# 审批与权限（Approvals）

> 目标：**每一项权限都靠申请获得，每一次决定都留痕，批完真的生效。**
> 状态：v0.51.0 · 2026-10-31

---

## 1. 为什么单独做一套

之前平台里"审批"这件事散在三处，形态还不一样：

| 位置 | 形态 | 问题 |
|---|---|---|
| 模型订阅 | `cx_eap_model_subscriptions` | 只有订阅能审批 |
| 写操作 | `cx_eap_proposals`（0 行） | 表在，没有流程，写工具一律 409 |
| 工具权限 | 无 | MCP 广场显示"部分需申请"，但没有申请入口 |

于是产生两个后果：

```
① 想用某个工具 → 找不到申请的地方 → 只能找管理员改角色
② 改角色 → 同角色所有人一起获得权限 → "最小权限"变成幻觉
```

## 2. 设计要点

```
一张表 cx_eap_approvals   —— 所有类型的申请（工具权限 / 权限点 / 其他）
一张表 cx_eap_user_permissions —— 审批通过后写这里，load_grants 合并生效
```

三条硬原则：

1. **批完必须生效**：`decide` 通过时直接写 `user_permissions`，而不是
   "记录一下，请管理员自己去改角色"。批了没兑现 = 骗人。
2. **不动角色**：一个人申请，不能连带同角色的所有人。
3. **不能自批**：申请人不能审批自己的单（超管除外），否则"审批"没有意义。

## 3. 数据流

```
申请人 POST /v1/approvals
        │  kind=tool_grant, target=ifs.pickup_receive_query, reason=...
        ▼
   cx_eap_approvals (status=pending)
        │  + 审计 approval.apply
        ▼
审批人 POST /v1/approvals/{id}/decide {approve:true, note:"已核岗位"}
        │
        ├─ status=approved, decided_by/at/note 落库
        ├─ 写 cx_eap_user_permissions (user_id, permission_code)
        └─ 审计 approval.decide（含 granted 了什么）
        ▼
下一次请求：load_grants = 角色权限 ∪ 用户直授  → 权限到手
```

## 4. 接口

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/v1/approvals` | 登录即可 | 提交申请；同人同对象重复提交返回原单（幂等） |
| GET | `/v1/approvals?scope=mine` | 登录即可 | 我提的申请 |
| GET | `/v1/approvals?scope=pending\|all` | `admin:approval:decide` | 待我审批（**不含自己提的**）/ 全部 |
| GET | `/v1/approvals/summary` | 登录即可 | 角标：我提的待审 / 待我审 |
| POST | `/v1/approvals/{id}/decide` | `admin:approval:decide` | 通过或驳回 |
| GET | `/v1/approvals/user-permissions` | 登录即可 | 我因审批额外获得的权限（透明性） |

## 5. 留痕清单（每次决定都在两处可见）

| 字段 | 位置 | 说明 |
|---|---|---|
| `reason` | approvals | 申请人自己写的理由，不许事后补 |
| `requested_by/at` | approvals | 谁、什么时候提的 |
| `decided_by/at` | approvals | 谁、什么时候批的 |
| `decision_note` | approvals | 审批意见（驳回时申请人会看） |
| `trace_id` | approvals | 当次请求链路，可回放到日志 |
| `approval.apply` / `approval.decide` | audit_logs | 独立审计流，"谁动了什么" |

**没有编辑接口**：审批记录被改，等于审计链断一环。要改只能新提一张单。

## 6. 运维

```bash
# 看待审
curl -s -H "Authorization: Bearer <admin>" "http://127.0.0.1:9000/v1/approvals?scope=pending"

# 通不过又不想驳回？保持 pending，申请人可以撤销（暂未做撤销按钮）
# 已处理完的单不能重复决定（409）
```

清理：审批记录属于审计事实，**不随用户删除而删除**（用户是软删）。

## 7. 写操作审批（kind=write_action）

写工具（风险等级 `write`）的放行规则与权限申请**完全不同**，别混：

| | 工具权限（tool_grant） | 写操作（write_action） |
|---|---|---|
| 批的是什么 | "这个人可以用这个工具" | **"这一笔具体操作"** |
| 绑定参数 | 否 | 是（入参 sha256 指纹） |
| 有效期 | 长期 | **一次性，用完即废** |
| 审批后 | 写 `user_permissions` | 不写任何权限 |

流程：

```
① 模型调用写工具 → 网关判风险 write
② 没有可执行审批单 → 生成 pending 单（target=工具名，args_hash=入参指纹）
   → 409，details 里带 approval_id + next_step
③ 审批人在「审批」页看过**具体参数**（payload 存了完整入参）后通过
④ 模型用**完全相同的参数**重试 → 匹配到 approved 且未消费的单 → 消费并执行
⑤ 再次重试 → 单已消费 → 重新拦下、生成新单
```

为什么要绑参数：**"允许调 refund" 和 "允许退这张单 320 元" 是两件事。**
只按工具名放行，等于批准一次就永久放开了这个写能力。

为什么要一次性：批的是这一笔；重复执行必须是新的一笔、新的审批。

幂等：同人同工具同参数重复调用只会有**一张** pending 单，
否则模型每重试一次就在审批中心堆一条，审批人会被噪音淹没。

## 8. 模型订阅聚合（历史流程）

模型订阅有自己的表（`cx_eap_model_subscriptions`）和自己的审批接口，**没有迁过来**——
历史数据在那里，迁表的风险大于收益。但"今天要批几件"必须在一个地方看得见，所以：

```
审批页在 scope=pending/all 时，额外拉一次 /v1/admin/subscriptions?status=pending
以"模型订阅申请（N）"卡片列在最上方，通过/驳回仍走原接口（不复制逻辑）
角标 pending_total = 审批单 + 模型订阅（否则角标显示 0、下面躺着待批，等于骗人）
```

## 9. 有效期（到期自动失效）

```
通过时可以带 expires_in_days → 写入 user_permissions.expires_at
生效方式：load_grants 读时判断（expires_at IS NULL OR expires_at > now()）
```

**为什么不做定时任务去删**：任务一旦挂了，过期权限会永远有效——那比不做过期更危险。
读时判断是幂等的，不依赖任何后台进程。

## 10. 申请人姓名（不显示 u_xxx）

历史问题：审批页的模型订阅卡片显示 `申请人：u_3c698938bb64`——那是**用户 ID**，
审批人看不懂"这是谁"，只能去系统页反查。

三处一起修：

```
① /v1/admin/subscriptions 增 user_name / department（join users）
   取值顺序：display_name → username → id（永不显示空）
② /v1/approvals 列表读时兜底：
   历史单里 requested_name 若为空或等于 id，用 users 表补一次
③ 前端不再拼 user_id，统一用后端给的 user_name
```

实测：`申请人='吴传榜' 部门='Agent应用开发部'`。

## 11. 个人信息弹窗

页脚的名字现在是个按钮，点开是**个人信息弹窗**（`components/ProfileDialog.tsx`）：

```
姓名 / 超级管理员徽标
用户类型（钉钉员工 / 外部用户 / 本地账号）· 部门
账号、用户 ID（可复制——报问题时要这个）
公司 / 邮箱 / 手机（有才显示）
角色（角色编码标签）
权限：全部（超管）或 N 项，可展开看具体权限码
因审批额外获得的权限：来源、授予人、时间、到期时间
```

**为什么要有**：页脚只能显示一个名字，用户看不到"我是谁、我有什么权限、为什么有"，
排查时最常听到的一句话就是"我明明有权限啊"。

**不显示**口令、令牌——这个弹窗只用于确认身份；API Key 仍在右上角单独管理。

截图：`docs/profile-dialog.png`

## 13. 「待我审批」的口径（重要）

```
待我审批 = status=pending 且 requested_by != 我
```

自己提的单**只出现在「我提的申请」**，理由是：

1. 审批自己的申请等于没有审批——这条规则不能有例外（**超管也不行**）
2. 角标如果把自己的单算进去，就是一个永远消不掉的红点
3. 模型订阅同理：自己提的订阅不进「待我审批」区块

对应的三个实现点：

```
GET /v1/approvals?scope=pending  → 加 requested_by != me 条件
GET /v1/approvals/summary        → pending_total / model_pending 同样排除自己
前端                             → 自己提的行不渲染「通过/驳回」按钮
```

## 14. 提交之后去哪了（用户报过"找不到"）

一个真实的踩坑链，三层叠加，症状都是"我提的申请不见了"：

```
① 提交成功后 setScope("mine") 是异步的，
   紧接着 load() 用的还是闭包里的旧 scope（pending），
   而 pending 按规则**不含自己提的单** → 列表空
   → 修：load("mine") 显式传参；并给出绿色提示"已提交，等待审批：xxx"

② 没有审批权的人点「全部记录」→ 接口 403 → 前端只有一条红字、列表空
   → 修：接口降级为"只看自己的"并返回 degraded=true，界面写明原因

③ "待我审批"不含自己的单（v0.55.0 的修复）
   → 自己的单只在「我提的申请」
```

现在的行为：

| 场景 | 表现 |
|---|---|
| 提交成功 | 顶部绿条「已提交，等待审批：xxx」，并自动切到「我提的申请」 |
| 重复提交同一目标 | 「这条申请之前已经提交过，等待审批：xxx」（幂等，不新增） |
| 无审批权看「全部记录」 | 只显示自己的，并提示「你没有审批权限，这里只显示我提的申请」 |

## 16. 类型与角色可见范围

### 四种类型

| kind | 界面标签 | 通过后授予 |
|---|---|---|
| `model_subscription` | 模型订阅 | （独立表，active 即可用） |
| `model_key` | 模型密钥申请 | `model:key:create` |
| `tool_grant` | 工具 MCP 申请 | `tool:<工具名>:call` |
| `skill_grant` | 技能申请 | `skill:<技能名>:use` |

界面顶部有类型筛选条：全部类型 / 模型订阅 / 模型密钥申请 / 工具 MCP 申请 / 技能申请。
模型订阅在独立表（历史原因），但**在这一个页面上按类型可见**。

### 「全部记录」不是全公司上帝视角

`scope=all` 的可见范围按角色算，并在界面右上角写明「可见范围：…」：

```
超管 / 有 admin:approval:decide 且 data_scope != dept  → 全部申请
有 admin:approval:decide 且 data_scope = dept          → 本部门 + 自己
没有 admin:approval:decide                             → 仅自己（degraded=true）
```

为什么：审批人需要历史，但"审批人"不该等于"能看全公司每个人的申请"。
`data_scope` 这个字段以前只有字段没有语义，现在在审批列表里第一次真正生效。

## 17. 已知限制

> 完整台账见 [TECH-DEBT.md](TECH-DEBT.md)。这里只列与本模块直接相关的：
>
> - **模型密钥申请是"记录型"审批**（TD-001）：通过后授予 `model:key:create`，
>   但目前没有任何接口检查它——自助建 Key 本来就不拦。要不要变成真闸门，待拍板。
> - **审批操作无二次确认、无撤销窗口**（TD-002）：误点无法撤回，已发生过一次。
> - **模型订阅未并入统一审批表**（TD-004）：独立表 + 独立接口，本页只做视图聚合。


- **不能撤销已通过的长期授权**：需要手工删 `user_permissions` 行（接口待补）。
- **写操作没有"撤销窗口"**：批了就是批了，执行前无法撤回（单子被消费即失效）。
- **没有任何写工具在线**：当前 6 个工具全是 `read`，写链路只在测试里跑通过（4 个用例）。
- **写操作没有"撤销窗口"**：批了就是批了，执行前无法撤回（单子被消费即失效）。
- **没有任何写工具在线**：当前 6 个工具全是 `read`，这条链路只在测试里跑通过
  （4 个用例），接第一个真实写工具时要再验一次。

## 11. 验收

```
✅ planner 申请工具权限 → 待审 1
✅ 审批前 /me 无该权限
✅ admin 通过 → granted=tool:ifs.pickup_receive_query:call
✅ 审批后 /me 含该权限（真的生效）
✅ 同角色的另一个人没有获得（没动角色）
✅ 自己批自己 → 403
✅ 审计两条：approval.apply / approval.decide
✅ 重复申请 → 返回原单（duplicated=true）
✅ 写工具首次调用 → 409 + 生成 pending 单（args_hash 落库）
✅ 同参数重试 3 次 → 只有 1 张单
✅ 批准后同参数重试 → 200（真执行）+ consumed_at 落库
✅ 第 3 次重试 → 又被拦，且换了一张新单
✅ 改金额（参数不同）→ 必须重新审批
✅ 带 expires_in_days 通过 → user_permissions.expires_at 有值
✅ 到期后 load_grants 不再返回该权限（读时判断，无需定时任务）
✅ 审批页聚合模型订阅申请 + 角标计入（实测 pending_total=2 / model_pending=2）
```
