# Agent 版本（agent_versions）设计文档

> 证据链的第 ② 段：**"这次回答用的是哪一版提示词"必须能查。**
> 状态：v0.45.0 已上线。

---

## 1. 目标与非目标

### 目标

1. 任何一次 Agent 执行，都能倒查出**当时生效的提示词、工具白名单、轮数**。
2. 改配置不产生"历史被重新解读"：历史任务按当时的版本解释。
3. 发布/回滚有明确语义，且时间轴线性可审计。

### 非目标

| 不做 | 原因 |
|---|---|
| 灰度发布（按比例分流） | 需要流量分片与统计显著性，当前规模用不上 |
| 版本间自动评测对比 | 依赖评测集（下一步），先把版本打牢 |
| 提示词模板变量化 | 属于模板引擎范畴，先解决"可追溯" |

---

## 2. 数据模型

### 2.1 `cx_eap_agent_versions`

```sql
CREATE TABLE cx_eap_agent_versions (
  id           VARCHAR(64)  NOT NULL COMMENT '版本 ID（agv_agent_vN）',
  agent_name   VARCHAR(64)  NOT NULL COMMENT '所属 Agent',
  version      INTEGER      NOT NULL COMMENT '版本号，从 1 递增',
  snapshot     JSON         NOT NULL COMMENT '行为快照',
  content_hash VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '快照 sha256（去重用）',
  note         VARCHAR(300) NOT NULL DEFAULT '' COMMENT '变更说明',
  status       VARCHAR(16)  NOT NULL DEFAULT 'draft' COMMENT 'draft/published/archived',
  created_by   VARCHAR(64)  NOT NULL DEFAULT '',
  created_at   DATETIME     NOT NULL DEFAULT (now()),
  PRIMARY KEY (id),
  UNIQUE KEY uk_agent_version (agent_name, version),
  KEY ix_agent_version_name (agent_name, version)
);
```

### 2.2 快照内容（只收"影响行为"的字段）

```
display_name / role / description / system_prompt / allowed_tools / max_rounds
```

**不收** `enabled` / `sort_order`——那是运营开关，改了不该产生新版本
（否则"把 Agent 停用一下"也会刷出一个版本，历史很快变成噪声）。

### 2.3 相关列

```
cx_eap_agent_defs.published_version  INTEGER DEFAULT 0   -- 0 = 从未发布
cx_eap_runs.agent_versions           JSON                -- {agent_name: version}
```

---

## 3. 状态机

```
        编辑配置（PATCH）
              │ 自动
              ▼
          ┌────────┐   发布    ┌───────────┐
          │ draft  │─────────► │ published │
          └────────┘           └─────┬─────┘
              │                      │ 发布别的版本
              │                      ▼
              │                 ┌──────────┐
              └────────────────►│ archived │
                                └──────────┘

回滚 = 用旧快照生成 **新版本** → 立刻 published
（不是把指针拨回去：时间轴必须线性，否则"v5 是回滚来的"就说不清）
```

**同一时刻只有一个 `published`**：发布时把所有其他版本置 `archived`。

---

## 4. 运行时语义（最关键的一条）

```
Orchestrator 加载 Agent
  → 查出该 Agent 的 published 快照
  → 有：覆盖 live 行上的行为字段（提示词/工具白名单/轮数）
    无（published_version=0）：用 live 配置，并在 run.agent_versions 里记 0
  → 执行
  → run.agent_versions = {agent_name: version}
```

**为什么运行时不能读 live 行**：读了 live 行，等于"改了提示词以后，
之前跑过的任务按现在的口径被重新解读"——历史不可复现，审计没有意义。

实测样本：

```json
// cx_eap_runs.agent_versions（真实数据）
{"delivery_analyst": 0, "purchase_analyst": 3}
// purchase_analyst 用的是已发布 v3；delivery_analyst 从未发布，故为 0
```

---

## 5. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/admin/agents/{name}/versions` | 版本列表 + 当前生效版本 |
| POST | `/v1/admin/agents/{name}/versions` | 用当前配置生成版本（内容相同则不新建） |
| POST | `.../versions/{v}/publish` | 发布 |
| POST | `.../versions/{v}/rollback` | 回滚（生成新版本并发布） |
| GET | `.../versions/{a}/diff/{b}` | 字段级差异 |

权限：读 `admin:agent:read`，写 `admin:agent:write`；发布/回滚各写一条 `audit_logs`。

---

## 6. 界面

`Agent → 某行 → 🕘 版本`

```
版本列表：版本号 / 状态徽标 / 变更说明 / 时间 / [发布] [回滚到此版] [对比]
顶部：生效中 v3 或 "未发布（运行时用实时配置）"
对比：字段级 before/after（提示词按字段折叠，不整段糊在一起）
```

---

## 7. 运维

```
改了提示词但没生效？  → 只生成了 draft，需要「发布」
发布错了？            → 「回滚到此版」生成新版本，历史保留
想知道某次任务用的哪版？ → 链路详情里看 run.agent_versions
版本太多？            → 目前不自动清理（版本是审计证据，不建议自动删）
```

---

## 8. 已知限制

| 限制 | 影响 | 何时处理 |
|---|---|---|
| 没有 Agent 级的"评测门禁" | 发布前无法自动验证质量 | 接评测集后（下一步） |
| 版本不绑定模型 | 同一版本换模型不影响版本号 | 若要严格复现，需把 model 也纳入快照 |
| 无 diff 的语义层 | 只做字段级字符串对比 | 提示词大改时可读性差，可后续接 LLM 摘要 |
| 未发布 Agent 记 0 | "0" 含义是"未发布"，不是"第一版" | 界面已标注 |

---

## 9. 关键决策

| 决策 | 理由 | 反例 |
|---|---|---|
| 编辑即生成 draft | 证据链靠"自动"，不靠"记得点" | 手动建版本 → 总有人忘，历史就有洞 |
| 回滚生成新版本 | 时间轴线性、可审计 | 指针回退 → "v2 到底是旧版还是回滚版"说不清 |
| 运行时读已发布快照 | 历史可复现 | 读 live 行 → 历史被新配置污染 |
| 快照不含 enabled/sort_order | 运营开关不该刷版本 | 全字段快照 → 版本被噪声淹没 |
| 同内容不新建版本 | 避免"点保存就 +1" | 不去重 → 一天能刷出几十个空版本 |
