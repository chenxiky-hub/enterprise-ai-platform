# 接入 Dify

平台侧**已经写好** Dify 适配器（`src/eap/servers/dify/`），把 Dify 工作流包装成 MCP 工具
`dify.workflow_run`。剩下的是把 Dify 跑起来并接上线。

## 一、先决策：Dify 部署在哪

| 方案 | 适用 | 代价 | 建议 |
|---|---|---|---|
| **A. 公司 Linux 服务器 + Docker Compose** | 长期使用、多人访问 | 需要一台 Linux（4C8G） | **首选**，Dify 官方只保证 Docker 部署 |
| **B. 本机 Windows + Docker Desktop** | 单人试用 | 需要 WSL2（见下方"当前阻塞"） | 试用可以，别当生产 |
| **C. 本机 Windows 原生部署（无 Docker）** | 完全没 Docker | 需 Postgres + Redis + 向量库 + 手动装 Dify 0.15.x | 风险最高，且用的是老版本 |

> Dify 1.x 引入 **plugin daemon**（模型/工具的独立进程），官方只有 Docker 镜像。
> 原生部署只能用 0.15.x 这一代（模型在界面直接配，不需要 plugin daemon）。

## 二、当前阻塞（本机 Windows）

```
Docker Desktop → 引擎起不来：WSL update required
现有 wsl.exe 是旧版存根（不支持 --version / --install）
WSL 功能已启用、WSL2 内核已装，缺的是 WSL 应用本体（wsl.3.0.3.0.x64.msi，350MB）
本机到 GitHub 实测 1.7 ~ 13 KB/s → 下载预计数小时，winget 在非交互 shell 无法运行
```

**解除办法（任选）**：
1. 浏览器下载 <https://github.com/microsoft/WSL/releases/download/3.0.3/wsl.3.0.3.0.x64.msi>
   双击安装 → 重启 Docker Desktop → 回来告诉我，我继续（后续全自动）
2. 或在 Docker Desktop 界面里点它自己提示的 "Install WSL" 更新
3. 或给我一台 Linux 服务器

## 三、方案 A：Linux 服务器部署（推荐）

```bash
# 1) 代码
git clone https://github.com/langgenius/dify.git /opt/dify
cd /opt/dify/docker
cp .env.example .env

# 2) 端口（避免和已有服务冲突；本平台占 9000-9005）
sed -i 's/^EXPOSE_NGINX_PORT=.*/EXPOSE_NGINX_PORT=8080/' .env

# 3) 起
docker compose up -d
docker compose ps          # 等全部 healthy，首次拉镜像约 10GB
```

初始化管理员：浏览器打开 `http://<服务器>:8080`。

## 四、本机 Docker（方案 B，WSL 修好后）

```bash
git clone https://github.com/langgenius/dify.git D:/tools/dify
cd D:/tools/dify/docker
cp .env.example .env
# Windows 上 80 端口常被占，改到 8080
sed -i 's/^EXPOSE_NGINX_PORT=.*/EXPOSE_NGINX_PORT=8080/' .env
docker compose up -d
```

⚠️ `sandbox` 容器在 Windows 上可能因 seccomp 起不来。它只用于"代码执行节点"，
不写代码节点的工作流不受影响；必要时在 `docker-compose.yaml` 里注释掉 sandbox 服务。

## 五、关键一步：让 Dify 的模型走我们的网关

**不做这一步，适配器会拒绝启动**（`EAP_DIFY__MODEL_VIA_GATEWAY` 是硬约束），
因为 Dify 直连厂商时，那部分用量平台看不见、配额管不住、审计留不下——等于开了后门。

Dify 界面：

```
设置 → 模型供应商 → OpenAI-API-compatible → 添加模型
  Base URL : http://<平台地址>:9000/v1      ← 我们的 OpenAI 兼容入口
  API Key  : sk-eap-xxxx                    ← 平台签发的虚拟 Key
  模型名称  : deepseek-v4-flash
  上下文长度: 64000
```

然后在平台「用量」页确认能看到来源 `external_api / openai_compat / 模型调用` 的记录。

## 六、接入平台（Dify 起来之后）

**1) 在 Dify 里建工作流并发布**

```
工作室 → 创建应用 → 工作流 → 编排（开始 → LLM → 结束）→ 发布
→ 左侧「访问 API」→ 复制 App Key（app- 开头）
```

**2) 平台 `.env`**

```bash
EAP_DIFY__API_BASE=http://127.0.0.1:8080/v1
EAP_DIFY__API_KEY=<粘贴 App Key，别提交 git>
EAP_DIFY__DEFAULT_WORKFLOW=采购摘要
EAP_DIFY__MODEL_VIA_GATEWAY=true
EAP_DIFY__TIMEOUT_S=100
```

**3) 起适配器**

`scripts/dev.py` 已支持：配了上面几项就会自动多起一个 **9005（Dify 适配器）**，
没配则跳过并打印"跳过 Dify 适配器：未配置"。

**4) 注册到 MCP 网关**

平台界面 → MCP → 发布服务：

```
服务标识 : dify
显示名   : Dify 工作流
地址     : http://127.0.0.1:9005/mcp
鉴权     : none（回环不鉴权；跨机部署请改 bearer）
```

发布后自动真连一次，工具数应为 1（`dify.workflow_run`）。

**5) 授权**

```
系统 → 角色 → 采购计划员 → 勾选 tool:dify.workflow_run:call
```

## 七、验证（真机顺序）

```
① 平台健康      GET  :9000/healthz                 200
② 适配器健康    GET  :9005/healthz                 200
③ 工具可见      GET  :9002/v1/tools                含 dify.workflow_run
④ 直连工具      POST :9005/mcp tools/call          能拿到工作流 outputs
⑤ 经模型调用    平台对话「帮我跑一下采购摘要工作流」 出现 tool_call/tool_result
⑥ 用量归因      llm_usage 出现一次 Dify 内部的模型调用（走我们网关）
⑦ 审计          audit_logs tool.call dify.workflow_run ok
```

## 八、两种形态（代码已支持，按配置择一）

| 形态 | 配置 | 前提 |
|---|---|---|
| `native_mcp` | `EAP_DIFY__MCP_URL=http://<dify>/mcp/server/<code>/mcp` | 需 Dify **企业版 license** |
| `workflow_api` | `EAP_DIFY__API_BASE` + `API_KEY` | 社区版可用（推荐） |

## 九、双向接入（比单向有价值）

1. **Dify → 我们**：Dify 内部模型指向平台网关（第五节），用量/配额/审计全覆盖
2. **我们 → Dify**：`dify.workflow_run` 作为工具给模型用（本项目已实现）
3. **Dify 调我们的 MCP 工具**：Dify 1.x 支持 MCP 客户端，把我们广场上的服务地址填进 Dify，
   这样 Dify 编排的 Agent 也能查 IFS 订单状态——**这是第 3 条才真正把两边打通**
