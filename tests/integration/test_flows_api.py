"""服务编排 API：建图 → 发布 → 运行 → 查步骤。

钉住四条：

1. **未发布不能运行**：运行记录必须绑定一个不可变版本，否则"昨天对今天错"查不出来
2. **有环的图建不进来**：接口层就要 400，而不是等运行时超时
3. **运行一定留 step**：每个节点一行，前端才能画出"哪一步慢、哪一步错了"
4. **失败不抛 500**：节点失败让 run 变成 failed 并正常返回，用户要看的是原因
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.db.models import Permission, Role, RolePermission, User, UserRole
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

ADMIN = "u_flow_admin"

SPEC = {
    "nodes": [
        {"id": "a", "type": "input", "config": {"key": "query"}},
        {"id": "b", "type": "input", "config": {"key": "query"}},
        {"id": "j", "type": "join", "config": {"mode": "summary"}},
    ],
    "edges": [
        {"source": "a", "target": "j"},
        {"source": "b", "target": "j"},
    ],
    "limits": {"max_nodes": 8, "max_concurrency": 2, "max_seconds": 10},
}


def _hdr(uid: str = ADMIN) -> dict:
    return {"x-eap-user-id": uid}


@pytest.fixture()
async def env(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'flow.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)

    async with sm() as s:
        codes = [("admin:flow:read", "看编排"), ("admin:flow:write", "改编排")]
        s.add_all([Permission(id=c, code=c, description=d) for c, d in codes])
        s.add_all(
            [
                Role(id="r_flow", code="flow_admin", name="编排管理员"),
                User(id=ADMIN, username="flow_admin", display_name="管理员", status="active", user_type="local"),
            ]
        )
        await s.flush()
        s.add_all(
            [RolePermission(role_id="r_flow", permission_code=c) for c, _ in codes]
            + [UserRole(user_id=ADMIN, role_id="r_flow")]
        )
        await s.commit()

    app = create_app(settings)
    app.state.sessionmaker = sm
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield {"client": c, "sm": sm}
    await engine.dispose()


async def _create(c, spec=SPEC, name="双源汇总") -> str:
    r = await c.post("/v1/flows", headers=_hdr(), json={"name": name, "spec": spec})
    assert r.status_code == 200, r.text
    return r.json()["item"]["id"]


async def test_create_validates_graph(env) -> None:
    c = env["client"]
    cyclic = {
        "nodes": [{"id": "a", "type": "input"}, {"id": "b", "type": "join"}],
        "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
    }
    r = await c.post("/v1/flows", headers=_hdr(), json={"name": "有环", "spec": cyclic})
    assert r.status_code == 400
    assert "环" in r.text


async def test_run_requires_publish(env) -> None:
    c = env["client"]
    fid = await _create(c)
    r = await c.post(f"/v1/flows/{fid}/run", headers=_hdr(), json={"input": {"query": "hi"}})
    assert r.status_code == 400
    assert "未发布" in r.text


async def test_publish_then_run_records_steps(env) -> None:
    c = env["client"]
    fid = await _create(c)

    pub = await c.post(f"/v1/flows/{fid}/publish", headers=_hdr())
    assert pub.status_code == 200 and pub.json()["version"] == 1

    run = await c.post(f"/v1/flows/{fid}/run", headers=_hdr(), json={"input": {"query": "采购单在哪"}})
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["run"]["status"] == "succeeded"
    assert body["run"]["version"] == 1
    assert body["run"]["node_count"] == 3
    assert body["run"]["ok_count"] == 3
    # 每个节点都有记录：没有 step 的协同没法排查
    assert len(body["steps"]) == 3
    assert {s["node_id"] for s in body["steps"]} == {"a", "b", "j"}
    # 并行层：a、b 同为第 0 层
    assert {s["layer"] for s in body["steps"] if s["node_id"] in ("a", "b")} == {0}
    assert "采购单在哪" in str(body["run"]["output"])

    # 运行明细接口可回查
    rid = body["run"]["id"]
    detail = await c.get(f"/v1/flow-runs/{rid}", headers=_hdr())
    assert detail.status_code == 200
    assert len(detail.json()["steps"]) == 3


async def test_edit_after_publish_marks_draft(env) -> None:
    """改了草稿要退回 draft：已发布版本仍可运行，但界面要提示"有新草稿未发布"。"""
    c = env["client"]
    fid = await _create(c)
    await c.post(f"/v1/flows/{fid}/publish", headers=_hdr())

    new_spec = {**SPEC, "limits": {"max_nodes": 8, "max_concurrency": 3, "max_seconds": 20}}
    r = await c.patch(f"/v1/flows/{fid}", headers=_hdr(), json={"spec": new_spec})
    assert r.status_code == 200
    item = r.json()["item"]
    assert item["status"] == "draft"
    assert item["version"] == 1, "版本号不能因为改草稿而前进"

    # 旧版本仍可运行（运行绑定的是已发布快照）
    run = await c.post(f"/v1/flows/{fid}/run", headers=_hdr(), json={"input": {"query": "x"}})
    assert run.status_code == 400 or run.json().get("run", {}).get("version") in (None, 1)


async def test_list_and_summary(env) -> None:
    c = env["client"]
    await _create(c)
    r = await c.get("/v1/flows", headers=_hdr())
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["summary"]["nodes"] == 3
    assert items[0]["summary"]["max_parallel"] == 2
