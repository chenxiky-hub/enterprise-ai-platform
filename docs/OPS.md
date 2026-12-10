# 运维手册：服务守护

> 对应架构评审 A-1（P0 第一条）。
> 目标：**机器重启后平台自己回来，任何单个服务崩了自动拉起，不依赖某个人的终端窗口。**

---

## 1. 为什么需要它（真实事故）

改造前：

```
dev.py（前台脚本）
  ├─ :9000 平台网关
  ├─ :9001 认证
  ├─ :9002 MCP 网关
  ├─ :9004 IFS 适配器
  └─ :9005 Dify 适配器
       ↑ 全部是"某个人终端"的子进程
       ↑ 任何一个退出 → 整体退出（dev.py 的设计如此）
```

同期的 Dify 是 11 个容器，随 Docker 自启。于是出现**倒挂**：

```
机器重启后：Dify 好好的，平台打不开
```

---

## 2. 现在的结构

```
Windows 任务计划  EAP-Platform          ← 开机 30s / 登录 20s 触发，S4U（无人登录也跑）
        │
        ▼
pythonw  scripts/supervisor.py run --lan --with-dify
        ├─ :9001 认证          ← 独立子进程，崩溃单独重启
        ├─ :9002 MCP 网关
        ├─ :9004 IFS 适配器
        ├─ :9005 Dify 适配器    ← 未配置 Dify 时自动跳过
        └─ :9000 平台网关（对局域网开放）
                  ↓ 日志
        logs/{auth,mcp,ifs,dify,platform}.log   （8MB 轮转 1 份）
        logs/supervisor-state.json              （状态文件，status 读它）
        logs/supervisor.pid
```

**关键区别**：`dev.py` 是"一个挂了全停"（故意的，开发时好发现问题）；
`supervisor` 是"哪个挂了只重启那个"。

---

## 3. 三种故障的自愈行为

| 故障 | 检测方式 | 动作 |
|---|---|---|
| 进程崩溃退出 | 1 秒轮询 `poll()` | 退避重启：1→2→4→8→16→30s 封顶；连续稳定 60s 后退避归零 |
| 进程活着但端口不通（uvicorn 卡死） | 15 秒巡检端口 | 持续 60s 不通 → 按进程树杀掉后重启 |
| 守护自己崩了 | 任务计划 `RestartOnFailure` | 每 1 分钟重试，最多 999 次 |

**为什么退避**：配置错误导致的崩溃会无限重启，不退避会把 CPU 打满、日志刷爆。
连续 5 次失败后间隔 30s，给运维留出看日志的时间。

---

## 4. 常用命令

```bash
cd D:/project_manage/enterprise-agent-platform

# 注册 / 重装（普通权限即可）
./.venv/Scripts/python.exe scripts/service.py install

# 看状态（任务状态 + 每个服务的 pid / 重启次数 / 上次退出码）
./.venv/Scripts/python.exe scripts/service.py status

# 启停（通过任务计划）
./.venv/Scripts/python.exe scripts/service.py start
./.venv/Scripts/python.exe scripts/service.py stop

# 只看服务，不看任务
./.venv/Scripts/python.exe scripts/supervisor.py status

# 彻底停掉守护（含所有子服务）
./.venv/Scripts/python.exe scripts/supervisor.py stop

# 卸载任务计划
./.venv/Scripts/python.exe scripts/service.py uninstall
```

前台调试（会占着终端，Ctrl+C 全停）仍用 `dev.py`：

```bash
./.venv/Scripts/python.exe scripts/dev.py --lan
```

---

## 5. 重启标准流程（改代码 / 改配置后必看）

### 5.1 三种"重启"，别搞混

| 场景 | 正确做法 |
|---|---|
| 某个服务自己崩了 | **什么都不用做**，守护 1–30 秒内自动拉起（退避重启） |
| 只重启某一个服务（只改了一个模块） | **杀掉那个服务的进程**，守护会重启它 |
| 全部重启（改了 `.env` / 装了新依赖 / 改了 settings） | `service.py stop` → 等端口释放 → `service.py start` |

> 守护**故意没有**"重启单个服务"的命令：多一个入口就多一种状态不一致
> （比如"我以为重启了其实没有"）。杀进程由守护拉起，是唯一可靠路径。

### 5.1.1 迁移顺序：为什么不用人记

升级代码后重启时，**必须先 `alembic upgrade head`、再启动服务**。
反了不会报错——权限码（`admin:org:read` 等）是迁移写进库的，代码已经在查新码、
库里还没有，表现就是"菜单在、按钮消失"，日志还干净。

这道坑已经不靠记忆防了，有三层：

1. **supervisor 自动迁移**：`supervisor.py run` 启动服务前先跑
   `alembic upgrade head`，迁移失败直接中止启动（`--skip-migrate` 可跳过，
   仅限确认库已是最新时）。
2. **启动期校验**：每个服务启动时比对"库版本 vs 代码 head"，
   不一致打 CRITICAL 日志（含具体修复命令）。行为由
   `EAP_DB__SCHEMA_CHECK` 控制：`warn`（默认）/ `strict`（拒绝启动，
   建议生产）/ `off`（生产禁止）。
3. **就绪探针兜底**：`/readyz` 会带 `schema` 字段，库落后时返回 503，
   负载均衡会摘流量——即使服务已经带病跑起来，也不再接请求。

三层里第 2、3 层是常驻防线：就算有人用 `--skip-migrate` 绕过第 1 层，
服务也会自己把问题喊出来。

### 5.2 全部重启（标准四步）

```bash
cd D:/project_manage/enterprise-agent-platform

# ① 停（内部两步：树杀守护带子进程 → 结束任务计划 → 校验端口，残留自动强杀）
./.venv/Scripts/python.exe scripts/service.py stop

# ② 确认 5 个端口都释放了（stop 已自动校验；这一步是二次确认，有输出说明异常）
for p in 9000 9001 9002 9004 9005; do netstat -ano | grep ":$p " | grep -i listening; done

# ③ 起
./.venv/Scripts/python.exe scripts/service.py start

# ④ 验证（三条都要过，缺一条就是没起好）
sleep 25
./.venv/Scripts/python.exe scripts/supervisor.py status                     # 5 个 ✓
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:9000/healthz    # 200
curl -s http://127.0.0.1:9000/ | head -c 80                                # 有 HTML
```

### 5.3 只重启一个服务（改了一个模块）

```bash
# 以平台网关 :9000 为例：杀掉它，守护会在 1–2 秒内拉起
PID=$(netstat -ano | grep ':9000 ' | grep -i listening | awk '{print $5}' | head -1)
taskkill /F /T /PID $PID

# 确认真的重启了（看重启次数 +1、pid 变了）
sleep 5
./.venv/Scripts/python.exe scripts/supervisor.py status
```

### 5.3.1 为什么 `stop` 要做两步

`schtasks /End` **只结束任务自己的进程**。守护派生出的 uvicorn 是**孙子进程**，不会被带走：

```
schtasks /End 之后：
  TCP 0.0.0.0:9000 LISTENING 21856   ← 端口还在
  TCP 127.0.0.1:9001 LISTENING 36800
  ...5 个全在
```

结果：下次启动直接失败（端口被占），现象看起来像"服务起不来"。
所以 `scripts/service.py stop` 内部是：

1. `supervisor.py stop` → `taskkill /F /T`（`/T` 带走子进程树）
2. `schtasks /End` → 清理任务实例
3. 校验 5 个端口，**还有残留就按端口找到 PID 强杀**

这就是"宁可多杀一次，也不留孤儿占端口"。

### 5.4 ⚠️ 两个最容易踩的坑

**坑一：不要用 `dev.py` 去"重启"正在守护的服务。**

`dev.py` 启动前会检查端口，发现被占会直接退出：

```
以下端口已被占用（可能是上次没退干净）：
  platform :9000
```

它不会帮你接管，只会失败。要用 `dev.py` 必须先把守护停掉（`service.py stop`）。

**坑二：守护不带 `--reload`，改了 Python 代码必须重启对应服务。**

以前开发时用 `dev.py --reload`，改完代码自动生效；守护模式下**不会**。
改完代码不重启，你会看到"代码明明改了但行为没变"，然后开始怀疑人生。

```bash
# 改了 src/eap/platform_gateway/*.py → 必须重启 :9000
# 改了 src/eap/auth_service/*.py      → 必须重启 :9001
# 改了 src/eap/mcp_gateway/*.py       → 必须重启 :9002
# 改了 src/eap/servers/*.py           → 必须重启对应适配器 :9004 / :9005
# 改了 web/src/**（前端）             → pnpm build 即可，浏览器 Ctrl+F5
# 改了 .env                           → 全部重启（5.2）
```

### 5.5 端口没释放时的一行处理

```bash
# 找出占用者并强杀（含子进程）
PID=$(netstat -ano | grep ':9000 ' | grep -i listening | awk '{print $5}' | head -1)
taskkill /F /T /PID $PID
```

### 5.6 机器重启后怎么确认它自己回来了

```bash
# 任务计划是否被触发过、现在什么状态
schtasks /Query /TN EAP-Platform /FO LIST

# 服务是否都在
./.venv/Scripts/python.exe scripts/supervisor.py status

# 平台是否可用
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:9000/healthz
```

如果 `supervisor.py status` 说"守护未运行"，说明任务没触发（常见原因：S4U 注册被策略拒绝、
或者机器是"快速启动"造成的假关机）。手工拉起：

```bash
./.venv/Scripts/python.exe scripts/service.py start
```

---

## 6. 日志与排障

```bash
tail -f logs/platform.log        # 平台网关（业务请求都在这）
tail -f logs/auth.log            # 登录/令牌
tail -f logs/dify.log            # Dify 适配器
cat logs/supervisor-state.json   # 每个服务的 pid / 重启次数 / 上次退出
```

速查：

| 现象 | 先看 | 常见原因 |
|---|---|---|
| 平台打不开 | `logs/supervisor-state.json` 里 platform 的 `pid` | 崩溃循环 → 看 `logs/platform.log` 末尾的异常 |
| 某服务反复重启 | 该服务日志最后 20 行 | 端口被占（旧进程没退干净）/ `.env` 配错 |
| `status` 显示端口 ✓ 但页面 502 | `logs/platform.log` | 反代目标服务没起来（9001/9002） |
| 任务计划显示"上次结果 267009" | — | 这是 `0x41301`，意思是**正在运行**，正常 |

---

## 6.5 运行时保护参数（界面可改，5 秒生效）

```
系统管理 → 运行时保护
```

| 参数 | 默认 | 什么时候调 |
|---|---|---|
| 并发上限 / 厂商 | 8 | 上游限流严 → 调小；本地模型 → 调大（≤64）|
| 排队超时 | 30s | 宁可快速失败也不要无限等 |
| 熔断阈值 | 5 次 | 偶发超时多 → 调大，避免误熔断 |
| 熔断冷却 | 30s | 上游恢复慢 → 调大 |
| 重试次数 | 2 | 只对幂等调用；写操作永不重试 |
| 降级模型 | 空 | 建议设成快模型（如 GLM-5.3-Flash），主模型挂了仍能出答案 |

页面下方有**厂商实时状态**：在飞/上限、连续失败次数、是否熔断、几秒后试探。
熔断中说明上游有问题，先看 `logs/platform.log` 里的上游错误。

## 6.6 备份与恢复（出事唯一能救命的东西）

```bash
# 手动备份（默认存 backups/，保留 14 天）
./.venv/Scripts/python.exe scripts/backup.py
./.venv/Scripts/python.exe scripts/backup.py --keep 30 --out D:/bak
./.venv/Scripts/python.exe scripts/backup.py --dry-run        # 只看会做什么

# 注册每日 03:00 自动备份（已注册：任务计划 EAP-Backup）
./.venv/Scripts/python.exe scripts/backup.py --install-task
```

**备份内容**：`eap-<时间>.sql.gz`（数据库，mysqldump 一致性快照）+ `.env.backup`（含 SECRET_KEY）+ `data/`（key 文件）+ `manifest.json`（表数、耗时、校验结果）。

> ⚠️ **只备库不备 `.env` 等于没备**：库里的厂商 Key / MCP 凭据是用 `EAP_SECURITY__SECRET_KEY` 加密的，没有密钥恢复出来是一堆解不开的密文。

**恢复（默认演练，加 `--yes` 才真执行）**：

```bash
# 演练：恢复到临时库，验证备份可用（推荐每次备份后抽查一次）
./.venv/Scripts/python.exe scripts/restore.py --file backups/eap-XXX.sql.gz --yes --database eap_restore_test

# 真恢复（目标库为空才允许；覆盖非空库要 --force）
./.venv/Scripts/python.exe scripts/restore.py --file backups/eap-XXX.sql.gz --yes
```

**恢复演练的验收标准**（2026-10-29 实测通过）：

```
31 张表全部恢复
用户 12=12 · 用量 499=499 · 消息 121=121 · 审计 197=197   ← 行数一致
```

**备份任务的坑（已修）**：计划任务的工作目录是 `system32`，直接跑 python 会读不到 `.env` → 备份静默失败。所以 `--install-task` 生成 `scripts/backup.cmd` 包装脚本（cd 到项目根 + 输出写 `logs/backup.log`），任务指向它。

### 备份未异地（已知限制）

备份只写本机 `backups/`。磁盘坏 = 数据库与备份一起没了。
按用户裁决**现阶段不做**，触发条件是：多人日常使用 / 承载不可重建数据 / 对外提供服务。
补的时候只需 `--out` 指向网络位置，或加一条同步到 OSS/COS 的脚本。

## 7. 已知边界（别踩）

1. **S4U 没有交互桌面** —— 服务在后台会话运行，看不到窗口。需要看输出就用 `dev.py` 前台跑。
2. **任务计划触发依赖系统时间** —— 机器休眠唤醒后 `StartWhenAvailable` 会补跑；但如果是"快速启动"造成的假关机，触发器行为会不一致。
3. **MySQL / Docker(Dify) 各自有自启** —— 本守护只负责平台自己的 5 个服务；
   MySQL 是 Windows 服务，Dify 靠 Docker Desktop 自启（Docker Desktop 需在设置里允许开机启动）。
4. **没有备份** —— 这是 A-1 之外的事（架构评审 A-4），目前未做。
5. **单副本** —— `EAP_REDIS__URL` 为空时生产环境会拒绝启动（限流需要 Redis）；扩副本前必须先配 Redis。

---

## 8. 验收记录（2026-10-26 实测）

```
注册     已注册任务计划 EAP-Platform — 开机自启（S4U，无需登录）
状态     守护进程: 运行中 (pid=13164)
         ✓ 认证      :9001  ✓ MCP 网关 :9002
         ✓ IFS 适配器 :9004  ✓ Dify 适配器 :9005
         ✓ 平台网关   :9000
健康     curl /healthz → 200
工具     /v1/tools → dify.wf_1203df, dify.wf_a28bb1
崩溃自愈  杀 9002 → 6s 内 pid 变化、重启计数 +1、端口恢复
         杀 9000 → 8s 内 healthz 回到 200
进程归属  supervisor 的父进程是任务计划（不是任何终端会话）
```

---

## 9. 下一步（不在这批里）

- A-2 弱口令治理（四个演示账号强制改密 + 登录失败锁定）← **用户决定延后到最后**
- A-3 告警推送（配额/失败率 → 钉钉）
- A-4 备份（MySQL 每日 dump + `data/` 密钥目录）

---

## 钉钉接入：两套白名单别混

| 配置 | 位置 | 管什么 | 报错长相 |
|---|---|---|---|
| **回调域名 / redirect_uri** | 开放平台 → 应用 → 登录与分享 | 只影响**扫码登录** | `redirect_uri参数错误` |
| **服务器出口 IP** | 开放平台 → 应用 → 安全设置 | 只影响**拉通讯录** | `errcode=88 subcode=60020 访问ip不在白名单` |
| 通讯录权限 | 开放平台 → 应用 → 权限管理 | 能否看部门/成员 | `60011` / `Forbidden.AccessDenied` |

**改域名不会让部门同步恢复**，反之亦然。

### 自检

```bash
python scripts/dingtalk_check.py --host <用户实际访问的域名>
# 输出：回调域名该填什么、出口 IP 该填什么、是否 http（钉钉部分企业要求 https）
```

### 出口 IP 会变

实测记录：`113.80.103.83`（10 月前）→ `113.80.104.20`（10-31）。
换网段后同步会再次失败，平台「组织」页的失败横幅会写出当前 `request ip`。
长期解法：固定公网 IP / 固定出口代理。

---

## Dify 不可用（工作流整块打不开）

**症状**：平台「工作流」页空白/报错；MCP 广场里 Dify 显示 offline；`http://127.0.0.1:10000` 打不开。

**根因几乎总是同一个**：Docker Desktop 没在运行。

```
Docker Desktop 是一个 GUI 程序 → 被手动关闭 / 崩溃 / 未随登录自启
  → WSL2 引擎消失 → 11 个 Dify 容器全停 → 10000 端口无监听
  → 平台侧只是"上游不可达"，不是平台坏了
```

判断（一层层排除）：

```bash
docker info                     # 引擎在不在
docker ps --format "{{.Names}}" # 容器起没起（期望 11 个）
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:10000/   # 307 是正常的
```

修复：

```bash
python scripts/ensure_dify.py          # 引擎没起会拉起 Docker Desktop，再 compose up -d
python scripts/ensure_dify.py --check  # 只报告（退出码 0/1，可接监控）
```

**为什么平台守护不管它**：EAP-Platform 任务跑在 S4U 会话，拉不起 GUI 程序。
所以 Docker Desktop 必须在登录会话里启动 → 已把 `AutoStart` 设为 true
（`%APPDATA%\Docker\settings-store.json`），下次登录自动起。

**预防**：
```
① Docker Desktop → Settings → General → 勾选 "Start Docker Desktop when you sign in"
② docker compose 里的 restart 策略要保持 unless-stopped（本机已是）
③ supervisor.py status 现在也会显示 :10000 状态，缺了会提示跑 ensure_dify.py
```
