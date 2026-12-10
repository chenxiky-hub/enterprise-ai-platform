"""Monitoring: alert rules/events tables + permission codes.

对照 HLD 3.2（监控流程 = 采集 → 聚合 → 处置）补齐"处置"的结构：
  * cx_eap_alert_rules    窗口指标阈值规则
  * cx_eap_alert_events   有状态告警事件（open/ack/closed + 责任人 + 链路 ID）

权限码新增三个，存量兼容原则与 7c41d0e5a2b9 一致（原来能看的，升级后仍能看）：
  * menu:monitor        持有 admin:usage:read 或 platform_admin 的角色
  * admin:alert:read    持有 admin:quota:read 或 platform_admin 的角色
  * admin:alert:write   持有 admin:quota:write 或 platform_admin 的角色
"""

import sqlalchemy as sa
from alembic import op

revision = "c5d7e9a1b3f2"
down_revision = "b8e2f6d31c47"
branch_labels = None
depends_on = None

NEW_PERMISSIONS = [
    ("menu:monitor", "菜单：监控（指标视图与告警）", ("admin:usage:read",)),
    ("admin:alert:read", "监控告警：查看指标、规则与事件", ("admin:quota:read",)),
    ("admin:alert:write", "监控告警：维护规则、认领/关闭事件", ("admin:quota:write",)),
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
        "cx_eap_alert_rules",
        sa.Column("id", sa.String(64), primary_key=True, comment="规则 ID（uuid hex）"),
        sa.Column("name", sa.String(96), nullable=False, comment="规则名（进告警文案）"),
        sa.Column(
            "metric",
            sa.String(24),
            nullable=False,
            comment="指标：error_rate / p95_ms / calls_per_min / cost_per_call",
        ),
        sa.Column(
            "comparator", sa.String(4), nullable=False, server_default="gte", comment="比较符：gte（暂只支持大于等于）"
        ),
        sa.Column("threshold", sa.Float(), nullable=False, comment="阈值"),
        sa.Column("window_s", sa.Integer(), nullable=False, server_default="300", comment="统计窗口（秒）"),
        sa.Column(
            "min_calls",
            sa.Integer(),
            nullable=False,
            server_default="5",
            comment="最小样本量：窗口内调用不足不评估（防误报）",
        ),
        sa.Column("filter_vendor", sa.String(64), nullable=False, server_default="", comment="限厂商标识（空=不限）"),
        sa.Column("filter_model", sa.String(96), nullable=False, server_default="", comment="限模型目录 id（空=不限）"),
        sa.Column("filter_agent", sa.String(64), nullable=False, server_default="", comment="限 Agent 名（空=不限）"),
        sa.Column("filter_app", sa.String(64), nullable=False, server_default="", comment="限来源应用 id（空=不限）"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1"), comment="是否启用"),
        sa.Column("notify", sa.Boolean(), nullable=False, server_default=sa.text("1"), comment="触发时是否钉钉推送"),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="", comment="创建人 users.id"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        comment="监控告警规则：窗口指标阈值（对照 HLD 3.2 有状态告警）",
    )
    op.create_index("ix_cx_eap_alert_rules_enabled", "cx_eap_alert_rules", ["enabled", "metric"])

    op.create_table(
        "cx_eap_alert_events",
        sa.Column("id", sa.String(64), primary_key=True, comment="事件 ID（uuid hex）"),
        sa.Column("rule_id", sa.String(64), nullable=False, comment="触发规则（逻辑外键，不挂 FK）"),
        sa.Column("rule_name", sa.String(96), nullable=False, comment="规则名快照（规则删除后仍可读）"),
        sa.Column("metric", sa.String(24), nullable=False, comment="触发的指标"),
        sa.Column("threshold", sa.Float(), nullable=False, comment="阈值快照"),
        sa.Column("value", sa.Float(), nullable=False, server_default="0", comment="触发时实测值"),
        sa.Column(
            "sample_calls", sa.Integer(), nullable=False, server_default="0", comment="窗口内调用数（评估样本量）"
        ),
        sa.Column("window_s", sa.Integer(), nullable=False, server_default="300", comment="统计窗口（秒）"),
        sa.Column("state", sa.String(16), nullable=False, server_default="open", comment="状态：open / ack / closed"),
        sa.Column("owner", sa.String(64), nullable=False, server_default="", comment="责任人（确认人 users.id）"),
        sa.Column(
            "trace_id",
            sa.String(32),
            nullable=False,
            server_default="",
            comment="最近一条失败调用的链路 ID（点进链路排查）",
        ),
        sa.Column("detail", sa.JSON(), nullable=False, comment="现场快照：错误 Top、过滤条件、各分位延迟"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ack_at", sa.DateTime(timezone=True), nullable=True, comment="确认时间"),
        sa.Column("ack_by", sa.String(64), nullable=True, comment="确认人 users.id"),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True, comment="关闭时间"),
        sa.Column("closed_by", sa.String(64), nullable=True, comment="关闭人 users.id"),
        comment="监控告警事件：open/ack/closed + 责任人 + 关联链路",
    )
    op.create_index("ix_cx_eap_alert_events_state", "cx_eap_alert_events", ["state", "created_at"])
    op.create_index("ix_cx_eap_alert_events_rule", "cx_eap_alert_events", ["rule_id", "created_at"])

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
    op.drop_index("ix_cx_eap_alert_events_rule", table_name="cx_eap_alert_events")
    op.drop_index("ix_cx_eap_alert_events_state", table_name="cx_eap_alert_events")
    op.drop_table("cx_eap_alert_events")
    op.drop_index("ix_cx_eap_alert_rules_enabled", table_name="cx_eap_alert_rules")
    op.drop_table("cx_eap_alert_rules")
    for code, _desc, _legacy in NEW_PERMISSIONS:
        conn.execute(sa.text("DELETE FROM cx_eap_role_permissions WHERE permission_code = :code"), {"code": code})
        conn.execute(sa.text("DELETE FROM cx_eap_permissions WHERE code = :code"), {"code": code})
