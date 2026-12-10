"""全表加 cx_eap_ 前缀（命名规范）

为什么手写而不是 autogenerate：
  自动生成会把"改名"识别成 drop + create，**数据全丢**。
  这里用 RENAME TABLE（保留数据）与 RENAME INDEX（保持索引命名一致）。

  * MySQL 的 RENAME TABLE 会自动更新外键指向，不需要重建约束
  * 外键约束名（xxx_ibfk_1）保持原样：它只是约束标识，不影响可读性
  * alembic_version 不参与改名：它是框架表，名字由 Alembic 配置决定

Revision ID: e13edaf3beb7
Revises: a9851e548fb7
"""

from __future__ import annotations

from alembic import op

revision = "e13edaf3beb7"
down_revision = "a9851e548fb7"
branch_labels = None
depends_on = None


# (旧名, 新名)
TABLES = [
    ("agent_defs", "cx_eap_agent_defs"),
    ("audit_logs", "cx_eap_audit_logs"),
    ("llm_usage", "cx_eap_llm_usage"),
    ("mcp_servers", "cx_eap_mcp_servers"),
    ("model_vendors", "cx_eap_model_vendors"),
    ("permissions", "cx_eap_permissions"),
    ("roles", "cx_eap_roles"),
    ("runs", "cx_eap_runs"),
    ("sessions", "cx_eap_sessions"),
    ("skills", "cx_eap_skills"),
    ("users", "cx_eap_users"),
    ("api_keys", "cx_eap_api_keys"),
    ("messages", "cx_eap_messages"),
    ("model_entries", "cx_eap_model_entries"),
    ("proposals", "cx_eap_proposals"),
    ("refresh_tokens", "cx_eap_refresh_tokens"),
    ("role_permissions", "cx_eap_role_permissions"),
    ("run_steps", "cx_eap_run_steps"),
    ("user_roles", "cx_eap_user_roles"),
    ("model_subscriptions", "cx_eap_model_subscriptions"),
]

# (改名后的表, 旧索引名, 新索引名)
INDEXES = [
    ("cx_eap_audit_logs", "ix_audit_trace", "ix_cx_eap_audit_trace"),
    ("cx_eap_audit_logs", "ix_audit_kind_ts", "ix_cx_eap_audit_kind_ts"),
    ("cx_eap_audit_logs", "ix_audit_actor_ts", "ix_cx_eap_audit_actor_ts"),
    ("cx_eap_llm_usage", "ix_usage_key_created", "ix_cx_eap_usage_key_created"),
    ("cx_eap_llm_usage", "ix_usage_model_created", "ix_cx_eap_usage_model_created"),
    ("cx_eap_llm_usage", "ix_usage_source_created", "ix_cx_eap_usage_source_created"),
    ("cx_eap_llm_usage", "ix_usage_created", "ix_cx_eap_usage_created"),
    ("cx_eap_llm_usage", "ix_usage_user_created", "ix_cx_eap_usage_user_created"),
    ("cx_eap_mcp_servers", "ix_mcp_servers_category", "ix_cx_eap_mcp_servers_category"),
    ("cx_eap_model_vendors", "ix_model_vendors_enabled", "ix_cx_eap_model_vendors_enabled"),
    ("cx_eap_runs", "ix_runs_user_started", "ix_cx_eap_runs_user_started"),
    ("cx_eap_runs", "ix_runs_trace", "ix_cx_eap_runs_trace"),
    ("cx_eap_runs", "ix_runs_status", "ix_cx_eap_runs_status"),
    ("cx_eap_sessions", "ix_sessions_user_updated", "ix_cx_eap_sessions_user_updated"),
    ("cx_eap_sessions", "ix_sessions_archived", "ix_cx_eap_sessions_archived"),
    ("cx_eap_skills", "ix_skills_category", "ix_cx_eap_skills_category"),
    ("cx_eap_users", "ix_users_mobile", "ix_cx_eap_users_mobile"),
    ("cx_eap_users", "ix_users_type_status", "ix_cx_eap_users_type_status"),
    ("cx_eap_api_keys", "ix_api_keys_user", "ix_cx_eap_api_keys_user"),
    ("cx_eap_messages", "ix_messages_run", "ix_cx_eap_messages_run"),
    ("cx_eap_messages", "ix_messages_session", "ix_cx_eap_messages_session"),
    ("cx_eap_model_entries", "ix_model_entries_enabled", "ix_cx_eap_model_entries_enabled"),
    ("cx_eap_model_entries", "ix_model_entries_vendor", "ix_cx_eap_model_entries_vendor"),
    ("cx_eap_proposals", "ix_proposals_status_created", "ix_cx_eap_proposals_status_created"),
    ("cx_eap_refresh_tokens", "ix_refresh_user", "ix_cx_eap_refresh_user"),
    ("cx_eap_run_steps", "ix_run_steps_run_seq", "ix_cx_eap_run_steps_run_seq"),
    ("cx_eap_model_subscriptions", "ix_sub_status", "ix_cx_eap_sub_status"),
    ("cx_eap_model_subscriptions", "ix_sub_user", "ix_cx_eap_sub_user"),
]


def upgrade() -> None:
    for old, new in TABLES:
        op.rename_table(old, new)
    for table, old_ix, new_ix in INDEXES:
        op.execute(f"ALTER TABLE `{table}` RENAME INDEX `{old_ix}` TO `{new_ix}`")


def downgrade() -> None:
    for table, old_ix, new_ix in reversed(INDEXES):
        op.execute(f"ALTER TABLE `{table}` RENAME INDEX `{new_ix}` TO `{old_ix}`")
    for old, new in reversed(TABLES):
        op.rename_table(new, old)
