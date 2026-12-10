# 企业 AI 中枢 · 架构设计（HLD）

> 定位：这不是"又一个 AI 应用"，是**全公司 AI 调用的必经之路 + 质量与成本的事实中心**。
> 本文只定"骨头"：职责边界、数据契约、不变量、演进路线。
> 具体实现可以随场景调整，但**不变量不许破**。

---

## 一、背景：2026 年企业建 AI 平台（早期多叫 Agent 平台）的共性失败

年初一波企业建 Agent 平台，一年后能说清"值不值"的很少。失败不是模型不行，是**把治理当补丁**：

| 共性做法 | 一年后的问题 |
|---|---|
| 先做"能对话"，监控/评测/成本事后加 | 数据模型没留位置，事后只能看日志、无法归因 |
| 各业务各自接模型、各自管 Key | 账单分散，没人说得清花了多少、花在哪 |
| 只统计调用次数和 token | 答不上"每个成功任务多少钱"（token ≠ 价值） |
| 没有版本概念 | 改了提示词，好了还是坏了，只能凭感觉 |
| 出问题靠人肉翻日志 | 定位一次故障 2-4 小时，无法沉淀规则 |
| 评测做成"跑分演示" | 分数好看但不影响任何发布决策 |

**根因**：这些能力需要"数据从一开始就带维度"。事后补，补的是报表；一开始设计，才是能力。

所以本文的第一原则是：

> **每一次 AI 调用，从第一天起就必须是可归因的（谁/什么应用/哪个版本/多久/多少钱/成没成/为什么）。**

---

## 二、中枢的职责边界

```
           ┌─────────────────────────────────────────────┐
  入口层    │ 网页 · IDE/API · 外部系统 · 定时任务          │
           └──────────────────┬──────────────────────────┘
                              ▼
           ┌─────────────────────────────────────────────┐
  治理层    │ 身份 · 授权 · 配额 · 计量 · 审计 · 内容留存   │  ← 平台的地基
           └──────────────────┬──────────────────────────┘
                              ▼
           ┌─────────────────────────────────────────────┐
  执行层    │ 单/多 Agent 编排 · 工具(MCP) · 模型路由 · 会话 │  ← 可以外包给 Dify
           └──────────────────┬──────────────────────────┘
                              ▼
           ┌─────────────────────────────────────────────┐
  质量层    │ 链路 · 信号 · 评测 · 成本 · 异常 · 改进闭环   │  ← 中枢的价值所在
           └─────────────────────────────────────────────┘
```

**四条边界（写死在架构里，不随场景改）**：

1. **任何 AI 调用必须经过治理层**——不过网关的调用等于黑账（外部系统直连模型 → 无配额/无审计/无链路）。
2. **执行层可替换**——自研编排、Dify、LangGraph 都允许，但**都必须向治理层报同一种事件**。
3. **质量层只读事实表**——不双写、不另存一份真相（否则必然与事实不一致）。
4. **中枢不碰业务写库**——只调业务系统的对外 API（不许直连对方数据库）。

---

## 三、六大能力：做成结构，而不是功能

### 3.1 稳定性：靠"隔离"而不是靠"扛"

| 机制 | 结构位置 | 效果 |
|---|---|---|
| 舱壁（bulkhead） | 每个下游/厂商独立并发池 | 一类调用打满不影响其它类 |
| 熔断 | 厂商级、工具级 | 上游挂了 → 快速失败，不占连接/线程 |
| 退避重试 | 仅幂等调用（GET/查询类） | 抖动自愈；写操作绝不自动重试 |
| 降级 | 模型别名链（strong → flash） | 大模型不可用仍能出答案，响应里标明降级 |
| 守护 | 进程级 | 崩了 6-8 秒回来（已实现） |
| 备份 | 数据级 | 出事能恢复（未实现） |

**结构要点**：这些必须在**统一的调用出口**实现一次，而不是每个 Agent 各写一遍。
我们现在 `Semaphore 0 处 / 熔断 0 处`，等于所有 Agent 共用一根裸管。

### 3.2 监控流程：一个事件契约，而不是一堆埋点

所有调用（聊天 / 工具 / 工作流 / 检索）产出**同一张事实表**的一行：

```
call_event(
  trace_id, span_id, parent_span_id,
  org_id, user_id, app_id, agent_version,      ← 归因维度（缺一不可）
  entry,                                        ← web/api/ide/dify/scheduler
  kind,                                         ← llm/tool/retrieval/workflow
  target,                                       ← 模型名 / 工具名
  status,                                       ← ok/error/denied/timeout/degraded
  error_class,                                  ← 首因分类（见 3.5）
  latency_ms, prompt_tokens, completion_tokens, cost_micro,
  started_at
)
```

**监控流程 = 三个固定动作**（不靠人记得做）：

```
① 采集   调用天然产生事件（不额外埋点）
② 聚合   每 1 分钟滚动：QPS / P95 / 错误率 / 成本 —— 按 组织×应用×版本×模型
③ 处置   超过阈值 → 告警事件 → 推送（钉钉/企微）→ 记录"谁处理了、怎么处理"
```

**关键**：告警不是"发个消息"，是**一条有责任人、有状态（open/ack/closed）的记录**，否则告警会退化成人人静音的噪音。

### 3.3 测评：Agent 版本 + 门禁，而不是跑分

```
Agent 应用 = 名称 + 场景 + 数据域
Agent 版本 = 提示词 + 工具集 + 模型 + 参数 + 知识库版本（不可变快照）
```

**没有版本，就没有"变好了还是变坏了"，只有感觉。**

发布流程固定三条门禁：

```
① 回归集必过    该 Agent 的 golden set（问题/期望工具/答案要点/红线用例）
② 关键指标不退化  成功率、工具选择正确率、P95、单位成本 不劣于上一版
③ 结果留档      哪个版本、什么时候、谁批的、差在哪
```

评测判定分层（成本从低到高，按需组合）：

| 层 | 方法 | 适用 |
|---|---|---|
| L1 规则 | 期望工具命中、必填字段合规、答案含关键实体 | 每次提交都跑（秒级、零成本） |
| L2 事实 | 答案与工具返回是否一致（防止编造） | 每次提交都跑 |
| L3 裁判 | LLM-as-judge 打分（相关性/完整性/口吻） | 发布前跑（有成本） |
| L4 人工 | 抽样盲评（每周 10 条） | 校准 L3 的可信度 |

### 3.4 成本：三层归因 + 单位成本

```
第一层 组织/部门   —— 谁在花（预算归属）
第二层 应用        —— 哪个 Agent 在花（值不值）
第三层 个人        —— 谁在用（配额与异常检测）
```

**核心指标不是"token 数"，是单位成本：**

```
单位成本 = 总花费 / 成功任务数
例：采购助手 3,200 元 / 420 次成功 = 7.6 元一次
    摘要助手   800 元 / 15,000 次    = 0.05 元一次
```

有了单位成本，才能回答老板唯一关心的问题：**"这东西该不该继续投"**。
也才能发现异常：某天单位成本突然翻倍 → 一定是重试变多或换了贵模型。

### 3.5 异常在哪里：三层定位 + 首因分类

```
第一层 入口异常   登录失败、429 超额、403 无权限        → 治理问题
第二层 执行异常   工具 5xx/超时/参数不合法、模型 429/超时 → 集成问题
第三层 质量异常   答非所问、编造、绕路、重问             → 提示词/工具描述问题
```

每层只回答一个问题，**不允许混在一起看**。这就是"首因分类"（error_class）：

```
auth_denied / quota_exceeded / upstream_timeout / upstream_5xx /
bad_args / tool_not_found / empty_result / model_refused /
hallucination_suspect / loop_detected / degraded
```

有了 error_class，异常自动聚类成"Top 5 问题"，而不是 1 万条日志。

### 3.6 如何做得更好：闭环，不是口号

```
信号  →  归因  →  动作  →  验证
 │        │        │        │
 │        │        │        └─ 同一评测集重跑，指标必须改善
 │        │        └────────── 改提示词/工具描述/schema/模型/加缓存
 │        └─────────────────── error_class + 意图标签 + 工具链
 └──────────────────────────── 每轮对话派生 6 个信号（见下表）
```

**六个信号**（全部可从事实表派生，不需要用户点按钮）：

| 信号 | 判定 | 指向的优化 |
|---|---|---|
| 工具空结果率 | `empty_result` 占比 | 工具描述、参数 schema |
| 重问率 | 相邻两轮语义相似 | 提示词、答案结构 |
| 重复调用率 | 同会话同工具同参数 ≥2 | 记忆回灌、缓存 |
| 分工返工率 | 多 Agent 同角色重复/复核否决 | planner 能力边界 |
| 长尾步骤 | 按 kind+target 的 P95 | 换模型、加缓存、超时 |
| 单位成本漂移 | 单位成本环比 | 重试、模型选型 |

---

## 四、数据模型（HLD → LLD）

### 4.1 ER 总览

```
users ─┬─< sessions ─< messages
       ├─< llm_usage ──> model_entries ──> model_vendors
       └─< api_keys

agents(应用) ─< agent_versions(不可变快照)
     │                │
     │                └─< eval_cases(回归集)
     │                └─< eval_runs ─< eval_results
     └─< deployments(哪个版本在哪个环境生效)

audit_logs / runs / run_steps / external_spans   ← 既有事实表（链路）
turn_signals                                     ← 派生层（每轮质量信号）
feedback                                         ← 用户显式反馈
alert_rules ─< alert_events                      ← 告警有状态、有责任人
```

### 4.2 新增表 DDL（MySQL 8.0）

```sql
-- ① Agent 应用（稳定标识，不随版本变）
CREATE TABLE cx_eap_agents (
  id            VARCHAR(64)  NOT NULL COMMENT '应用 ID（ag_ 前缀）',
  name          VARCHAR(96)  NOT NULL COMMENT '应用名（唯一）',
  scene         VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '场景/业务域，如 purchase',
  data_domain   VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '数据域（部门隔离用）',
  owner_user_id VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '负责人（告警发给谁）',
  enabled       TINYINT(1)   NOT NULL DEFAULT 1,
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_agents_name (name),
  KEY ix_agents_scene (scene)
) COMMENT='Agent 应用：监控与评测的归因主体';

-- ② Agent 版本（不可变：改任何配置都产生新版本）
CREATE TABLE cx_eap_agent_versions (
  id            VARCHAR(64)  NOT NULL COMMENT '版本 ID（av_ 前缀）',
  agent_id      VARCHAR(64)  NOT NULL,
  version_no    INT          NOT NULL COMMENT '版本号，自增',
  prompt        MEDIUMTEXT   NOT NULL COMMENT '系统提示词全文',
  tools_json    JSON         NOT NULL COMMENT '工具集快照（名称+版本+描述hash）',
  model_id      VARCHAR(96)  NOT NULL DEFAULT '' COMMENT '默认模型',
  params_json   JSON         NOT NULL COMMENT 'temperature/max_tokens/超时等',
  kb_version    VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '知识库版本（有 RAG 时）',
  status        VARCHAR(16)  NOT NULL DEFAULT 'draft' COMMENT 'draft/canary/active/retired',
  created_by    VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_agent_version (agent_id, version_no),
  KEY ix_agent_versions_status (agent_id, status)
) COMMENT='Agent 版本快照：一切对比的前提';

-- ③ 部署（哪个版本在生效）
CREATE TABLE cx_eap_agent_deployments (
  id          BIGINT       NOT NULL AUTO_INCREMENT,
  agent_id    VARCHAR(64)  NOT NULL,
  version_id  VARCHAR(64)  NOT NULL,
  env         VARCHAR(16)  NOT NULL COMMENT 'dev/staging/prod',
  traffic_pct INT          NOT NULL DEFAULT 100 COMMENT '灰度比例',
  deployed_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_deploy_agent_env (agent_id, env)
) COMMENT='部署记录：支持灰度与回滚';

-- ④ 评测集（回归集）
CREATE TABLE cx_eap_eval_cases (
  id            BIGINT       NOT NULL AUTO_INCREMENT,
  agent_id      VARCHAR(64)  NOT NULL,
  name          VARCHAR(128) NOT NULL,
  input         TEXT         NOT NULL COMMENT '用户输入',
  expect_tools  JSON         NOT NULL COMMENT '期望调用的工具（可空=不限制）',
  expect_points JSON         NOT NULL COMMENT '答案必须覆盖的要点/实体',
  forbid        JSON         NOT NULL COMMENT '红线：不许出现的内容（如编造单号）',
  tags          JSON         NOT NULL COMMENT '分类标签（意图/难度）',
  enabled       TINYINT(1)   NOT NULL DEFAULT 1,
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_eval_cases_agent (agent_id, enabled)
) COMMENT='评测用例：发布门禁的判据';

-- ⑤ 评测运行
CREATE TABLE cx_eap_eval_runs (
  id          VARCHAR(64)  NOT NULL COMMENT '运行 ID（er_ 前缀）',
  agent_id    VARCHAR(64)  NOT NULL,
  version_id  VARCHAR(64)  NOT NULL,
  baseline_id VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '对比基线运行',
  total       INT          NOT NULL DEFAULT 0,
  passed      INT          NOT NULL DEFAULT 0,
  tool_acc    FLOAT        NOT NULL DEFAULT 0 COMMENT '工具选择正确率',
  point_cov   FLOAT        NOT NULL DEFAULT 0 COMMENT '答案要点覆盖率',
  p95_ms      INT          NOT NULL DEFAULT 0,
  cost_micro  BIGINT       NOT NULL DEFAULT 0,
  status      VARCHAR(16)  NOT NULL DEFAULT 'running' COMMENT 'running/done/failed',
  created_by  VARCHAR(64)  NOT NULL DEFAULT '',
  created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_eval_runs_agent (agent_id, created_at)
) COMMENT='一次评测运行（对应一个版本）';

-- ⑥ 评测明细
CREATE TABLE cx_eap_eval_results (
  id         BIGINT      NOT NULL AUTO_INCREMENT,
  run_id     VARCHAR(64) NOT NULL,
  case_id    BIGINT      NOT NULL,
  trace_id   VARCHAR(32) NOT NULL DEFAULT '' COMMENT '可点进链路回放',
  ok         TINYINT(1)  NOT NULL DEFAULT 0,
  tool_ok    TINYINT(1)  NOT NULL DEFAULT 0,
  point_hit  FLOAT       NOT NULL DEFAULT 0,
  judge_score FLOAT      NOT NULL DEFAULT 0 COMMENT 'LLM 裁判分（0-5）',
  latency_ms INT         NOT NULL DEFAULT 0,
  cost_micro BIGINT      NOT NULL DEFAULT 0,
  fail_reason VARCHAR(64) NOT NULL DEFAULT '' COMMENT 'error_class 或规则名',
  answer     MEDIUMTEXT  NOT NULL COMMENT '实际输出（脱敏后）',
  PRIMARY KEY (id),
  KEY ix_eval_results_run (run_id),
  KEY ix_eval_results_trace (trace_id)
) COMMENT='评测明细：每条用例的结果与失败原因';

-- ⑦ 每轮质量信号（派生，可重算）
CREATE TABLE cx_eap_turn_signals (
  id             BIGINT      NOT NULL AUTO_INCREMENT,
  trace_id       VARCHAR(32) NOT NULL,
  session_id     VARCHAR(64) NOT NULL DEFAULT '',
  agent_id       VARCHAR(64) NOT NULL DEFAULT '',
  agent_version  VARCHAR(64) NOT NULL DEFAULT '',
  user_id        VARCHAR(64) NOT NULL DEFAULT '',
  intent         VARCHAR(64) NOT NULL DEFAULT '' COMMENT '意图标签（聚类/分类）',
  tools_used     JSON        NOT NULL COMMENT '本轮工具链',
  tool_error_cnt INT         NOT NULL DEFAULT 0,
  empty_result   TINYINT(1)  NOT NULL DEFAULT 0,
  repeated_call  TINYINT(1)  NOT NULL DEFAULT 0,
  reasked        TINYINT(1)  NOT NULL DEFAULT 0 COMMENT '与上一轮语义重复',
  turns          INT         NOT NULL DEFAULT 1,
  latency_ms     INT         NOT NULL DEFAULT 0,
  tokens         INT         NOT NULL DEFAULT 0,
  cost_micro     BIGINT      NOT NULL DEFAULT 0,
  outcome        VARCHAR(16) NOT NULL DEFAULT 'ok' COMMENT 'ok/degraded/error',
  error_class    VARCHAR(32) NOT NULL DEFAULT '',
  created_at     DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_turn_trace (trace_id),
  KEY ix_turn_agent_time (agent_id, created_at),
  KEY ix_turn_class (error_class, created_at)
) COMMENT='每轮派生信号：优化点清单的数据来源';

-- ⑧ 用户反馈
CREATE TABLE cx_eap_feedback (
  id         BIGINT      NOT NULL AUTO_INCREMENT,
  trace_id   VARCHAR(32) NOT NULL,
  session_id VARCHAR(64) NOT NULL DEFAULT '',
  user_id    VARCHAR(64) NOT NULL DEFAULT '',
  agent_id   VARCHAR(64) NOT NULL DEFAULT '',
  rating     SMALLINT    NOT NULL COMMENT '1 有用 / -1 无用',
  reason     VARCHAR(32) NOT NULL DEFAULT '' COMMENT 'wrong/incomplete/slow/unsafe/other',
  comment    VARCHAR(500) NOT NULL DEFAULT '',
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_feedback_trace_user (trace_id, user_id),
  KEY ix_feedback_agent_time (agent_id, created_at)
) COMMENT='显式反馈：最便宜且最可信的质量信号';

-- ⑨ 告警规则
CREATE TABLE cx_eap_alert_rules (
  id          VARCHAR(64) NOT NULL COMMENT '规则 ID',
  name        VARCHAR(96) NOT NULL,
  scope       VARCHAR(16) NOT NULL COMMENT 'global/agent/model/tool',
  scope_id    VARCHAR(64) NOT NULL DEFAULT '' COMMENT '配合 scope 的实体 ID',
  metric      VARCHAR(32) NOT NULL COMMENT 'error_rate/p95_ms/qps/cost_per_success',
  op          VARCHAR(4)  NOT NULL COMMENT 'gt/lt',
  threshold   FLOAT       NOT NULL,
  window_min  INT         NOT NULL DEFAULT 5,
  silence_min INT         NOT NULL DEFAULT 30 COMMENT '同规则静默期（防轰炸）',
  notify      JSON        NOT NULL COMMENT '接收人/渠道',
  enabled     TINYINT(1)  NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  KEY ix_alert_rules_enabled (enabled)
) COMMENT='告警规则：阈值 + 静默 + 接收人';

-- ⑩ 告警事件（有状态、有责任人）
CREATE TABLE cx_eap_alert_events (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  rule_id     VARCHAR(64) NOT NULL,
  scope_id    VARCHAR(64) NOT NULL DEFAULT '',
  metric_value FLOAT      NOT NULL,
  severity    VARCHAR(8)  NOT NULL DEFAULT 'warn' COMMENT 'warn/critical',
  status      VARCHAR(8)  NOT NULL DEFAULT 'open' COMMENT 'open/ack/closed',
  notified_to VARCHAR(500) NOT NULL DEFAULT '',
  acked_by    VARCHAR(64) NOT NULL DEFAULT '',
  acked_at    DATETIME    NULL,
  closed_at   DATETIME    NULL,
  detail      JSON        NOT NULL COMMENT '触发时的取样数据',
  created_at  DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_alert_events_status (status, created_at),
  KEY ix_alert_events_rule (rule_id, created_at)
) COMMENT='告警事件：不是消息，是可追踪的工单';
```

### 4.3 数据流

```
① 调用时（热路径，异步、失败不影响主流程）
   网关/编排 → 计量 + 审计 + call_event → llm_usage / audit_logs

② 每轮结束（派生，可重跑）
   messages + run_steps + llm_usage + feedback
        → turn_signals（意图/工具链/重问/异常/成本）
        → 失败则打 error_class

③ 每分钟（聚合）
   turn_signals → 指标视图 → 与 alert_rules 比对 → alert_events → 推送

④ 发布前（门禁）
   eval_cases × agent_version → eval_runs → eval_results
        → 与 baseline 比较 → 通过/拦截

⑤ 优化时（闭环）
   alert_events / turn_signals 排序 → 归因 → 改配置 → 新版本 → 重跑 ④
```

---

## 五、不变量（违反即架构破功）

| # | 不变量 | 为什么 |
|---|---|---|
| 1 | 每次 AI 调用都有 `trace_id` + `app_id` + `agent_version` | 缺一个维度，事后无法归因 |
| 2 | Agent 配置不可变：任何改动产生新版本 | 没有版本 = 无法对比、无法回滚 |
| 3 | 事实表是唯一真相；信号/指标只派生不双写 | 双写必然不一致 |
| 4 | 成本与内容分表 | 生命周期不同（长期 vs 90 天） |
| 5 | 写操作不自动重试 | 避免重复下单/重复发信 |
| 6 | 模型调用必须有并发上限与熔断 | 否则上游抖动会拖垮全站 |
| 7 | 告警必须有状态与责任人 | 否则退化成人人静音的噪音 |
| 8 | 评测必须可回放：同一版本 + 同一用例 = 同一流程 | 否则对比无意义 |
| 9 | 权限码由代码定义，界面只能分配 | 避免配置出越权 |
| 10 | 审计只增不改，永不删除 | 删了就失去审计意义 |
| 11 | 审计/用量/内容三张表**永不挂 CASCADE 外键** | 挂上就会"删用户连带删审计"，是合规灾难 |
| 12 | 用户与会话一律软删（disabled/archived），不做物理删除 | 硬删会产生孤儿；软删才能回溯 |
| 13 | 逻辑外键（无 FK 的引用）必须有巡检兜底 | 约定只存在人脑里 = 迟早失效 |

---

## 六、现状差距（对照实测基线 v0.35.0）

| 能力 | 现状 | 差距 |
|---|---|---|
| 稳定性 | 守护 ✅ / 超时 ✅ | **并发上限、熔断、重试、降级全无** |
| 监控 | Prometheus + `/metrics` ✅ / 链路 ✅ | 无监控页、无告警规则、无聚合视图 |
| 测评 | 无 | 全部缺（含 Agent 版本概念） |
| 成本 | token 计量 + 配额拦截 ✅ | 无金额（无单价）、无单位成本、无应用归因 |
| 异常 | 链路可查 ✅ | 无 error_class、无聚类、无首因 |
| 改进 | 无 | 无信号层、无反馈、无闭环 |

规模基线：29 张业务表 / 107 端点 / 266 测试 / 35 项能力中 5 项完整。

---

## 七、演进路线（架构先行，实现可裁剪）

### 阶段一：把"事实"补全（1 周内）
```
+ agents / agent_versions / deployments   （版本是一切对比的前提）
+ turn_signals / feedback                 （优化点的数据来源）
+ call_event 维度补全（app_id/agent_version/error_class）
验收：任取一条会话，能回答"谁、哪个应用、哪个版本、多久、多少钱、成没成、为什么"
```

### 阶段二：把"看见"做实（1 周）
```
+ 监控页（QPS/P95/错误率/单位成本，按 应用×版本×模型）
+ 告警规则 + 事件（有状态、有责任人）+ 钉钉推送
验收：人为制造一次上游 5xx，30 秒内收到告警，并能点进链路定位
```

### 阶段三：把"证明"做硬（2 周）
```
+ 评测集（每个应用 ≥20 条，含红线用例）
+ eval runner + 与基线对比 + 发布门禁
验收：改一次提示词，能给出"哪些用例变好、哪些变差、差多少"
```

### 阶段四：把"改进"做顺（2 周）
```
+ 优化点清单页（Top 问题 × 归因 × 建议动作）
+ 会话意图聚类（告诉你该建什么能力）
验收：每周自动产出 5 条"值得做的优化"，且做完能验证
```

### 阶段五：把"中枢"做深（按需）
```
知识层（RAG，带数据域过滤）· 多 Agent 灰度 · 成本预算到部门
```

---

## 八、明确不做（架构层面拒绝）

| 不做 | 理由 |
|---|---|
| 自研 workflow 编排器 | Dify/LangGraph 已够；中枢的价值不在画布 |
| 把评测做成"跑分演示" | 不影响发布决策的分数没有意义 |
| 用 Grafana 当产品监控页 | 运营同学不会用；Grafana 是给 SRE 的补充 |
| 无版本的"在线调提示词" | 改了不知道好坏，等于赌博 |
| 只统计 token 不统计单位成本 | 老板只关心"一次成功任务多少钱" |
| 多租户 SaaS 计费 | 与"公司内部中枢"是两种产品 |
| **异地/对象存储备份**（延后） | 用户裁决：现阶段不做重运维。**触发条件见下** |
| **微服务拆分 / 多副本**（延后） | 用户裁决：等整体架构可用后再做细粒度拆分与正确部署 |

---

## 九、一句话

**中枢不是"能对话的系统"，是"所有 AI 调用都必须留下可归因的事实，并且这些事实能驱动优化"的系统。**

模型会换、编排会换、业务会变——**事实契约和不变量不该变**。这就是"架构走在前面"的意思。

---

## 十、透明度契约（Transparency Contract）

> "一切都是透明、可追溯的" —— 这条不是口号，要能被判定。
> 判定方式只有一个：**任取一条结论，能不能倒查到底层证据**。

### 10.1 先把"透明"拆成五层（混在一起谈就会变成空话）

| 层 | 要回答的问题 | 谁关心 | 现状 |
|---|---|---|---|
| L1 调用透明 | 谁、什么时候、调了什么、花了多少、成没成 | IT/财务 | 🟡 有链路与计量，缺应用/版本维度 |
| L2 决策透明 | **为什么**这么答、为什么调这个工具、为什么被拒绝 | 业务/审计 | ❌ 只有"做了什么"，没有"为什么" |
| L3 数据透明 | 用了哪些数据、来自哪个系统、是否越权 | 合规/安全 | ❌ 无数据谱系；`data_scope` 未生效 |
| L4 变更透明 | 提示词/工具/模型什么时候改的、谁改的、谁批的 | 管理者 | ❌ 无版本、无配置变更审计 |
| L5 使用者透明 | 用户能否知道"为什么拒绝我""记住了我什么""我的数据去哪了" | 员工 | ❌ 完全空白 |

**现在的状态：L1 半通，L2–L5 没做。** 而"赋能企业"恰恰卡在 L2/L5 —— 员工不信、管理者不敢放权。

### 10.2 可追溯 = 一条完整的证据链（六段，缺一段就断）

```
用户提问
  → ① 会话与身份       session_id / user_id / org / data_domain
  → ② 生效版本         agent_id + agent_version（提示词/工具集/模型快照）
  → ③ 检索与工具       调了谁、入参、返回、耗时、是否空结果
  → ④ 模型调用         厂商/模型/参数/token/耗时/是否降级
  → ⑤ 决策理由         为什么选这个工具、为什么给这个答案（一句话理由）
  → ⑥ 结果与反馈       输出、用户评价、是否重问、是否被审批拦截
```

**回放能力**：`②版本 + ③④的原始入参` 必须足以重跑一次——
这是"可追溯"和"能复盘"的分界线。现在的障碍是：没有 ②，内容只留 90 天。

### 10.3 必须补的三个结构点（其余都是展示问题）

**① 版本快照（已在阶段一计划）**
没有版本，"当时用的是哪版提示词"永远答不出。

**② 决策理由（新增，最便宜也最有价值）**
`run_steps` 现在记 `args/result`，但没记**为什么**。加一列即可：

```sql
ALTER TABLE cx_eap_run_steps
  ADD COLUMN rationale VARCHAR(500) NOT NULL DEFAULT ''
  COMMENT '这一步的理由：为什么选这个工具/为什么这么分工（模型自述或规则生成）';
```

规则：**每一步必须能一句话解释自己**。解释不出来的步骤，本身就是要优化的点。

**③ 配置变更审计（新增）**
谁改了提示词、谁改了配额、谁给了权限——现在的 `audit_logs` 只覆盖业务动作，不覆盖**配置动作**。

```sql
CREATE TABLE cx_eap_config_audit (
  id         BIGINT      NOT NULL AUTO_INCREMENT,
  actor      VARCHAR(64) NOT NULL COMMENT '操作人',
  action     VARCHAR(48) NOT NULL COMMENT 'agent.version.publish / quota.update / role.grant …',
  target     VARCHAR(96) NOT NULL COMMENT '对象类型:ID',
  before     JSON        NOT NULL COMMENT '变更前快照（敏感字段脱敏）',
  after      JSON        NOT NULL COMMENT '变更后快照',
  reason     VARCHAR(300) NOT NULL DEFAULT '' COMMENT '变更原因（必填项由界面强制）',
  trace_id   VARCHAR(32) NOT NULL DEFAULT '',
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_cfg_audit_target (target, created_at),
  KEY ix_cfg_audit_actor (actor, created_at)
) COMMENT='配置变更审计：透明度的地基，只增不改';
```

**④ 数据谱系（和 L3 相关）**

```sql
CREATE TABLE cx_eap_data_access (
  id         BIGINT      NOT NULL AUTO_INCREMENT,
  trace_id   VARCHAR(32) NOT NULL,
  user_id    VARCHAR(64) NOT NULL DEFAULT '',
  system     VARCHAR(32) NOT NULL COMMENT 'ifs/srm/oms/wms',
  object     VARCHAR(64) NOT NULL COMMENT '对象类型，如 purchase_order',
  object_ids JSON        NOT NULL COMMENT '读到的业务对象 ID 列表（不含业务内容）',
  data_domain VARCHAR(64) NOT NULL DEFAULT '' COMMENT '命中的数据域',
  decision   VARCHAR(16) NOT NULL DEFAULT 'allow' COMMENT 'allow/deny（越权被拦）',
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_data_access_trace (trace_id),
  KEY ix_data_access_obj (system, object, created_at)
) COMMENT='数据谱系：谁在哪次对话里读了哪些业务对象（不存内容，只存 ID）';
```

**注意**：只记 `object_ids`，不记业务内容——这样既能回答"他有没有查过不该查的单"，又不会变成第二个业务库。

### 10.4 透明 vs 隐私：必须写死取舍规则

透明不是"全都留"，否则要么爆存储、要么泄隐私。规则：

| 对象 | 保留 | 形态 | 理由 |
|---|---|---|---|
| 审计/配置变更 | **永久**，只增不改 | 结构化 | 合规证据 |
| 数据谱系（对象 ID） | 180 天 | 只存 ID | 能查"读过什么"，不复制业务数据 |
| 模型输入输出 | 90 天 | 截断 2000 字 + 脱敏 | 排障够用，泄密面小 |
| 链路与指标 | 长期 | 聚合 | 趋势与归因 |
| 决策理由 | 永久 | 一句话 | 复盘的核心证据 |

**"谁在什么情况下能看内容"也要可审计**：查看他人 prompt/回答必须留一条 `audit_logs(kind=content.view)`。
**能看用量**和**能看别人问了什么**，是两个权限（已实现 `admin:trace:content`）。

### 10.5 面向使用者的三个透明界面（L5，决定员工敢不敢用）

```
①「这次为什么拒绝我」
   403 的具体原因（缺哪个权限 / 超出哪个数据域 / 配额超额）+ 找谁申请

②「系统记住了我什么」
   列出与我相关的长期记忆条目，逐条可删（合规要求，也是信任的来源）

③「我的数据去了哪」
   本次对话读了哪些系统的哪些对象（从 data_access 表渲染，不含内容）
```

这三屏不是"锦上添花"，是**企业内部推广的阻力来源**：员工不怕 AI 笨，怕的是"我不知道它把我的东西给谁看了"。

### 10.6 新增不变量（接前面的 10 条，编号 11–14）

| # | 不变量 | 为什么 |
|---|---|---|
| 11 | 每个决策步骤必须能给出 `rationale`（一句话理由） | 解释不出来的步骤就是待优化点 |
| 12 | 任何配置变更必须留 `config_audit`（谁/前后/原因） | 没有它，"透明"只覆盖业务不覆盖管理 |
| 13 | 查看他人内容必须留痕（`content.view`） | 透明机制本身也要被监督 |
| 14 | 数据访问只记对象 ID，不复制业务内容 | 避免中枢变成第二个业务库 |

### 10.7 验收：一条"追溯演练"（写进 CI 前的手工脚本）

任取一条真实回答，按顺序回答下面 7 个问题；**任何一问答不出，即架构未达标**：

```
1. 谁问的？（user_id / 部门 / 数据域）
2. 当时生效的是哪个 Agent 版本？提示词原文是什么？
3. 调了哪些工具？入参是什么？返回了什么？为什么选它？
4. 用的哪个模型？多少 token？多久？有没有降级？
5. 这条回答花了多少钱？算在谁头上？
6. 读过哪些业务对象？有没有越权尝试？
7. 用户满意吗？有没有重问？
```

现在的差距：**第 2、3（为什么）、5（金额）、6 答不出**。

### 10.8 一句话

**透明不是"给人看日志"，是"任何一条结论都能倒查到证据，并且看证据这件事本身也被记录"。**
做到这一层，平台才敢往业务里放——因为出了事，能说清是谁、在什么时候、基于什么、做了什么。

---

## 十一、成熟度模型：从"能用"到"可进化"

> 行业正在从"第一阶段：做一个 Agent 平台"进入
> "**第二阶段：做一个可审计的 Agent 平台**"。
> 这个判断是对的，但要防止把"可审计"做成"多留日志"——那只是 L1。

### 11.1 四个阶段（每个阶段有明确的准入门槛）

| 阶段 | 一句话 | 判定标准（做到了才算） | 谁在推 |
|---|---|---|---|
| **P1 能用** | 能对话、能调工具、能交付结论 | 一条真实业务链路端到端跑通，业务方愿意每天用 | 业务部门 |
| **P2 可管** | 知道谁在用、花了多少、能不能拦 | 超额能拦（不只是统计）、权限可配、每笔消耗可归因到人 | IT / 财务 |
| **P3 可审** | 每个结论都能倒查到证据 | 七问全答（见 10.7）；配置变更可追；查看内容本身留痕 | 内审 / 合规 / 安全 |
| **P4 可证** | 能证明"变好了"和"值这个钱" | 有版本、有回归集、有发布门禁；单位成本与成功率可对比 | 管理者 / 董事会 |
| **P5 可进化** | 优化由数据驱动，不靠拍脑袋 | 每周自动产出 Top 优化项，且做完能被同一评测集验证 | 平台团队 |

**多数企业的现状**：P1 做得很热闹，P2 半通（能统计不能拦），P3 刚开始（留日志），P4/P5 没碰。
**我们现在**：P2 基本通（配额拦截 + 归因），P3 差证据链第 2/5/6 段，P4/P5 空白。

### 11.2 为什么现在集体转向"可审"

| 触发因素 | 表现 |
|---|---|
| 试点转生产 | 从 10 人试用变成 3 个部门 300 人，出问题要能定位 |
| 账单上桌 | 财务问"这 8 万花在哪"，只有 token 数答不上来 |
| 内审介入 | "AI 给出的采购建议，依据是什么？谁批的？" |
| 事故驱动 | 一次编造单号/越权查询，管理层要求"可解释、可追责" |
| 外部要求 | 客户/供应商开始问"你们用 AI 处理我的数据，怎么保证不泄露" |

### 11.3 "可审计"的准确含义：审计对象是**决策**，不是日志

```
✗ 错的理解：把 prompt 和回答存下来 = 可审计
✓ 正的理解：给定任何一个结论，能重建当时的决策现场
              （谁、什么版本、看到什么数据、为什么这么选、谁批的）
```

三个不同受众要的证据不一样：

| 受众 | 他们要的证据 | 对应章节 |
|---|---|---|
| 内审 / 合规 | 决策链完整、配置变更可追、越权尝试有记录 | 10.2 / 10.3 |
| 业务负责人 | 这个 Agent 靠不靠谱、错在哪、改了有没有变好 | P4 评测 |
| 外部客户 / 监管 | 我的数据被谁、为什么、在什么授权下使用 | 10.4 / L5 界面 |

### 11.4 过度审计的代价（必须提前定规则）

审计不是越多越好，否则平台会被自己拖死：

| 风险 | 规则 |
|---|---|
| 存储爆炸 | 内容 90 天 + 截断 + 脱敏；只长期留"决策理由/对象 ID" |
| 性能拖累 | 审计与内容写入走独立事务 + 异步，失败不影响主流程 |
| 隐私反噬 | 数据谱系只记 ID 不记内容；查看他人内容必须留痕 |
| 责任泛化 | 每条告警/审计事件必须有 owner，没有 owner 的记录等于没人看 |

### 11.5 越过每条线需要什么（对应到我们的路线）

| 跨越 | 缺什么 | 我们的计划 |
|---|---|---|
| P2 → P3 | 版本快照、决策理由、配置审计、数据谱系 | 阶段一（已定） |
| P3 → P4 | 评测集、eval runner、发布门禁、单位成本 | 阶段三 |
| P4 → P5 | 信号层聚合、优化点清单、验证闭环 | 阶段二 + 四 |

### 11.6 一句话

**P1 卖的是"AI 能干活"，P3 卖的是"出事说得清"，P4 卖的是"值得继续投"。**
企业愿意为后两者付钱，而它们恰好都不是模型能力，是**架构承诺**。

### 11.7 已确认的延后项：ACP（IDE 入口）

> 决策（2026-10-29，用户）：**方向认可，本期不做，后期迭代时再补。**
> 记在这里是为了避免"下次重新论证一遍"。

**ACP 是什么**：Agent Client Protocol，Zed / OpenCode 等编辑器用 stdio JSON-RPC 调用外部 Agent。
Octop 做了双向（既能被 IDE 调，也能委派给 Claude Code）。

**为什么现在不做（三个理由）**

1. **它是薄适配器，不是新能力**
   ```
   ACP(stdio JSON-RPC)  ──映射──►  我们的 /v1/chat (SSE)
   initialize / session·new / session·prompt / session·update / permission
   ```
   主体逻辑一行都不用改，只是把协议语义翻译成现有的 chat 流。
   估计 200~300 行 + 一个 CLI 子命令，不构成架构风险。

2. **它的价值依赖两件还没做完的事**
   - **会话与身份**：ACP 客户端不知道我们的 user/org，必须先有稳定的会话契约
   - **工具授权**：IDE 里发起的工具调用要能落到"谁批的、能不能执行"，依赖现有 RBAC + 风险闸门
   这两件属于证据链（阶段一）范畴 —— 先把它们做实，ACP 才不是"能连但不敢用"。

3. **入口已经有一个**
   Anthropic 兼容入口（`/v1/messages`）已经让 Claude Code 能用本平台；
   ACP 是**增量入口**，不是**唯一入口**，晚做不损失现有能力。

**将来做的时候，验收标准先写在这里**

```
① `eap acp --agent <id>` 起一个 stdio ACP server
② Zed 里能选择本平台作为 agent，一轮对话可用
③ IDE 触发的每次工具调用，在链路里可查（trace 贯穿，不新建一条链）
④ 权限不足时，IDE 侧看到的是明确原因（而不是"工具不存在"）
⑤ 会话归属正确：IDE 里的对话进的是同一个人的会话列表，可审计
```

**优先级位置**：排在"证据链 → 监控告警 → 评测"之后，与"IM 入口（钉钉/企微）"同级竞争。
如果只能选一个，**先 IM 后 ACP**：企业用户 90% 时间在 IM，IDE 只覆盖研发。

### 11.8 已确认的延后项：异地备份与微服务拆分

> 决策（2026-10-29，用户）：**现阶段不做重运维，等整体架构可用后再做服务细腻拆分与正确部署。**

**现状与风险（如实记录，不粉饰）**

```
备份目前只在本机 backups/ 目录
  → 磁盘坏 / 机器丢 = 数据库与备份一起消失
  → 这是"已知限制"，不是"已解决"
```

**为什么现在可以接受**

1. 当前是单机、单用户试用阶段，数据可从 IFS/Dify 与人工重新录入恢复大部分
2. 备份机制本身（dump + 密钥 + 校验 + 恢复演练）已就绪 —— 加异地只是**加一条复制命令**，不是重构
3. 过早引入对象存储/多副本，会让"改一行代码要看三处配置"

**触发条件（满足任一就必须补）**

```
① 平台进入多人日常使用（≥10 人）        → 加异机/共享目录备份
② 平台承载不可重建的数据（人工录入、审批记录）→ 加对象存储（OSS/COS）+ 版本保留
③ 对外提供服务（客户/供应商可访问）      → 加多副本 + 反代 + HTTPS
④ 单表数据量 > 500 万行或日调用 > 5 万次  → 考虑读写分离/归档，而不是先拆微服务
```

**将来补的时候怎么做（成本预判，避免高估）**

```
异地备份   scripts/backup.py --out \\nas\eap-backups   （已支持，加一条 schtasks 即可）
          或 ossutil/coscli 同步 backups/ → 一个 30 行脚本
微服务    优先按"读多写少"拆：观测查询、评测执行；
          治理主干（网关/配额/审计）必须在一起，拆开就会出现跨服务事务与对账
```

---

## 十二、知识层（RAG）实现要点

> 完整设计（数据模型 DDL / 流程 / 算法 / 权限 / 运维 / 已知限制）见
> **[KNOWLEDGE-BASE.md](KNOWLEDGE-BASE.md)**；配置项清单见 **[CONFIGURATION.md](CONFIGURATION.md)**。
> 本节只保留"为什么这么设计"的取舍，不复制细节（避免两处腐烂）。

> v0.39.0 落地。这一层最容易做成"演示很酷、生产很难用"，所以先说清取舍。

### 12.1 三个刻意选择

| 选择 | 不这么做的后果 |
|---|---|
| **先按 Markdown 标题分节，再按句子累积切片** | 硬切固定字数会把"适用范围"和"审批流程"切进同一块，检索出来的片段前言不搭后语 |
| **中文检索用 MySQL FULLTEXT(nGram)，不依赖向量库** | 没配 embedding 的企业整块不可用；而 nGram 对中文制度类文本已经够准 |
| **切片带标题路径（`制度 / 2. 退货时限`）** | 回答里给不出可核对的出处，业务不敢信 |

### 12.2 数据模型

```
cx_eap_kb_bases    知识库（可见范围 / 数据域 / 切片参数）
  └ cx_eap_kb_docs 文档（原文 + 内容哈希去重）
      └ cx_eap_kb_chunks 切片（FULLTEXT nGram + 可选 embedding）
```

**没有外键**（与全库口径一致）：删库时按"切片 → 文档 → 库"顺序手工删，
顺序写死在 `delete_base` 里，巡检脚本（`check_integrity.py`）兜底。

### 12.3 检索评分

```
score = FULLTEXT 相关性归一化 + 0.25 ×（命中词出现在小节标题）
```

标题加权是必要的：制度类文档里"退货时限"这种词经常只在标题出现，
正文写的是"7 日内"。实测三个问题（退货几天 / 跨境多长 / 多少钱要审批）
正确小节都排第一。

### 12.4 权限（先严后松）

```
private         → 只有创建者
data_domain 非空 → 暂时只对管理员开放（部门数据域映射还没接）
org             → 所有登录用户
```

宁可先严：知识库最容易出的问题不是"搜不到"，是"搜到了不该看的"。

### 12.5 给模型的接口

MCP 工具 `kb.search(query, base_ids?, top_k?)`，只读、风险等级 read。
工具描述里明确写了"回答内部规定相关问题前先调用本工具，不要编造条款"——
实测模型会主动调用两次（分别查"一般订单"和"跨境订单"），并在答案里给出章节出处。

### 12.6 四项补完（v0.40.0）

| 能力 | 做法 | 关键取舍 |
|---|---|---|
| **向量检索** | FTS 召回 → 余弦重排（`weight` 可配，默认 0.6 仍是全文为主） | 没配 embedding 就**自动降级**，不假装有向量 |
| **PDF / Word** | pymupdf + python-docx；Word 标题还原成 Markdown 标题、表格转文本 | 解析失败给人话原因（加密/扫描件/旧版 .doc） |
| **重建切片** | 按当前 chunk_size 重切整库 + 重算向量 | 改参数**必须**重建，接口直接返回 `needs_rebuild` |
| **文档级权限** | `cx_eap_kb_docs.restricted_roles`（角色编码列表，空=继承库） | 与 JWT 里的 roles 同口径（存编码不存 id） |

**embedding 配置已改为界面可配（v0.41.0）**

```
系统 → 运行时保护 → 向量检索
  ☑ 启用向量检索    权重 0.5（0=纯全文 / 1=纯向量）
  Base URL / 模型 / API Key（加密入库，只回末 4 位）
  [测试连接] → 直接告诉你通不通、多少维
```

存 `cx_eap_runtime_config(key='embedding')`，**5 秒热生效**，不重启；
Key 用 `SecretBox` 加密，接口只回 `****7d82`。

**关键机制：向量补召回（不只是重排）**

只做重排的话，候选来自全文检索——用户问"货物退回去的期限是多久"，
正文里没有"退货"这个词，全文零命中，向量再准也没机会参与。
所以：**全文命中不足时，用向量在库内扫一遍补候选**（上限 2000 片、相似度门槛 0.30）。

实测四条纯语义问法，正确小节全部排第一：

```
货物退回去的期限是多久      → 2. 退货时限   vec 0.721
供应商把东西送错了多久处理   → 2. 退货时限   vec 0.679
违约金最高能罚多少          → 违约与索赔    vec 0.677
付款账期几天               → 付款条件      vec 0.747
```

**.env 直配（也支持，适合容器化部署）**

```
# 方式一：直接给端点
EAP_EMBEDDING__ENABLED=true
EAP_EMBEDDING__BASE_URL=https://open.bigmodel.cn/api/paas/v4
EAP_EMBEDDING__MODEL=embedding-3
EAP_EMBEDDING__API_KEY=****

# 方式二：复用模型目录里已配好的厂商（不用二次录入 key）
EAP_EMBEDDING__ENABLED=true
EAP_EMBEDDING__VENDOR_ID=mv_xxx
EAP_EMBEDDING__MODEL=embedding-3
```

配好后先跑 `python scripts/check_embedding.py`：它直接告诉你端点通不通、维度多少，
而不是等入库时才发现"静默降级成全文检索"。

### 12.7 两种切片存储（v0.42.0，逐库可选）

| 模式 | 切片存哪 | 每次入库/检索的 token | 用途 |
|---|---|---|---|
| `fulltext` | MySQL（无向量） | **0** | 测试期、关键词类查询、不想花钱 |
| `hybrid` | MySQL（含向量 JSON） | 入库批量 + 检索 1 次 | 默认推荐，召回最好 |
| `vector` | 外部向量库（Qdrant） | 同上，但向量不占 MySQL | 十万级切片、要多实例共享 |

**为什么默认是 `fulltext`**：测试阶段改切片参数会反复重建，每次都调 embedding 是纯浪费。
零 token 模式让"调切片参数"这件事可以随便试。

切换后必须点「重建切片」——`retrieval_mode` 和 `chunk_size` 一样，只对**新入库**生效。

护栏（都实测过）：

```
vector 模式但未配向量库  → 入库照常、检索退化为全文，日志明确告警，不崩
查询向量缓存 15 分钟     → 同一个问题反复问不重复计费
向量库调用失败          → 只用全文结果，不假装正常
```

配置入口：`系统 → 运行时保护`
```
向量检索（embedding）  Base URL / 模型 / Key / 权重 / 测试连接
外部向量库            Qdrant Base URL / 集合 / 维度 / 测试连接
```

### 12.8 两个必须记住的坑

1. **Alembic autogenerate 会删掉"模型里没声明"的索引**
   FULLTEXT 索引必须写进模型的 `__table_args__`（`mysql_prefix="FULLTEXT", mysql_with_parser="ngram"`），
   否则下一次 `--autogenerate` 会生成 `drop_index`，检索报 1191（错误信息与索引无关，极难定位）。

2. **PATCH 模型必须 `extra="forbid"`**
   `chunk_size` 曾不在 `BasePatch` 里，前端传了被 pydantic 静默忽略 →
   用户看到"改了切片参数没变化"。现在写错字段名直接 422。

