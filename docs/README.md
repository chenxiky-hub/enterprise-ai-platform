# 文档索引

> 一套平台能不能被别人接手，看的不是代码写得多好，而是**新人照着文档能不能跑起来、配好、改对**。

---

## 1. 文档地图（按"我要干什么"找）

| 我要… | 看这份 |
|---|---|
| **快速跑起来**（本机 / Docker） | [QUICKSTART.md](QUICKSTART.md) · [DEPLOY-DOCKER.md](DEPLOY-DOCKER.md) |
| **配起来**（环境变量、界面配置、生效时机） | [CONFIGURATION.md](CONFIGURATION.md) |
| **搞懂整体架构与不变量** | [ARCHITECTURE-HUB.md](ARCHITECTURE-HUB.md)（权威） · [ARCHITECTURE.md](ARCHITECTURE.md) · [HLD.md](HLD.md) |
| **看分层与模块**（图 + 简述） | [OVERVIEW.md](OVERVIEW.md) · [architecture.html](architecture.html) · [architecture-blueprint.html](architecture-blueprint.html) |
| **查某个关键取舍为什么这么定** | [ADR-0001](ADR-0001-不内嵌编排框架.md) · [ADR-0002](ADR-0002-采纳LangGraph.md) |
| **技术债与未决问题台账** | [TECH-DEBT.md](TECH-DEBT.md) |
| **做知识库** | [KNOWLEDGE-BASE.md](KNOWLEDGE-BASE.md) |
| **Agent 版本 / 发布回滚** | [AGENT-VERSIONS.md](AGENT-VERSIONS.md) |
| **证据链（可审计的六段）** | [EVIDENCE-CHAIN.md](EVIDENCE-CHAIN.md) |
| **配审批与授权**（申请/审批/生效/留痕） | [APPROVALS.md](APPROVALS.md) |
| **反馈与效果度量**（采纳率/重问率/检索质量） | [FEEDBACK.md](FEEDBACK.md) |
| **实现 MCP Server** | [MCP-ONBOARDING.md](MCP-ONBOARDING.md) |
| **接 Dify / 钉钉 / 飞书** | [DIFY.md](DIFY.md) · [DINGTALK.md](DINGTALK.md) · [FEISHU.md](FEISHU.md) |
| **运维**（重启/备份/排障/守护） | [OPS.md](OPS.md) · [MONITORING.md](MONITORING.md) |
| **评测门禁** | [EVALS.md](EVALS.md) |
| **成本计量** | [COST.md](COST.md) |
| **流程 / 降级 / 提示词** | [FLOWS.md](FLOWS.md) · [FALLBACK.md](FALLBACK.md) · [PROMPTS.md](PROMPTS.md) |
| **应用与能力目录** | [APPS.md](APPS.md) · [CATALOG.md](CATALOG.md) |

架构图：[architecture-sme.png](architecture-sme.png) / [architecture-sme.html](architecture-sme.html)（可缩放矢量版）、
[architecture.mmd](architecture.mmd)、[arch-blueprint.png](arch-blueprint.png)、[arch-preview.png](arch-preview.png)。

> **发现不一致，改文档优先于改代码注释**——文档是给别人的，注释是给自己的。

---

## 2. 文档分层（谁管什么，别写重）

| 层 | 文档 | 回答 |
|---|---|---|
| L1 决策层 | `ARCHITECTURE-HUB.md` + `ADR/*` | 为什么这么设计，改一次要想清楚 |
| L2 设计层 | `KNOWLEDGE-BASE.md` / `DIFY.md` / `MCP-ONBOARDING.md` / `DINGTALK.md` / `FEISHU.md` 等模块文档 | 这块怎么实现的，随代码同 PR 更新 |
| L3 操作层 | `CONFIGURATION.md` / `OPS.md` / `DEPLOY-DOCKER.md` / `QUICKSTART.md` | 怎么配、怎么跑、坏了怎么修，面向运维 |

**禁止**：把配置项抄进设计文档（会腐烂）。设计文档只写"有哪些配置项、影响什么"，
具体键名和默认值一律指向 `CONFIGURATION.md`。

---

## 3. 产出规范：每个功能交「三件套」

| 件 | 放哪 | 必须写清 |
|---|---|---|
| **① 设计** | `docs/<模块>.md` | 目标/非目标、数据模型 DDL、流程、算法口径、权限、已知限制、演进 |
| **② 配置** | `docs/CONFIGURATION.md` 对应章节 | 每个配置项：位置、默认值、范围、生效方式 |
| **③ 验证** | `tests/` | 可复现的命令或数字，不接受"已测试通过" |

### 设计文档最小骨架

```markdown
# <模块> 设计文档
> 状态：vX.Y.Z 已上线 / 本文与代码同步维护

## 1. 目标与非目标        ← 非目标比目标重要（防止范围蔓延）
## 2. 架构（图 + 职责边界）
## 3. 数据模型（可执行 DDL，含注释与索引）
## 4. 主流程（时序/步骤，标出失败分支）
## 5. 关键算法或判定口径（公式、阈值、为什么这么定）
## 6. 权限模型（谁能看什么，落点在哪行代码/SQL）
## 7. 配置项（指向 CONFIGURATION.md）
## 8. 运维手册（改了参数怎么生效、挂了怎么查）
## 9. 已知限制（诚实清单 + 什么时候处理）   ← 最容易被省略，也最有用
## 10. 演进路线
## 11. 关键决策记录（决策 / 理由 / 反例）
```

---

## 4. 什么时候必须更新文档

| 触发 | 必须更新 |
|---|---|
| 新增表/字段 | 设计文档数据模型章节 + Alembic 迁移 |
| 新增配置项 | `CONFIGURATION.md` 对应章节 + `.env.example` 注释 |
| 新增接口 | 设计文档流程章节 |
| 改判定口径（阈值、公式） | 设计文档并写清为什么改 |
| 改权限规则 | 设计文档 + 单测 |
| 换依赖/换存储 | ADR 新增一篇 |

---

## 5. 一句话标准

> **新人只读 `QUICKSTART` + `CONFIGURATION` + 对应模块设计文档，就能跑起来并改对一处配置。**
> 做不到，就是这份文档还没写完。
