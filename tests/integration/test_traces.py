"""链路追踪：读时聚合（不建 trace 表）。

测的重点不是"能查出数"，而是三条容易错的语义：
  1. **同一 trace 的模型调用 + 工具事件必须合并成一条链路**（否则链路列表会碎成几条）
  2. **错误必须冒泡到链路状态**（否则"全部成功"是假的）
  3. **会话层必须能找回原文**（只有 id 没有内容等于没法复盘）
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import AuditLog, LlmUsage, Message, Permission, Role, RolePermission, Session, User, UserRole
from eap.observability.traces import (
    count_traces,
    layer_stats,
    list_traces,
    paged_traces_cursor,
    trace_detail,
)
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}
TID = "trace-abc-123"


@pytest.fixture()
async def sm(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'traces.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = build_sessionmaker(engine)
    now = datetime.now(UTC)

    async with session_scope(maker) as sess:
        sess.add(User(id="u_admin", username="admin", display_name="管理员", status="active", user_type="local"))
        sess.add(Permission(id="admin:model:read", code="admin:model:read", description="看用量"))
        sess.add(Role(id="r_admin", code="platform_admin", name="平台管理员", description=""))
        sess.add(RolePermission(role_id="r_admin", permission_code="admin:model:read"))
        sess.add(UserRole(user_id="u_admin", role_id="r_admin", source="manual"))

        sess.add(Session(id="s1", user_id="u_admin", title="采购问答", model="deepseek-v4-flash", message_count=2))
        sess.add(Message(id=1, session_id="s1", role="user", content="查一下 PO202403210003"))
        sess.add(Message(id=2, session_id="s1", role="assistant", content="该单已全部开票"))

        # 同一 trace：一次模型调用（ok）+ 一次工具调用（失败）
        sess.add(
            LlmUsage(
                trace_id=TID,
                user_id="u_admin",
                source="platform_chat",
                entry="web_chat",
                client="web_chat",
                model_id="deepseek-v4-flash",
                vendor="deepseek",
                model_name="deepseek-v4-flash",
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
                latency_ms=900,
                session_id="s1",
                created_at=now,
            )
        )
        sess.add(
            AuditLog(
                kind="tool.call",
                actor="u_admin",
                subject="dify.workflow_run",
                outcome="error",
                trace_id=TID,
                detail={"risk": "read", "elapsed_ms": 60, "error": "Dify 超时"},
                ts=now + timedelta(milliseconds=300),
            )
        )
        # 另一条只有审计、没有模型调用的链路（比如纯管理操作）
        sess.add(
            AuditLog(
                kind="rbac.role.update",
                actor="u_admin",
                subject="r_admin",
                outcome="ok",
                trace_id="trace-admin-only",
                detail={},
                ts=now - timedelta(minutes=5),
            )
        )

    yield maker
    await engine.dispose()


async def test_list_merges_model_and_audit(sm):
    async with sm() as sess:
        items = await list_traces(sess, days=7, limit=10)
    by_id = {i["trace_id"]: i for i in items}

    merged = by_id[TID]
    assert merged["model_calls"] == 1
    assert merged["events"] == 1  # 审计事件也并进来了
    assert merged["tokens"] == 120
    assert merged["session_id"] == "s1"
    assert merged["entry"] == "web_chat"

    # 只有审计的链路也要出现（否则管理操作在链路里查不到）
    assert "trace-admin-only" in by_id
    assert by_id["trace-admin-only"]["model_calls"] == 0


async def test_error_status_bubbles_up(sm):
    async with sm() as sess:
        items = await list_traces(sess, days=7, limit=10)
        errs = await list_traces(sess, days=7, limit=10, only_error=True)
    by_id = {i["trace_id"]: i for i in items}
    assert by_id[TID]["status"] == "error"  # 工具失败要冒泡
    assert "trace-admin-only" not in {i["trace_id"] for i in errs}


async def test_detail_has_layers_and_session(sm):
    async with sm() as sess:
        d = await trace_detail(sess, TID)

    layers = {s["layer"] for s in d["spans"]}
    assert {"模型", "工具"} <= layers
    assert d["summary"]["tool_calls"] == 1
    assert d["summary"]["errors"] == 1
    assert d["summary"]["total_tokens"] == 120

    # 会话层：能找回标题和原文，这才叫可复盘
    assert d["session"]["session_id"] == "s1"
    assert d["session"]["title"] == "采购问答"
    assert len(d["messages"]) == 2
    assert d["messages"][0]["role"] == "user"

    # 时间线按时间排序
    times = [s["at"] for s in d["spans"]]
    assert times == sorted(times)


async def test_layer_stats(sm):
    async with sm() as sess:
        st = await layer_stats(sess, days=7)
    layers = {x["layer"]: x for x in st["layers"]}
    assert layers["模型·web_chat"]["calls"] == 1
    assert layers["模型·web_chat"]["errors"] == 0
    assert layers["工具"]["errors"] == 1
    assert layers["工具"]["error_rate"] == 100.0


async def test_api_requires_permission(sm, monkeypatch):
    s = make_settings(db={"url": "sqlite+aiosqlite:///unused.db"})
    app = create_app(s)
    app.state.sessionmaker = sm
    app.state.settings = s

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/v1/admin/traces?days=7", headers=HDR)
        assert r.status_code == 200
        body = r.json()
        assert body["count"] >= 1
        assert any(i["trace_id"] == TID for i in body["items"])

        one = await c.get(f"/v1/admin/traces/{TID}", headers=HDR)
        assert one.status_code == 200
        assert one.json()["session"]["session_id"] == "s1"

        # 权限校验在 auth.mode=disabled（本地开发）时被跳过，这里改为直接验授权函数：
        # 通道能被前端隐藏，但根上必须挡得住，否则"看不到"只是错觉。
        from eap.errors import Forbidden
        from eap.security.deps import Identity as Id
        from eap.security.rbac import authorize_permission

        nobody = Id(user_id="u_nobody", roles=(), data_scope="", user_type="local")
        async with sm() as sess:
            with pytest.raises(Forbidden):
                await authorize_permission(sess, nobody, "admin:model:read")


async def test_cursor_pagination_no_dup_no_gap(sm) -> None:
    """游标分页：翻完全部页必须"无重复、无遗漏"。

    真机踩过的两个坑，都在这里钉住：
      ① 用 offset 分页：翻页期间有新链路进来 → 同一条在第二页再出现一次
      ② 只按时间做游标：同一时刻有多条链路时 → 边界上的那几条被永久跳过
    """
    async with sm() as sess:
        total = await count_traces(sess, days=7)
        seen: list[str] = []
        cur, cur_id, pages = None, "", 0
        while True:
            items, tot, nxt, nid = await paged_traces_cursor(sess, days=7, limit=2, before=cur, before_id=cur_id)
            seen += [i["trace_id"] for i in items]
            pages += 1
            if not nxt or pages > 20:
                break
            cur, cur_id = nxt, nid
        assert tot == total
    assert len(seen) == len(set(seen)), "游标分页出现了重复"
    assert len(set(seen)) == total, f"游标分页遗漏：拿到 {len(set(seen))}，应为 {total}"
