# Enterprise AI Platform

> **许可**：本项目采用 [PolyForm Noncommercial License 1.0.0](LICENSE)，**仅允许非商业目的**（个人学习/研究/实验、非营利组织、测试评估）使用、修改与分发；**禁止任何商业使用**（营利性组织使用、商业产品/服务、业务运营或商业工作流、付费分发）。如需商业使用须另行取得书面授权。本项目属源码可用（source-available），不是 OSI 开源软件。

## 定位

**企业 AI 平台**——把模型、知识、工具、智能体统一到一处治理：员工开箱即用，系统按契约接入。

为什么不叫另外两个名字：

| 名字 | 为什么不选 |
|---|---|
| 企业 Agent 平台 | 只描述了"智能体"这一种用法，埋没了模型接入、知识库、工具网关、计量计费这些底座 |
| 企业 AI 中台 | "中台"的核心 KPI 是**被其他系统复用**；当前还没有应用（app）维度的归因，答不上"接了几个系统" |

"中台"是目标态，不是当前自称。可验证的改口标准见 [docs/TECH-DEBT.md](docs/TECH-DEBT.md) 的 TD-070。

---

企业 AI 平台。目标：让模型**通过治理后的工具**访问业务系统，且每次调用都可审计、可计量、可回溯。

当前 `v0.19.x`：已完成鉴权/RBAC、模型目录与订阅、MCP 网关（发布/编辑/删除/凭据加密）、
用量计量与虚拟 Key、多 Agent 协同（计划→分工→复核→汇总）、IFS 真实数据接入、CI 门禁。

> 上层关系：平台坐在 `llm-gateway`（模型统一入口，别名 `fast/default/strong`）之上、业务系统（IFS/SRM/OMS/WMS/NS）之下。
> 目标架构与设计图还原见 `docs/ARCHITECTURE.md`。
>
> **接手先读 → [文档索引（docs/README.md）](docs/README.md)**：架构、配置、部署、模块说明与 ADR 的入口。

## 目标架构

![企业 AI 平台目标架构（中小企业版）](docs/architecture-sme.png)

入口与统一身份 → Agent/工具调用网关 → 核心服务层（Agent 编排 / 模型服务 / 共享 RAG / MCP 工具网关）→ 企业级可观测中心 → 业务领域系统。
可缩放矢量版：[docs/architecture-sme.html](docs/architecture-sme.html)（放大不糊，嵌入文档/PPT 优先用它）。

## 快速开始

```bash
uv sync                      # 装依赖（只认 uv.lock）
python scripts/bootstrap.py  # 一键初始化：.env + 建库 + 迁移 + 演示账号 + 自检
python scripts/dev.py        # 启动全部服务（9000/9001/9002/9004）
```

浏览器打开 **http://127.0.0.1:9000/** ，用 `admin / Admin@12345` 登录。

详细步骤、演示账号、常见问题 → **[`docs/QUICKSTART.md`](docs/QUICKSTART.md)**

质量门禁（本地与 CI 同一份）：`bash scripts/ci.sh`；快速版 `bash scripts/ci.sh --fast`。

## 已实现（有测试与端到端证据）

| 能力 | 说明 | 位置 |
|---|---|---|
| 自建鉴权 | 登录/刷新/登出/我的信息；refresh 轮换、撤销即时生效 | `src/eap/auth_service/` |
| 用户体系 | 单表 + `user_type`：`dingtalk_employee` / `external` | `db/models.py::User` |
| RBAC | 用户-角色-权限-角色权限四表；权限码 `域:对象:动作`，支持 `*`/`tool:*` | `security/rbac.py` |
| 口令安全 | scrypt（stdlib，自带盐与参数） | `security/passwords.py` |
| 令牌 | HS256 签发；预留 JWKS 对接统一身份，claims 契约不变 | `security/tokens.py` |
| MCP Server | 身份与 `data_scope` 只认令牌，请求头不可伪造；工具级授权 + 审计 | `servers/ifs/`、`servers/dify/` |
| Dify 接入 | 原生 MCP / App API 两条路由；未声明"模型走网关"即 fail-closed | `servers/dify/client.py` |
| 生产地基 | 配置/错误/日志/契约/数据库/限流/观测/统一应用工厂 | `settings.py`、`errors.py`、`logging.py`、`contracts/`、`db/`、`ratelimit/`、`observability/`、`app_factory.py` |

## 前端（同仓 `web/`）

React 18 + TypeScript + Vite + Tailwind + shadcn 令牌；AntD 仅在需要表格/树/上传时引入（本期未用）。

```bash
cd web
pnpm install
pnpm build          # 产物 web/dist，网关会自动同源托管
# 开发热更新：
pnpm dev            # http://127.0.0.1:5173，/v1/* 代理到 9000
```

浏览器只访问 **一个源**（网关 9000）：`/` 出页面、`/v1/*` 出接口、`/v1/auth/*` 反代认证服务。
**不配 CORS，也不跨域传 token。**

## 工具调用（模型自动调）

模型不再只会聊天：它会自己决定调用哪个工具、填什么参数。

```
用户提问 ──▶ 平台网关 ──▶ 模型
                            │ 返回 tool_calls
                            ▼
                       MCP 网关 :9002 ──▶ 适配器 ──▶ IFS/SRM/OMS
                            │  权限 / 参数校验 / 限流 / 审计
                            ▼
                       结果回填模型 ──▶ 最终回答
```

必须经过的闸门（都在 MCP 网关，不交给模型）：

| 闸门 | 行为 |
|---|---|
| 工具授权 | 无权调用的工具**不出现在模型的可选列表里**，强行调用 403 |
| 参数校验 | JSON Schema，多一个字段都拒（422），且**不发往上游** |
| 风险判定 | 未声明只读的工具一律按写处理；写操作在审批流接入前返回 409 |
| 限流 | 单用户单工具每分钟 N 次 |
| 审计 | 成功/拒绝/拦截全部落 `audit_logs`，独立事务提交 |

配置：

```ini
EAP_CHAT__TOOLS_ENABLED=true
EAP_CHAT__TOOL_GATEWAY_URL=http://127.0.0.1:9002
EAP_CHAT__MAX_TOOL_ROUNDS=3
```

## 模型设置（界面可管，存数据库）

管理员登录后在顶栏点 **模型设置**，即可增删厂商、填 API Key、维护模型目录——**不用改 .env、不用重启**。

| 能力 | 说明 |
|---|---|
| 厂商管理 | 标识 / Base URL / API Key / 超时 / 启停 |
| Key 安全 | AES-256-GCM 加密存库，接口只回 `sk-...a1b2`，**任何响应都不含明文** |
| 模型目录 | 每个厂商挂多个模型；别名全局唯一；可标 `reasoning` |
| 连通性测试 | 「测试」按钮真发一次 1 token 请求，只回成功/失败与状态码 |
| 立即生效 | 保存后模型下拉即时更新（目录缓存失效，无需重启） |
| 优先级 | 数据库有启用的厂商+模型 → 用数据库；否则回退 .env 静态配置 |

需要权限 `admin:model:read` / `admin:model:write`（`platform_admin` 角色已包含）。

> ⚠️ 必须先配置 `EAP_SECURITY__SECRET_KEY`（32 位以上随机串）才能保存 Key；
> 未配置时写接口明确拒绝，**不会明文落库**。

## 多模型厂商

支持同时接多家厂商，**你在界面上选模型，不用改代码**。

```ini
EAP_CHAT__PROVIDER=openai

EAP_CHAT__VENDORS={"deepseek":{"base_url":"https://api.deepseek.com/v1","api_key":"sk-..."},
                   "qwen":{"base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1","api_key":"sk-..."},
                   "zhipu":{"base_url":"https://open.bigmodel.cn/api/paas/v4","api_key":"..."}}

EAP_CHAT__MODELS=[{"id":"deepseek-chat","vendor":"deepseek","model":"deepseek-chat",
                   "label":"DeepSeek V3","aliases":["fast","default"]},
                  {"id":"deepseek-reasoner","vendor":"deepseek","model":"deepseek-reasoner",
                   "label":"DeepSeek R1","reasoning":true},
                  {"id":"qwen-max","vendor":"qwen","model":"qwen-max","label":"通义千问 Max"}]

EAP_CHAT__DEFAULT_MODEL=deepseek-chat
```

| 概念 | 说明 |
|---|---|
| `vendors` | 厂商 = 一个 OpenAI 兼容端点 + 一把 key（可加 `extra_headers`，如 OpenRouter 的 Referer） |
| `models[].id` | 前端传给后端的标识，全局唯一，建议直接用厂商模型名 |
| `models[].model` | 发给厂商的真实模型名（个别厂商要求带版本后缀时与 id 不同） |
| `models[].aliases` | 兼容别名 `fast/default/strong`，别名必须全局唯一 |
| `models[].reasoning` | 该模型输出思考内容，前端给它加「思考」标记 |
| `DEFAULT_MODEL` | 新会话默认选中项 |

**选路规则**（`EAP_CHAT__PROVIDER`）：

| 取值 | 行为 |
|---|---|
| `auto`（默认） | 选中模型的厂商**有 Key → 真调**；没 Key → 本地回放。生产环境没 Key 会直接报错，绝不静默回放 |
| `openai` | 强制真调，缺 Key 明确报错（生产推荐，问题早暴露） |
| `replay` | 强制回放，仅本地契约联调 |

在「模型设置」里填好 Key 之后**不用再改任何开关**，下一次对话就是真的。

> 没有真 Key 也想验证真调用链路？仓库里有本地假厂商：
> `PYTHONPATH=src .venv/Scripts/python.exe -m uvicorn scripts.mock_openai:app --port 9100`
> 然后在模型设置里加厂商 `http://127.0.0.1:9100/v1`、Key 随便填。

`GET /v1/models` 返回完整目录（含 vendor / label / default / reasoning），前端下拉直接按 `optgroup` 分组渲染。

**启动即校验**：`vendor` 拼错、`id` 重复、`alias` 冲突、`openai` 模式缺 key，服务直接起不来，不会等用户选中那个模型才 500。

## 快速开始

```bash
cd D:/project_manage/enterprise-agent-platform
uv sync
cp .env.example .env            # 至少改 EAP_AUTH__JWT_SECRET 与 EAP_DB__PASSWORD
make init-db                    # 建库(MySQL) + seed 权限/角色/用户
make doctor                     # 检查模型与库是否漂移
make verify                     # 真实 HTTP 端到端验证
```

### 数据库

主库为 **MySQL 8.0**（`127.0.0.1:3306/eap`，InnoDB / utf8mb4）。

口令含 `@`、`:`、`/` 这类字符时，**不要拼进 `EAP_DB__URL`**，用结构化字段：

```ini
EAP_DB__DIALECT=mysql
EAP_DB__HOST=127.0.0.1
EAP_DB__PORT=3306
EAP_DB__USER=root
EAP_DB__PASSWORD=含特殊字符也没问题
EAP_DB__NAME=eap
```

```bash
make init-db     # 幂等建库 + seed
make doctor      # schema 漂移自检（模型与库比对）
make reset-db    # 删表重建 + seed（仅非生产，会丢数据）
```

### 结构文档

| 命令 | 作用 |
|---|---|
| `make schema-sql` | 从模型生成 `docs/sql/schema.sql`（含表/字段中文注释、索引、约束） |
| `make check-sql` | 校验 SQL 文档是否与模型一致（CI 关卡） |
| `make verify-sql` | 在临时库真执行一遍并逐字段对账 |

`schema.sql` **不要手改**：唯一事实来源是 `src/eap/db/models.py`。
执行方式与改表检查清单见 `docs/sql/README.md`。

### 结构变更（Alembic）

已接入 Alembic，**生产只允许走迁移**（`db.auto_create` 在生产被强制关闭）。

```bash
make migrate-new m="add supplier_code to runs"   # 生成迁移，先审阅再提交
make migrate                                     # 应用
make migrate-check                               # 校验迁移与模型无差异（CI 关卡）
make migrate-down                                # 回滚一步
make migrate-history                             # 查看版本链
```

开发期若模型改动太大、数据可丢，可用 `make reset-db`（删表重建 + seed）快速对齐。

**存量库首次接入**（表已存在、数据不能丢）用 `stamp` 收养，不重建：

```bash
make migrate          # 若表还没建
# 或：表已存在时
.venv/Scripts/python.exe -m alembic stamp head
PYTHONPATH=src .venv/Scripts/python.exe -m alembic current   # 必须回显 <rev> (head)
```

> 注意：`stamp` 后**一定**用 `alembic current` 复核。
> 踩过：`alembic_version` 表建了但没写入行，`current` 空输出，
> 之后 `alembic check` 报 `Target database is not up to date`。

> 踩过的坑：自动生成的 `downgrade()` 会逐条 `drop_index`，在 MySQL 上报
> `1553 Cannot drop index needed in a foreign key constraint`。
> baseline 的 downgrade 已改为"按子表→父表顺序 drop_table"。

预期输出（节选）：

```
① 登录（钉钉员工 planner）  HTTP 200  user_type=dingtalk_employee  data_scope=warehouse=NB
② 带 token 查单            ok=True   status=已审批   scope=warehouse=NB
③ 数据范围拦截             ok=False  error=超出数据范围（warehouse=NB）
⑤ 无 token 调用            HTTP 401  code=UNAUTHENTICATED
端到端通过 ✓
```

起服务（三个进程）：

```bash
make run-auth      # :9001  鉴权
make run-ifs       # :9004  IFS MCP Server
make run-gateway   # :9000  平台网关（+ 同源托管前端）
```

打开 http://127.0.0.1:9000/ ，用 `planner / Planner@123` 登录。

> 当前 `EAP_CHAT__PROVIDER=replay`：接口与前端都是真的，**模型输出是契约回放**，
> 界面上会明确标注"契约回放（未接真实模型）"。接真模型只需起 llm-gateway 并改这个变量。

| 入口 | 地址 |
|---|---|
| 鉴权 Swagger | http://127.0.0.1:9001/docs |
| IFS MCP | http://127.0.0.1:9004/mcp |
| 指标 | http://127.0.0.1:9001/metrics |

## 默认账号（seed 生成，生产前必须重置）

| 账号 | 口令 | 类型 | 角色 | 数据范围 |
|---|---|---|---|---|
| `admin` | `Admin@12345` | 钉钉员工 | 平台管理员（superuser） | 全部 |
| `planner` | `Planner@123` | 钉钉员工 | 采购计划员 | `warehouse=NB` |
| `supplier_demo` | `Supplier@123` | 外部用户 | 只读用户 | `warehouse=NB` |

## 关键设计取舍

1. **权限不进 JWT**：令牌只带身份与角色编码，权限每次从库读 → 撤销即时生效。代价是查库开销，后续加 Redis 缓存。
2. **身份只从令牌取**：MCP Server 不再信任 `x-eap-user-id` 这类请求头，`data_scope` 同样来自令牌。
3. **dev 旁路显式化**：只有 `auth.mode=disabled` 才跳过鉴权，且生产 validator 禁止该模式。
4. **夹具不可能上线**：`FixtureIFSClient` / `UnconfiguredDifyClient` 在 staging/prod 构造即抛错。
5. **生产 fail-fast**：缺 Redis / OTel / 鉴权密钥 / IFS 地址，或开了 `auto_create`、`approval_mode=auto`、`llm_mode=stub`，启动直接失败。
6. **配置只读 `app.state.settings`**：多服务单仓下读全局 `get_settings()` 会被默认值覆盖（踩过：hs256 被当 disabled）。

## 目录

```
src/eap/
├── settings.py  errors.py  logging.py  app_factory.py
├── contracts/        跨服务契约（pydantic + 版本号）
├── security/         tokens / passwords / rbac / deps
├── db/               base / models（用户·RBAC·run·proposal·audit） / seed
├── ratelimit/        Redis 分布式 + 内存（仅 local/test）
├── observability/    tracing / metrics / audit / middleware
├── auth_service/     自建鉴权
└── servers/          ifs（只读）/ dify（原生 MCP 或 App API）
docs/                 ARCHITECTURE.md / HLD.md / architecture.mmd / ADR-0001·0002 / QUICKSTART.md
scripts/verify_flow.py
```

## 下一步

见 `docs/TECH-DEBT.md` 的技术债清单与 `docs/ARCHITECTURE.md` 的目标态演进路径。
