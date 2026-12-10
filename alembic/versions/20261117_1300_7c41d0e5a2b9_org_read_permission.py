"""Split organization permissions into read/write.

读接口原来挂在 ``admin:org:write`` 上：只有菜单没有写权限的角色点进组织页
会拿到 403，前端又没提示，表现为整页空白。本次拆出 ``admin:org:read``：

* 查看部门/成员、预览钉钉与飞书通讯录 → read
* 同步通讯录、维护部门-角色映射      → write

存量数据的兼容原则是「原来能看的，升级后仍然能看」：所有持有
``admin:org:write`` 或 ``menu:org`` 的角色，都补授 ``admin:org:read``。
"""

import sqlalchemy as sa
from alembic import op

revision = "7c41d0e5a2b9"
down_revision = "3845ec3f6053"
branch_labels = None
depends_on = None

PERMISSION_CODE = "admin:org:read"
PERMISSION_DESC = "组织架构：查看部门与成员、预览钉钉/飞书通讯录"
LEGACY_CODES = ("admin:org:write", "menu:org")
WRITE_CODE = "admin:org:write"
WRITE_DESC = "组织架构：同步钉钉/飞书通讯录"


def upgrade() -> None:
    conn = op.get_bind()

    exists = conn.execute(
        sa.text("SELECT 1 FROM cx_eap_permissions WHERE code = :code"), {"code": PERMISSION_CODE}
    ).first()
    if not exists:
        conn.execute(
            sa.text("INSERT INTO cx_eap_permissions (id, code, description) VALUES (:id, :code, :desc)"),
            {"id": PERMISSION_CODE, "code": PERMISSION_CODE, "desc": PERMISSION_DESC},
        )
    # 写权限的描述里原来混着"查看部门与成员"，拆开后只保留同步语义。
    conn.execute(
        sa.text("UPDATE cx_eap_permissions SET description = :desc WHERE code = :code"),
        {"desc": WRITE_DESC, "code": WRITE_CODE},
    )

    # 已持有旧口径权限（能看组织页）的角色，补授读权限，避免升级后变空白页。
    role_rows = conn.execute(
        sa.text(
            "SELECT DISTINCT role_id FROM cx_eap_role_permissions "
            "WHERE permission_code IN ('admin:org:write', 'menu:org')"
        )
    ).fetchall()
    for (role_id,) in role_rows:
        granted = conn.execute(
            sa.text(
                "SELECT 1 FROM cx_eap_role_permissions "
                "WHERE role_id = :role_id AND permission_code = :code"
            ),
            {"role_id": role_id, "code": PERMISSION_CODE},
        ).first()
        if not granted:
            conn.execute(
                sa.text(
                    "INSERT INTO cx_eap_role_permissions (role_id, permission_code) "
                    "VALUES (:role_id, :code)"
                ),
                {"role_id": role_id, "code": PERMISSION_CODE},
            )


def downgrade() -> None:
    conn = op.get_bind()
    # 回退到旧口径：授权与权限字典都删掉，读接口重新依赖 admin:org:write（该授权仍在）。
    conn.execute(
        sa.text("DELETE FROM cx_eap_role_permissions WHERE permission_code = :code"),
        {"code": PERMISSION_CODE},
    )
    conn.execute(
        sa.text("DELETE FROM cx_eap_permissions WHERE code = :code"),
        {"code": PERMISSION_CODE},
    )
