"""回答反馈与检索质量度量。

钉住四条不变量：

1. **一条消息一个人只有一票**：重复提交是改票，不是堆票（否则差评率失真）
2. **差评必须给原因**：没有原因的差评只能统计比例，不能指导改进
3. **不能评价别人的会话**：反馈是本人的判断，不是可代投的票
4. **统计接口要权限**：内部质量数据不能对全员开放

另外钉住重问检测的核心判据（Jaccard 相似度）——
它比点赞更真实：多数人不会点按钮，但会直接重问一遍。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.db.models import Feedback, Message, Permission, Role, RolePermission, Session, User, UserRole
from eap.platform_gateway.app import create_app
from eap.platform_gateway.feedback_api import _jaccard
from tests.conftest import make_settings

ADMIN = "u_fb_admin"
ME = "u_fb_me"
OTHER = "u_fb_other"
SESSION_ID = "s_fb_test01"


def _hdr(uid: str) -> dict:
    return {"x-eap-user-id": uid}


@pytest.fixture()
async def env(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'fb.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add_all(
            [
                Permission(id="admin:usage:read", code="admin:usage:read", description="看用量"),
                Role(id="r_fb_admin", code="fb_admin", name="反馈管理员"),
                User(id=ADMIN, username="fb_admin", display_name="管理员", status="active", user_type="local"),
                User(id=ME, username="fb_me", display_name="我", status="active", user_type="local"),
                User(id=OTHER, username="fb_other", display_name="别人", status="active", user_type="local"),
                RolePermission(role_id="r_fb_admin", permission_code="admin:usage:read"),
                UserRole(user_id=ADMIN, role_id="r_fb_admin"),
                Session(id=SESSION_ID, user_id=ME, title="测试会话"),
            ]
        )
        await s.flush()
        # 两条助手回答：一条属于我，一条属于别人
        s.add_all(
            [
                Message(id=1001, session_id=SESSION_ID, role="assistant", content="回答 A", trace_id="t1"),
                Message(id=1002, session_id="s_fb_other", role="assistant", content="回答 B"),
                Message(id=1003, session_id=SESSION_ID, role="user", content="问题"),
                Session(id="s_fb_other", user_id=OTHER, title="别人的会话"),
            ]
        )
        await s.commit()

    app = create_app(settings)
    app.state.sessionmaker = sm
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield {"client": c, "sm": sm}
    await engine.dispose()


async def test_down_vote_requires_reason(env) -> None:
    r = await env["client"].post(
        "/v1/feedback", headers=_hdr(ME), json={"message_id": 1001, "rating": -1}
    )
    assert r.status_code == 400
    assert "原因" in r.text


async def test_vote_upsert_keeps_single_row(env) -> None:
    c = env["client"]
    first = await c.post(
        "/v1/feedback",
        headers=_hdr(ME),
        json={"message_id": 1001, "rating": -1, "reason": "incomplete", "comment": "少细节"},
    )
    assert first.status_code == 200 and first.json()["action"] == "created"

    second = await c.post("/v1/feedback", headers=_hdr(ME), json={"message_id": 1001, "rating": 1})
    assert second.status_code == 200 and second.json()["action"] == "updated"

    from sqlalchemy import func, select

    async with env["sm"]() as s:
        n = (await s.execute(select(func.count()).select_from(Feedback))).scalar()
        row = (await s.execute(select(Feedback))).scalars().first()
    assert n == 1, "同一条消息同一个人只应有一票"
    assert row.rating == 1 and row.reason == "", "改票要覆盖旧原因，不能残留"


def test_cannot_vote_others_session() -> None:
    """不能评价别人的会话。

    直接测判定函数而不是打接口：`auth.mode=disabled`（本地/测试）会整体跳过鉴权，
    接口级断言永远返回 200 —— 那种"测试通过但什么也没验证"的情况比没测更糟。
    """
    from types import SimpleNamespace

    from eap.errors import Forbidden
    from eap.platform_gateway.feedback_api import ensure_can_vote

    me = SimpleNamespace(user_id=ME, is_superuser=False)
    ensure_can_vote(ME, me)  # 自己的会话：放行

    with pytest.raises(Forbidden):
        ensure_can_vote(OTHER, me)  # 别人的会话：拒绝

    ensure_can_vote(OTHER, me, is_superuser=True)  # 超管可复核


async def test_cannot_vote_user_message(env) -> None:
    r = await env["client"].post("/v1/feedback", headers=_hdr(ME), json={"message_id": 1003, "rating": 1})
    assert r.status_code == 400
    assert "助手" in r.text


async def test_stats_shape(env) -> None:
    """统计接口的形状（权限拦截由 rbac 的接口权限矩阵测试覆盖）。"""
    r = await env["client"].get("/v1/admin/feedback/stats", headers=_hdr(ADMIN))
    assert r.status_code == 200
    body = r.json()
    for key in ("votes", "adoption_rate", "coverage", "reasons", "daily", "reask"):
        assert key in body


async def test_kb_quality_shape(env) -> None:
    r = await env["client"].get("/v1/admin/kb/quality", headers=_hdr(ADMIN), params={"days": 7})
    assert r.status_code == 200
    body = r.json()
    for key in ("strong_rate", "weak_rate", "zero_rate", "latency_p95_ms", "top_weak"):
        assert key in body


def test_reask_similarity_threshold() -> None:
    """重问判据：内容词重合度高才算重问，换个话题不算。"""
    a = {"备份", "多久", "一次", "执行"}
    b = {"备份", "几次", "保留", "执行"}
    c = {"切片", "大小", "设置", "调整"}
    same_topic, other_topic = _jaccard(a, b), _jaccard(a, c)
    assert same_topic > other_topic, "同话题换措辞的重合度必须高于换话题"
    assert other_topic == 0.0
    # 0.5 的阈值偏保守（宁少算不多算）：把它当成"下限信号"而不是精确指标
    assert 0.3 <= same_topic <= 0.6  # 实测同话题约 0.33，阈值取 0.35 才抓得住
