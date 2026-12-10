"""12-factor 配置。所有可变项走环境变量（前缀 EAP_，嵌套用 __ 分隔）。

原则：
1. 密钥一律 SecretStr，日志/异常里不会被打出来。
2. 生产环境缺关键配置直接启动失败（fail-fast），不允许"跑起来再说"。
3. 每个服务的差异只体现在 URL，不体现在代码分支。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["local", "dev", "test", "staging", "prod"]


class DBSettings(BaseModel):
    """数据库配置。

    两种写法，**显式 url 优先**：
      1) EAP_DB__URL=mysql+asyncmy://user:pw@host:3306/db   ← 方便，但口令里的 @ : / 需自行转义
      2) EAP_DB__DIALECT=mysql + HOST/PORT/USER/PASSWORD/NAME ← 推荐，口令由代码转义

    为什么提供第 2 种：MySQL 口令常含 `@`、`:`、`/` 等 URL 保留字符。若口令是 `pw@x`，
    直接拼成 `user:pw@x@host` 会被解析成"用户 pw、主机 x@host"——连接串静默错位。
    """

    url: str = ""
    dialect: Literal["sqlite", "mysql", "postgres"] = "sqlite"
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "root"
    password: SecretStr = SecretStr("")
    name: str = "eap"
    charset: str = "utf8mb4"

    pool_size: int = 10
    max_overflow: int = 20
    echo: bool = False
    statement_timeout_ms: int = 5_000
    auto_create: bool = True  # 仅 local/test；生产 validator 强制 false，只走 Alembic
    # 启动期校验"库里的 alembic 版本 == 代码 head"。
    # off=不查；warn=只告警（默认）；strict=不一致就拒绝启动。
    # 生产建议 strict：迁移没跑就重启会让权限码缺失，表现为"菜单在、按钮消失"。
    schema_check: Literal["off", "warn", "strict"] = "warn"

    def dsn(self) -> str:
        if self.url:
            return self.url
        if self.dialect == "sqlite":
            return f"sqlite+aiosqlite:///./data/{self.name}.db"

        from urllib.parse import quote_plus

        pwd = quote_plus(self.password.get_secret_value()) if self.password else ""
        auth = f"{self.user}:{pwd}@" if self.user else ""
        if self.dialect == "mysql":
            return f"mysql+asyncmy://{auth}{self.host}:{self.port}/{self.name}?charset={self.charset}"
        return f"postgresql+psycopg://{auth}{self.host}:{self.port}/{self.name}"

    def safe_repr(self) -> str:
        """日志/健康检查可安全输出的形式，不含口令。"""
        if self.url:
            from urllib.parse import urlsplit

            parts = urlsplit(self.url)
            return f"{parts.scheme}://{parts.hostname}:{parts.port or ''}{parts.path}"
        return f"{self.dialect}://{self.host}:{self.port}/{self.name}"


class RedisSettings(BaseModel):
    """空 url = 不启用。生产必须启用（限流、缓存、幂等锁都依赖它）。"""

    url: str = ""
    key_prefix: str = "eap:"
    socket_timeout_s: float = 2.0


class AuthSettings(BaseModel):
    """对接 sso 统一身份的验签配置。

    mode=hs256  本地/内网自签，密钥由配置中心下发
    mode=jwks   生产：从 auth 服务拉 JWKS，按 kid 验签，支持密钥轮换
    mode=disabled 仅 test 允许
    """

    mode: Literal["hs256", "jwks", "disabled"] = "disabled"  # 默认关，生产 validator 强制开
    jwt_secret: SecretStr = SecretStr("")
    algorithms: list[str] = Field(default_factory=lambda: ["HS256"])
    jwks_url: str = ""
    issuer: str = ""
    audience: str = ""
    leeway_s: int = 30
    clock_skew_s: int = 5


class OtelSettings(BaseModel):
    service_namespace: str = "enterprise-agent-platform"
    otlp_endpoint: str = ""  # 空 = console exporter（仅 local）
    sample_ratio: float = 0.1
    console: bool = False


class DifySettings(BaseModel):
    """Dify 接入。

    两组凭据用途不同，别混：
      * app_key（App Key）：跑工作流，Service API
      * console_email / console_password：取节点级明细，Console API（Service API 没有）
    Dify 两种接入方式互斥，优先 native_mcp。
    """

    mcp_url: str = ""  # 路由 A：/mcp/server/<server_code>/mcp
    api_base: str = ""  # 路由 B：/v1
    api_key: SecretStr = SecretStr("")
    model_via_gateway: bool = False  # 硬约束声明，false 时拒绝调用
    default_workflow: str = ""
    timeout_s: float = 100.0
    # 节点级明细回填（可选）：不配则链路只到 workflow 级
    app_id: str = ""
    console_email: str = ""
    console_password: SecretStr = SecretStr("")
    console_auth_mode: Literal["legacy", "cookie"] = "legacy"
    console_base: str = ""  # 留空则从 api_base 去掉 /v1 推导
    catalog_url: str = ""  # 平台目录接口（http://127.0.0.1:9000/v1/internal/dify/apps）
    catalog_token: str = ""  # 适配器取目录的共享令牌


class VendorSettings(BaseModel):
    """一个模型厂商的接入参数（OpenAI 兼容端点）。"""

    base_url: str = Field(min_length=1, description="如 https://api.deepseek.com/v1")
    api_key: SecretStr = SecretStr("")
    timeout_s: float = 120.0
    # 有的厂商需要额外头（如 OpenRouter 的 HTTP-Referer），透传即可
    extra_headers: dict[str, str] = Field(default_factory=dict)


class ModelSpec(BaseModel):
    """模型目录里的一项 = 前端下拉里的一行。

    id   前端传的标识，全局唯一（建议用厂商模型名，如 deepseek-chat）
    vendor 指向 chat.vendors 的键
    model  发给厂商的真实模型名（一般与 id 相同，个别厂商要求带版本后缀）
    label  界面展示名
    aliases 兼容别名（fast/default/strong），可多个模型共享不同别名
    """

    id: str = Field(min_length=1, max_length=96)
    vendor: str = Field(min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=96)
    label: str = ""
    aliases: list[str] = Field(default_factory=list)
    reasoning: bool = Field(default=False, description="该模型是否输出 reasoning（前端展示思考块）")
    supports_tools: bool = Field(
        default=True,
        description="该模型是否支持 function calling。降级选路时，带工具的请求绝不能切到不支持的模型——"
        "它不会报错，而是编造工具结果，比失败严重得多。",
    )


class ChatSettings(BaseModel):
    """对话引擎。

    provider=openai   任何 **OpenAI 兼容**端点：厂商直连（DeepSeek/Qwen/智谱/Moonshot…）
                      或自建 llm-gateway 都行。
    provider=replay   契约回放：不调模型，按固定脚本吐事件。仅 local/dev/test，
                      用于前端联调与契约测试——**绝不产生"模型真的回答了"的假象**。

    两种配置风格（**多厂商用 vendors + models**，单厂商可用旧字段，向后兼容）：

    风格 A（推荐，多厂商）：
        EAP_CHAT__VENDORS={"deepseek":{"base_url":"...","api_key":"..."},
                           "qwen":{"base_url":"...","api_key":"..."}}
        EAP_CHAT__MODELS=[{"id":"deepseek-chat","vendor":"deepseek","model":"deepseek-chat",
                           "label":"DeepSeek V3","aliases":["fast","default"]},
                          {"id":"qwen-max","vendor":"qwen","model":"qwen-max","label":"通义千问 Max"}]
        EAP_CHAT__DEFAULT_MODEL=deepseek-chat

    风格 B（单厂商，等价于 A 只配一个 vendor）：
        EAP_CHAT__BASE_URL / EAP_CHAT__API_KEY / EAP_CHAT__MODEL_MAP
    """

    # auto   有 Key 就真调、没 Key 回放（本地默认，配了 Key 立刻生效，不需要再改开关）
    # openai 强制真调，缺 Key 直接报错（生产推荐：暴露问题而不是静默回放）
    # replay 强制回放，仅本地联调契约用
    provider: Literal["auto", "openai", "replay"] = "auto"

    # ---- 风格 A：多厂商 ----
    vendors: dict[str, VendorSettings] = Field(default_factory=dict)
    models: list[ModelSpec] = Field(default_factory=list)
    default_model: str = ""

    # ---- 风格 B：单厂商（保留兼容）----
    base_url: str = ""  # 例：https://api.deepseek.com/v1
    api_key: SecretStr = SecretStr("")
    timeout_s: float = 120.0

    model: str = "default"
    allowed_models: list[str] = Field(default_factory=lambda: ["fast", "default", "strong"])
    # 别名 → 厂商模型名，例：{"fast":"deepseek-chat","strong":"deepseek-reasoner"}
    model_map: dict[str, str] = Field(default_factory=dict)
    temperature: float = 0.3
    max_tokens: int = 2048

    # ---- 工具调用（编排循环）----
    tools_enabled: bool = True
    tool_gateway_url: str = "http://127.0.0.1:9002"  # MCP 网关；工具调用一律经过它
    max_tool_rounds: int = 3  # 最多几轮"模型→工具→模型"，防死循环
    include_usage: bool = True  # 请求上游返回 token 用量（个别厂商不支持时关掉）
    tool_timeout_s: float = 30.0
    replay_delay_ms: int = 120
    title_max_len: int = 32

    # ---- 分级降级（生产标准：能力过滤 + 场景差异化 + deadline 预算 + 会话粘性）----
    # 有序降级链（目录 id / 别名），主模型熔断且重试耗尽后按序尝试。
    # 默认给出一套面向"官网 DeepSeek 主力"的示例链：
    #   L2 = 百炼托管的 DeepSeek（同模型换部署，行为差异最小）
    #   L3 = 智谱 GLM（跨模型，工具场景需先通过 function calling 评测）
    # 目录里不存在的 id 会在构建候选时被跳过并告警，不会阻断主流程。
    fallback_chain: list[str] = Field(
        default_factory=lambda: ["deepseek-chat-bailian", "glm-4-plus"],
        description="对话类请求的降级链（按序尝试）",
    )
    # 工具调用型请求的降级链：默认只降到同模型的其他部署（L2），
    # 不跨模型——不同厂商的 function calling 语义差异必须先过评测再放行。
    fallback_chain_tools: list[str] = Field(
        default_factory=lambda: ["deepseek-chat-bailian"],
        description="工具调用型请求的降级链；留空则按能力过滤后复用 fallback_chain",
    )
    # 整条降级链共享的 deadline（秒），从主模型第一次尝试起算。
    # 预算耗尽后不再尝试下一级，宁可快失败也不慢折磨。0 = 不启用。
    fallback_deadline_s: float = Field(default=30.0, ge=0.0, le=600.0)
    # 会话粘性 TTL（秒）：某轮降级后，该会话在 TTL 内直接用降级模型，
    # 避免每一轮都重付"主模型重试+退避"的延迟。过期后自然回切主模型。0 = 不粘。
    sticky_ttl_s: float = Field(default=900.0, ge=0.0, le=86400.0)

    @field_validator("provider", mode="before")
    @classmethod
    def _alias_gateway(cls, v: object) -> object:
        # 兼容早期配置写法：gateway 本质就是"OpenAI 兼容端点"
        return "openai" if v == "gateway" else v


class MCPSettings(BaseModel):
    """MCP 工具网关。

    upstreams: 下游 MCP Server，键为命名空间前缀（工具名 <prefix>.<action>），
               值为该 Server 的 base_url（网关会 POST {base}/mcp）。
    """

    upstreams: dict[str, str] = Field(default_factory=lambda: {"ifs": "http://127.0.0.1:9004"})
    rest_allowed_origins: list[str] = Field(default_factory=list)
    timeout_s: float = 20.0
    discovery_ttl_s: int = 30  # tools/list 缓存时间，避免每次对话都打上游
    rate_limit_per_min: int = 60  # 单用户单工具每分钟上限
    # 写操作必须走人工审批；在审批流接入前，网关对 write 工具**拒绝执行**
    write_requires_approval: bool = True
    # 广场是否展示"我无权调用"的工具：展示可让用户知道系统能力并申请权限，
    # 但对内部工具清单敏感的组织应关掉。
    market_show_unauthorized: bool = True


class ContentSettings(BaseModel):
    """输入/输出内容留存。

    默认开启、截断 2000 字、保留 90 天：
      * 开启：链路里能看到"模型到底说了什么"，排障必需
      * 截断：避免一次长 prompt 撑爆库
      * 90 天：内容比计量敏感，不该永久保留
    """

    enabled: bool = True
    max_chars: int = 2000
    keep_days: int = 90


class OtlpSettings(BaseModel):
    """OTLP 接收端配置。

    令牌为空表示不校验（只应在内网/回环使用）；生产建议设一个共享令牌，
    并在 Dify 的 tracing 配置里填成 api_key。
    """

    enabled: bool = True
    token: str = ""


class AlertSettings(BaseModel):
    """监控告警引擎（HLD 3.2：采集 → 聚合 → 处置）。

    评估器跑在平台网关进程里：单机部署下网关本来就唯一，
    再开一个进程反而多一种"引擎没起来"的可能。
    """

    interval_s: float = 30.0  # 评估周期：验收标准是"30 秒内收到告警"
    enabled: bool = True  # False = 只能手动触发评估（测试/排障用）


class EvalSettings(BaseModel):
    """评测门禁（M2：golden 用例 + eval runner）。

    门禁挂在 Agent 版本发布动作上：发布前先跑 L1 冒烟用例，全过才放行。
    gate_fail_policy=warn 时门禁只记录不拦截——新项目冷启动、还没有用例积累时用。
    """

    enabled: bool = True  # False = 评测模块整体关闭（不参与路由注册）
    # 评测与 LLM 判定共用的模型目录 id；空 = 注册表默认模型
    model_id: str = ""
    # 单个用例的执行超时（秒）：卡住的调用不该拖死整个评测
    case_timeout_s: float = 120.0
    # 发布门禁开关：关闭后发布不做评测（仅建议在冷启动阶段使用）
    gate_enabled: bool = True
    # 门禁不过的处理：block=拒绝发布；warn=放行但留档（报告里看得见）
    gate_fail_policy: Literal["block", "warn"] = "block"


class DingTalkSettings(BaseModel):
    """钉钉对接配置。

    app_secret **绝不入 git**：只从环境变量 ``EAP_DINGTALK__APP_SECRET`` 读。
    base_url 可改，用于本地对着 mock 服务器联调（生产保持官方地址）。
    """

    enabled: bool = False
    app_key: str = ""
    app_secret: SecretStr = SecretStr("")
    agent_id: str = ""
    corp_id: str = ""
    base_url: str = "https://oapi.dingtalk.com"
    auto_create_users: bool = True
    default_role: str = "viewer"
    sync_dept_root: int = 1
    # 钉钉里没有的人是否自动停用。默认 False —— 首次接入时通讯录往往不全，
    # 直接停用会把还没同步进来的同事（含平台管理员）锁在门外。
    sync_disable_missing: bool = False
    timeout_s: float = 15.0
    # 显式回调地址：**默认忽略**（按用户实际访问的地址动态推导）。
    # 只有钉钉后台只登记了一个域名、必须固定时才把 force_redirect_uri 打开。
    force_redirect_uri: bool = False
    # 配了域名/反代之后建议写死，避免 IP 与域名不一致导致 redirect_uri 不匹配。
    redirect_uri: str = ""
    # 钉钉应用的出口白名单按 IPv4 配置时，可限制通讯录客户端用 IPv4 建连。
    force_ipv4: bool = False
    # 告警机器人（自定义机器人 webhook，加签模式）。空 = 不推送（事件仍落库）。
    # 绝不入 git：只从 EAP_DINGTALK__ALERT_WEBHOOK / ALERT_SECRET 读。
    alert_webhook: str = ""
    alert_secret: SecretStr = SecretStr("")

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.app_key and self.app_secret.get_secret_value())


class SecuritySettings(BaseModel):
    """应用层密钥。

    secret_key 用于加密数据库里的厂商 API Key（AES-GCM）。
    **生产必须配置**；本地不配则"模型设置"的写接口会拒绝执行，
    但 .env 静态配置的模型仍可正常使用。
    """

    secret_key: SecretStr = SecretStr("")


class SystemsSettings(BaseModel):
    """被接入的业务系统。空值 = 未配置；生产未配置则启动失败（禁止夹具数据上线）。"""

    ifs_base_url: str = ""
    ifs_token: SecretStr = SecretStr("")
    ifs_timeout_s: float = 8.0


class ServiceUrls(BaseModel):
    auth: str = "http://127.0.0.1:9001"
    mcp: str = "http://127.0.0.1:9002"
    orchestrator: str = "http://127.0.0.1:9002"
    mcp_gateway: str = "http://127.0.0.1:9003"
    ifs: str = "http://127.0.0.1:9004"
    dify: str = "http://127.0.0.1:9005"


class EmbeddingSettings(BaseSettings):
    """向量检索用的 embedding 模型。

    两种配法（优先级从高到低）：
      1. 直接给 base_url + api_key + model（适合 OpenAI 兼容的任何端点）
      2. 只给 ``vendor_id``：复用模型目录里某个厂商的 base_url 与 Key
         （典型场景：配好智谱/阿里厂商后，embedding 直接借用它的凭据）
    两者都没有 → 自动降级为"仅全文检索"，不会报错也不会假装有向量。
    """

    model_config = SettingsConfigDict(extra="forbid", case_sensitive=False)

    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    vendor_id: str = ""
    dim: int = 0  # 0 = 由第一次调用自动探测
    timeout_s: float = 20.0
    batch: int = 16
    weight: float = 0.6  # 混合检索里向量分量的权重（0=纯全文，1=纯向量）


class FeishuSettings(BaseModel):
    enabled: bool = False
    app_id: str = Field(default="", max_length=64)
    app_secret: SecretStr = SecretStr("")
    tenant_key: str = Field(default="", max_length=64)
    redirect_uri: str = ""
    auto_create_users: bool = False
    directory_enabled: bool = False
    root_department_id: str = Field(default="0", pattern=r"^[a-zA-Z0-9_-]+$", max_length=64)
    default_role: str = ""
    timeout_s: float = Field(default=10, gt=0, le=30)

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.app_id and self.app_secret.get_secret_value() and self.tenant_key)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EAP_",
        env_nested_delimiter="__",
        env_file=os.environ.get("EAP_ENV_FILE", ".env"),  # 测试可指向不存在的文件以隔离本地 .env
        env_file_encoding="utf-8",
        extra="forbid",  # 打错变量名要立刻发现，而不是静默忽略
        case_sensitive=False,
    )

    environment: Environment = "local"
    app_name: str = "enterprise-agent-platform"
    debug: bool = False

    # ---- 服务自身 ----
    host: str = "127.0.0.1"
    port: int = 9000
    max_steps: int = 6
    approval_mode: Literal["staged", "auto"] = "staged"
    tool_rpm: int = 60
    upstream_timeout_s: float = 15.0
    upstream_retries: int = 2

    # ---- 子配置 ----
    db: DBSettings = Field(default_factory=DBSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    otel: OtelSettings = Field(default_factory=OtelSettings)
    dify: DifySettings = Field(default_factory=DifySettings)
    urls: ServiceUrls = Field(default_factory=ServiceUrls)
    systems: SystemsSettings = Field(default_factory=SystemsSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    # 监控告警引擎：平台网关内的周期评估器
    alert: AlertSettings = Field(default_factory=lambda: AlertSettings())
    # 评测门禁：发布前跑 golden 用例（M2）
    eval: EvalSettings = Field(default_factory=EvalSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    dingtalk: DingTalkSettings = Field(default_factory=DingTalkSettings)
    feishu: FeishuSettings = Field(default_factory=FeishuSettings)
    otlp: OtlpSettings = Field(default_factory=OtlpSettings)
    content: ContentSettings = Field(default_factory=ContentSettings)

    # ---- P0 遗留（模型访问），P1 迁到模型网关后移除 ----
    llm_mode: Literal["stub", "gateway"] = "stub"
    gateway_base_url: str = "http://127.0.0.1:4000/v1"
    gateway_api_key: SecretStr = SecretStr("")
    model_default: str = "default"
    model_strong: str = "strong"

    @property
    def is_prod(self) -> bool:
        return self.environment in ("staging", "prod")

    @model_validator(mode="after")
    def _check_llm_credentials(self) -> Settings:
        """provider=openai 却没配 base_url / api_key —— 启动就失败，别等用户发第一条消息。

        对所有环境生效：本地配错了也应该立刻发现，而不是第一次对话时才报连接错误。
        """
        # 模型目录必须能构建出来（否则用户选到那个模型时才会 500）
        from eap.chat.models import build_catalog

        try:
            build_catalog(self)
        except ValueError as exc:
            raise ValueError(f"模型目录配置错误: {exc}") from exc

        if self.chat.provider == "openai" and not self.chat.vendors:
            base = self.chat.base_url or self.gateway_base_url
            key = self.chat.api_key or self.gateway_api_key
            missing = []
            if not base:
                missing.append("EAP_CHAT__BASE_URL")
            if not key.get_secret_value():
                missing.append("EAP_CHAT__API_KEY")
            if missing:
                raise ValueError(
                    "chat.provider=openai 但缺少: "
                    + "、".join(missing)
                    + "（示例：EAP_CHAT__BASE_URL=https://api.deepseek.com/v1）"
                )
        return self

    @model_validator(mode="after")
    def _validate_for_env(self) -> Settings:
        if self.environment == "prod":
            if self.auth.mode == "disabled":
                raise ValueError("生产环境禁止 auth.mode=disabled")
            if self.auth.mode == "hs256" and not self.auth.jwt_secret.get_secret_value():
                raise ValueError("生产环境 auth.mode=hs256 必须提供 EAP_AUTH__JWT_SECRET")
            if self.auth.mode == "jwks" and not self.auth.jwks_url:
                raise ValueError("生产环境 auth.mode=jwks 必须提供 EAP_AUTH__JWKS_URL")
            if not self.redis.url:
                raise ValueError("生产环境必须配置 Redis（限流与幂等依赖）")
            if self.llm_mode == "stub":
                raise ValueError("生产环境禁止 llm_mode=stub")
            if self.debug:
                raise ValueError("生产环境禁止 debug=True")
            if not self.systems.ifs_base_url:
                raise ValueError("生产环境必须配置 EAP_SYSTEMS__IFS_BASE_URL（禁止夹具数据上线）")
            if not self.otel.otlp_endpoint and not self.otel.console:
                raise ValueError("生产环境必须配置 OTel 出口")
            if self.db.auto_create:
                raise ValueError("生产环境禁止 db.auto_create，schema 变更只允许 Alembic")
            if self.db.schema_check == "off":
                raise ValueError("生产环境禁止 db.schema_check=off（迁移顺序错了会静默丢权限）")
            if not self.security.secret_key.get_secret_value():
                raise ValueError("生产环境必须配置 EAP_SECURITY__SECRET_KEY（厂商 API Key 需加密存储）")
            if self.chat.provider == "replay":
                raise ValueError("生产环境 chat.provider 必须是 openai（禁止契约回放）")
        if self.approval_mode == "auto" and self.is_prod:
            raise ValueError("生产环境禁止 approval_mode=auto（写操作必须人工审批）")
        return self

    def ensure_dirs(self) -> None:
        """SQLite 才需要保证目录存在；MySQL 由服务端管。"""
        if self.db.dialect == "sqlite":
            Path("data").mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s


def reset_settings_cache() -> None:
    """仅测试用：环境变量变更后强制重读。"""
    get_settings.cache_clear()
