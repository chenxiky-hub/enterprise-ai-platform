# 钉钉对接（DingTalk Integration）

> 目的：换一个人接手，照着这份能独立完成"钉钉扫码登录 + 组织架构同步"，出问题能自己定位。
> 状态：v0.47.7 · 2026-10-31 校准（本文与代码同步维护）

---

## 1. 能力范围

| 能力 | 方向 | 需要什么 | 现状 |
|---|---|---|---|
| **扫码登录** | 浏览器 → 钉钉 → 平台 | 回调域名白名单 + AppKey/Secret | ✅ 已上线 |
| **组织架构同步** | 平台 → 钉钉（主动拉） | 出口 IP 白名单 + 通讯录权限 | ✅ 已上线 |
| **部门/成员变更实时推送** | 钉钉 → 平台（事件订阅） | 公网可达回调 URL + AES 加密配置 | ⬜ 未做 |
| 工作台菜单免登 | 钉钉工作台 → 平台 | 应用首页地址 + 免登码 | ⬜ 未做 |
| 消息推送（机器人） | 平台 → 钉钉群/个人 | 机器人 Webhook / 工作通知 | ⬜ 未做 |

**最容易搞混的一条**：登录靠「回调域名」，同步靠「出口 IP」。改一个不会修好另一个（见 §7）。

---

## 2. 前置条件

```
① 企业已开通钉钉（有管理员权限）
② 建的是「企业内部应用」，不是「第三方企业应用」
③ 应用已获得：通讯录部门信息读权限、成员信息读权限
④ 平台所在机器能出网访问 oapi.dingtalk.com / api.dingtalk.com
```

---

## 3. 控制台地址与建应用

```
开放平台首页       https://open-dev.dingtalk.com/
应用列表           https://open-dev.dingtalk.com/fe/app#/corp/app
```

流程：

```
1. 登录开放平台（需企业管理员或已授权的开发者）
2. 应用开发 → 企业内部应用 → 创建应用
   名称随意（本项目实测用 creeks-test）
3. 建完在「凭证与基础信息」里拿到三个值：
     AppKey（Client ID）
     AppSecret（Client Secret）   ← 只显示一次，立刻保存
     AgentId                       ← 工作台/免登用，同步登录都不用它
4. 「权限管理」申请：
     通讯录部门信息读权限
     成员信息读权限
   （提交后需企业管理员审批，审批前调用会返回 60011）
```

---

## 4. 三个必配项（各自管一件事）

### 4.1 回调域名（管扫码登录）

```
路径：应用详情 → 登录与分享 → 回调域名
填：  你的平台访问域名（只填域名）
```

规则：

```
✅ 只填域名：        app.example.com
✅ 带非标准端口要写：app.example.com:9000   ← 但钉钉一般只允许 80/443
❌ 不要带 http://    不要带路径 /v1/auth/...
```

如果该栏位要求「完整 redirect_uri」，则填：

```
https://app.example.com/v1/auth/dingtalk/callback
```

**必须和平台实际生成的回调地址完全一致**。平台从 v0.47.5 起按"用户实际访问的地址"动态生成：

```bash
# 打印当前会用的回调地址
python scripts/dingtalk_check.py --host <你实际访问的域名>
```

实测三种入口各自生成各自的回调：

| 访问地址 | 生成的回调 |
|---|---|
| `172.21.17.180:9000` | `http://172.21.17.180:9000/v1/auth/dingtalk/callback` |
| `app.example.com` | `http://app.example.com/v1/auth/dingtalk/callback` |
| `app.example.com` + X-Forwarded-Proto=https | `https://app.example.com/v1/auth/dingtalk/callback` |

如果企业只允许登记一个域名，把 `.env` 改成：

```bash
EAP_DINGTALK__REDIRECT_URI=https://app.example.com/v1/auth/dingtalk/callback
EAP_DINGTALK__FORCE_REDIRECT_URI=true    # 默认 false，true 才强制用上面这个
```

> **为什么默认不写死**：写死会导致"从隧道/其他域名进来的人，扫码后被送回那个固定地址"，
> 外网打不开 → 白屏；就算打开了，登录态也落在另一个 origin 上。

### 4.2 服务器出口 IP（管组织架构同步）

```
路径：应用详情 → 安全设置 → 服务器出口 IP / IP 白名单
填：  平台所在网络的公网出口 IP
```

怎么拿这个 IP：

```bash
# 方式一：平台「组织」页点「立即同步」，失败横幅里会写 request ip=<IP>
# 方式二：本机直接查
curl -s https://myip.ipip.net
```

**这个 IP 会变**。实测记录：

```
2026-10 之前：113.80.103.83
2026-10-31  ：113.80.104.20
```

宽带给的是动态 IP，换了就同步失败。长期方案：

```
① 申请固定公网 IP（最省心）
② 把所有可能出口段一次性加进白名单（粗但有效）
③ 用一台固定 IP 的云主机做出口代理，只让同步流量走它
```

### 4.3 通讯录权限（管"能不能看"）

```
路径：应用详情 → 权限管理
必需：通讯录部门信息读权限、成员信息读权限
```

未审批/未申请的表现：`60011 无权限` 或 `Forbidden.AccessDenied`（**不是** 60020）。

---

## 5. 平台侧配置（`.env`）

```bash
EAP_DINGTALK__ENABLED=true
EAP_DINGTALK__APP_KEY=<AppKey>
EAP_DINGTALK__APP_SECRET=<AppSecret>        # 只走环境变量，绝不入 git
EAP_DINGTALK__AGENT_ID=<AgentId>            # 免登/工作台用；当前登录流程不需要
EAP_DINGTALK__CORP_ID=<CorpId>              # 可选

# 登录回调（默认留空 = 按访问地址动态生成）
EAP_DINGTALK__REDIRECT_URI=
EAP_DINGTALK__FORCE_REDIRECT_URI=false

# 同步策略
EAP_DINGTALK__SYNC_DEPT_ROOT=1              # 从哪个部门开始（1=根）
EAP_DINGTALK__AUTO_CREATE_USERS=true        # 钉钉有、平台没有 → 自动建
EAP_DINGTALK__DEFAULT_ROLE=viewer           # 新建用户的默认角色
EAP_DINGTALK__SYNC_DISABLE_MISSING=false    # 钉钉里没了是否停用（默认 false）
EAP_DINGTALK__TIMEOUT_S=15
```

配置优先级与生效方式见 [CONFIGURATION.md](CONFIGURATION.md)：**这些是启动配置，改完要重启**。

安全约束：

```
AppSecret 只在 .env，不进 git、不进日志、不进接口响应
接口只回 AppKey 末 4 位（app_key_tail）
```

---

## 6. 两条流程

### 6.1 扫码登录（浏览器）

```
① 前端 POST /v1/auth/dingtalk/qrcode
     → 服务端生成 state（一次性，TTL 5 分钟）并返回 authorize_url
     → redirect_uri = 按"用户实际访问的 host"动态生成
② 浏览器跳钉钉授权页（扫码/点确认）
③ 钉钉 302 回 GET /v1/auth/dingtalk/callback?code=...&state=...
④ 服务端：校验 state → code 换身份 → 找到/建立本地账号
⑤ 生成一次性 ticket（TTL 60 秒）→ 302 到 /?dt_ticket=<ticket>
⑥ 前端 POST /v1/auth/dingtalk/exchange {ticket}
     → 换取 access_token + refresh_token
```

**为什么多一层 ticket**：直接把 token 拼在 URL 里会进浏览器历史、Referer、代理日志。
ticket 只能用一次、60 秒过期，泄露窗口极小。

失败时前端拿到的是 `/?dt_error=<原因>`，页面会显示人话。

### 6.2 组织架构同步（主动拉）

```
POST /v1/admin/dingtalk/sync  {root_dept?: "1"}
权限：admin:org:write（同步）

GET /v1/admin/dingtalk/{status,departments,users}、/v1/admin/org/dept-roles
权限：admin:org:read（查看；有组织架构菜单即可读，不需要写权限）
```

内部行为：

```
① 取 app token（oapi gettoken）
② 从根部门开始 BFS：部门详情 + 子部门 + 部门成员
③ 部门 upsert 到 cx_eap_departments（含 parent_id、完整路径）
④ 成员按 dingtalk_user_id 幂等 upsert 到 cx_eap_users
     user_type = dingtalk_employee
     新用户按 default_role 授权
⑤ 部门→角色映射（cx_eap_dept_role_mappings）生效
⑥ 记录 cx_eap_dingtalk_sync_logs（depts / created / updated / disabled / error）
```

三条刻意设计：

```
① 幂等：按 dingtalk_user_id upsert，重跑不会造重复账号
② 不删人只停用：sync_disable_missing 默认 false
   ——首次接入时通讯录往往不全，直接停用会把还没同步进来的同事（含管理员）锁在门外
③ 永不停用 platform_admin：即使它在钉钉里消失了
```

---

## 7. 排障手册（按报错长相查）

| 报错/现象 | 含义 | 改哪里 |
|---|---|---|
| `redirect_uri参数错误` | 回调域名没登记 / 与生成的地址不一致 / 协议不符 | §4.1 |
| 扫码后**空白页**、地址栏是自己的内网 IP | 回调被写死成内网 IP（v0.47.5 已修） | 升级到 ≥ v0.47.5，或检查 `FORCE_REDIRECT_URI` |
| `errcode=88 subcode=60020 访问ip不在白名单` | 出口 IP 未加 | §4.2（把报错里的 `request ip` 加进去） |
| `60011 无权限` / `Forbidden.AccessDenied` | 通讯录权限没申请/没审批 | §4.3 |
| `40014 不合法的access_token` | token 过期或串用了别的应用的 token | 检查是否混用 AppKey（**每个应用 Key 不可串用**） |
| `40089 凭据错误` / `40001 appkey 无效` | AppKey/Secret 错或已被重置 | §3 重新取凭据 |
| `登录已过期，请重新扫码` | state 已被消费（重复回调）或超过 TTL | 重新扫码；确认没有两个标签页同时回调 |
| 同步成功但人数变少 | 被 `sync_disable_missing=true` 停用了 | 改回 false 再同步一次 |

### 自检命令

```bash
# 一屏看清"该在钉钉后台填什么"
python scripts/dingtalk_check.py --host <你实际访问的域名>

# 接口层面看状态（含上一次失败原因 + 出口 IP）
curl -H "Authorization: Bearer $TOK" http://127.0.0.1:9000/v1/admin/dingtalk/status

# 不依赖平台的裸测（绕过本系统，直接验钉钉侧凭据与权限）
curl -s "https://oapi.dingtalk.com/gettoken?appkey=$KEY&appsecret=$SECRET"
#   期望 {"errcode":0,"access_token":"...","expires_in":7200}
curl -s "https://oapi.dingtalk.com/topapi/v2/department/listsub?access_token=$TOKEN" \
     -d "dept_id=1"
#   期望 errcode=0；60011 = 部门权限没批
```

### 一个反直觉的事实

钉钉**新旧两套服务端 API 都受出口 IP 限制**（实测）：

```
POST api.dingtalk.com/v1.0/oauth2/accessToken   200   ← 取 token 不校验 IP
GET  api.dingtalk.com/v1.0/contact/users/me     403   Forbidden.AccessDenied.IpNotInWhiteList
GET  oapi.dingtalk.com/topapi/v2/...            88/60020
```

所以"换新版 API 绕过白名单"是行不通的，只能加 IP。

---

## 8. 安全要求

```
① AppSecret 只存在 .env（chmod 600），不入 git、不进镜像层
② 任何接口/日志/文档只回末 4 位
③ 回调多一层一次性 ticket，token 不进 URL
④ 权限不进 JWT：每次请求回库校验（token_version + load_grants）
⑤ 同步与登录都写审计：auth.dingtalk_login / dingtalk.sync
⑥ 同步不覆盖本地角色分配：钉钉只决定"人在哪个部门"，平台决定"他有什么权限"
```

---

## 9. 已知限制

| 限制 | 影响 | 处理时机 |
|---|---|---|
| 出口 IP 会变 | 换网段后同步失败 | 固定 IP / 出口代理 |
| 只支持 http 隧道时可能被拒 | 回调域名校验失败 | 用 https 域名 |
| 无事件订阅 | 部门/成员变更要手动点同步 | 需要实时性时（见 §10） |
| 无工作台免登 | 从钉钉工作台进平台仍要扫码 | 需要单点进入时 |
| 部门→数据域映射未接 | `data_domain` 只对管理员生效 | 下一步 |
| 钉钉侧改密码/离职不即时同步 | 最长滞后一个同步周期 | 事件订阅可解决 |

---

## 10. 后续：事件订阅（若需要实时同步）

```
① 钉钉开放平台 → 事件订阅 → 通讯录变更事件（user_add / user_modify / user_leave / dept_*）
② 填公网可达回调 URL：https://app.example.com/v1/dingtalk/events
③ 配置加密：AES Key + Token（钉钉会先发一次验证请求）
④ 平台侧需要新增：验签（HMAC）、AES-CBC 解密、幂等（同一 event_id 只处理一次）
```

验收标准（写死，避免做成半成品）：

```
① 同一事件重复推送不产生重复账号
② 解密失败/签名不对 → 400 且记审计，不静默丢弃
③ 人员离职事件到达后，平台在 10 秒内停用该账号（而非删除）
```

---

## 11. 接入验收清单

```
[ ] 应用已建，AppKey/AppSecret/AgentId 已存入 .env（未入 git）
[ ] 通讯录两个读权限已审批通过
[ ] 回调域名已登记，且与 dingtalk_check.py 输出一致
[ ] 扫码登录成功：浏览器地址栏出现 /v1/auth/dingtalk/callback?code=...
[ ] 登录后 /v1/auth/me 返回 roles 非空
[ ] 出口 IP 已加入白名单（记录在案：当前 = ____，日期 ____）
[ ] 「立即同步」返回 status=ok，depts_synced > 0
[ ] 重复点两次同步，用户数不增加（幂等）
[ ] 钉钉里停用一个人 → 同步后平台该账号 disabled（而非删除）
[ ] platform_admin 不受 sync_disable_missing 影响
```

---

## 12. 关键决策记录

| 决策 | 理由 | 反例（会怎样） |
|---|---|---|
| 回调地址动态生成，默认不写死 | 多入口（内网/隧道/域名）都要能用 | 写死 → 从别的域名登录白屏 + 登录态串 origin |
| 回调多一层 60 秒 ticket | token 进 URL 会留在历史/Referer/代理日志 | 直接回 token → 看一眼日志就能拿到登录态 |
| 同步按 dingtalk_user_id 幂等 | 重跑不造重复账号 | 按手机号/姓名 → 改名或重号就分裂出两个账号 |
| 默认不停用缺失人员 | 首次接入通讯录常不全，停用会锁死管理员 | 默认 true → 第一次同步就把没同步进来的人踢出去 |
| 永不停用 platform_admin | 保证平台永远有管理员能进来 | 钉钉侧组织调整 → 平台无人可管 |
| 不覆盖本地角色 | 钉钉管组织，平台管授权 | 每次同步覆盖 → 手工调整的权限天天被冲掉 |
| 勾选"两个读权限"最小集 | 多了要重新审批，少了跑不通 | 申请全量通讯录写权限 → 审批周期长、风险大 |
