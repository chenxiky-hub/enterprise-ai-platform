# Docker 部署（换一台机器，30 分钟能用）

> 目标：在任何一台装了 Docker 的 Linux/Windows 上，用 3 条命令把平台跑起来。
> 前提：**不需要** node、不需要 Python、不需要手工建库。

---

## 1. 快速开始

```bash
git clone <repo> eap && cd eap

# ① 生成配置（只需要填 2 个值）
cp .env.docker.example .env
python -c "import secrets;print('EAP_SECURITY__SECRET_KEY='+secrets.token_urlsafe(48))"   # 粘进 .env
# 再填 EAP_CHAT__API_KEY=你的模型 Key

# ② 起（首次构建镜像约 3–5 分钟）
docker compose up -d

# ③ 验
curl -s http://localhost:9000/healthz          # {"status":"ok"}
docker compose ps                              # 8 个容器全部 running/healthy
```

打开 `http://<服务器IP>:9000/`，用演示账号登录：

```
admin        / Admin@12345     平台管理员
planner      / Planner@123      采购计划员
supplier_demo/ Supplier@123     外部供应商（只读）
```

> 演示账号是**故意**保留的：新装的人第一眼就能看懂这东西能干什么。
> 企业正式启用前删掉即可（见第 5 节）。

---

## 2. 起了哪 8 个容器

| 容器 | 作用 | 对外 |
|---|---|---|
| `mysql` | 业务库（29 张表，自动建） | 否 |
| `redis` | 限流 / 幂等锁（多副本必需） | 否 |
| `migrate` | 一次性：Alembic 迁移 + 种子数据 | 否（跑完即退出） |
| `auth` | 认证服务 :9001 | 否 |
| `mcp` | MCP 网关 :9002 | 否 |
| `ifs` | IFS 适配器 :9004 | 否 |
| `dify` | Dify 适配器 :9005 | 否 |
| `platform` | 平台网关 :9000（含前端静态资源） | **是** |

只有 9000 对外。其余服务在 `eap` 网络内用容器名互通
（`EAP_URLS__AUTH=http://auth:9001` 等，compose 里已配好）。

---

## 3. 配置项

`.env`（compose 会自动读取）：

| 键 | 必填 | 说明 |
|---|---|---|
| `EAP_SECURITY__SECRET_KEY` | ✅ | 加密厂商 API Key / MCP 凭据的主密钥。**换机器必须带走**，否则旧密钥解不开 |
| `EAP_CHAT__API_KEY` | ✅ | 模型厂商 Key（示例为 DeepSeek） |
| `EAP_CHAT__BASE_URL` | ✅ | OpenAI 兼容端点（内网网关填内网地址） |
| `EAP_CHAT__MODEL_MAP` | ✅ | 模型目录，如 `{"default":"deepseek-chat","strong":"deepseek-reasoner"}`；**不填则前端没有可选模型** |
| `MYSQL_ROOT_PASSWORD` | 建议改 | 默认 `eap_root_pw_change_me` |
| `EAP_HTTP_PORT` | 可选 | 对外端口，默认 9000 |
| `EAP_DIFY__*` | 可选 | Dify 接入；不填则适配器自动降级，不影响其它功能 |

---

## 4. 从 staging 切到 prod

compose 默认 `EAP_ENVIRONMENT=staging`，这是**故意的**：
`prod` 会强制校验 8 项，填不全直接起不来，第一次落地会被卡住。

确认下面都齐了，再把 `.env` 改成 `EAP_ENVIRONMENT=prod`：

```
[ ] EAP_AUTH__MODE=hs256 + EAP_AUTH__JWT_SECRET（或 jwks + JWKS_URL）
[ ] EAP_REDIS__URL（compose 已提供）
[ ] EAP_SECURITY__SECRET_KEY
[ ] EAP_CHAT__PROVIDER=openai + BASE_URL + API_KEY（禁止 replay/stub）
[ ] EAP_SYSTEMS__IFS_BASE_URL（禁止夹具数据上线）
[ ] EAP_OTEL__OTLP_ENDPOINT（或 console 出口）
[ ] EAP_DB__AUTO_CREATE=false（compose 已设）
[ ] EAP_DEBUG=false
[ ] approval_mode != auto（写操作必须人工审批）
```

然后：

```bash
docker compose up -d        # 配置校验失败会立刻退出并打印缺哪一项
```

---

## 5. 删除演示账号（企业正式启用前）

```bash
# 预演：会删谁、会连带删多少数据（不执行）
docker compose exec platform python scripts/clean_demo.py

# 执行（保留 admin、保留审计日志、保留用量历史）
docker compose exec platform python scripts/clean_demo.py --yes

# 连用量与内容一起清干净（不建议：成本报表会缺历史）
docker compose exec platform python scripts/clean_demo.py --yes --purge-usage
```

删完记得改 `admin` 的口令（演示口令是全世界的公开秘密）。

---

## 6. 备份与恢复（**上线前必须做**）

```bash
# 备份（建议进 crontab，每天 3 点）
docker compose exec -T mysql mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction eap \
  | gzip > backup/eap-$(date +%F).sql.gz

# 别忘了这两样，否则恢复出来是"解不开密钥的空壳"
#   1) .env 里的 EAP_SECURITY__SECRET_KEY
#   2) volume: eap_mysql-data
```

恢复：

```bash
gunzip -c backup/eap-2026-10-26.sql.gz | docker compose exec -T mysql mysql -uroot -p"$MYSQL_ROOT_PASSWORD" eap
```

---

## 7. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `platform` 起不来，日志报 `请先在 .env 里设置 EAP_SECURITY__SECRET_KEY` | 没填主密钥 | 生成一个填进 `.env` |
| `migrate` 退出码非 0 | 迁移失败 / 库还没好 | `docker compose logs migrate` |
| 页面能开但登录 500 | `auth` 没起来 | `docker compose ps` / `logs auth` |
| 模型对话报 401 | `EAP_CHAT__API_KEY` 错 | 检查 `.env`，`docker compose up -d` 重建 |
| 想改代码后生效 | 镜像是构建时打包的 | `docker compose up -d --build` |
| 端口冲突 | 9000 被占 | `.env` 里改 `EAP_HTTP_PORT=9100` |

---

## 8. 与 Windows 原生部署的关系

| 方式 | 适合 | 守护 |
|---|---|---|
| **Docker compose**（本文） | 任何 Linux/Windows 服务器，交付给别人 | `restart: unless-stopped` |
| Windows 任务计划（`docs/OPS.md`） | 我们这台开发机，需要热改代码 | 任务计划 + 崩溃重试 |

两者不冲突，但**不要同时跑**（会抢 9000 端口）。
