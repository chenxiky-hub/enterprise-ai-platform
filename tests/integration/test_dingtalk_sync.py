"""钉钉同步：真 HTTP 打通（对着 mock 服务），验证幂等与停用策略。

为什么用真 HTTP 而不是 mock 掉 client：
  协议细节（errcode 判定、翻页字段名、token 只取一次）正是最容易错的地方，
  把它们 mock 掉等于只测了自己写的 if。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import (
    Department,
    DeptRoleMapping,
    DingTalkSyncLog,
    Role,
    User,
    UserDepartment,
    UserRole,
)
from eap.dingtalk.client import DingTalkClient
from eap.dingtalk.sync import sync
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def mock_dt():
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.Popen(  # noqa: S603 命令与参数均为常量，无外部输入
        [
            sys.executable,
            "-m",
            "uvicorn",
            "scripts.mock_dingtalk:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # 等就绪
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture()
async def sm(tmp_path):
    engine = build_engine(make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'dt.db'}"}))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = build_sessionmaker(engine)
    async with session_scope(session_maker) as s:
        s.add(Role(id="r_viewer", code="viewer", name="只读", description=""))
    yield session_maker
    await engine.dispose()


def _client(base: str) -> DingTalkClient:
    return DingTalkClient(app_key="mock-key", app_secret="mock-secret", base_url=base)


@pytest.mark.parametrize("force_ipv4", [False, True])
async def test_token_cached(mock_dt, force_ipv4):
    c = DingTalkClient(app_key="mock-key", app_secret="mock-secret", base_url=mock_dt, force_ipv4=force_ipv4)
    t1 = await c.token()
    t2 = await c.token()
    assert t1 == t2 == "mock-access-token"


async def test_departments_and_members(mock_dt):
    c = _client(mock_dt)
    subs = await c.sub_departments("1")
    assert {d.name for d in subs} == {"IT 中心", "采购部"}
    users = await c.users_in_dept("110")
    assert {u.name for u in users} == {"吴传榜", "林小雨", "孙悦"}


async def test_sync_creates_users_with_dept_links(mock_dt, sm):
    result = await sync(sm, _client(mock_dt), triggered_by="u_admin", root_dept="1", default_role="viewer")
    assert result.status == "ok"
    assert result.depts == 5  # 根部门 + IT 中心 / 平台组 / 应用组 / 采购部
    assert result.users_created == 6

    async with session_scope(sm) as s:
        users = (await s.execute(select(User))).scalars().all()
        assert len(users) == 6
        wcb = next(u for u in users if u.display_name == "吴传榜")
        assert wcb.user_type == "dingtalk_employee"
        assert wcb.mobile == "13800000001"
        assert wcb.department == "IT 中心"
        # 工号作登录名
        assert wcb.username == "S0001"
        # 一人两部门
        links = (await s.execute(select(UserDepartment).where(UserDepartment.user_id == wcb.id))).scalars().all()
        assert len(links) == 2
        assert sum(1 for link in links if link.is_primary) == 1
        # 默认角色
        roles = (await s.execute(select(UserRole).where(UserRole.user_id == wcb.id))).scalars().all()
        assert len(roles) == 1
        # 部门树 path
        dept = (await s.execute(select(Department).where(Department.name == "平台组"))).scalar_one()
        assert dept.path == "IT 中心/平台组"


async def test_sync_is_idempotent(mock_dt, sm):
    first = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    second = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    assert first.users_created == 6
    assert second.users_created == 0
    assert second.users_updated == 6
    async with session_scope(sm) as s:
        assert len((await s.execute(select(User))).scalars().all()) == 6


async def test_missing_user_is_disabled_not_deleted(mock_dt, sm):
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    # 手工造一个"钉钉里已不存在"的人
    async with session_scope(sm) as s:
        s.add(
            User(
                id="u_ghost",
                user_type="dingtalk_employee",
                username="ghost",
                display_name="离职员工",
                password_hash="!x!",
                dingtalk_user_id="9999",
                status="active",
            )
        )
    result = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer", disable_missing=True)
    assert result.users_disabled == 1
    async with session_scope(sm) as s:
        ghost = await s.get(User, "u_ghost")
        assert ghost is not None, "不能删除用户，只停用"
        assert ghost.status == "disabled"
        assert ghost.token_version == 2, "停用必须让已签发的 token 失效"


async def test_sync_log_written(mock_dt, sm):
    result = await sync(sm, _client(mock_dt), triggered_by="u_admin", root_dept="1", default_role="viewer")
    async with session_scope(sm) as s:
        row = await s.get(DingTalkSyncLog, result.sync_id)
        assert row is not None
        assert row.status == "ok"
        assert row.triggered_by == "u_admin"
        assert row.finished_at is not None


async def test_bad_credentials_fail_cleanly(tmp_path):
    engine = build_engine(make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'x.db'}"}))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    s_maker = build_sessionmaker(engine)
    client = DingTalkClient(app_key="k", app_secret="s", base_url="http://127.0.0.1:1")  # 必连不上
    result = await sync(s_maker, client, root_dept="1", default_role="viewer")
    assert result.status == "failed"
    assert result.errors
    await engine.dispose()


async def test_missing_user_kept_active_by_default(mock_dt, sm):
    """默认不停用：首次接入通讯录不全，停用会把同事锁在门外。"""
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    async with session_scope(sm) as s:
        s.add(
            User(
                id="u_ghost2",
                user_type="dingtalk_employee",
                username="ghost2",
                display_name="不在钉钉里的人",
                password_hash="!x!",
                dingtalk_user_id="8888",
                status="active",
            )
        )
    result = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    assert result.users_disabled == 0
    async with session_scope(sm) as s:
        ghost = await s.get(User, "u_ghost2")
        assert ghost.status == "active"


async def test_admin_never_disabled_even_when_enabled(mock_dt, sm):
    """即使开启停用，平台管理员也绝不能被同步停掉（否则一次同步能把运维锁在门外）。"""
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    async with session_scope(sm) as s:
        s.add(Role(id="r_admin", code="platform_admin", name="平台管理员", description=""))
    async with session_scope(sm) as s:
        s.add(
            User(
                id="u_boss",
                user_type="dingtalk_employee",
                username="boss",
                display_name="管理员",
                password_hash="!x!",
                dingtalk_user_id="7777",
                status="active",
            )
        )
        s.add(UserRole(user_id="u_boss", role_id="r_admin"))
    result = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer", disable_missing=True)
    async with session_scope(sm) as s:
        boss = await s.get(User, "u_boss")
        assert boss.status == "active", "管理员被同步停用了，这是不可接受的"
        assert result.users_disabled == 0


# ---------------------------------------------------------------- 部门 → 角色映射
async def _dept_id(sm, name: str) -> str:
    async with session_scope(sm) as s:
        row = (await s.execute(select(Department).where(Department.name == name))).scalar_one()
        return row.dept_id


async def _role_ids(sm, user_id: str) -> set[str]:
    async with session_scope(sm) as s:
        rows = (await s.execute(select(UserRole).where(UserRole.user_id == user_id))).scalars().all()
        roles = (await s.execute(select(Role))).scalars().all()
        by_id = {r.id: r.code for r in roles}
        return {by_id.get(r.role_id, r.role_id) for r in rows}


async def test_dept_mapping_grants_role(mock_dt, sm):
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    d110 = await _dept_id(sm, "平台组")
    async with session_scope(sm) as s:
        s.add(Role(id="r_planner", code="purchase_planner", name="采购计划员", description=""))
    async with session_scope(sm) as s:
        s.add(DeptRoleMapping(id="m1", dept_id=d110, role_id="r_planner", include_children=False))

    result = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    assert result.roles_granted >= 1

    async with session_scope(sm) as s:
        uid = (await s.execute(select(User).where(User.display_name == "林小雨"))).scalar_one().id
    assert "purchase_planner" in await _role_ids(sm, uid)


async def test_mapping_include_children(mock_dt, sm):
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    d100 = await _dept_id(sm, "IT 中心")  # 平台组/应用组 的父部门
    async with session_scope(sm) as s:
        s.add(Role(id="r_planner2", code="purchase_planner", name="采购计划员", description=""))
    async with session_scope(sm) as s:
        s.add(DeptRoleMapping(id="m2", dept_id=d100, role_id="r_planner2", include_children=True))

    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    async with session_scope(sm) as s:
        # 陈默在「应用组」，是 IT 中心的子部门
        uid = (await s.execute(select(User).where(User.display_name == "陈默"))).scalar_one().id
    assert "purchase_planner" in await _role_ids(sm, uid)


async def test_removing_mapping_revokes_only_auto_roles(mock_dt, sm):
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    d110 = await _dept_id(sm, "平台组")
    async with session_scope(sm) as s:
        s.add(Role(id="r_extra", code="purchase_planner", name="采购计划员", description=""))
    async with session_scope(sm) as s:
        s.add(DeptRoleMapping(id="m3", dept_id=d110, role_id="r_extra", include_children=False))
    await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")

    async with session_scope(sm) as s:
        s.add(Role(id="r_extra2", code="viewer2", name="手工角色", description=""))
    async with session_scope(sm) as s:
        uid = (await s.execute(select(User).where(User.display_name == "林小雨"))).scalar_one().id
        s.add(UserRole(user_id=uid, role_id="r_extra2", source="manual"))

    # 删掉映射再同步：自动角色被回收，手工角色保留
    async with session_scope(sm) as s:
        m = await s.get(DeptRoleMapping, "m3")
        await s.delete(m)
    result = await sync(sm, _client(mock_dt), root_dept="1", default_role="viewer")
    assert result.roles_revoked >= 1
    roles = await _role_ids(sm, uid)
    assert "purchase_planner" not in roles, "部门映射撤掉后，自动授予的角色应被回收"
    assert "viewer2" in roles, "手工授予的角色绝不能被同步回收"
    assert "viewer" in roles, "默认角色应保留"
