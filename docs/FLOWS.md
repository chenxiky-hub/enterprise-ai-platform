# 服务编排（DAG）：多 Agent 协同的确定性版本

> 对话里的多 Agent 是"模型临时决定下一步"——适合探索，但不可复用、不可审计、不可并行。
> 编排图是"人定义好的流程"——谁先谁后、哪些能并行、失败怎么办都写在图里，跑一次和跑一百次一样。

## 1. 两种多 Agent，别混为一谈

| | Planner（对话内） | 编排图（Flows） |
|---|---|---|
| 谁决定顺序 | 模型 | 人（写在图里） |
| 可复现 | 否（每次可能不同） | 是（绑定发布版本） |
| 并行 | 无（串行 ≤4 步） | 有（按拓扑层并行） |
| 适用 | 探索式任务 | 稳定业务（日报、批量核对、多源汇总） |

## 2. 图的构成

```json
{
  "nodes": [
    { "id": "q",      "type": "input",     "config": { "key": "query" } },
    { "id": "route",  "type": "condition", "config": { "left": "$input.query", "op": "contains", "right": "采购" } },
    { "id": "tool",   "type": "tool",      "config": { "tool": "ifs.pickup_query", "args": { "batch_no": "$q.value" } } },
    { "id": "agent",  "type": "agent",     "config": { "agent": "purchase_analyst", "prompt": "基于以下事实回答：{upstream}" } },
    { "id": "merge",  "type": "join",      "config": { "mode": "summary" } }
  ],
  "edges": [
    { "source": "q",     "target": "route" },
    { "source": "route", "target": "tool",  "when": "true" },
    { "source": "route", "target": "agent", "when": "false" },
    { "source": "tool",  "target": "agent" },
    { "source": "agent", "target": "merge" }
  ],
  "limits": { "max_nodes": 8, "max_concurrency": 2, "max_seconds": 30 }
}
```

**节点类型**：`input` / `tool`（只走 MCP 网关）/ `agent`（只用发布快照）/ `join`（concat/first/summary/verdict）/ `condition` / `compare`
**边条件**：`success`（默认）/ `failure` / `true` / `false` / `always`

## 3. 四条硬规则（代码里落实，不靠文档约束）

```
① 必须无环        建图时就 400，不等运行时超时
② 不能有孤立节点  多半是漏连线，跑起来会"结果少一半"
③ 未发布不能运行  运行绑定不可变版本，否则"昨天对今天错"查不出来
④ 失败向下 skipped 不拿空输入硬跑（那是幻觉的温床），并写清原因
```

## 3.5 判定用 compare，不用模型（v0.71.0）

**为什么**：同一份数据，模型两次给出过相反的"一致/不一致"。数值是否对得上是事实判断，
应该由代码做；模型只负责把结论写成话。

```json
{ "id": "r_over", "type": "compare", "name": "规则C-未超收",
  "config": {
    "left": "$recv.received_total",
    "op": "lte",
    "right": { "sub": ["$pick.data.0.order_qty", "$pick.data.0.cancel_qty"] },
    "ok_verdict": "一致", "fail_verdict": "不一致", "detail": "规则C：超收"
  } }
```

- `op` 仅 `gt/gte/lt/lte/eq/ne`（**不支持任意表达式求值**——配图的人不等于可信到能执行代码）
- 操作数：数字 / `$node.field` / `{"add|sub|max|min": [...]}` / 数组下标 `$a.data.0.qty`
- 输出：`{ok, verdict, rule, left, right, op, delta}`

汇总用 `join mode=verdict`：

| 上游情况 | 结论 |
|---|---|
| 全部 ok:true | 一致 |
| 任一 ok:false | 不一致（附未通过规则） |
| 任一 failed/skipped | **无法判定**（有检查没跑，不能默认通过） |
| 任一 gated | 忽略（边条件不满足，属设计） |

## 3.6 四种节点状态

```
ok       正常执行完成
failed   执行出错（工具报错、超时、异常）
skipped  上游失败/跳过，这项检查没条件做
gated    边条件不满足（如"未完成状态不做欠收检查"）—— 正常设计，不是失败
```

`skipped` 与 `gated` 必须分开：混在一起会让 verdict 把正常流程判成"无法判定"。

## 4. 并行与预算

```
按拓扑层执行：同一层的节点并发（asyncio.gather + Semaphore 限制并发数）
预算三项写在图里：max_nodes / max_concurrency / max_seconds
实测：3 个 300ms 节点串行需 0.9s，同层并行 0.3s 完成（测试 test_same_layer_runs_in_parallel）
```

## 4.5 画布怎么用（v0.75.0，交互对齐 Dify）

```
左侧节点栏   搜索 + 按用途分组（输入输出/取数/智能处理/判断汇总）+ 图标 + 一行说明
             两种添加方式：拖到画布，或直接点一下（落在当前视口中央）
画布         点节点选中（蓝框）→ 右侧配置；从右侧圆点拖到目标节点左侧圆点建连线
             连线默认 success；点连线在右侧改条件（success/failure/true/false/always）
             右下角小地图可平移缩放；左下角缩放按钮；网格吸附 12px
工具栏       撤销 / 重做（Ctrl+Z、Ctrl+Shift+Z、Ctrl+Y）/ 重新排版 / 高级 JSON / 保存 / 发布
             有未保存改动时标题旁显示橙色标记（列表里也会标"未保存"）
运行         输入参数 → 运行 vN → 节点直接变绿/红/灰并显示耗时
             底部「运行追踪」逐行列出 层/节点/类型/状态/耗时/摘要；点一行选中节点
             右侧面板底部「上次运行」折叠块显示该节点上次的输出或错误
```

**几个刻意的取舍**

| 决定 | 原因 |
|---|---|
| 边只在 `true/false/failure` 时显示标签 | `success/always` 是常态，全标出来满屏噪音 |
| 运行状态画在节点上，而不是只放日志 | 排查时先看"哪一步红了"，比读日志快一个数量级 |
| 追踪行可点击 → 右侧面板显示该节点 I/O | 编排的调试是"看某个节点的输入输出"，不是看整体日志 |
| 画布坐标存进 `spec.ui` | 否则每次打开都重排，用户手摆的布局白做 |
| 草稿允许孤立节点、发布才拦 | 建图中途必然有"刚拖进来还没连线"的节点 |

## 4.6 调试：单节点试跑 / 从失败处重跑 / 两次运行对比（v0.76.0）

```
单节点试跑   选中节点 → 右侧「试运行此节点」
             用**上次运行的上游输出**喂它，只执行这一个节点
             典型用法：改了提示词/参数，只想验证这一步

从失败处重跑  运行追踪头部「从失败处重跑」（仅当本次有失败节点时出现）
             上次成功的节点直接复用输出，不重跑工具/模型；失败的及其下游重算

运行对比      「运行历史」里选两次 → 逐节点列出 状态变化 / 耗时变化 / 输出是否变化
             耗时变慢 1.5 倍以上会标 ⚠
```

**为什么不是"整条重跑"**

| 做法 | 一单耗时 | 成本 | 可复现性 |
|---|---|---|---|
| 整条重跑 | 5–10 秒 | 重复调 3 个工具 + 1 次模型 | 高 |
| 复用成功节点 | **186ms** | 只算重跑的那部分 | 高（同输入 + 同版本 + 同上游输出） |

实测：订单核对流程整跑 5264ms → 复用重跑 **186ms**（11/12 节点复用）。

**三条实现约束**

```
① 只复用 status=ok 的节点：失败/跳过的本来就没有可用输出，复用等于把错误传下去
② 复用写进 step.error="复用上次运行结果"：审计要能看出这一步没真跑
③ 运行记录带 mode（run/rerun/node_test）+ parent_run_id：
   否则统计"失败率"时会把单节点试跑的失败算进整条流程
```

## 4.7 打开即见上次结果 / 一键到链路（v0.77.0）

```
打开流程 → 自动载入"最近一次运行"：节点颜色、耗时、结论、追踪表全部就位
           提示条写明 性质（完整/重跑/单节点）· 状态 · 耗时
运行摘要右侧 → 「复制链路 ID」+「去链路看 →」直接跳到链路页并定位到那条 trace
链路详情 → 完整 32 位 trace_id + 「复制完整 ID」+ 模型输入输出（run 的进/出）
```

**为什么打开要载入上次结果**：编排的常见动作是"看一眼昨天跑成什么样"，
而不是每次先跑一遍。载入只读历史（不发请求给模型/工具），零成本。

## 4.8 人工卡点（HITL，v0.82.0）

**节点类型 `approval`**：跑到这里整张图**暂停**，审批人在「审批中心」通过后才继续。

```
q(输入) → g(审批) → o(汇总)
运行时：q 执行完 → 在 g 暂停 → 运行状态 waiting → 生成审批单（kind=flow_gate）
审批后：从 g 继续 → 只跑 g 之后的节点，q 不重跑
```

**为什么用 LangGraph 原生 `interrupt()` + 持久 checkpointer**

```
自研"挂起后回放"的语义是"把上游再算一遍"，不是"从卡点继续"：
  · 审批可能等几小时，期间服务重启 —— 内存 checkpointer 全丢
  · 回放要重新调模型/工具，慢且可能拿到不同数据（结论不可复现）
interrupt 把图状态写进 checkpointer，恢复时从那个节点继续。
```

依赖 `langgraph-checkpoint-sqlite`，状态文件 `data/flow-checkpoints.sqlite`（**要跟数据库一起备份**）。

**三条硬规则**

```
① 发起人不能自批（超管也不例外）—— 否则卡点只是自娱自乐
② 驳回 = 运行终止（status=rejected），下游不执行
③ 恢复不重跑已完成的节点（单测用调用计数钉死）
```

**接口**

```
POST /v1/flows/runs/{run_id}/gate   {approve: bool, note: str}
  权限：admin:approval:decide
  通过 → 续跑并返回完整 steps；驳回 → 运行标记 rejected
```

**已知限制**

```
· 审批没有超时自动处理（长期挂起需人工清理）
· 卡点只能加在节点之间，不能"运行到一半暂停等确认再算"
· checkpointer 是 SQLite 单文件：多副本部署时会各写各的（单机无影响）
```

## 5. 接口

```
GET    /v1/flows                  列表（含节点数/层数/最大并行）
POST   /v1/flows                  建草稿（建图即校验）
GET    /v1/flows/{id}             详情（含最近 5 次运行）
PATCH  /v1/flows/{id}             改草稿（改后退回 draft，版本号不动）
POST   /v1/flows/{id}/publish     发布：校验 → 版本 +1 → 快照
POST   /v1/flows/{id}/run         运行已发布版本，返回每个节点的状态与输出
GET    /v1/flows/{id}/runs        运行历史
GET    /v1/flow-runs/{run_id}     单次运行明细（含全部 step）
```

## 6. 已知限制

```
① 前端是 JSON 编辑器，不是拖拽画布（先保证"能定义、能校验、能跑"，画布后置）
② agent 节点每次都是单轮模型调用，不带工具（需要工具就拆成 tool → agent 两步）
③ 没有人工介入节点（审批/暂停确认），长流程无法中途卡点
④ 没有重试策略：节点失败即向下 skipped，需要重试请自己拆图
⑤ 并行只在同层内，跨层仍是屏障（上一层全跑完才进下一层）
```
