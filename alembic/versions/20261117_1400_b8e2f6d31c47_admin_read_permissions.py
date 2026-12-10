"""Split admin user/quota permissions into read/write.

上一轮把组织架构拆成了 ``admin:org:read`` / ``admin:org:write``，这次清完剩下的同类欠账：

* ``GET /v1/admin/keys``        ``admin:user:write``  → ``admin:user:read``
* ``GET /admin/quotas``         ``admin:quota:write`` → ``admin:quota:read``
* ``GET /admin/quota-alerts``   ``admin:quota:write`` → ``admin:quota:read``
* ``GET /v1/admin/subscriptions`` ``admin:model:write`` → ``admin:model:read``（该权限已存在）

读接口挂写权限的后果是老问题：只有菜单、没有写权限的角色点进去 403，
前端无提示 → 整页空白。

存量兼容原则同上一轮：**原来能看的，升级后仍然能看**。所有持有对应
``*:write`` 的角色补授 ``*:read``；另外平台管理员角色显式补齐（它在旧库里
没有 ``admin:quota:write``，但配额页确实归它管）。
"""

import sqlalchemy as sa
from alembic import op

revision = "b8e2f6d31c47"
down_revision = "7c41d0e5a2b9"
branch_labels = None
depends_on = None

# 新增的权限码：(code, 说明)
NEW_PERMISSIONS = [
    ("admin:user:read", "查看用户列表与各自的 API Key"),
    ("admin:quota:read", "配额与成本告警：查看额度、用量与待处理告警"),
]

# 拆分对照：写权限 → 读权限
SPLIT = {
    "admin:user:write": "admin:user:read",
    "admin:quota:write": "admin:quota:read",
}

PLATFORM_ADMIN_ROLE_CODE = "platform_admin"


def _ensure_permission(conn, code: str, desc: str) -> None:
    exists = conn.execute(sa.text("SELECT 1 FROM cx_eap_permissions WHERE code = :code"), {"code": code}).first()
    if not exists:
        conn.execute(
            sa.text("INSERT INTO cx_eap_permissions (id, code, description) VALUES (:id, :code, :desc)"),
            {"id": code, "code": code, "desc": desc},
        )


def _grant(conn, role_id: str, code: str) -> None:
    granted = conn.execute(
        sa.text("SELECT 1 FROM cx_eap_role_permissions WHERE role_id = :role_id AND permission_code = :code"),
        {"role_id": role_id, "code": code},
    ).first()
    if not granted:
        conn.execute(
            sa.text("INSERT INTO cx_eap_role_permissions (role_id, permission_code) VALUES (:role_id, :code)"),
            {"role_id": role_id, "code": code},
        )


def upgrade() -> None:
    conn = op.get_bind()

    for code, desc in NEW_PERMISSIONS:
        _ensure_permission(conn, code, desc)

    # ① 持有写权限的角色补授读权限（升级前它们本来就能调这些 GET）
    for write_code, read_code in SPLIT.items():
        rows = conn.execute(
            sa.text("SELECT DISTINCT role_id FROM cx_eap_role_permissions WHERE permission_code = :code"),
            {"code": write_code},
        ).fetchall()
        for (role_id,) in rows:
            _grant(conn, role_id, read_code)

    # ② 平台管理员角色显式补齐：配额页归它管，但旧库里它没有 admin:quota:write，
    #    只靠 ① 会漏掉，导致升级后管理员看不见配额（与新库 seed 结果不一致）。
    admin_role = conn.execute(
        sa.text("SELECT id FROM cx_eap_roles WHERE code = :code"), {"code": PLATFORM_ADMIN_ROLE_CODE}
    ).first()
    if admin_role is not None:
        for _, read_code in SPLIT.items():
            _grant(conn, admin_role[0], read_code)


def downgrade() -> None:
    conn = op.get_bind()
    # 回退到旧口径：读权限的授权与字典都删掉，读接口重新依赖对应的写权限（该授权仍在）。
    for code, _ in NEW_PERMISSIONS:
        conn.execute(
            sa.text("DELETE FROM cx_eap_role_permissions WHERE permission_code = :code"), {"code": code}
        )
        conn.execute(sa.text("DELETE FROM cx_eap_permissions WHERE code = :code"), {"code": code})
