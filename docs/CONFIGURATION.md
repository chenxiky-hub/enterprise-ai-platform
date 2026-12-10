# 配置手册（Configuration Reference）

> 目的：**同一个配置，只有一条路能找到、一条路能改、一个明确时间生效。**
> 本文是"配置的唯一目录"：新增配置项必须同时更新这里，否则视为未完成。

---

## 0. 三类配置，先分清

| 类别 | 存在哪 | 怎么改 | 生效方式 | 典型内容 |
|---|---|---|---|---|
| **启动配置** | `.env` | 改文件 | **必须重启** | 数据库、JWT 密钥、主密钥、钉钉、Dify 地址 |
| **运行时配置** | 数据库 `cx_eap_runtime_config` | 界面改 | **5 秒内热生效** | 并发/熔断、向量模型、向量库 |
| **业务配置** | 各业务表 | 界面改 | 立即 | 知识库切片参数、配额、角色权限 |

**判断标准**：改完会不会影响启动流程（连接串、密钥、路由）→ 是则进 `.env`；
只是"让系统行为变一变"→ 进数据库 + 界面。

> 这是硬约束：**能给界面的绝不写死在 `.env`**。
> 企业里改 `.env` 就意味着"要上服务器、要重启、要有人值班"，那是事故放大器。

---

## 1. 启动配置（`.env`）

### 1.1 基础

| 键 | 默认 | 说明 |
|---|---|---|
| `EAP_ENVIRONMENT` | `local` | `local` / `staging` / `prod`。`prod` 会禁用 seed、要求 OTel 出口 |
| `EAP_DEBUG` | `false` | 打开后日志更详细，**生产禁止开启** |
| `EAP_HOST` / `EAP_PORT` | `127.0.0.1` / `9000` | 平台网关监听地址 |
| `EAP_MAX_STEPS` | `6` | 单轮对话最多几步工具调用（防止死循环） |
| `EAP_TOOL_RPM` | `60` | 单用户工具调用速率上限 |
| `EAP_UPSTREAM_TIMEOUT_S` | `15` | 下游 MCP 工具超时 |

### 1.2 数据库

| 键 | 默认 | 说明 |
|---|---|---|
| `EAP_DB__DIALECT` | `mysql` | `mysql` / `postgres` / `sqlite`（测试用） |
| `EAP_DB__HOST` / `PORT` / `USER` / `PASSWORD` / `NAME` | — | 连接串组件 |
| `EAP_DB__AUTO_CREATE` | `true` | 本地自动建表；生产走 Alembic |
| `EAP_DB__SCHEMA_CHECK` | `warn` | 启动时校验"库的 alembic 版本 == 代码 head"：`off` / `warn` / `strict`。生产禁止 `off`；建议生产用 `strict`（不一致拒绝启动） |

> `EAP_DB__NAME` 就是业务库名（默认 `eap`），41 张 `cx_eap_` 表都在里面。

### 1.3 密钥（**换机器必须整组带上**）

| 键 | 作用 | 丢了会怎样 |
|---|---|---|
| `EAP_SECURITY__SECRET_KEY` | AES-256-GCM 主密钥，加密厂商 Key / MCP 凭据 / embedding Key | **库里的凭据全部解不开**（且无 kid、无轮换机制） |
| `EAP_AUTH__JWT_SECRET` | 签发登录令牌 | 所有人被强制重登 |
| `EAP_AUTH__MODE` | `hs256` | — |

**备份清单必含 `.env`**：只备数据库不备主密钥 = 备了一堆密文。

### 1.4 模型（聊天）

| 键 | 说明 |
|---|---|
| `EAP_CHAT__PROVIDER` | `auto` / `gateway` / `mock` |
| `EAP_CHAT__DEFAULT_MODEL` | 默认模型 ID |
| `EAP_CHAT__VENDORS` | JSON：厂商 → `{base_url, api_key}` |
| `EAP_CHAT__MODELS` | JSON 数组：模型元数据（上下文长度、单价等） |

> **注意**：`.env` 里的模型只解决"怎么调"，**下拉框读的是数据库目录**
> （`model_vendors` / `model_entries`）。新环境必须跑一次
> `python -m eap.chat.catalog_sync`，否则登录后一个模型都看不到。

### 1.5 下游系统

| 键 | 说明 |
|---|---|
| `EAP_URLS__IFS` | IFS 适配器地址（默认 `http://127.0.0.1:9004`） |
| `EAP_MCP__UPSTREAMS` | JSON：MCP 上游 → base_url（也可在 MCP 广场里配，DB 优先） |
| `EAP_MCP__REST_ALLOWED_ORIGINS` | JSON 数组，默认 `[]`。填写获准的 HTTP API 来源，仅包含协议、主机和可选端口，如 `["https://oms.example.com","http://wms.intra:8080"]`。MCP 网关在保存、探测和调用时检查。修改后重启 MCP 网关。 |
| `EAP_DIFY__API_BASE` / `API_KEY` | Dify 工作流调用凭据 |
| `EAP_DIFY__DEFAULT_WORKFLOW` | 默认工作流名（Key 与应用的匹配规则） |
| `EAP_DIFY__CATALOG_URL` | Dify 应用目录同步地址（指向本平台内部接口） |
| `EAP_DIFY__MODEL_VIA_GATEWAY` | Dify 调模型是否经本平台网关（**true 才能计量**） |
| `EAP_DINGTALK__*` | 钉钉扫码登录：AppKey/Secret/AgentId/回调地址/默认角色 |
| `EAP_DINGTALK__FORCE_IPV4` | 默认 `false`。通讯录同步客户端可设为 `true`，通过 IPv4 直连钉钉。出口地址仍由部署网络决定。修改后重启平台网关。 |
| `EAP_FEISHU__*` | 飞书网页登录和通讯录导入，默认关闭。配置企业自建应用、Tenant Key 与回调地址后，重启认证服务和平台网关。详见 [飞书接入](FEISHU.md)。 |
| `EAP_DIFY__CONSOLE_AUTH_MODE` | 默认 `legacy`，用于原始密码和 JSON token 的控制台。使用 Base64 密码及会话 Cookie 的控制台（如 Dify 1.19.0）设为 `cookie`，并保持控制台 URL 与 Cookie 的 HTTPS 要求一致。修改后重启使用 Dify 控制台的服务。 |

### 1.6 可观测

| 键 | 说明 |
|---|---|
| `EAP_OTEL__EXPORTER` | `console` / `otlp` / `none`。**staging/prod 必须显式设置** |
| `EAP_OTEL__CONSOLE` | 本地调试打印 span |
| `EAP_ALERT__INTERVAL_S` | 告警评估周期，默认 `30`（秒）。验收标准：制造上游 5xx 后 30 秒内收到告警 |
| `EAP_ALERT__ENABLED` | 默认 `true`。设 `0` 停用评估循环（测试/排障用） |
| `EAP_DINGTALK__ALERT_WEBHOOK` | 告警钉钉机器人 webhook（自定义机器人，加签模式）。空 = 不推送，事件仍落库 |
| `EAP_DINGTALK__ALERT_SECRET` | 机器人加签密钥（SEC 开头），**不入 git** |

详见 `docs/MONITORING.md`。

### 1.7 评测门禁

| 键 | 说明 |
|---|---|
| `EAP_EVAL__ENABLED` | 默认 `true`。设 `0` 关闭评测模块 |
| `EAP_EVAL__MODEL_ID` | 评测（含 LLM 判定）用的模型目录 id。空 = 注册表默认模型 |
| `EAP_EVAL__CASE_TIMEOUT_S` | 单用例执行超时，默认 `120`（秒） |
| `EAP_EVAL__GATE_ENABLED` | 默认 `true`。发布 Agent 版本前强制跑 L1 冒烟用例 |
| `EAP_EVAL__GATE_FAIL_POLICY` | `block`（默认，不达标拒绝发布）/ `warn`（放行但留档，冷启动期用） |

详见 `docs/EVALS.md`。

---

## 2. 运行时配置（数据库，5 秒热生效）

表：`cx_eap_runtime_config(key, value JSON, updated_by, updated_at)`，
代码侧 `ConfigStore` 带 5 秒 TTL 缓存，保存后立即失效缓存。

### 2.1 `key = 'resilience'`（模型调用保护）

| 字段 | 默认 | 范围 | 说明 |
|---|---|---|---|
| `concurrency_per_vendor` | 8 | 1–64 | 每厂商同时在飞的请求上限（舱壁） |
| `queue_timeout_s` | 30 | 1–300 | 排队超时，超过直接失败（不无限等） |
| `breaker_fail_threshold` | 5 | 2–50 | 连续失败多少次熔断 |
| `breaker_cooldown_s` | 30 | 5–600 | 熔断冷却，之后放一个请求试探 |
| `retry_max` | 2 | 0–5 | 只对幂等调用重试 |
| `retry_base_ms` | 400 | 100–5000 | 指数退避基础间隔 + 抖动 |
| `fallback_model` | `""` | 模型 ID | 主模型熔断时降级到谁 |

界面：`系统 → 运行时保护`

### 2.2 `key = 'embedding'`（向量模型）

| 字段 | 默认 | 说明 |
|---|---|---|
| `enabled` | false | 关闭时知识库只能用 `fulltext` 模式 |
| `base_url` | — | OpenAI 兼容端点（会请求 `{base_url}/embeddings`） |
| `model` | — | 如 `text-embedding-v4`（阿里百炼，1024 维） |
| `api_key_ct` | — | **加密存储**，接口只回末 4 位 |
| `dim` | 0 | 0=自动探测；**换模型必须同步改**（维度不同的向量不能混用） |
| `weight` | 0.6 | 混合检索权重：0=纯全文，1=纯向量 |
| `vendor_id` | `""` | 可选：复用模型目录里某厂商的 base_url + Key |

界面：`厂商配置 → 向量模型（embedding）` 或 `系统 → 运行时保护 → 向量检索`

### 2.3 `key = 'vector_store'`（外部向量库）

| 字段 | 默认 | 说明 |
|---|---|---|
| `enabled` | false | 只有知识库用 `vector` 模式时才需要 |
| `base_url` | — | Qdrant 兼容 REST（如 `http://127.0.0.1:6333`） |
| `collection` | `eap_kb` | 集合名（不存在会自动创建） |
| `dim` | 1024 | 必须与 embedding 模型维度一致 |
| `api_key_ct` | — | 可选，加密存储 |

界面：`系统 → 运行时保护 → 外部向量库`

---

## 3. 业务配置（表 + 界面）

| 配置 | 表 | 界面 | 生效 |
|---|---|---|---|
| 知识库检索模式 / 切片参数 | `cx_eap_kb_bases` | 知识库 | 需「重建切片」 |
| 文档可见角色 | `cx_eap_kb_docs.restricted_roles` | 知识库 → 🔒 | 立即 |
| 模型厂商与 Key | `cx_eap_model_vendors` | 厂商配置 | 下一次调用 |
| 模型订阅（谁能用哪个模型） | `cx_eap_model_subscriptions` | 对话页 → 模型订阅 | 立即 |
| 配额（厂商级 / 个人级） | `cx_eap_quota_rules` | 用量 → 配额 | 立即（超限 429） |
| **模型单价**（元/百万 token） | `cx_eap_model_prices` | 用量 → 成本卡片（铅笔图标） | 只影响之后写入的账单 |
| 角色与权限 | `cx_eap_roles` / `role_permissions` | 系统 → 角色 | 立即（需重新取令牌） |
| 菜单可见性 | `role_permissions` 的 `menu:*` | 系统 → 角色 | 刷新页面 |
| Agent 定义 / 技能 | `cx_eap_agents` / `cx_eap_skills` | Agent / 技能 | 立即 |

---

## 4. 生效时机总表（最容易出错的地方）

| 改了什么 | 多久生效 | 还要做什么 |
|---|---|---|
| `.env` 任意项 | **重启后** | `scripts/service.py stop && start` |
| 运行时配置（resilience / embedding / vector_store） | **≤5 秒** | 无 |
| 知识库 `chunk_size` / `retrieval_mode` | 只影响新文档 | **必须重建切片** |
| 知识库 `visibility` / 文档 `restricted_roles` | 立即 | 无 |
| 角色权限 | 立即（下一次请求校验） | 前端菜单刷新页面 |
| 模型厂商 Key | 下一次调用 | 无 |
| 主密钥 `SECRET_KEY` | 重启后 | **已有密文全部失效**，必须重新录入所有 Key |

---

## 5. 排查「配了不生效」

按这个顺序走，90% 的问题在前三步：

```
1. 是不是改了 .env 但没重启？
   → service.py status 看启动时间是否早于文件修改时间

2. 是不是运行时配置还没过 5 秒缓存窗口？
   → 等 6 秒重试；或界面点「重新读取」

3. 是不是"只影响新数据"的配置？
   → 知识库：改完要「重建切片」

4. 是不是权限挡了？
   → 用管理员账号复现一次

5. 是不是改了但界面看的是另一处？
   → 向量模型有两处入口（厂商配置 / 运行时保护），它们是同一份数据
```

**验证工具**

```bash
python scripts/check_embedding.py        # embedding 端点通不通、多少维
curl -H "Authorization: Bearer $TOK" http://127.0.0.1:9000/v1/admin/runtime-config
curl -H "Authorization: Bearer $TOK" http://127.0.0.1:9000/v1/admin/runtime-config/embedding
```

---

## 6. 凭据管理规范

```
① 明文只允许出现在两处：.env 文件、界面输入框（提交后立刻加密）
② 任何接口/日志/文档只回末 4 位（****7d82）
③ 令牌类凭据（IFS key / Dify key）只允许写临时文件 data/*.key，用完即删
④ 凭据一旦贴进对话或提交进 Git，视为泄露 → 必须轮换
⑤ 轮换方式：界面覆盖新值（5 秒生效），不需要改代码或重启
```

---

## 7. 配置项新增流程（给后续开发者）

```
1. 判断属于哪一类（启动 / 运行时 / 业务）
2. 启动类 → 加进 Settings 子模型，并在 .env.example 写注释
   运行时类 → 复用 ConfigStore 模式（DB + TTL 缓存），不要新增配置文件
   业务类 → 加表字段 + 迁移 + 界面
3. **同步更新本文档第 1/2/3 章**
4. 在 CHANGELOG 的「新增」里写一句配置项说明
5. 单测覆盖默认值 + 边界（尤其范围校验）
```

**判定"配置项做完了"的标准**：一个没用过这套系统的人，只看本文档就能把它配起来。
