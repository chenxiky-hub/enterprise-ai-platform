"""Evaluation: golden case/run tables + permission codes.

M2 评测门禁（HLD 质量层"证明与改进"）：
  * cx_eap_eval_cases  golden 用例（L1 门禁冒烟 / L2 全量回归）
  * cx_eap_eval_runs   评测运行留档（门禁依据 + 报告）

权限码新增三个，存量兼容原则与 c5d7e9a1b3f2 一致（原来能看的，升级后仍能看）：
  * menu:evals        持有 menu:agents 或 platform_admin 的角色
  * admin:eval:read   持有 admin:usage:read 或 platform_admin 的角色
  * admin:eval:write  持有 admin:agent:write 或 platform_admin 的角色
"""

import sqlalchemy as sa
from alembic import op

revision = "a3b7c2d4e910"
down_revision = "d9f4a2c8e617"
branch_labels = None
depends_on = None

NEW_PERMISSIONS = [
    ("menu:evals", "菜单：评测（用例与报告）", ("menu:agents",)),
    ("admin:eval:read", "评测：查看用例与评测报告", ("admin:usage:read",)),
    ("admin:eval:write", "评测：维护用例、触发评测", ("admin:agent:write",)),
]


def _ensure_permission(conn: sa.engine.Connection, code: str, desc: str) -> None:
    exists = conn.execute(sa.text("SELECT 1 FROM cx_eap_permissions WHERE code = :code"), {"code": code}).first()
    if not exists:
        conn.execute(
            sa.text("INSERT INTO cx_eap_permissions (id, code, description) VALUES (:id, :code, :desc)"),
            {"id": code, "code": code, "desc": desc},
        )


def _grant(conn: sa.engine.Connection, role_id: str, code: str) -> None:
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
    op.create_table(
        "cx_eap_eval_cases",
        sa.Column("id", sa.String(64), primary_key=True, comment="用例 ID（ec_ + uuid hex）"),
        sa.Column(
            "agent_name",
            sa.String(64),
            nullable=False,
            comment="目标 Agent（逻辑外键不挂 FK，与 AlertEvent.rule_id 同理）",
        ),
        sa.Column("name", sa.String(128), nullable=False, comment="用例名（进报告与失败明细）"),
        sa.Column("level",
            sa.String(4), nullable=False, server_default="L2", comment="级别：L1（门禁冒烟）/ L2（全量回归）"),
        sa.Column("scorer",
            sa.String(16), nullable=False, server_default="contains", comment="判分器：exact / contains / llm"),
        sa.Column("input", sa.Text(), nullable=False, server_default=sa.text("('')"), comment="发给 Agent 的用户输入"),
        sa.Column(
            "expected",
            sa.Text(),
            nullable=False,
            server_default=sa.text("('')"),
            comment="期望：exact=期望全文；contains=每行一个关键词；llm=判定标准描述",
        ),
        sa.Column("enabled",
            sa.Boolean(), nullable=False, server_default=sa.text("1"), comment="是否启用（停用不参与评测）"),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="", comment="创建人 users.id"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, comment="更新时间"),
        comment="评测用例（golden set）：L1 门禁冒烟 / L2 全量回归",
    )
    op.create_index("ix_cx_eap_eval_cases_agent", "cx_eap_eval_cases", ["agent_name", "level", "enabled"])

    op.create_table(
        "cx_eap_eval_runs",
        sa.Column("id", sa.String(64), primary_key=True, comment="运行 ID（er_ + uuid hex）"),
        sa.Column("agent_name", sa.String(64), nullable=False, comment="被评测的 Agent"),
        sa.Column("version",
            sa.Integer(), nullable=False, server_default="0", comment="被评测的发布版本号（0=草稿/未发布）"),
        sa.Column("trigger",
            sa.String(16), nullable=False, server_default="manual", comment="触发方式：gate（发布门禁）/ manual"),
        sa.Column("level", sa.String(4), nullable=False, server_default="L2", comment="评测级别：L1 / L2"),
        sa.Column("status",
            sa.String(16), nullable=False, server_default="completed", comment="运行状态：completed / failed"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0", comment="用例总数"),
        sa.Column("passed", sa.Integer(), nullable=False, server_default="0", comment="通过数"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0", comment="失败数"),
        sa.Column("pass_rate", sa.Float(), nullable=False, server_default="0", comment="通过率（0~1）"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0", comment="总耗时（毫秒）"),
        sa.Column("model_id",
            sa.String(96), nullable=False, server_default="", comment="评测用的模型目录 id（复现评测结果用）"),
        sa.Column("detail",
            sa.JSON(), nullable=False, comment="逐用例明细：case_id/name/scorer/passed/reason/actual/trace_id"),
        sa.Column("created_by",
            sa.String(64), nullable=False, server_default="", comment="触发人 users.id（gate 为发布操作人）"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, comment="开始时间"),
        comment="评测运行：一次批量评测的报告留档（门禁依据）",
    )
    op.create_index("ix_cx_eap_eval_runs_agent", "cx_eap_eval_runs", ["agent_name", "created_at"])

    # 权限字典 + 存量角色补授
    conn = op.get_bind()
    for code, desc, legacy in NEW_PERMISSIONS:
        _ensure_permission(conn, code, desc)
        for legacy_code in legacy:
            role_rows = conn.execute(
                sa.text("SELECT DISTINCT role_id FROM cx_eap_role_permissions WHERE permission_code = :code"),
                {"code": legacy_code},
            ).fetchall()
            for (role_id,) in role_rows:
                _grant(conn, role_id, code)
        # platform_admin 显式拿全：seed 只对新库生效，存量库靠这里
        admin = conn.execute(sa.text("SELECT id FROM cx_eap_roles WHERE code = 'platform_admin'")).first()
        if admin:
            _grant(conn, admin[0], code)


def downgrade() -> None:
    conn = op.get_bind()
    op.drop_index("ix_cx_eap_eval_runs_agent", table_name="cx_eap_eval_runs")
    op.drop_table("cx_eap_eval_runs")
    op.drop_index("ix_cx_eap_eval_cases_agent", table_name="cx_eap_eval_cases")
    op.drop_table("cx_eap_eval_cases")
    for code, _desc, _legacy in NEW_PERMISSIONS:
        conn.execute(sa.text("DELETE FROM cx_eap_role_permissions WHERE permission_code = :code"), {"code": code})
        conn.execute(sa.text("DELETE FROM cx_eap_permissions WHERE code = :code"), {"code": code})
