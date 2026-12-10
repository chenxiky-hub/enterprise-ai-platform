"""数据模型。

约定（很重要，改之前先读）：

1. **所有表与字段都必须有 comment**。MySQL 的 comment 会进 ``information_schema``，
   DBA 用任意客户端都能直接看到，这是最省事的"数据库自带文档"。
2. **所有 NOT NULL 列都必须有 server_default**。MySQL 严格模式下，省略无服务端默认值的
   NOT NULL 列会直接 1364 报错；Python 侧 ``default=`` 只对 ORM 生效，
   对 DBA 手工插数、初始化脚本、迁移回填全都不生效。
3. **TEXT 列必须用表达式默认值** ``DEFAULT ('')``：MySQL 拒绝字面量 ``DEFAULT ''``（1101），
   8.0.13+ 接受表达式写法；SQLite 同样接受。
4. **DDL 不手写**。``docs/sql/schema.sql`` 由 ``make schema-sql`` 从本文件生成，
   用于 DBA 审阅与建库执行；改模型后必须重新生成，CI 用 ``make check-sql`` 拦截漂移。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from eap.db.base import Base

# SQLite 不支持 BIGSERIAL 自增语义，用 variant 保证两边都能跑；生产迁移里落成 bigserial
BigIntPK = BigInteger().with_variant(Integer, "sqlite")


def _now() -> datetime:
    return datetime.now(UTC)


class Run(Base):
    """一次 Agent 执行的完整记录。

    一行 = 用户发起到结束的一轮任务（可能包含多次工具调用）。
    用途：审计、问题复盘、按 trace_id 串联跨服务日志。
    """

    __tablename__ = "cx_eap_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="执行 ID（uuid hex），对外暴露")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="发起人 users.id")
    session_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default", comment="所属会话 sessions.id"
    )
    agent_versions: Mapped[dict[str, int]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="本次各 Agent 使用的版本号：{agent_name: version}",
    )
    agent: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="承接的 Agent，如 purchase / inventory"
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="running",
        server_default="running",
        comment="状态：running / waiting_approval / done / failed / cancelled",
    )
    trace_id: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="链路追踪 ID，与日志/OTel 对齐"
    )
    input_text: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("('')"), comment="用户原始输入"
    )
    output_text: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("('')"), comment="最终回答（失败时为空）"
    )
    error_code: Mapped[str | None] = mapped_column(String(48), comment="失败时的错误码，见 eap.errors.ErrorCode")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="开始时间（UTC）"
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment="结束时间（UTC）；未结束为 NULL"
    )

    __table_args__ = (
        Index("ix_cx_eap_runs_user_started", "user_id", "started_at"),
        Index("ix_cx_eap_runs_status", "status"),
        Index("ix_cx_eap_runs_trace", "trace_id"),
        {"comment": "Agent 单次执行记录：审计与回放的最小单元"},
    )


class Session(Base):
    """对话会话。对应界面左侧的"历史会话"。"""

    __tablename__ = "cx_eap_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="会话 ID（s_ 前缀 + uuid 片段）")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="归属用户 users.id，越权访问返回 403")
    title: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default="未命名会话",
        server_default="未命名会话",
        comment="会话标题，默认取首条用户消息前 32 字",
    )
    model: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="default",
        server_default="default",
        comment="默认模型别名 fast/default/strong",
    )
    message_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="消息条数（含用户与助手）"
    )
    archived: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="软删除标记：1=用户已删除，仅从列表隐藏，数据保留",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        server_default=func.now(),
        comment="最后活跃时间（UTC），列表按此倒序",
    )

    __table_args__ = (
        Index("ix_cx_eap_sessions_user_updated", "user_id", "updated_at"),
        Index("ix_cx_eap_sessions_archived", "archived"),
        {"comment": "对话会话：侧栏历史会话列表的来源"},
    )


class Message(Base):
    """会话消息原文。

    用于两件事：① 前端历史回显；② 下一轮拼接模型上下文（取最近 20 条）。
    """

    __tablename__ = "cx_eap_messages"

    id: Mapped[int] = mapped_column(
        BigIntPK, primary_key=True, autoincrement=True, comment="自增主键，同时决定消息顺序"
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("cx_eap_runs.id", ondelete="CASCADE"), comment="关联执行 runs.id；对话消息可为空"
    )
    session_id: Mapped[str | None] = mapped_column(String(64), comment="所属会话 sessions.id，按会话直查")
    role: Mapped[str] = mapped_column(String(16), nullable=False, comment="角色：user / assistant / system")
    content: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("('')"), comment="消息正文（Markdown 原文）"
    )
    name: Mapped[str | None] = mapped_column(String(64), comment="产生该消息的 provider 或工具名，便于溯源")
    # 链路 ID 跟着消息落库：用户问"这条回答的链路是什么"时，答案必须来自数据，
    # 而不是让模型去猜（模型猜不出来就会编，编出来的 ID 比不给更坏）。
    trace_id: Mapped[str] = mapped_column(
        String(32), default="", server_default=text("('')"), comment="产生该条消息的调用链路"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_messages_run", "run_id", "id"),
        Index("ix_cx_eap_messages_session", "session_id", "id"),
        {"comment": "会话消息原文：前端回显与模型上下文拼接"},
    )


class AuditLog(Base):
    """审计日志，append-only。

    **禁止 UPDATE/DELETE**：应在数据库权限层面收回，而不是靠代码自觉。
    记录登录、工具调用、授权拒绝、审批动作。
    """

    __tablename__ = "cx_eap_audit_logs"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    kind: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="事件类型：auth.login / auth.fail / tool.call / tool.denied / chat.turn"
    )
    actor: Mapped[str] = mapped_column(String(64), nullable=False, comment="操作者 users.id（或用户名）")
    subject: Mapped[str] = mapped_column(String(128), nullable=False, comment="操作对象：工具名 / 会话 ID / login 等")
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, comment="结果：ok / denied / error")
    trace_id: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="链路追踪 ID"
    )
    run_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="关联执行 runs.id（可为空串）"
    )
    agent: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="产生该事件的组件名"
    )
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, comment="事件详情（已脱敏，敏感字段以 *** 落库）"
    )
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="事件时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_audit_actor_ts", "actor", "ts"),
        Index("ix_cx_eap_audit_kind_ts", "kind", "ts"),
        Index("ix_cx_eap_audit_trace", "trace_id"),
        {"comment": "审计日志（append-only）：登录/工具调用/授权拒绝/审批留痕"},
    )


# ============================ 身份与权限 ============================
# 单表区分两类用户：钉钉员工 / 外部用户。
# 理由：登录方式、归属、生命周期不同，但"主体"语义一致（都要做权限、审计、数据范围），
# 拆两张表会让每次鉴权都要 union，权限模型无法统一。


class User(Base):
    """权限主体。

    单表 + user_type 区分两类用户，由 CHECK 约束保证类型与字段匹配：

    - ``dingtalk_employee`` 必须有 dingtalk_user_id
    - ``external`` 必须有 company_name
    """

    __tablename__ = "cx_eap_users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="用户 ID（u_ 前缀 + 唯一标识）")
    user_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="dingtalk_employee",
        server_default="dingtalk_employee",
        comment="用户类型：dingtalk_employee(钉钉员工) / external(外部用户)",
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="登录账号，全局唯一")
    display_name: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="显示名（界面展示用）"
    )
    password_hash: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        default="",
        server_default="",
        comment="口令哈希，scrypt 格式；钉钉免登用户为空串",
    )

    # 钉钉员工字段
    dingtalk_user_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, comment="钉钉 userid，员工必填且唯一；外部用户为 NULL"
    )
    department: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="所属部门（钉钉组织架构同步）"
    )

    # 外部用户字段
    company_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="所属公司，外部用户必填"
    )
    contact_person: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="联系人姓名（外部用户）"
    )

    # 公共字段
    mobile: Mapped[str] = mapped_column(String(32), nullable=False, default="", server_default="", comment="手机号")
    email: Mapped[str] = mapped_column(String(128), nullable=False, default="", server_default="", comment="邮箱")
    data_scope: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        default="",
        server_default="",
        comment="数据范围，形如 warehouse=NB;org=SC；空串=无数据权限",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
        comment="账号状态：active / disabled（disabled 登录直接拒绝）",
    )
    is_superuser: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), comment="超级管理员，绕过权限码校验"
    )
    token_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
        comment="令牌版本号：改密/禁用后自增，使已签发的 access token 立即失效",
    )
    must_change_password: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否必须改密：管理员设初始口令后置 true，改密成功置 false",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="最后登录时间（UTC）")

    __table_args__ = (
        Index("ix_cx_eap_users_type_status", "user_type", "status"),
        Index("ix_cx_eap_users_mobile", "mobile"),
        # 三种主体各自的必填字段：
        #   dingtalk_employee → 必须有钉钉 userid（同步来的）
        #   external          → 必须有公司名（供应商/外部合作方）
        #   local             → 本地账号（服务账号、测试号、没有钉钉的岗位）
        CheckConstraint(
            "(user_type = 'dingtalk_employee' AND dingtalk_user_id IS NOT NULL) OR "
            "(user_type = 'external' AND company_name <> '') OR "
            "(user_type = 'local')",
            name="ck_users_type_fields",
        ),
        {"comment": "权限主体：钉钉员工与外部用户单表区分（CHECK 约束保证类型与字段匹配）"},
    )


class ModelVendor(Base):
    """模型厂商配置（数据库可管，不再依赖改 .env 重启）。

    API Key **加密存储**：库里只存 AES-GCM 密文 + 末 4 位提示，
    接口任何时候都不回传明文，界面只显示 ``sk-…a1b2`` 这种形态。
    """

    __tablename__ = "cx_eap_model_vendors"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="厂商 ID（mv_ 前缀）")
    name: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, comment="厂商标识，如 deepseek / qwen / zhipu（模型引用它）"
    )
    base_url: Mapped[str] = mapped_column(
        String(512), nullable=False, comment="OpenAI 兼容端点，如 https://api.deepseek.com/v1"
    )
    api_key_ct: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("('')"), comment="API Key 密文（AES-GCM，含 nonce）"
    )
    api_key_hint: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="Key 末 4 位，仅供界面确认是哪把 key"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后该厂商下模型不可选"
    )
    timeout_s: Mapped[int] = mapped_column(
        Integer, nullable=False, default=120, server_default=text("120"), comment="请求超时（秒）"
    )
    extra_headers: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, comment="附加请求头（如 OpenRouter 的 HTTP-Referer）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后修改时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_model_vendors_enabled", "enabled"),
        {"comment": "模型厂商配置：端点 + 加密后的 API Key，可由界面管理"},
    )


class ModelEntry(Base):
    """模型目录项（一个厂商下的一个可选模型）。

    前端下拉里的每一行 = 一条记录。``id`` 就是前端传给后端的模型标识，全局唯一。
    """

    __tablename__ = "cx_eap_model_entries"

    id: Mapped[str] = mapped_column(
        String(96), primary_key=True, comment="模型标识（前端传值，全局唯一），如 deepseek-chat"
    )
    vendor_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_model_vendors.id", ondelete="CASCADE"), nullable=False, comment="所属厂商 model_vendors.id"
    )
    model_name: Mapped[str] = mapped_column(
        String(96), nullable=False, comment="发给厂商的真实模型名，如 deepseek-reasoner"
    )
    label: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="界面展示名，空则用 id"
    )
    aliases: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, comment='兼容别名，如 ["fast","default"]；别名必须全局唯一'
    )
    reasoning: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), comment="是否输出思考内容（前端展示思考块）"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后不在选择器出现"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="排序，越小越靠前"
    )
    price_in_per_m: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="输入价（元 / 百万 token），0 表示未配置"
    )
    price_out_per_m: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="输出价（元 / 百万 token），0 表示未配置"
    )
    published: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否发布到订阅广场（员工可申请）。false 则仅管理员可见",
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否默认选中项；全表最多一条为 true（由接口保证）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后修改时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_model_entries_vendor", "vendor_id", "sort_order"),
        Index("ix_cx_eap_model_entries_enabled", "enabled"),
        {"comment": "模型目录：前端选择器里的一行，引用所属厂商"},
    )


class Skill(Base):
    """技能：把"提示词 + 可用工具"打包成一个可复用的任务模板。

    与 Agent 的区别：技能是**一次性、单轮**的用法（用户点一下，把提示词带进对话），
    不是有状态的自主规划。这样能覆盖 80% 的高频场景，且行为可预期、易审计。
    """

    __tablename__ = "cx_eap_skills"

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="技能标识（sk_ 前缀或语义 id），如 order_status"
    )
    name: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="展示名，如 查订单状态"
    )
    description: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="一句话说明这个技能做什么"
    )
    category: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="分类：采购/仓储/财务…（技能广场按它分组）"
    )
    prompt: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default=text("('')"),
        comment="带进对话的提示词模板，可用 {{变量}} 占位",
    )
    tools: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, comment="该技能建议使用的工具（MCP 工具全名），仅作展示与提示"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后不在技能广场展示"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="排序，越小越靠前"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后修改时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_skills_category", "category", "sort_order"),
        {"comment": "技能：提示词 + 建议工具的任务模板，供用户一键带入对话"},
    )


class ModelSubscription(Base):
    """模型订阅：员工申请使用权，管理员审批。

    职责边界（很重要）：
      * 厂商 API Key 只存在 ``model_vendors``，**员工永远看不到、也不需要**
      * 员工订阅的是"能不能用这个模型"，不是拿到密钥
      * 平台用统一的厂商 Key 代为调用，按订阅关系控制可用范围

    这也是"后续所有模型 key 都在这里申请"的落点：申请的是使用权，不是凭据。
    """

    __tablename__ = "cx_eap_model_subscriptions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="订阅 ID（uuid hex），对外暴露")
    user_id: Mapped[str] = mapped_column(ForeignKey("cx_eap_users.id"), nullable=False, comment="申请人 users.id")
    model_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_model_entries.id", ondelete="CASCADE"), nullable=False, comment="申请的模型 model_entries.id"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="状态：pending 待审批 / active 已开通 / rejected 已驳回 / revoked 已取消",
    )
    note: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="申请理由（员工填写，便于审批判断）"
    )
    decided_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="审批人 users.id（未审为空）"
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="审批时间（UTC，未审为 NULL）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="申请时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后变更时间（UTC）"
    )

    __table_args__ = (
        UniqueConstraint("user_id", "model_id", name="uq_sub_user_model"),
        Index("ix_cx_eap_sub_status", "status", "created_at"),
        Index("ix_cx_eap_sub_user", "user_id", "status"),
        {"comment": "模型订阅：员工对模型使用权的申请与审批记录"},
    )


class ModelPrice(Base):
    """模型单价（按生效时间分段）。

    为什么带 effective_from 而不是就地改：
      价格变了，历史账单不能跟着变。每次计量按"当时的单价"结算，
      写进 llm_usage.cost 之后就是永久事实——这与"审计只增不改"同一原则。

    单位：每百万 token 的金额（人民币）。用百万而不是千，是因为差异主要在万位。
    """

    __tablename__ = "cx_eap_model_prices"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="价格 ID（mp_ 前缀）")
    model_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="模型 ID（model_entries.id）")
    vendor: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    input_per_mtok: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="输入单价：元/百万 token"
    )
    output_per_mtok: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="输出单价：元/百万 token"
    )
    input_cache_per_mtok: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.0,
        server_default=text("0"),
        comment="缓存命中输入单价：元/百万 token；0 = 未配置（按输入单价结算，不猜测折扣）",
    )
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="CNY", server_default="CNY")
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="生效时间"
    )
    note: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="", comment="来源/备注")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")

    __table_args__ = (
        Index("ix_model_price_model", "model_id", "effective_from"),
        # 同一模型同一生效时刻只允许一条：两条同刻记录时
        # `order_by(effective_from.desc()).limit(1)` 取到哪条是不确定的，
        # 会表现为"同一笔调用两次算出不同金额"。
        UniqueConstraint("model_id", "effective_from", name="uq_model_price_model_from"),
        {"comment": "模型单价（按生效时间分段，历史账单不随改价变化）"},
    )


class LlmUsage(Base):
    """模型调用计量流水（一次调用一行）。

    为什么要有这张表：
      * 平台内对话与"下发给员工的虚拟 key"是两种完全不同的流量，
        混在一起就无法归因，也无法按人/按部门做预算。
      * 因此每条流水都带 **来源四元组**：source（平台/外部）/ entry（入口）/
        key_id（哪把钥匙）/ client（什么工具）。

    ``estimated=True`` 表示上游没返回 usage（部分厂商流式不给），
    由字符数估算 —— 明确标记，不与真实计量混为一谈。
    """

    __tablename__ = "cx_eap_llm_usage"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    trace_id: Mapped[str] = mapped_column(String(32), nullable=False, default="", server_default="", comment="链路 ID")
    user_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="费用归属人 users.id"
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="platform_chat",
        server_default="platform_chat",
        comment="来源：platform_chat 平台内对话 / external_api 下发 key 的外部调用 / system 内部任务",
    )
    entry: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="web_chat",
        server_default="web_chat",
        comment="入口：web_chat / openai_compat / skill / cron",
    )
    # 哪个 Agent 花的钱。没有这一列只能按入口/模型归因，
    # 而"哪个 Agent 最贵、哪个一直在重试烧钱"恰恰是观测的核心问题。
    agent: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
        index=True,
        comment="Agent 名称（历史数据为空）",
    )
    agent_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        comment="Agent 版本号（agent_versions.version_no；0=非 Agent 调用或未发布）",
    )
    error_class: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="",
        server_default="",
        comment="首因分类（HLD 3.5）：upstream_5xx/timeout/quota_exceeded 等，异常自动聚类用",
    )
    key_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
        comment="使用的虚拟 key（api_keys.id），平台内调用为空",
    )
    key_prefix: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="",
        server_default="",
        comment="key 前缀（便于展示与排查，泄露明文相关性低）",
    )
    app_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
        comment="来源应用 apps.id；空 = 平台内对话或未归因（故意不加外键：事实表不为归因字段阻塞写入）",
    )
    backfilled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="成本补算时间；NULL = 原始结算值。补算只针对 price_id 为空的历史行",
    )
    client: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="",
        server_default="",
        comment="客户端标识：cursor/cline/continue/python/unknown",
    )
    session_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="会话 ID（平台内）"
    )
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="", comment="执行 ID")
    model_id: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="模型目录 id"
    )
    vendor: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="", comment="厂商标识")
    model_name: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="厂商真实模型名"
    )
    prompt_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="输入 token"
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="输出 token"
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="合计 token"
    )
    cached_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        comment="输入中命中上游前缀缓存的部分（prompt_tokens 的子集）；历史行为 0，命中率按 0 计",
    )
    cost: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="本次金额（元），按当时单价结算"
    )
    price_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="结算所用价格行（空=未配价）"
    )
    estimated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), comment="token 是否为估算值（上游未返回 usage）"
    )
    latency_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="端到端耗时（毫秒）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ok", server_default="ok", comment="结果：ok / error"
    )
    error_code: Mapped[str] = mapped_column(
        String(48), nullable=False, default="", server_default="", comment="失败错误码"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="发生时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_usage_created", "created_at"),
        Index("ix_cx_eap_usage_source_created", "source", "created_at"),
        Index("ix_cx_eap_usage_user_created", "user_id", "created_at"),
        Index("ix_cx_eap_usage_key_created", "key_id", "created_at"),
        Index("ix_cx_eap_usage_model_created", "model_id", "created_at"),
        {"comment": "模型调用计量流水：来源归因 + token 统计（成本与治理的数据基础）"},
    )


class App(Base):
    """应用注册表：谁在调平台（业务系统 / 工具 / 内部服务）。

    为什么必须有这张表（B 路线的前提）：
      没有它，平台只能回答"这个月谁烧了多少钱"，
      回答不了"采购系统调了多少次、占多少成本、是不是被我限了配额"。
      中台化的第一步不是加功能，是给每个调用方一张**身份证**。

    与 User 的分工：
      user  = 人（谁在用）
      app   = 系统（谁在调），一个人可以拥有多个应用；一个应用也可以由多人维护

    为什么 code 唯一且不可改：
      它是对外口径（日志、账单、监控都按它聚合），改名会让历史数据对不上。
    """

    __tablename__ = "cx_eap_apps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="app_ 前缀")
    code: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, comment="应用编码（对外口径，如 purchase-system）"
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="中文名")
    description: Mapped[str] = mapped_column(
        String(256), nullable=False, default="", server_default="", comment="用途说明"
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_users.id"), nullable=False, comment="负责人 users.id（配额与账单的对接人）"
    )
    department: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="归属部门（成本分摊口径）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active", comment="active / disabled"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_cx_eap_apps_owner", "owner_user_id", "status"),
        {"comment": "应用注册表：密钥、配额、计费都按 app 归因"},
    )


class ApiKey(Base):
    """虚拟 API Key：给员工在自己电脑上的 AI 工具使用。

    安全模型（三条硬规则）：
      1. **库里不存明文**：只存 sha256 哈希 + 前缀，明文仅在创建响应里出现一次。
         泄露时无法从库里复原；离职/异常可立即吊销。
      2. **可即时吊销**：status=revoked 后下一个请求就失效（鉴权每次查库，不缓存）。
      3. **范围受限**：allowed_models 为空表示"按该用户的订阅范围"，
         非空则只放行列出的模型 —— 不允许 key 越过订阅与白名单。

    归属人 user_id 决定计量与配额归到谁头上（费用不可能算错人）。
    """

    __tablename__ = "cx_eap_api_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="key ID（uuid hex），对外暴露")
    user_id: Mapped[str] = mapped_column(ForeignKey("cx_eap_users.id"), nullable=False, comment="归属人 users.id")
    name: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="备注名，如 我的笔记本-Cursor"
    )
    prefix: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="前缀（sk-eap-xxxxxxxx），用于识别与展示，唯一"
    )
    key_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="明文密钥的 sha256（hex）。**库里绝不留明文**"
    )
    app_id: Mapped[str | None] = mapped_column(
        ForeignKey("cx_eap_apps.id"),
        nullable=True,
        comment="归属应用 apps.id；NULL = 个人工具 key（未归因到具体应用）",
    )
    allowed_models: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, comment="允许的模型 id 列表；空数组=按归属人的订阅范围"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
        comment="状态：active 可用 / revoked 已吊销",
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="过期时间（UTC，NULL 表示长期有效）"
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最后使用时间（UTC），用于识别僵尸 key"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="吊销时间（UTC）"
    )
    revoked_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="吊销操作人 users.id"
    )

    __table_args__ = (
        UniqueConstraint("prefix", name="uq_api_keys_prefix"),
        Index("ix_cx_eap_api_keys_user", "user_id", "status"),
        {"comment": "虚拟 API Key：员工本地工具使用，哈希存储、可吊销、按订阅限范围"},
    )


class McpSystem(Base):
    """业务系统，可关联多个 MCP 连接。"""

    __tablename__ = "cx_eap_mcp_systems"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(96), nullable=False)
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="", server_default="")
    owner: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())


class McpServer(Base):
    """MCP 服务清单（广场展示用）。

    与配置的分工：
      * ``EAP_MCP__UPSTREAMS`` 决定**连不连**（谁是上游、地址在哪）
      * 本表决定**怎么展示**（中文名、分类、负责人、文档链接）

    上游在配置里但表里没有时，网关会自动补一条占位记录（display_name=name），
    保证广场不会因为"忘了建元数据"而一片空白。
    """

    __tablename__ = "cx_eap_mcp_servers"

    system_name: Mapped[str | None] = mapped_column(
        ForeignKey("cx_eap_mcp_systems.name", name="fk_cx_eap_mcp_servers_system_name_cx_eap_mcp_systems"),
        index=True,
        nullable=True,
    )
    published_tools: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    endpoint_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rest_tool: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)

    name: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="上游标识，与 EAP_MCP__UPSTREAMS 的键一致，如 ifs"
    )
    display_name: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="展示名，如 IFS 采购系统"
    )
    description: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="一句话说明这个服务能做什么"
    )
    category: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="分类：采购/仓储/财务/物流…（广场按它分组）"
    )
    owner: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="负责人（出问题找谁）"
    )
    docs_url: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="文档/使用说明链接"
    )
    base_url: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
        server_default="",
        comment="MCP 服务地址，如 http://10.0.0.8:8080；留空表示地址仍由 EAP_MCP__UPSTREAMS 提供",
    )
    transport: Mapped[str] = mapped_column(
        String(16), nullable=False, default="http", server_default="http", comment="传输方式：http（stdio/sse 预留）"
    )
    auth_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="passthrough",
        server_default="passthrough",
        comment="下游鉴权：passthrough 透传调用方令牌 / bearer / header 自定义头 / none",
    )
    auth_header_name: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Authorization",
        server_default="Authorization",
        comment="auth_type=header 时的头名",
    )
    auth_secret_ct: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="",
        server_default="",
        comment="下游凭据密文（AES-256-GCM，v1: 前缀）。绝不明文入库、绝不出现在响应里",
    )
    auth_secret_hint: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="凭据提示（末 4 位），用于确认是哪一把"
    )
    health_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="unknown",
        server_default="unknown",
        comment="健康状态：unknown / online / offline",
    )
    server_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="上游 initialize 返回的版本号"
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最后一次健康探测时间（UTC）"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后不在广场展示、路由不命中"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="排序，越小越靠前"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后修改时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_mcp_servers_category", "category", "sort_order"),
        {"comment": "MCP 服务清单：广场的展示元数据（连通性由配置上游决定）"},
    )


class AgentDef(Base):
    """Agent 定义：一个角色 = 一段系统提示词 + 一组可用工具。

    设计原则：
      * **工具白名单是硬约束**（跑的时候按它过滤），不是提示词里的"建议"
      * 所有 Agent 共用调用人的身份 —— 子 Agent 不放大权限
    """

    __tablename__ = "cx_eap_agent_defs"

    name: Mapped[str] = mapped_column(String(64), primary_key=True, comment="标识，如 purchase_analyst")
    display_name: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="展示名"
    )
    role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="executor",
        server_default="executor",
        comment="角色：planner / executor / reviewer",
    )
    description: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="",
        server_default="",
        comment="一句话说明这个 Agent 擅长什么（给 Planner 看）",
    )
    system_prompt: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("('')"), comment="系统提示词：职责边界与输出要求"
    )
    allowed_tools: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default=text("('[]')"),
        comment="可用工具白名单（JSON 数组）；空数组=不限制。运行时按它过滤，属硬约束",
    )
    max_rounds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default=text("2"), comment="单个 Agent 内部最多几轮工具循环"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后不参与编排"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="排序"
    )
    published_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        comment="当前生效的版本号；0=从未发布（编排时退回实时配置并标记未发布）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后修改时间（UTC）"
    )

    __table_args__ = ({"comment": "Agent 定义：角色、提示词与工具白名单"},)


class AgentVersion(Base):
    """Agent 的不可变版本快照。

    为什么必须"不可变 + 版本号"：
      出了"昨天答得对、今天答错了"的问题时，第一件事是确认**当时用的是哪一版提示词**。
      如果提示词是就地改的，这个答案永远查不到——证据链在这里断掉。

    快照内容 = 影响行为的全部字段（提示词、工具白名单、轮数、模型偏好），
    不含展示用的 sort_order / enabled 这类"运营开关"。
    """

    __tablename__ = "cx_eap_agent_versions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="版本 ID（agv_ 前缀）")
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属 Agent（cx_eap_agent_defs.name）")
    version: Mapped[int] = mapped_column(Integer, nullable=False, comment="版本号，从 1 递增")
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="行为快照：提示词/工具白名单/轮数等")
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="快照 sha256：内容相同则不新增版本"
    )
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="", comment="变更说明")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="draft",
        server_default="draft",
        comment="draft 草稿 / published 生效中 / archived 历史",
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("agent_name", "version", name="uk_agent_version"),
        Index("ix_agent_version_name", "agent_name", "version"),
        {"comment": "Agent 版本快照：回答'当时用的是哪一版提示词'"},
    )


class RunStep(Base):
    """多 Agent 执行的一步：可回放"这件事是怎么被做出来的"。"""

    __tablename__ = "cx_eap_run_steps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="步骤 ID（uuid hex）")
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cx_eap_runs.id", ondelete="CASCADE"), nullable=False, comment="所属执行 runs.id"
    )
    seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="序号，从 1 开始"
    )
    agent: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="执行的 Agent"
    )
    kind: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="step",
        server_default="step",
        comment="类型：plan / delegate / tool / review / answer",
    )
    title: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="这一行给用户看的标题"
    )
    rationale: Mapped[str] = mapped_column(
        String(300),
        nullable=False,
        default="",
        server_default="",
        comment="一步一句话理由：为什么调这个工具 / 为什么这么分工（模型当轮自述，未自述则为空）",
    )
    tool_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="调用的工具名（kind=tool 时）"
    )
    args_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("('{}')"), comment="工具入参（JSON）"
    )
    result_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("('{}')"), comment="工具结果（JSON，截断保存）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ok", server_default="ok", comment="状态：ok / error / skipped"
    )
    error: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="", comment="失败原因")
    tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="本步消耗 token"
    )
    latency_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="本步耗时"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_run_steps_run_seq", "run_id", "seq"),
        {"comment": "多 Agent 执行的步骤流水：用于回放与成本归因"},
    )


class Department(Base):
    """钉钉部门树。

    单独建表而不是塞进 users.department 字符串：
    一个人可属多部门，且部门要做权限映射（按部门授角色），字符串存不下。
    """

    __tablename__ = "cx_eap_departments"

    dept_id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="钉钉部门 ID")
    parent_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="上级部门 ID；根部门为空"
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="", server_default="", comment="部门名称")
    path: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="路径，如 总部/IT/平台组"
    )
    order_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="钉钉侧排序号"
    )
    member_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="直属成员数（同步时写入）"
    )
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后同步时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_dept_parent", "parent_id"),
        {"comment": "钉钉部门树：按部门授角色、按部门做数据范围的依据"},
    )


class UserDepartment(Base):
    """用户与部门的多对多关系（一个人可属多个部门）。"""

    __tablename__ = "cx_eap_user_departments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment="自增主键")
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cx_eap_users.id", ondelete="CASCADE"), nullable=False, comment="平台用户 ID"
    )
    dept_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="钉钉部门 ID")
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), comment="是否主部门"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )

    __table_args__ = (
        UniqueConstraint("user_id", "dept_id", name="uq_user_dept"),
        Index("ix_cx_eap_user_dept", "dept_id"),
        {"comment": "用户-部门关联：一个人可属多部门"},
    )


class DingTalkSyncLog(Base):
    """每次同步的结果留痕：谁触发、拉了多少、建/更了多少、失败原因。"""

    __tablename__ = "cx_eap_dingtalk_sync_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="同步 ID（uuid hex）")
    triggered_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="触发人 user_id；定时任务为 system"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="running", server_default="running", comment="running / ok / failed"
    )
    depts_synced: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="同步部门数"
    )
    users_created: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="新建用户数"
    )
    users_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="更新用户数"
    )
    users_disabled: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="因离职/删除被停用的人数"
    )
    error: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="失败原因（截断）"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="开始时间（UTC）"
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="结束时间（UTC）")

    __table_args__ = (
        Index("ix_cx_eap_dt_sync_started", "started_at"),
        {"comment": "钉钉同步记录：可追溯每次同步的规模与失败原因"},
    )


class DeptRoleMapping(Base):
    """部门 → 角色映射：同步时按人所属部门自动授角色。

    为什么按 dept_id 而不是部门名：
      部门可以改名，名字会变；dept_id 是钉钉侧稳定标识。
    include_children 让"IT 中心及其所有子部门"一条规则搞定。
    """

    __tablename__ = "cx_eap_dept_role_mappings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="映射 ID（uuid hex）")
    dept_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="钉钉部门 ID（映射的起点）")
    role_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cx_eap_roles.id", ondelete="CASCADE"), nullable=False, comment="要授予的角色"
    )
    include_children: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="是否对子部门同样生效"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后不再参与授予"
    )
    note: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="", comment="备注")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )

    __table_args__ = (
        UniqueConstraint("dept_id", "role_id", name="uq_dept_role"),
        Index("ix_cx_eap_dept_role_role", "role_id"),
        {"comment": "部门到角色的映射：通讯录同步时自动授角色"},
    )


class QuotaRule(Base):
    """用量配额：按「厂商」/「部门」/「人」限制，超出即拒绝或告警。

    三级同时生效：
      * scope=vendor：一个厂商（可能是公司统一采购的额度）本期总用量上限 → 超额拒绝
      * scope=dept  ：部门本期**金额预算** → 超额只告警，不拦截（见下方 cost_limit）
      * scope=user  ：一个人本期总用量上限（跨厂商合并计算）→ 超额拒绝

    部门预算为什么不做硬拦截：预算被击穿时把整个部门停掉，是把"成本问题"
    升级成"业务事故"。要硬拦请用 vendor/user 的 token 额度。

    为什么用 token 而不是金额做主口径：
      价格会变、不同模型单价差十倍，而 token 是上游一定会返回的事实。
      金额只用于展示与告警（按模型目录里的价格字段估算）。
    """

    __tablename__ = "cx_eap_quota_rules"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="规则 ID（uuid hex）")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, comment="作用域：vendor（厂商）/ user（个人）")
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="作用域对象：vendor_id 或 user_id")
    period: Mapped[str] = mapped_column(
        String(8), nullable=False, default="day", server_default="day", comment="周期：day / month（UTC 自然日/自然月）"
    )
    token_limit: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0"), comment="本期 token 上限；0 表示不限制"
    )
    cost_limit: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.0,
        server_default=text("0"),
        comment="本期金额上限（元）；0 表示不限制。部门预算用，只告警不拦截",
    )
    alert_pcts: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[80, 100]",
        server_default=text("('[80, 100]')"),
        comment="告警阈值百分比（JSON 数组），达到后落一条告警，同一周期同一阈值只报一次",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="停用后该规则不生效"
    )
    note: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="备注：为什么设这个额度"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="最后修改时间（UTC）"
    )

    __table_args__ = (
        UniqueConstraint("scope", "scope_id", "period", name="uq_quota_scope"),
        {"comment": "用量配额规则：厂商级与个人级两级并存"},
    )


class QuotaAlert(Base):
    """配额告警：阈值被触碰时落一条，同一规则同一周期同一阈值只报一次。"""

    __tablename__ = "cx_eap_quota_alerts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="告警 ID（uuid hex）")
    rule_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cx_eap_quota_rules.id", ondelete="CASCADE"), nullable=False, comment="触发规则"
    )
    scope: Mapped[str] = mapped_column(String(16), nullable=False, comment="冗余：作用域，便于列表直接展示")
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="冗余：作用域对象")
    period_key: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="周期标识，如 2026-10-24（日）或 2026-10（月）"
    )
    threshold_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="触发的阈值百分比"
    )
    used_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0"), comment="触发时的已用量"
    )
    limit_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0"), comment="触发时的上限快照"
    )
    used_cost: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="触发时已用金额（元）；金额类告警用"
    )
    limit_cost: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="触发时金额上限快照（元）"
    )
    level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="warn", server_default="warn", comment="级别：warn（预警）/ block（已拦截）"
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="确认时间；未确认为 NULL")
    acknowledged_by: Mapped[str | None] = mapped_column(String(64), comment="确认人 users.id")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )

    __table_args__ = (
        UniqueConstraint("rule_id", "period_key", "threshold_pct", name="uq_quota_alert_once"),
        Index("ix_cx_eap_quota_alert_created", "created_at"),
        {"comment": "配额告警记录：同一周期同一阈值只报一次，可人工确认"},
    )


class AlertRule(Base):
    """监控告警规则：对 LlmUsage 窗口指标设定阈值。

    为什么独立于 QuotaRule：配额回答"花没花超"，告警回答"服务正不正常"
    （错误率 / 延迟 / 流量骤变）。两者语义不同，混用会让告警规则页
    变成一半是预算一半是稳定性，谁也看不懂。

    过滤条件全部可空（空 = 不限）：规则按 厂商/模型/Agent/应用 圈定范围。
    """

    __tablename__ = "cx_eap_alert_rules"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="规则 ID（uuid hex）")
    name: Mapped[str] = mapped_column(String(96), nullable=False, comment="规则名（进告警文案）")
    metric: Mapped[str] = mapped_column(
        String(24), nullable=False, comment="指标：error_rate / p95_ms / calls_per_min / cost_per_call"
    )
    comparator: Mapped[str] = mapped_column(
        String(4), nullable=False, default="gte", server_default="gte", comment="比较符：gte（暂只支持大于等于）"
    )
    threshold: Mapped[float] = mapped_column(Float, nullable=False, comment="阈值")
    window_s: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300, server_default=text("300"), comment="统计窗口（秒）"
    )
    min_calls: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=5,
        server_default=text("5"),
        comment="最小样本量：窗口内调用不足不评估（防误报）",
    )
    filter_vendor: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="限厂商标识（空=不限）"
    )
    filter_model: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="限模型目录 id（空=不限）"
    )
    filter_agent: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="限 Agent 名（空=不限）"
    )
    filter_app: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="限来源应用 id（空=不限）"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="是否启用"
    )
    notify: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), comment="触发时是否钉钉推送"
    )
    created_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="创建人 users.id"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_cx_eap_alert_rules_enabled", "enabled", "metric"),
        {"comment": "监控告警规则：窗口指标阈值（对照 HLD 3.2 有状态告警）"},
    )


class AlertEvent(Base):
    """告警事件：触发后是一条**有状态、有责任人**的记录，不是一条推送消息。

    为什么不挂规则外键（HLD 不变量 11 的精神同理）：
        删掉规则不应连带删掉历史告警——"上个月为什么熔断过"是排障证据。
        rule_name 冗余快照，规则删了事件还能看懂。
    """

    __tablename__ = "cx_eap_alert_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="事件 ID（uuid hex）")
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="触发规则（逻辑外键，不挂 FK）")
    rule_name: Mapped[str] = mapped_column(String(96), nullable=False, comment="规则名快照（规则删除后仍可读）")
    metric: Mapped[str] = mapped_column(String(24), nullable=False, comment="触发的指标")
    threshold: Mapped[float] = mapped_column(Float, nullable=False, comment="阈值快照")
    value: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="触发时实测值"
    )
    sample_calls: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="窗口内调用数（评估样本量）"
    )
    window_s: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300, server_default=text("300"), comment="统计窗口（秒）"
    )
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open", comment="状态：open / ack / closed"
    )
    owner: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="责任人（确认人 users.id）"
    )
    trace_id: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="最近一条失败调用的链路 ID（点进链路排查）"
    )
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, comment="现场快照：错误 Top、过滤条件、各分位延迟"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    ack_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="确认时间")
    ack_by: Mapped[str | None] = mapped_column(String(64), comment="确认人 users.id")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="关闭时间")
    closed_by: Mapped[str | None] = mapped_column(String(64), comment="关闭人 users.id")

    __table_args__ = (
        Index("ix_cx_eap_alert_events_state", "state", "created_at"),
        Index("ix_cx_eap_alert_events_rule", "rule_id", "created_at"),
        {"comment": "监控告警事件：open/ack/closed + 责任人 + 关联链路"},
    )


class Role(Base):
    """角色。权限通过 role_permissions 授予，用户通过 user_roles 关联角色。"""

    __tablename__ = "cx_eap_roles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="角色 ID（r_ 前缀）")
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="角色编码，如 purchase_planner")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="角色名称，如 采购计划员")
    description: Mapped[str] = mapped_column(
        String(256), nullable=False, default="", server_default="", comment="角色说明"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间（UTC）"
    )

    __table_args__ = ({"comment": "角色：权限的集合载体"},)


class Permission(Base):
    """权限码字典。

    格式 ``<域>:<对象>:<动作>``，例如 ``tool:ifs.order_status:call`` / ``admin:user:write``。
    支持通配 ``*`` 与 ``tool:*``，通配也必须在此表有一条记录（否则外键插不进去）。
    """

    __tablename__ = "cx_eap_permissions"

    id: Mapped[str] = mapped_column(String(96), primary_key=True, comment="权限 ID，直接等于权限码")
    code: Mapped[str] = mapped_column(String(96), nullable=False, unique=True, comment="权限码：域:对象:动作")
    description: Mapped[str] = mapped_column(
        String(256), nullable=False, default="", server_default="", comment="权限说明"
    )

    __table_args__ = ({"comment": "权限码字典：域:对象:动作，支持 * 与 tool:* 通配"},)


class UserRole(Base):
    """用户-角色关联表。多对多，一个用户可有多个角色，权限取并集。"""

    __tablename__ = "cx_eap_user_roles"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_users.id", ondelete="CASCADE"), primary_key=True, comment="用户 users.id"
    )
    role_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_roles.id", ondelete="CASCADE"), primary_key=True, comment="角色 roles.id"
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="manual",
        server_default="manual",
        comment="来源：manual（手工授予）/ dingtalk（部门映射或默认角色自动授予）",
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="授予时间（UTC）"
    )

    __table_args__ = ({"comment": "用户-角色关联：一个用户可多角色，权限取并集"},)


class RolePermission(Base):
    """角色-权限关联表。

    permission_code 外键指向 permissions.code，保证不会出现拼错的权限码。
    """

    __tablename__ = "cx_eap_role_permissions"

    role_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_roles.id", ondelete="CASCADE"), primary_key=True, comment="角色 roles.id"
    )
    permission_code: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_permissions.code", ondelete="CASCADE"), primary_key=True, comment="权限码 permissions.code"
    )

    __table_args__ = ({"comment": "角色-权限关联：外键保证权限码不会拼错"},)


class ExternalIdentity(Base):
    """外部企业身份与平台权限主体的稳定映射。"""

    __tablename__ = "cx_eap_external_identities"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="身份绑定键的 SHA-256 摘要")
    provider: Mapped[str] = mapped_column(String(16), nullable=False, server_default="", comment="身份来源")
    app_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default="", comment="身份应用 ID")
    tenant_key: Mapped[str] = mapped_column(String(64), nullable=False, server_default="", comment="企业租户 ID")
    subject: Mapped[str] = mapped_column(String(128), nullable=False, server_default="", comment="应用内用户标识")
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cx_eap_users.id", ondelete="CASCADE"), nullable=False, comment="平台用户 ID"
    )
    __table_args__ = (
        Index("ix_cx_eap_external_identities_directory", "provider", "app_id", "tenant_key"),
        {"comment": "外部企业身份绑定"},
    )


class ExternalLoginChallenge(Base):
    """浏览器绑定的短期授权挑战，由数据库跨认证副本保存。"""

    __tablename__ = "cx_eap_external_login_challenges"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="浏览器绑定凭据的 SHA-256 摘要")
    state_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="", comment="OAuth state 的 SHA-256 摘要"
    )
    verifier: Mapped[str] = mapped_column(String(128), nullable=False, server_default="", comment="PKCE verifier")
    code: Mapped[str] = mapped_column(String(512), nullable=False, server_default="", comment="待一次性兑换的授权码")
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True, comment="挑战有效期（UTC）"
    )
    __table_args__ = ({"comment": "外部登录短期挑战"},)


class RefreshToken(Base):
    """刷新令牌白名单。

    只存 sha256 哈希，不存明文：库被读走也无法直接冒用。
    登出 / 改密 / 禁用时置 revoked_at 立即失效。
    """

    __tablename__ = "cx_eap_refresh_tokens"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="令牌记录 ID")
    user_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_users.id", ondelete="CASCADE"), nullable=False, comment="归属用户 users.id"
    )
    token_hash: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, comment="刷新令牌的 sha256 哈希（不存明文）"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, comment="过期时间（UTC）")
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment="撤销时间（UTC）；NULL 表示仍有效"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="签发时间（UTC）"
    )

    __table_args__ = (
        Index("ix_cx_eap_refresh_user", "user_id"),
        {"comment": "刷新令牌白名单：只存哈希，登出/改密即撤销"},
    )


class ExternalSpan(Base):
    """外部系统（Dify 等）通过 OTLP 推来的 span。

    为什么单独一张表：
      外部 span 是"别人的链路"，字段来自 OTel 规范（trace_id/span_id/父子关系），
      和我们自己的 llm_usage / audit_logs 结构完全不同；混进同一张表只会互相妥协。

    关联方式：Dify 的 trace_id 与我们的 trace_id 不是同一个（它不转发我们的头），
    所以链路页把它们作为独立链路展示，靠 workflow_run_id / 时间窗口做人工对齐。
    """

    __tablename__ = "cx_eap_external_spans"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="dify", comment="来源系统：dify")
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="OTel trace_id（32 位 hex）")
    span_id: Mapped[str] = mapped_column(String(32), nullable=False, comment="OTel span_id（16 位 hex）")
    parent_span_id: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="父 span_id（根为空）"
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="", comment="span 名称（如 LLM / 知识检索）")
    service: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="service.name")
    kind: Mapped[str] = mapped_column(
        String(24), nullable=False, default="", comment="span kind：internal/client/server"
    )
    start_ns: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="开始时间（Unix 纳秒）")
    end_ns: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="结束时间（Unix 纳秒）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unset", comment="状态：ok / error / unset")
    attributes: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, comment="OTel 属性原文")
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        comment="入库时间（UTC）",
    )

    __table_args__ = (
        Index("ix_cx_eap_ext_span_trace", "trace_id"),
        Index("ix_cx_eap_ext_span_start", "start_ns"),
        {"comment": "外部 OTLP span：Dify 等工作流的节点级链路"},
    )


class LlmContent(Base):
    """模型调用的输入/输出内容（截断 + 脱敏后留存）。

    为什么不塞进 llm_usage：
      llm_usage 是**计量表**，一行只记"账"（谁、哪个模型、多少 token、多久）。
      内容是另一个量级和另一种敏感度：一次调用可能几万字，且常含客户名、订单号、手机号。
      混在一起会让计量表膨胀、索引变胖，而且清理内容时会连带影响计量的保留。

    所以刻意拆开：计量长期保留，内容按保留期滚动删除。
    """

    __tablename__ = "cx_eap_llm_content"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="所属链路 trace_id")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="发起人 users.id")
    entry: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", comment="入口：web_chat / openai_compat / anthropic"
    )
    model_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="模型别名")
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="", comment="user / assistant / system")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="内容（已截断脱敏）")
    chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="原始字符数")
    truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, comment="是否被截断（界面须显示，别让人误以为全文）"
    )
    redacted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否发生脱敏替换")
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        comment="创建时间（UTC）",
    )

    __table_args__ = (
        Index("ix_cx_eap_llm_content_trace", "trace_id"),
        Index("ix_cx_eap_llm_content_created", "created_at"),
        {"comment": "模型输入输出内容（截断脱敏，按保留期滚动删除）"},
    )


class DifyApp(Base):
    """Dify 应用目录：一个工作流 → 平台一个工具。

    为什么要有这张表：
      以前一个适配器只认一个默认工作流（`EAP_DIFY__DEFAULT_WORKFLOW`），
      Dify 里加到第 10 个工作流时，平台侧就得改配置、重启、手工注册工具。
      目录化之后：Dify 那边建好发布，这边同步一次就多一个工具。

    api_key 加密落库（SecretBox），界面只回末 4 位——
    App Key 是 Dify 侧的唯一凭据，泄漏等于别人能直接跑你的工作流。
    """

    __tablename__ = "cx_eap_dify_apps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="内部 ID（uuid hex）")
    app_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="Dify app_id")
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="", comment="Dify 应用名")
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="workflow", comment="应用类型")
    tool_name: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, comment="平台工具名（dify.<slug>，模型看到的名字）"
    )
    api_key_enc: Mapped[str] = mapped_column(
        Text, nullable=False, default="", comment="App Key（AES-GCM 密文，v1: 前缀）"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否对模型暴露")
    input_schema: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=dict, comment="入参 schema（来自 Dify /parameters）"
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近同步时间（UTC）")
    sync_error: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", comment="同步/取 schema 失败原因（空=正常）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        comment="创建时间（UTC）",
    )

    __table_args__ = (
        Index("ix_cx_eap_dify_apps_enabled", "enabled"),
        {"comment": "Dify 应用目录：一个工作流对应平台一个工具"},
    )


class RuntimeConfig(Base):
    """运行时参数（界面可改、即时生效）。

    为什么单独一张表而不是塞进 .env：
      并发上限/熔断阈值这类参数需要"改完立刻生效"，而 .env 要重启；
      而且改的人应该是运维/值班，不是一个能登服务器改文件的人。
    """

    __tablename__ = "cx_eap_runtime_config"

    key: Mapped[str] = mapped_column(String(64), primary_key=True, comment="配置组，如 resilience")
    value: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="配置值（JSON）")
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = ({"comment": "运行时参数：界面可改，服务端 5 秒内热生效"},)


# ============================================================ 知识库（RAG）


class KbBase(Base):
    """知识库：一个可授权、可检索的文档集合。

    为什么要"库"这一层，而不是把所有文档堆一起：
      权限是按库给的（采购制度库 vs 供应商合同库不是一个可见范围），
      检索也要能限定范围（否则模型拿合同去回答制度问题）。
    """

    __tablename__ = "cx_eap_kb_bases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="知识库 ID（kb_ 前缀）")
    name: Mapped[str] = mapped_column(String(96), nullable=False, unique=True, comment="库名，全局唯一")
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    data_domain: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="数据域（部门隔离用，空=全局）"
    )
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default="org", server_default="org", comment="可见范围：org 全员 / private 仅创建者"
    )
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False, default=700, server_default="700")
    chunk_overlap: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100")
    retrieval_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="fulltext",
        server_default="fulltext",
        comment="检索模式：fulltext=仅全文(零 token) / hybrid=全文+向量(存 MySQL) / vector=外部向量库",
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("visibility IN ('org','private')", name="ck_kb_base_visibility"),
        {"comment": "知识库：文档集合 + 权限边界 + 切片参数"},
    )


class KbDoc(Base):
    """知识库文档。内容全文保留，切片另存，便于"改完重新切片"。"""

    __tablename__ = "cx_eap_kb_docs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="文档 ID（kbd_ 前缀）")
    base_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属知识库 kb_bases.id")
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="paste", server_default="paste", comment="来源：paste / upload / url"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="原文全文（重新切片的依据）")
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="内容 sha256：同库内去重"
    )
    chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="indexed", server_default="indexed", comment="indexed / failed"
    )
    error: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    restricted_roles: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("('[]')"),
        comment="文档级可见角色（空=继承知识库可见性）；填了则只对这些角色可见",
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("base_id", "content_hash", name="uk_kb_doc_hash"),
        Index("ix_kb_doc_base", "base_id", "created_at"),
        {"comment": "知识库文档：原文 + 切片统计，同库内按内容哈希去重"},
    )


class KbChunk(Base):
    """切片：检索的最小单位。

    没有 embedding 列也不影响可用性——中文检索走 MySQL FULLTEXT(nGram)，
    embedding 是"有了更好"的增益项，不是前置条件（否则没配向量模型就整块不可用）。
    """

    __tablename__ = "cx_eap_kb_chunks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="切片 ID（kbc_ 前缀）")
    base_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属知识库（冗余，便于按库检索）")
    doc_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属文档 kb_docs.id")
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="文档内顺序")
    heading: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default="", comment="所属标题（Markdown 标题路径）"
    )
    text: Mapped[str] = mapped_column(Text, nullable=False, comment="切片正文")
    chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    embedding: Mapped[list[float] | None] = mapped_column(
        JSON, nullable=True, comment="向量（可空：未配置 embedding 时只走全文检索）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_kb_chunk_base", "base_id"),
        Index("ix_kb_chunk_doc", "doc_id", "seq"),
        # 必须在这里声明：Alembic autogenerate 会把"数据库里有、模型里没有"的索引
        # 当成多余对象**删掉**（曾因此让全文检索静默失效，报错还是 1191 无关信息）。
        Index(
            "ft_kb_chunk_text",
            "text",
            mysql_prefix="FULLTEXT",
            mysql_with_parser="ngram",
        ),
        {"comment": "知识库切片：FULLTEXT(nGram) 中文检索 + 可选向量"},
    )


class KbQuery(Base):
    """知识库检索日志。

    为什么必须有这张表：
      没有它就只能靠"用户反馈搜不到"来发现问题，而用户通常直接放弃不反馈。
      有了它才能回答三个运营问题：
        ① 大家在问什么（top 查询）
        ② 什么问法是零命中（该补文档还是该调切片）
        ③ 命中率在变好还是变坏（调参/换模型后对比）
    """

    __tablename__ = "cx_eap_kb_queries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    base_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="本次检索涉及的库")
    query: Mapped[str] = mapped_column(String(500), nullable=False, comment="原始查询")
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="fulltext", server_default="fulltext", comment="本次实际走的检索模式"
    )
    hits: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="命中条数")
    weak_hits: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="其中弱命中（分数低于阈值）条数"
    )
    top_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    vec_used: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0"), comment="是否用到向量（区分零 token 与降级）"
    )
    degraded: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default="", comment="降级原因（向量库/embedding 不可用）"
    )
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_kb_query_created", "created_at"),
        Index("ix_kb_query_user", "user_id", "created_at"),
        {"comment": "知识库检索日志：回答'大家在问什么、什么搜不到'"},
    )


class Flow(Base):
    """服务编排图（DAG）：把多个 Agent / 工具 / 判断组合成一次可执行的流程。

    为什么需要它（而不是继续用 Planner 串行拆步）：
      Planner 是"模型临时决定下一步"，适合探索，但不可复用、不可审计、不可并行；
      编排图是"人定义好的确定性流程"，适合稳定业务：谁先谁后、哪些能并行、失败怎么办，
      都写在图里，跑一次和跑一百次一样。

    版本规则与 Agent 版本一致：**草稿可改，发布后不可变**。
    运行记录绑定 flow_version，所以"昨天跑对了、今天跑错了"能查到当时用的是哪张图。
    """

    __tablename__ = "cx_eap_flows"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="flow_ 前缀")
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    spec: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="草稿图（可编辑）")
    published_spec: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="已发布图（不可变快照）；None=从未发布"
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="已发布版本号，0=未发布"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft", comment="draft / published"
    )
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = ({"comment": "服务编排图：DAG 定义与发布版本"},)


class FlowRun(Base):
    """一次编排执行。

    为什么单独一张表而不是塞进 cx_eap_runs：
      run 的语义是"一次对话/任务执行"，flow_run 的语义是"一张图的实例"，
      混在一起会让两条链路的统计口径互相污染（会话数 vs 流程执行数）。
    """

    __tablename__ = "cx_eap_flow_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="fr_ 前缀")
    flow_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="cx_eap_flows.id")
    flow_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="running",
        server_default="running",
        comment="running / succeeded / failed / partial",
    )
    input: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    node_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    ok_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # run=完整运行 · rerun=从失败处重跑 · node_test=单节点试跑（审计要能分清这三种）
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="run", server_default="run", comment="run/rerun/node_test"
    )
    parent_run_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="重跑来源"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    __table_args__ = (
        Index("ix_flow_runs_flow", "flow_id", "started_at"),
        {"comment": "编排执行实例（含输入输出与计数）"},
    )


class FlowStep(Base):
    """编排里的一个节点执行记录。

    并行执行时 seq 不代表顺序，真正的顺序由 layer + started_at 表达；
    seq 只保证"每条记录有稳定编号"，便于前端排序与定位。
    """

    __tablename__ = "cx_eap_flow_steps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("cx_eap_flow_runs.id", ondelete="CASCADE"), nullable=False)
    node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    node_type: Mapped[str] = mapped_column(String(24), nullable=False, default="", server_default="")
    layer: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ok", server_default="ok", comment="ok / failed / skipped"
    )
    input: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_flow_steps_run", "run_id", "seq"),
        {"comment": "编排节点执行记录：每个节点一行"},
    )


class Feedback(Base):
    """回答反馈：赞 / 踩 + 原因。

    为什么单独一张表而不是给 messages 加两列：
      ① 一个人可以对同一条回答改主意（赞 → 踩），需要留最近一次状态而不是追加列；
      ② 原因、备注、链路 ID 都要能按维度统计（"哪类问题被踩得最多"）；
      ③ 事实与内容分离：消息正文按留存期清理时，反馈统计不该跟着消失。

    唯一键 (message_id, user_id)：同一个人对同一条回答只有一票，重复提交是"改票"。
    """

    __tablename__ = "cx_eap_feedback"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="fb_ 前缀")
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="被评价的 assistant 消息 id")
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="投票人")
    rating: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1=有用 / -1=没用（不存 0：没投票就不该有行）"
    )
    reason: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="差评原因枚举，赞可空"
    )
    comment: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default="", comment="补充说明（可选）"
    )
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("message_id", "user_id", name="uq_feedback_message_user"),
        Index("ix_feedback_created", "created_at"),
        Index("ix_feedback_rating", "rating", "created_at"),
        {"comment": "回答反馈：用于算采纳率与差评原因分布"},
    )


class Approval(Base):
    """审批单（工具权限申请 / 写操作 / 其它授权）。

    为什么单独一张表而不是复用 proposals：
      proposals 是"某次执行里要执行某个写动作"的幂等单（键=run+tool+args_hash），
      而审批中心要承载"人向人申请一项权利"——没有 run、可以跨会话、要能驳回并留言。
      两者生命周期不同，混在一张表里会让幂等键变得不可解释。

    留痕要求（每一列都是为此存在）：
      requested_by/at  谁在什么时候申请的
      reason           申请人自己写的理由（不许事后补，与 rationale 同一原则）
      decided_by/at    谁批的、什么时候
      decision_note    批/驳的理由
      trace_id         当次请求的调用链路，可回放到日志
    """

    __tablename__ = "cx_eap_approvals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="审批单 ID")
    kind: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="类型：tool_grant（工具权限）/ perm_grant（权限点）/ other"
    )
    target: Mapped[str] = mapped_column(String(128), nullable=False, comment="申请对象：工具名、权限码或自定义标识")
    payload: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("('')"), comment="附加信息（JSON，如申请理由上下文）"
    )
    reason: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=text("('')"), comment="申请人填写的理由"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
        comment="状态：pending / approved / rejected / cancelled",
    )
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True, comment="申请人 users.id")
    requested_name: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default=text("('')"),
        comment="申请人显示名（冗余，防止用户改名后历史不可读）",
    )
    decided_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("('')"), comment="审批人 users.id"
    )
    decided_name: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("('')"), comment="审批人显示名"
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="审批时间")
    decision_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=text("('')"), comment="审批意见"
    )
    trace_id: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=text("('')"), comment="申请发生时的链路 ID"
    )
    # 写操作审批专用：批准的是"这一次调用"，不是长期权限。
    # args_hash 让"同参数重试"能匹配到同一张单；consumed_at 保证一单只能执行一次。
    args_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default=text("('')"),
        comment="写操作入参指纹（sha256），同参数重试复用同一张单",
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment="写操作实际执行时间（一单只能消费一次）"
    )
    consumed_trace: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=text("('')"), comment="执行时的链路 ID"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="申请时间（UTC）"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=func.now(),
        comment="更新时间（UTC）",
    )

    __table_args__ = (
        Index("ix_cx_eap_approvals_status", "status", "created_at"),
        Index("ix_cx_eap_approvals_match", "requested_by", "kind", "target", "args_hash"),
        Index("ix_cx_eap_approvals_target", "kind", "target"),
        {"comment": "审批中心：申请/审批/意见全留痕，审批通过后落到 user_permissions"},
    )


class UserPermission(Base):
    """用户级直授权限（角色权限之外的那一份）。

    为什么需要它：
      RBAC 原来是"用户→角色→权限"，审批通过一项工具权限时，
      不能因为一个人申请就动整个角色（会连带影响所有同角色的人）。
      所以单开一张用户级授权表，审批通过 → 插一行 → load_grants 合并生效。

    expires_at 先留空：现在不做过期，将来做"临时授权"不用改表。
    """

    __tablename__ = "cx_eap_user_permissions"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    user_id: Mapped[str] = mapped_column(
        ForeignKey("cx_eap_users.id"), nullable=False, index=True, comment="被授权用户"
    )
    permission_code: Mapped[str] = mapped_column(
        String(96), nullable=False, comment="权限码，如 tool:ifs.pickup_query:call"
    )
    granted_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("('')"), comment="授予人（审批人）"
    )
    approval_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("('')"), comment="来源审批单，便于追溯"
    )
    reason: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=text("('')"), comment="授予理由（抄自审批单）"
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="过期时间，空=长期")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="授予时间"
    )

    __table_args__ = (
        UniqueConstraint("user_id", "permission_code", name="uq_cx_eap_user_permissions"),
        {"comment": "用户级直授权限：审批通过后写入，与角色权限合并生效"},
    )


class EvalCase(Base):
    """评测用例（golden set）：验证一个 Agent 的输出是否符合预期。

    设计要点：
      * 用例按 **level 分级**：L1 = 发布门禁必过的冒烟用例（少而精），
        L2 = 全量回归用例（出得分报告，用于版本对比）。
      * scorer 决定 expected 怎么被解释：
        exact    expected 是期望全文（去首尾空白后全等）
        contains expected 每行一个关键词，全部命中才算过
        llm      expected 是自然语言判定标准，由判定模型按标准打分
      * M2 的 runner 以**单轮对话**方式调用 Agent（发布快照做 system 提示词），
        工具链路评测是后续迭代——先把"改了提示词有没有变差"这件事制度化。
    """

    __tablename__ = "cx_eap_eval_cases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="用例 ID（ec_ + uuid hex）")
    agent_name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="目标 Agent（逻辑外键不挂 FK，与 AlertEvent.rule_id 同理）"
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="用例名（进报告与失败明细）")
    level: Mapped[str] = mapped_column(
        String(4), nullable=False, default="L2", server_default="L2", comment="级别：L1（门禁冒烟）/ L2（全量回归）"
    )
    scorer: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="contains",
        server_default="contains",
        comment="判分器：exact / contains / llm",
    )
    input: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("('')"), comment="发给 Agent 的用户输入"
    )
    expected: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("('')"),
        comment="期望：exact=期望全文；contains=每行一个关键词；llm=判定标准描述",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1"), comment="是否启用（停用不参与评测）"
    )
    created_by: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
        comment="创建人 users.id",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="创建时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=func.now(),
        comment="更新时间",
    )

    __table_args__ = (
        Index("ix_cx_eap_eval_cases_agent", "agent_name", "level", "enabled"),
        {"comment": "评测用例（golden set）：L1 门禁冒烟 / L2 全量回归"},
    )


class EvalRun(Base):
    """评测运行：一次批量评测的完整留档（报告即证据）。

    detail 是逐用例明细快照（含 trace_id）——评测失败时能直接点进链路看
    Agent 当时到底输出了什么，这是"评测 → 定位"闭环的第一环。
    """

    __tablename__ = "cx_eap_eval_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="运行 ID（er_ + uuid hex）")
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="被评测的 Agent")
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="被评测的发布版本号（0=草稿/未发布）"
    )
    trigger: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="manual",
        server_default="manual",
        comment="触发方式：gate（发布门禁）/ manual",
    )
    level: Mapped[str] = mapped_column(
        String(4), nullable=False, default="L2", server_default="L2", comment="评测级别：L1 / L2"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="completed",
        server_default="completed",
        comment="运行状态：completed / failed",
    )
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"), comment="用例总数")
    passed: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"), comment="通过数")
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"), comment="失败数")
    pass_rate: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"), comment="通过率（0~1）"
    )
    duration_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="总耗时（毫秒）"
    )
    model_id: Mapped[str] = mapped_column(
        String(96), nullable=False, default="", server_default="", comment="评测用的模型目录 id（复现评测结果用）"
    )
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, comment="逐用例明细：case_id/name/scorer/passed/reason/actual/trace_id"
    )
    created_by: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
        comment="触发人 users.id（gate 为发布操作人）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), comment="开始时间"
    )

    __table_args__ = (
        Index("ix_cx_eap_eval_runs_agent", "agent_name", "created_at"),
        {"comment": "评测运行：一次批量评测的报告留档（门禁依据）"},
    )
