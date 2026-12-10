"""审批与权限中心：申请 → 审批 → 生效 → 留痕。

钉住四条不变量（都是"不做就等于没做"的那类）：

1. 审批通过后权限**真的到位**（load_grants 能看到 user_permissions）
2. 审批不改角色（同角色的其他人不受影响）
3. 不能审批自己提交的申请（超管除外）
4. 每条决定留痕：decided_by / decided_at / decision_note 都落库
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.db.models import Permission, Role, RolePermission, User, UserRole
from eap.platform_gateway.app import create_app
from eap.security.rbac import load_grants
from tests.conftest import make_settings

ADMIN = "u_admin_t"
PLANNER = "u_planner_t"
OTHER = "u_other_t"


def _hdr(uid: str) -> dict:
    return {"x-eap-user-id": uid}


async def _grants(settings, user_id: str) -> set[str]:
    """用独立连接读权限：模拟"审批之后，下一次请求拿到的授权"。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = build_engine(settings)
    try:
        sm = async_sessionmaker(engine, expire_on_commit=False)
        async with sm() as s:
            granted, _ = await load_grants(s, user_id)
        return granted
    finally:
        await engine.dispose()


@pytest.fixture()
async def env(tmp_path):
    """注意：必须用**文件型** sqlite。内存库在 app 与测试之间是两个独立实例，
    表建了也看不到（踩过：no such table）。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'ap.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        # 先落主表再落关系表：没有 relationship 的对象，SQLAlchemy 不保证插入顺序
        s.add_all(
            [
                User(
                    id=ADMIN,
                    username="admin_t",
                    display_name="测试管理员",
                    status="active",
                    is_superuser=True,
                    user_type="local",
                ),
                User(id=PLANNER, username="planner_t", display_name="测试计划员", status="active", user_type="local"),
                User(id=OTHER, username="other_t", display_name="同角色的另一个人", status="active", user_type="local"),
                Role(id="r_planner_t", code="planner_t", name="计划员"),
                # 权限码本身也要先存在：role_permissions.permission_code 是外键
                Permission(id="menu:chat", code="menu:chat", description="菜单：对话"),
                Permission(id="admin:approval:decide", code="admin:approval:decide", description="审批：处理申请"),
            ]
        )
        await s.flush()
        s.add_all(
            [
                RolePermission(role_id="r_planner_t", permission_code="menu:chat"),
                UserRole(user_id=PLANNER, role_id="r_planner_t"),
                UserRole(user_id=OTHER, role_id="r_planner_t"),
            ]
        )
        await s.commit()

    await engine.dispose()
    app = create_app(settings)
    yield app, settings
    await engine.dispose()


@pytest.fixture()
async def client(env):
    app, _ = env
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=True), base_url="http://t") as c:
        yield c


async def test_apply_then_approve_grants_permission(env, client):
    """通过后权限必须真的生效——这是整个功能的意义。"""
    _, settings = env
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "ifs.pickup_receive_query", "reason": "要做交付分析"},
    )
    assert r.status_code == 200, r.text
    aid = r.json()["id"]

    # 审批前：没有这个权限
    assert "tool:ifs.pickup_receive_query:call" not in await _grants(settings, PLANNER)

    r2 = await client.post(f"/v1/approvals/{aid}/decide", headers=_hdr(ADMIN), json={"approve": True, "note": "同意"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["granted"] == "tool:ifs.pickup_receive_query:call"

    # 审批后：权限到位
    assert "tool:ifs.pickup_receive_query:call" in await _grants(settings, PLANNER)

    # 同角色的另一个人**没有**拿到（审批不改角色）
    assert "tool:ifs.pickup_receive_query:call" not in await _grants(settings, OTHER)


async def test_reject_does_not_grant(env, client):
    _, settings = env
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "dify.wf_secret", "reason": "想试试"},
    )
    aid = r.json()["id"]
    r2 = await client.post(
        f"/v1/approvals/{aid}/decide", headers=_hdr(ADMIN), json={"approve": False, "note": "与岗位无关"}
    )
    assert r2.json()["status"] == "rejected"
    assert "tool:dify.wf_secret:call" not in await _grants(settings, PLANNER)


async def test_superuser_cannot_decide_own_request(env, client):
    """超管也不能自批：这条规则的唯一意义就是没有例外。"""
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(ADMIN),
        json={"kind": "tool_grant", "target": "kb.search", "reason": "超管自己提"},
    )
    aid = r.json()["id"]
    r2 = await client.post(f"/v1/approvals/{aid}/decide", headers=_hdr(ADMIN), json={"approve": True, "note": ""})
    assert r2.status_code == 403, r2.text


async def test_cannot_decide_own_request(env, client):
    """自己批自己等于没审批。"""
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "perm_grant", "target": "admin:trace:content", "reason": "自己给自己开权限"},
    )
    aid = r.json()["id"]
    # 给计划员临时加审批权，模拟"他有权限但不能批自己"
    _, settings = env
    from sqlalchemy.ext.asyncio import async_sessionmaker

    eng = build_engine(settings)
    sm = async_sessionmaker(eng, expire_on_commit=False)
    async with sm() as s:
        s.add(RolePermission(role_id="r_planner_t", permission_code="admin:approval:decide"))
        await s.commit()
    await eng.dispose()

    r2 = await client.post(f"/v1/approvals/{aid}/decide", headers=_hdr(PLANNER), json={"approve": True, "note": ""})
    assert r2.status_code == 403, r2.text


async def test_decision_is_auditable(env, client):
    """留痕：谁批的、什么时候、什么意见。"""
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "kb.search", "reason": "查制度"},
    )
    aid = r.json()["id"]
    await client.post(f"/v1/approvals/{aid}/decide", headers=_hdr(ADMIN), json={"approve": True, "note": "已核岗位"})

    lst = await client.get("/v1/approvals", headers=_hdr(ADMIN), params={"scope": "all"})
    item = next(i for i in lst.json()["items"] if i["id"] == aid)
    assert item["status"] == "approved"
    assert item["decided_by"] == ADMIN
    assert item["decided_at"]
    assert item["decision_note"] == "已核岗位"
    assert item["requested_name"] == "测试计划员"


async def test_duplicate_apply_is_idempotent(env, client):
    body = {"kind": "tool_grant", "target": "kb.search", "reason": "重复提交"}
    r1 = await client.post("/v1/approvals", headers=_hdr(PLANNER), json=body)
    r2 = await client.post("/v1/approvals", headers=_hdr(PLANNER), json=body)
    assert r1.json()["id"] == r2.json()["id"]
    assert r2.json()["duplicated"] is True


async def test_own_request_not_in_pending_scope(env, client):
    """ "待我审批"只列我可以处理的：自己提的单必须只出现在「我提的申请」。"""
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "kb.search", "reason": "自己提的"},
    )
    aid = r.json()["id"]

    pending = await client.get("/v1/approvals", headers=_hdr(PLANNER), params={"scope": "pending"})
    assert pending.json()["count"] == 0

    mine = await client.get("/v1/approvals", headers=_hdr(PLANNER), params={"scope": "mine"})
    assert [i["id"] for i in mine.json()["items"]] == [aid]


async def test_summary_does_not_count_own_pending(env, client):
    """角标「待我审」不能把自己的单算进去——否则永远消不掉的红点。"""
    await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "kb.search", "reason": "自己的"},
    )
    # 给计划员审批权，模拟"他有审批权限、但只有自己提的单"
    _, settings = env
    from sqlalchemy.ext.asyncio import async_sessionmaker

    eng = build_engine(settings)
    sm = async_sessionmaker(eng, expire_on_commit=False)
    async with sm() as s:
        s.add(RolePermission(role_id="r_planner_t", permission_code="admin:approval:decide"))
        await s.commit()
    await eng.dispose()

    sum_ = await client.get("/v1/approvals/summary", headers=_hdr(PLANNER))
    body = sum_.json()
    assert body["can_decide"] is True
    assert body["pending_total"] == 0
    assert body["mine_pending"] == 1


async def test_mine_scope_only_shows_own(env, client):
    await client.post(
        "/v1/approvals", headers=_hdr(PLANNER), json={"kind": "tool_grant", "target": "kb.search", "reason": "a"}
    )
    mine = await client.get("/v1/approvals", headers=_hdr(OTHER), params={"scope": "mine"})
    assert mine.json()["count"] == 0


async def test_expiring_grant_stops_working_after_expiry(env, client):
    """临时授权到期即失效——靠"读时判断"，不靠定时任务。
    （定时任务一旦挂了，过期权限会永远有效，那比不做过期更危险。）"""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from eap.db.models import UserPermission

    _, settings = env
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "dify.wf_temp", "reason": "临时排查"},
    )
    aid = r.json()["id"]
    await client.post(
        f"/v1/approvals/{aid}/decide",
        headers=_hdr(ADMIN),
        json={"approve": True, "note": "只给 7 天", "expires_in_days": 7},
    )

    # 未到期：有权限
    assert "tool:dify.wf_temp:call" in await _grants(settings, PLANNER)

    # 手工把有效期改到过去（模拟 7 天后）
    from sqlalchemy.ext.asyncio import async_sessionmaker

    eng = build_engine(settings)
    sm = async_sessionmaker(eng, expire_on_commit=False)
    async with sm() as s:
        row = (
            await s.execute(select(UserPermission).where(UserPermission.permission_code == "tool:dify.wf_temp:call"))
        ).scalar_one()
        assert row.expires_at is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await s.commit()
    await eng.dispose()

    # 到期后：权限消失
    assert "tool:dify.wf_temp:call" not in await _grants(settings, PLANNER)


async def test_all_scope_degrades_for_non_decider(env, client, monkeypatch):
    """没有审批权的人看「全部记录」：降级为只看自己的，而不是 403 一片空白。

    这是用户报"我提的申请在记录里找不到"的直接原因之一：
    接口 403 → 前端只有一条红字，列表空 → 看起来像提交丢了。
    """
    r = await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "kb.search", "reason": "降级验证"},
    )
    aid = r.json()["id"]

    # 测试环境 auth.mode=disabled 会跳过权限校验（dev_mode），所以这里显式模拟"没有审批权"
    from eap.errors import Forbidden
    from eap.platform_gateway import approvals_api

    async def _deny(*_a, **_kw):
        raise Forbidden("缺少权限 admin:approval:decide")

    monkeypatch.setattr(approvals_api, "authorize_permission", _deny)

    resp = await client.get("/v1/approvals", headers=_hdr(PLANNER), params={"scope": "all"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["degraded"] is True
    assert [i["id"] for i in body["items"]] == [aid]


async def test_all_scope_full_for_decider(env, client):
    """有审批权的人看「全部记录」：能看到别人的单，degraded=False。"""
    await client.post(
        "/v1/approvals",
        headers=_hdr(PLANNER),
        json={"kind": "tool_grant", "target": "kb.search", "reason": "管理员可见"},
    )
    resp = await client.get("/v1/approvals", headers=_hdr(ADMIN), params={"scope": "all"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert body["count"] == 1


async def test_kind_filter(env, client):
    """按类型筛选：模型密钥 / 技能 / 工具 MCP 各自独立。"""
    for kind, target in (("model_key", "外部供应商"), ("skill_grant", "采购摘要"), ("tool_grant", "ifs.pickup_query")):
        await client.post("/v1/approvals", headers=_hdr(PLANNER), json={"kind": kind, "target": target, "reason": "x"})

    r = await client.get("/v1/approvals", headers=_hdr(PLANNER), params={"scope": "mine", "kind": "model_key"})
    kinds = [i["kind"] for i in r.json()["items"]]
    assert kinds == ["model_key"]

    bad = await client.get("/v1/approvals", headers=_hdr(PLANNER), params={"scope": "mine", "kind": "nope"})
    assert bad.status_code == 400

    # "模型订阅"不在 approvals 表里，但筛选值必须被接受（前端会传它），返回空而不是 400
    sub = await client.get(
        "/v1/approvals", headers=_hdr(PLANNER), params={"scope": "mine", "kind": "model_subscription"}
    )
    assert sub.status_code == 200, sub.text
    assert sub.json()["items"] == []

    # 反过来：建单时不允许用这个只读筛选值
    created = await client.post(
        "/v1/approvals", headers=_hdr(PLANNER), json={"kind": "model_subscription", "target": "x", "reason": "y"}
    )
    assert created.status_code == 400


async def test_dept_scope_limits_decider_visibility(env, client):
    """data_scope=dept 的审批人只看本部门 + 自己——否则"审批人"等于全公司上帝视角。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from eap.db.models import User

    _, settings = env
    eng = build_engine(settings)
    sm = async_sessionmaker(eng, expire_on_commit=False)
    async with sm() as s:
        s.add_all(
            [
                User(
                    id="u_other_dept",
                    username="other",
                    display_name="别的部门",
                    user_type="local",
                    department="销售部",
                ),
                User(
                    id="u_same_dept",
                    username="mate",
                    display_name="同部门",
                    user_type="local",
                    department="采购部",
                ),
            ]
        )
        await s.flush()
        # planner 设为部门范围，并给审批权
        me = await s.get(User, PLANNER)
        me.data_scope = "dept"
        me.department = "采购部"
        s.add(RolePermission(role_id="r_planner_t", permission_code="admin:approval:decide"))
        await s.commit()
    await eng.dispose()

    for uid in ("u_other_dept", "u_same_dept", PLANNER):
        await client.post(
            "/v1/approvals",
            headers=_hdr(uid),
            json={"kind": "tool_grant", "target": "kb.search", "reason": uid},
        )

    r = await client.get("/v1/approvals", headers=_hdr(PLANNER), params={"scope": "all"})
    body = r.json()
    got = sorted(i["requested_by"] for i in body["items"])
    assert "u_other_dept" not in got, got
    assert "u_same_dept" in got and PLANNER in got
    assert "本部门" in body["scope_note"]
