# 5 分钟跑起来

新克隆仓库后，**三条命令**就能在本机跑起完整平台。

## 前置

| 依赖 | 版本 | 说明 |
|---|---|---|
| Python | ≥ 3.11 | |
| uv | 最新 | `pip install uv` 或 https://astral.sh/uv |
| MySQL | 8.0 | 本地或 Docker 均可 |
| Node + pnpm | 20+ / 9+ | **只改前端才需要**，不改前端可跳过 |

MySQL 快速起一个（Docker）：

```bash
docker run -d --name eap-mysql -p 3306:3306 \
  -e MYSQL_ROOT_PASSWORD=你的口令 \
  mysql:8.0 --character-set-server=utf8mb4 --collation-server=utf8mb4_0900_ai_ci
```

## 1. 装依赖

```bash
uv sync
```

依赖只认 `uv.lock`，不要另外维护 `requirements.txt`。

## 2. 初始化（一条命令）

```bash
python scripts/bootstrap.py
```

它会依次做（**幂等**，重复跑安全）：

```
[1/5] .env 缺失则从 .env.example 生成，并随机生成 JWT / AES 主密钥
[2/5] 环境校验（staging/prod 会拒绝，防止误伤真实数据）
[3/5] 建库（若不存在）→ alembic upgrade head（与生产同一条迁移路径）
[4/5] 写入角色/权限/演示账号/技能/Agent 角色
[5/5] 自检：表数、演示数据、登录
```

只想看会做什么：`python scripts/bootstrap.py --dry-run`

## 3. 启动

```bash
python scripts/dev.py          # 只监听 127.0.0.1
python scripts/dev.py --lan    # 9000 监听 0.0.0.0，同事可访问
```

```
✓ 认证        http://127.0.0.1:9001
✓ MCP 网关    http://127.0.0.1:9002
✓ IFS 适配器  http://127.0.0.1:9004
✓ 平台网关    http://127.0.0.1:9000   ← 浏览器只认这个
```

Ctrl+C 一起停。任何一个服务挂掉，启动器会整体退出（避免"看着在跑其实半死"）。

## 4. 登录

浏览器打开 **http://127.0.0.1:9000/**

| 账号 | 口令 | 角色 | 用途 |
|---|---|---|---|
| `admin` | `Admin@12345` | platform_admin | 超管，全部权限 |
| `planner` | `Planner@123` | purchase_planner | 员工，已订阅默认模型 |
| `supplier_demo` | `Supplier@123` | viewer | 外部用户，数据范围 `warehouse=NB` |
| `nobody_demo` | `Nobody@123` | 无 | 验证拒绝路径 |

> ⚠️ 这些是**演示口令**，接了真实数据或对外开放前必须改掉。

## 5. 配模型（不配也能跑，但只能用回放）

登录后 → 右上「模型设置」→ 填厂商 Base URL + API Key → 加一条模型 → 设为默认。

| 厂商 | Base URL |
|---|---|
| DeepSeek 官方 | `https://api.deepseek.com/v1` |
| 企业模型网关 | `https://llm.example.com/v1` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 智谱 | `https://open.bigmodel.cn/api/paas/v4` |

**Base URL 填到 `/v1` 为止**，平台会自己拼 `/chat/completions`。
API Key 只填 key 本身，**不要带 `Bearer ` 前缀**（带了也会被自动剥掉，但别养成习惯）。

## 用命令行 AI 客户端接入（虚拟 Key）

平台同时提供两种协议，**base_url 约定不同，这是最常见的坑**：

| 客户端类型 | 例子 | base_url | 客户端自己拼 |
|---|---|---|---|
| OpenAI 兼容 | Cursor / Cline / Continue | `http://<主机>:9000/v1` | `/chat/completions` |
| Anthropic 兼容 | **Claude Code** | `http://<主机>:9000` | `/v1/messages` |

> ⚠️ Anthropic 客户端**不要**在 base_url 里写 `/v1`，否则会拼成 `/v1/v1/messages`。
> 平台对这种情况会返回 `400 BASE_URL_HAS_V1` 并说明怎么改（不会只给一个 405）。

### Claude Code（PyCharm 插件 / CLI）

在 `~/.claude/settings.json`（或项目级 `.claude/settings.local.json`）里：

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://172.21.17.180:9000",
    "ANTHROPIC_AUTH_TOKEN": "sk-eap-REPLACE_WITH_YOUR_KEY",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-chat",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-v4-flash",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "GLM-5.3",
    "API_TIMEOUT_MS": "600000",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }
}
```

- 三个型号可以映射不同模型：haiku 跑轻任务，opus 跑主循环（按任务分级省钱）
- key 的 `allowed_models` 必须覆盖上面用到的模型，否则 403
- `API_TIMEOUT_MS` 建议 600000（10 分钟）；设太大会在卡住时长时间无响应无报错

自测一条：

```bash
curl -s http://172.21.17.180:9000/v1/messages \
  -H "Authorization: Bearer $ANTHROPIC_AUTH_TOKEN" \
  -H 'anthropic-version: 2023-06-01' -H 'Content-Type: application/json' \
  -d '{"model":"deepseek-v4-flash","max_tokens":20,
       "messages":[{"role":"user","content":"说一句话证明通了"}]}'
```

返回 `{"type":"message","content":[{"type":"text",...}]}` 即通。

## 常见问题

**表数是 20 还是 21？**
文档 `docs/sql/schema.sql` 只列 **业务表 20 张**；实库还有一张框架表 `alembic_version`，
所以 `information_schema` 里是 **21 张**。核对：`python scripts/check_schema.py`

**没装 make 怎么办？**
`Makefile` 里的目标只是别名，直接用 `python scripts/*.py` 即可。
`make bootstrap` = `python scripts/bootstrap.py`，`make dev` = `python scripts/dev.py`。

**端口被占用？**
`python scripts/dev.py` 启动前会检查，并列出占用端口。Windows 停进程：
`taskkill /F /PID <pid>`（注意是单斜杠）。

**数据库口令不对？**
改 `.env` 里的 `EAP_DB__PASSWORD`。初始化脚本不猜口令，连不上会直接报错。

**想重置本地数据？**
```bash
python scripts/reset_db.py      # 删表重建 + seed（仅非生产）
```
`bootstrap.py` 不会删数据，只补缺的。

**主密钥丢了会怎样？**
`.env` 里的 `EAP_SECURITY__SECRET_KEY` 用来加密厂商 API Key 和 MCP 凭据。
**丢了或换了，库里已存的密文就解不开**，只能重新录入。换机器请连同 `.env` 一起带走。

## 接下来

- 开发规范与质量门禁：`bash scripts/ci.sh`（或 `make ci`）
- 业务系统接 MCP：[`docs/MCP-ONBOARDING.md`](./MCP-ONBOARDING.md)
- 架构说明：[ARCHITECTURE.md](ARCHITECTURE.md)
