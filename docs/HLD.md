# Enterprise Agent Platform — 概要设计（HLD）

版本 v0.1（骨架）· 2026-10-22

## 1. 背景与目标

公司内部已有 8+ 个业务系统（OMS / SRM / IFS / FMS / PDM / NS / 富勒 WMS / 三方仓），
数据与操作分散。`llm-gateway` 已把模型收敛为统一入口（别名 `fast/default/strong`）。
本平台要解决的是**下一层问题**：让模型能够"查到真实业务事实、发起真实业务操作"，
同时**不放弃权限、审批与审计**。

三个目标，按优先级：

1. **可信**：模型说的业务事实必须来自工具调用，不能来自记忆。
2. **可控**：写操作一律经人工审批，且同一请求重复提交不会重复生效。
3. **可换**：换模型、换业务系统、换编排框架，都不需要重写平台。

## 2. 架构

```
                    ┌──────────────────────────────┐
  使用者              │  API 层 (FastAPI + SSE)       │
  (钉钉/Web/脚本) ───►│  /v1/chat  /v1/proposals     │
                    └──────────────┬───────────────┘
                                   │  AgentEvent 流
                    ┌──────────────▼───────────────┐
                    │  编排层  core/turn.py         │
                    │  模型 ⇄ 工具，最多 N 步        │
                    └───┬──────────┬───────────┬───┘
                        │          │           │
              ┌─────────▼──┐  ┌────▼─────┐  ┌──▼──────────┐
              │ 工具层      │  │ 闸门层    │  │ 模型层       │
              │ tools/     │  │ guardrails│  │ llm/         │
              │ 契约+注册   │  │ 风险+审批 │  │ 协议+网关    │
              └─────┬──────┘  └────┬─────┘  └──┬───────────┘
                    │              │            │
              ┌─────▼──────┐  ┌────▼─────┐  ┌──▼───────────┐
              │ 适配层      │  │ 存储层    │  │ llm-gateway   │
              │ connectors/ │  │ memory/  │  │ (LiteLLM)     │
              │ 业务系统契约 │  │ SQLite   │  │ fast/default/ │
              └─────┬──────┘  └──────────┘  │ strong        │
                    │                       └───────────────┘
        ┌───────────┴────────────┐
        │ OMS  SRM  IFS  FMS  NS │   ← 权威数据仍在这里
        └────────────────────────┘
```

## 3. 分层职责

| 层 | 职责 | 不做什么 |
|---|---|---|
| API | 入参校验、SSE 推事件、审批动作 | 不做业务判断 |
| 编排 | 决定下一步（调模型 / 调工具 / 收口） | 不校验权限、不拼 SQL |
| 工具 | 声明能力（JSON Schema + 风险等级）、执行 | 不决定是否需要审批 |
| 闸门 | read 放行、write 挂起、审批后执行、幂等 | 不关心业务语义 |
| 模型 | 协议化访问 | 不直连厂商（只认网关别名） |
| 适配 | 每个业务系统一个实现 | 不缓存业务事实 |
| 存储 | runs / messages / proposals | 不做业务表 |

## 4. 关键设计决策

**D1. 幂等键只用不变量。**
`UNIQUE(run_id, tool, args_hash)`，`args_hash = sha256(排序后的 tool+args)`。
不含时间戳、不含随机数、不含数据库自增——所以重试、重放、双击批准都收敛到同一张单。

**D2. 闸门硬编码，不交给模型判断。**
`ToolSpec.risk` 在注册时声明，`ApprovalGate.needs_approval()` 里判断。
模型无法通过提示词把 write 降级成 read。

**D3. 工具参数白名单校验。**
`additionalProperties: False` + 代码侧校验未声明字段。防止模型"顺手"多传一个
`force=true` / `skip_check=true` 这类参数。

**D4. 写操作执行前二次校验。**
审批单里的 `args` 在 `approve()` 时重新跑一遍 `spec.validate()`，不信任落盘时的快照。

**D5. 审计三表分离。**
`cx_eap_runs`（一次请求）、`cx_eap_messages`（对话轨迹）、`cx_eap_proposals`（待批/已批动作）分开存，
因为它们的生命周期和查询模式不同：审计查 run，合规查 proposal。

## 5. 数据模型

```sql
runs(run_id PK, session_id, status, created_at, finished_at)
messages(id PK, run_id, role, content, name, created_at)
proposals(proposal_id PK, run_id, tool, args_json, args_hash,
          status, result_json, version, created_at, applied_at,
          UNIQUE(run_id, tool, args_hash))
```

`proposals.status`：`pending` → `applied`（原子认领，`UPDATE … WHERE status='pending'`）。

## 6. 演进路线

| 阶段 | 目标 | 关键动作 |
|---|---|---|
| **P0（当前）** | 链路可跑、闸门可信 | turn loop / 契约 / 审批 / 审计（已完成，7 测试 + 冒烟通过） |
| P1 | 接一个真实系统 | `connectors/` 实现一个只读查询；补 session 记忆、限流预算 |
| P2 | 多场景 | 工具按场景分组；接入 `sso` 身份；Eval 基线 |
| P3 | 规模化 | PostgreSQL、多副本、网关侧配额、观测大屏 |

## 7. 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| SRM 签名算法未确认 | 无法接 SRM | `signature.py::srm_sign` 显式抛错，不写猜测实现；拿到 jar 再补 |
| 模型幻觉穿透工具 | 回答不实 | 系统提示词强制"先查证"；工具返回 `ok=false` 时如实转述；P2 加 Eval |
| 审批人成为瓶颈 | 写操作积压 | 按风险分级（金额阈值内自动、超额审批），P1 落地 |
| SQLite 并发 | 多副本冲突 | P0 单实例；上量前换 PostgreSQL |
| 平台沉淀业务事实 | 双写不一致 | 明确禁止缓存业务权威数据，只透传 |
