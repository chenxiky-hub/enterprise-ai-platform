"""用户/角色/权限管理：CRUD 与三条"别把自己锁死"的保护。

这些保护不是洁癖：
  * 停用自己 / 摘掉自己的管理员角色 —— 一次误点就再也登不进来
  * 删掉还有人在用的角色 —— 那些人会变成"无角色"，但界面上看不出来
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import Permission, Role, RolePermission, User, UserRole
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'rbac.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)

    async with session_scope(sm) as sess:
        sess.add_all(
            [
                Permission(id="menu:chat", code="menu:chat", description="菜单：对话"),
                Permission(id="menu:system", code="menu:system", description="菜单：系统"),
                Permission(id="admin:user:write", code="admin:user:write", description="维护用户"),
            ]
        )
        sess.add(Role(id="r_admin", code="platform_admin", name="平台管理员", description=""))
        sess.add(Role(id="r_viewer", code="viewer", name="只读", description=""))

    async with session_scope(sm) as sess:
        sess.add_all(
            [
                RolePermission(role_id="r_admin", permission_code="menu:chat"),
                RolePermission(role_id="r_admin", permission_code="menu:system"),
                RolePermission(role_id="r_admin", permission_code="admin:user:write"),
                RolePermission(role_id="r_viewer", permission_code="menu:chat"),
            ]
        )

    async with session_scope(sm) as sess:
        sess.add(
            User(
                id="u_admin",
                user_type="dingtalk_employee",
                username="admin",
                display_name="管理员",
                password_hash="!x!",
                dingtalk_user_id="dt_admin",
                status="active",
                is_superuser=True,
            )
        )
        sess.add(
            User(
                id="u_staff",
                user_type="dingtalk_employee",
                username="staff",
                display_name="员工",
                password_hash="!x!",
                dingtalk_user_id="dt_staff",
                status="active",
            )
        )

    async with session_scope(sm) as sess:
        sess.add(UserRole(user_id="u_admin", role_id="r_admin", source="manual"))
        sess.add(UserRole(user_id="u_staff", role_id="r_viewer", source="dingtalk"))

    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c, sm
    await engine.dispose()


async def test_list_users_with_roles(env):
    c, _ = env
    r = await c.get("/v1/admin/users", headers=HDR)
    assert r.status_code == 200
    items = r.json()["items"]
    assert {u["username"] for u in items} == {"admin", "staff"}
    staff = next(u for u in items if u["username"] == "staff")
    assert staff["roles"][0]["code"] == "viewer"
    assert staff["roles"][0]["source"] == "dingtalk"


async def test_permission_catalog_grouped(env):
    c, _ = env
    r = await c.get("/v1/admin/permissions", headers=HDR)
    groups = {g["group"]: g for g in r.json()["groups"]}
    assert "菜单可见性" in groups
    assert any(i["code"] == "menu:chat" for i in groups["菜单可见性"]["items"])


async def test_patch_role_permissions(env):
    c, _ = env
    r = await c.patch("/v1/admin/roles/r_viewer", headers=HDR, json={"permissions": ["menu:chat", "menu:system"]})
    assert r.status_code == 200
    roles = (await c.get("/v1/admin/roles", headers=HDR)).json()["items"]
    viewer = next(x for x in roles if x["code"] == "viewer")
    assert set(viewer["permissions"]) == {"menu:chat", "menu:system"}


async def test_unknown_permission_code_rejected(env):
    c, _ = env
    r = await c.patch("/v1/admin/roles/r_viewer", headers=HDR, json={"permissions": ["menu:typo"]})
    assert r.status_code == 400
    assert "未知权限码" in r.json()["error"]["message"]


async def test_cannot_disable_self(env):
    c, _ = env
    r = await c.patch("/v1/admin/users/u_admin", headers=HDR, json={"status": "disabled"})
    assert r.status_code == 400
    assert "不能停用自己" in r.json()["error"]["message"]


async def test_cannot_drop_own_admin_role(env):
    c, _ = env
    r = await c.put("/v1/admin/users/u_admin/roles", headers=HDR, json={"role_ids": ["r_viewer"]})
    assert r.status_code == 400
    assert "平台管理员角色" in r.json()["error"]["message"]


async def test_cannot_delete_role_in_use(env):
    c, _ = env
    r = await c.delete("/v1/admin/roles/r_viewer", headers=HDR)
    assert r.status_code == 409
    assert "持有该角色" in r.json()["error"]["message"]


async def test_set_roles_keeps_dingtalk_grants(env):
    """手工设置角色只动 manual 那部分：部门映射来的角色由同步维护。"""
    c, _ = env
    r = await c.put("/v1/admin/users/u_staff/roles", headers=HDR, json={"role_ids": ["r_admin"]})
    assert r.status_code == 200
    body = r.json()
    assert body["manual"] == ["r_admin"]
    assert body["from_dingtalk"] == ["r_viewer"]

    users = (await c.get("/v1/admin/users", headers=HDR)).json()["items"]
    staff = next(u for u in users if u["username"] == "staff")
    codes = {x["code"] for x in staff["roles"]}
    assert codes == {"viewer", "platform_admin"}, "手工加的不能把自动授予冲掉"


async def test_user_detail_shows_effective_permissions(env):
    c, _ = env
    r = await c.get("/v1/admin/users/u_staff", headers=HDR)
    assert r.status_code == 200
    body = r.json()
    assert "menu:chat" in body["permissions"]
    assert body["is_superuser_effective"] is False
