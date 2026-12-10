# ADR-0002：编排层采纳 LangGraph（取代 ADR-0001）

- 状态：已采纳
- 日期：2026-10-22
- 取代：`docs/ADR-0001-不内嵌编排框架.md`
- 触发原因：设计图（`composer_2026-10-22_07-28-33-957_c3c0ad.svg`）在编排层明确标注
  `LangGraph / 状态机、任务编排、人工确认`，且存在 4 个业务 Agent 需要被同一状态机调度。

## 决策

1. **编排层用 LangGraph**，承载：状态机、任务编排、人工确认中断。
2. **风险闸门不从编排框架里拿**：`ToolSpec.risk` 与 `ApprovalGate` 仍然硬编码在平台侧，
   在 LangGraph 的"执行工具"节点内部调用。即：框架负责**什么时候**执行，平台负责**能不能**执行。
3. **保留 `core/turn.py`**，降级为"单 Agent 单轮"的最小节点实现，供简单场景与测试使用。
4. 图状态（`State`）必须显式包含：`run_id`、`user_id`、`data_scope`、`cx_eap_messages`、
   `pending_proposal_id`。人工确认通过 `interrupt` 落地，恢复时凭 `thread_id = run_id` 续跑。

## 为什么推翻 ADR-0001

ADR-0001 的判断前提是"P0 只验证单 Agent 能否安全动业务系统"。目标架构推翻了该前提：
存在总控 Agent + 4 业务 Agent + 人工确认 + 跨系统长事务，属于 ADR-0001 自己写下的
"重新评估"触发条件第 1、2 条。

## 仍然坚持的部分（ADR-0001 的遗产）

- 闸门与契约校验不交给框架、不交给模型。
- 平台对外只暴露 API 与事件类型，编排框架可替换。
- 依赖面可控：LangGraph 之外不再引入第二个编排框架。

## 代价

- 多一层状态与 checkpointer 的间接，排查"为什么没走审批"时要同时看框架日志和平台日志。
- 需要选定 checkpointer 后端（SQLite / Redis / PostgreSQL），与"会话存储"选型绑定。
