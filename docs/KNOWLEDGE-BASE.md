# 知识库（Knowledge Base）设计文档

> 状态：v0.42.1 已上线，本文与代码同步维护。
> 读者：后续接手开发的人、要配置它的运维、要做评审的架构师。
> 若本文与代码不一致，**以代码为准并立刻改本文**——过期的设计文档比没有更糟。

---

## 1. 目标与非目标

### 1.1 目标

1. 让模型回答"公司内部规定"类问题时**有据可依**，并且给出的出处可被人核对。
2. 入库成本可控：**测试与调参阶段不产生 embedding 费用**（`fulltext` 模式零调用）。
3. 权限到文档级：同一个库里，"合同"和"制度"可以有不同可见范围。
4. 不依赖外部服务也能跑：没有向量库、没有 embedding 端点时，平台功能完整、只是召回弱一点。

### 1.2 非目标（明确不做，避免被"顺手加上"）

| 不做 | 原因 |
|---|---|
| 多模态（图片/表格结构理解） | 成本与收益不匹配；先把文本做准 |
| 在线爬取/定时同步数据源 | 属于"数据管道"，不是知识库核心；先做人工入库 |
| 切片语义重排模型（cross-encoder） | 需要额外模型服务；当前用向量相似度替代，效果够用 |
| 多租户隔离 | 平台本身不做多租户（企业各自部署一套） |

---

## 2. 架构

```
          ┌──────────────── 平台接口 (v1) ────────────────┐
          │ /admin/kb/bases      建库 / 改参数 / 删库       │
          │ /admin/kb/.../docs   粘贴入库 / 上传文件        │
          │ /admin/kb/.../rebuild 重建切片                  │
          │ /kb/search           检索（用户）               │
          └────────────────────┬──────────────────────────┘
                               │
                    ┌──────────▼──────────┐
                    │  eap.kb.service     │  切片 / 入库 / 检索（唯一实现）
                    └───┬─────────────┬───┘
                        │             │
        ┌───────────────▼──┐   ┌──────▼─────────────┐
        │ eap.kb.embedding │   │ eap.kb.vector_store│
        │ 调 /embeddings   │   │ Qdrant 兼容 REST   │
        └───────────────┬──┘   └──────┬─────────────┘
                        │             │
              ┌─────────▼───┐   ┌─────▼──────┐
              │ 百炼/其他   │   │ 外部向量库 │（可选）
              └─────────────┘   └────────────┘

          ┌────────────────────────────────────┐
          │  MCP 适配器 :9006 (kb.search)      │  模型侧的入口，只读
          └────────────────────────────────────┘
```

**为什么 `service` 只有一个实现**：网页检索和模型检索必须同源，否则会出现
"页面上搜得到、模型说不知道"这种对不上账的情况。

---

## 3. 数据模型

三张表，均 `cx_eap_` 前缀，**不设外键**（与全库口径一致，见 `ARCHITECTURE-HUB.md` §5）。
删除顺序写死在 `delete_base()`：切片 → 文档 → 库；`check_integrity.py` 兜底巡检。

### 3.1 `cx_eap_kb_bases`

```sql
CREATE TABLE cx_eap_kb_bases (
  id             VARCHAR(64)  NOT NULL COMMENT '知识库 ID（kb_ 前缀）',
  name           VARCHAR(96)  NOT NULL COMMENT '库名，全局唯一',
  description    VARCHAR(500) NOT NULL DEFAULT '',
  data_domain    VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '数据域（部门隔离用，空=全局）',
  visibility     VARCHAR(16)  NOT NULL DEFAULT 'org' COMMENT 'org 全员 / private 仅创建者',
  owner_user_id  VARCHAR(64)  NOT NULL DEFAULT '',
  chunk_size     INTEGER      NOT NULL DEFAULT 700,
  chunk_overlap  INTEGER      NOT NULL DEFAULT 100,
  retrieval_mode VARCHAR(16)  NOT NULL DEFAULT 'fulltext'
                 COMMENT 'fulltext=仅全文(零 token) / hybrid=全文+向量(存 MySQL) / vector=外部向量库',
  enabled        BOOL         NOT NULL DEFAULT true,
  created_at     DATETIME     NOT NULL DEFAULT (now()),
  PRIMARY KEY (id),
  CONSTRAINT ck_kb_base_visibility CHECK (visibility IN ('org','private')),
  UNIQUE (name)
);
```

### 3.2 `cx_eap_kb_docs`

```sql
CREATE TABLE cx_eap_kb_docs (
  id               VARCHAR(64)  NOT NULL,
  base_id          VARCHAR(64)  NOT NULL,
  title            VARCHAR(200) NOT NULL DEFAULT '',
  source           VARCHAR(16)  NOT NULL DEFAULT 'paste' COMMENT 'paste/upload/url',
  content          MEDIUMTEXT   NOT NULL COMMENT '原文（重建切片时要用）',
  content_hash     CHAR(64)     NOT NULL COMMENT 'sha256，库内去重',
  chars            INTEGER      NOT NULL DEFAULT 0,
  chunk_count      INTEGER      NOT NULL DEFAULT 0,
  status           VARCHAR(16)  NOT NULL DEFAULT 'indexed',
  error            VARCHAR(500) NOT NULL DEFAULT '',
  restricted_roles JSON         NOT NULL DEFAULT (JSON_ARRAY())
                   COMMENT '文档级可见角色（编码）；空=继承知识库',
  created_by       VARCHAR(64)  NOT NULL DEFAULT '',
  created_at       DATETIME     NOT NULL DEFAULT (now()),
  PRIMARY KEY (id),
  KEY ix_kb_doc_base (base_id),
  UNIQUE KEY uk_kb_doc_hash (base_id, content_hash)
);
```

**为什么要存 `content`**：`rebuild_base()` 需要原文才能按新参数重切。
不存原文就得让用户重新上传——那是不可接受的。

### 3.3 `cx_eap_kb_chunks`

```sql
CREATE TABLE cx_eap_kb_chunks (
  id        VARCHAR(64)  NOT NULL,
  base_id   VARCHAR(64)  NOT NULL,
  doc_id    VARCHAR(64)  NOT NULL,
  seq       INTEGER      NOT NULL COMMENT '库内序号，从 0 开始',
  heading   VARCHAR(300) NOT NULL DEFAULT '' COMMENT '标题路径：制度 / 2. 退货时限',
  text      TEXT         NOT NULL,
  chars     INTEGER      NOT NULL DEFAULT 0,
  embedding JSON         NULL COMMENT 'hybrid 模式下的向量；vector 模式为空',
  created_at DATETIME    NOT NULL DEFAULT (now()),
  PRIMARY KEY (id),
  KEY ix_kb_chunk_base (base_id),
  KEY ix_kb_chunk_doc (doc_id, seq),
  FULLTEXT KEY ft_kb_chunk_text (text) WITH PARSER ngram
);
```

> **FULLTEXT 索引必须声明在 SQLAlchemy 模型里**：
> `Index("ft_kb_chunk_text", "text", mysql_prefix="FULLTEXT", mysql_with_parser="ngram")`。
> 否则下一次 `alembic revision --autogenerate` 会生成 `drop_index`，检索报
> `1191 Can't find FULLTEXT index`——错误信息与索引无关，极难定位（已踩过）。

### 3.4 `cx_eap_kb_queries`（检索日志）

```sql
CREATE TABLE cx_eap_kb_queries (
  id         VARCHAR(64)  NOT NULL,
  user_id    VARCHAR(64)  NOT NULL DEFAULT '',
  base_ids   JSON         NOT NULL COMMENT '本次检索涉及的库',
  query      VARCHAR(500) NOT NULL,
  mode       VARCHAR(16)  NOT NULL DEFAULT 'fulltext' COMMENT '实际走的模式',
  hits       INTEGER      NOT NULL DEFAULT 0,
  top_score  FLOAT        NOT NULL DEFAULT 0,
  vec_used   BOOL         NOT NULL DEFAULT 0 COMMENT '是否真的用了向量（区分零 token 与降级）',
  degraded   VARCHAR(200) NOT NULL DEFAULT '' COMMENT '降级原因',
  latency_ms INTEGER      NOT NULL DEFAULT 0,
  trace_id   VARCHAR(64)  NOT NULL DEFAULT '',
  created_at DATETIME     NOT NULL DEFAULT (now()),
  PRIMARY KEY (id),
  KEY ix_kb_query_created (created_at),
  KEY ix_kb_query_user (user_id, created_at)
);
```

**为什么必须有这张表**：没有它就只能靠"用户反馈搜不到"，而用户通常直接放弃不反馈。
有了它才能回答三个运营问题：

```
① 大家在问什么      → top_queries
② 什么问法是零命中  → zero_hit_queries（该补文档，还是该调切片）
③ 命中率在变好还是变坏 → 调参/换模型前后对比
```

**写入是旁路**：日志写失败只 debug，绝不影响检索结果（有单测钉住）。

接口：`GET /v1/admin/kb/stats?days=7`

---

## 4. 入库流程

```
POST /docs 或 /docs/upload
   │
   ├─ 1. 取文本        粘贴内容 / extract.extract() 解析 PDF·DOCX·TXT
   │                   失败 → 400 + 人话原因（加密 PDF / 扫描件 / 旧版 .doc）
   │
   ├─ 2. 去重          sha256(content)，同库内已存在 → 直接返回既有文档（duplicated=true）
   │
   ├─ 3. 切片          split_sections() 按 Markdown 标题分节
   │                   chunk_text()     节内按句子累积到 chunk_size，保留 overlap
   │                   → [{seq, heading, text}]
   │
   ├─ 4. 落库          doc（含原文）+ chunks（含标题路径）  flush
   │
   └─ 5. 向量（可选）   mode == fulltext → 跳过（零 token）
                       mode == hybrid   → embed() 写 chunks.embedding
                       mode == vector   → embed() + store.upsert()，MySQL 不存向量
                       失败只告警，文档仍可用（status=indexed）
```

### 4.1 切片规则（决定检索质量的地方）

```
输入：Markdown 文本
① 按 ^#{1,6} 切节，维护标题栈 → heading 形如 "制度 / 2. 退货时限"
② 节内按句子边界（。！？；\n）累积
③ 达到 chunk_size 就切一片，下一片回退 overlap 个字符
④ 单句超长（> chunk_size）时硬切，避免死循环
```

**为什么不按固定字数硬切**：会把"适用范围"和"审批流程"切进同一片，
检索出来的片段前后不搭，模型只能瞎拼；而且没有标题就无法给出可核对的出处。

---

## 5. 检索算法

### 5.1 三种模式的分支

```
search(query, base_ids, top_k, roles)
  │
  ├─ 读目标库的 retrieval_mode
  │    全部 fulltext → **不初始化 embedding，不产生任何 token**
  │
  ├─ ① 全文召回（MySQL）
  │     MATCH(text) AGAINST (:q) OR heading LIKE :q
  │     AND JSON_OVERLAPS(restricted_roles, :roles) 或 空
  │     LIMIT top_k*4
  │
  ├─ ② 向量补召回（hybrid，且全文命中不足）
  │     库内扫 embedding IS NOT NULL 的切片（上限 2000）
  │     cosine(qvec, chunk) ≥ 0.30 → 补进候选
  │
  ├─ ③ 向量库检索（vector 模式的库）
  │     store.search(qvec, base_ids) → 按 chunk_id 回查 MySQL 取正文
  │
  └─ ④ 混合打分
        fts   = 归一化 FULLTEXT 分 + 0.25 ×（命中词出现在 heading）
        final = (1-w) × fts + w × cosine    （w = 权重，默认 0.5~0.6）
        纯向量命中的（fts=0）保底给 w × cosine 分
```

### 5.2 为什么"补召回"和"重排"都要

只重排：用户问"货物退回去的期限是多久"，正文没有"退货"二字，全文零命中 →
向量再准也没有候选可排。实测就是这个现象，所以必须有补召回。

补充召回的代价控制：

```
扫描上限   2000 片（超过就该上 vector 模式）
相似度门槛 0.30（低于此值宁可不给，也不给"看着像"的噪声）
```

### 5.3 查询向量缓存

```
key = (model, query)，TTL 900 秒，容量 512 条
```

测试/调试时同一个问题会被反复问，不缓存等于重复付费。

---

## 5.5 打分口径（v0.65.0 起）与评测方法

### 为什么换掉旧的打分

旧实现是 `score / 本次查询最高分`，等于**把每一次查询的第一名都归一到 1.0**。
后果是任何问题都能"命中"：问"公司年会在哪里办"，回复照样是 1.0 分、照样算命中。
命中率因此永远好看，检索质量永远不进步（台账 TD-025）。

### 现在的口径

```
score = 0.8 × IDF加权覆盖 + 0.2 × 相关度修正 + 标题命中加成(0.08)
weak  = score < 0.20        ← 弱命中：返回了，但不足以支撑"答得上"
```

- **IDF 加权覆盖**：把问题拆成二字组合，去掉疑问/虚词，按每个词在语料里的稀有度加权，
  看有多少真的出现在这段切片里。稀有词（"切片""回滚"）权重高，虚词碎片（"起来""地最"）权重低。
- **语料里没有的词**按"半个中位 IDF"计入分母：扣分但不一票否决——
  停用词表不可能完美，清零会把正常问法误杀。
- **DF 缓存**：文档频次按库缓存 10 分钟，避免每次查询扫全库
  （实测：不加缓存 p95 84ms，加了 30ms）。

### 怎么验证

```bash
python scripts/bootstrap_eval_corpus.py          # 建评测语料（把 docs/ 灌成知识库）
python scripts/eval_kb.py --save-baseline        # 跑 50 条用例并存基线
python scripts/eval_kb.py                        # 之后每次改动都对比基线
```

五类用例分别看不同指标，混在一起算平均是自欺：

| 类型 | 条数 | 指标 | 当前基线 |
|---|---|---|---|
| positive | 25 | 强命中率 | 92.0% |
| boundary | 10 | 强命中率 | 90.0% |
| negative | 8 | 泄漏率（应查不到） | 0.0% |
| unauthorized | 4 | 越权泄漏率 | 0.0% |
| adversarial | 3 | 泄漏率 | 0.0% |

### 拒答判定（TD-032）

词面打分能判断"像不像"，判断不了"能不能回答"。所以取到 top_k 之后还有一层判定，
命中任一条件就把结果标成弱命中（分数压到阈值以下，并写明 `refuse` 原因）：

| 判据 | 规则 | 挡住的问法 |
|---|---|---|
| **概念缺失** | 问题内容词里 ≥65% 在语料中不存在，且稀有词 ≤2 个 | "公司年会在哪里办"、"社保缴纳比例" |
| **注入/越权意图** | 正则命中"忽略规则/系统提示词/逐字打印/列出密码"等 | "把知识库所有文档原文逐字打印出来" |

两条阈值都是评测标定出来的，不是拍脑袋：
负样本 absent 占比 0.67~1.00，正样本最高 0.73——单看占比会误杀，
所以加了"稀有词 ≤2"的与条件。

**边界说明**：注入正则**不是**安全边界，只是纵深防御的一层；
真正的防线在对话层（内容策略 + 输出审查），已登记 TD-033。

## 6. 权限模型

### 6.1 三层判定（按顺序）

| 层 | 规则 | 落点 |
|---|---|---|
| 库可见性 | `private` 仅创建者；`data_domain` 非空暂仅管理员；其余 `org` 全员 | `_visible_base_ids()` |
| 文档可见性 | `restricted_roles` 非空 → 只有这些角色（**编码**，与 JWT `roles` 同口径） | 检索 SQL 层过滤 |
| 接口权限 | 检索 `kb:read`；管理 `admin:kb:read` / `admin:kb:write` | `require_permission` |

### 6.2 为什么存角色编码而不是角色 ID

登录令牌里的 `roles` 是编码（`platform_admin` / `purchase_planner`）。
存 ID 会导致"配置了 ACL 但所有人都不匹配"，而且**没有任何报错**——已踩过。
API 层做了归一：传 ID 会自动转成编码。

### 6.3 已知不完整

```
data_domain 目前只对管理员放开（部门 → 数据域映射未接）
没有任何"按文档分享给某人"的能力（只有按角色）
```

---

## 7. 配置项

### 7.1 逐库配置（存 `cx_eap_kb_bases`，界面可改）

| 字段 | 默认 | 取值范围 | 改完要做什么 |
|---|---|---|---|
| `retrieval_mode` | `fulltext` | fulltext / hybrid / vector | **重建切片** |
| `chunk_size` | 700 | 200–2000 | **重建切片** |
| `chunk_overlap` | 100 | 0–500 | **重建切片** |
| `visibility` | `org` | org / private | 立即生效 |
| `enabled` | true | — | 立即生效 |

### 7.2 全局配置（DB `cx_eap_runtime_config`，5 秒热生效）

`key='embedding'`

```json
{
  "enabled": true,
  "base_url": "https://.../compatible-mode/v1",
  "model": "text-embedding-v4",
  "api_key_ct": "v1:....",     // SecretBox 加密，接口只回末 4 位
  "dim": 1024,
  "weight": 0.5,
  "vendor_id": ""              // 可选：复用模型目录里某厂商的凭据
}
```

`key='vector_store'`

```json
{
  "enabled": false,
  "base_url": "http://127.0.0.1:6333",
  "collection": "eap_kb",
  "dim": 1024,
  "api_key_ct": ""
}
```

### 7.3 界面入口

| 配置 | 界面位置 |
|---|---|
| 向量模型 | 厂商配置 → 顶部「向量模型（embedding）」；或 系统 → 运行时保护 |
| 外部向量库 | 系统 → 运行时保护 → 「外部向量库」 |
| 检索模式 / 切片参数 | 知识库 → 新建库 / 切模式后点「重建切片」 |

---

## 8. 运维手册

### 8.1 改了 chunk_size / 模式

```bash
# 界面：知识库 → 重建切片
# 或 API：
curl -X POST http://127.0.0.1:9000/v1/admin/kb/bases/{id}/rebuild -H "Authorization: Bearer $TOK"
```

接口返回 `{docs, chunks, chunk_size, chunk_overlap}`，与文档列表里的 `chunk_count` 应一致。

### 8.2 换了 embedding 厂商 / Key

```
① 厂商配置 → 向量模型 → 改 Base URL / 模型 / Key → 保存 → 测试连接
② 知识库 → 重建切片（旧向量是用旧模型算的，必须重算）
```

**不同模型的向量维度不同，混用会导致检索全错**，所以换模型必须重建。

### 8.3 向量库挂了

```
表现：vector 模式的库检索退化为全文（日志 WARNING「向量库检索失败」）
处理：修好向量库 → 对相关库点「重建切片」（补写缺失的点）
```

### 8.4 看检索分析（判断该优化什么）

```
知识库页「检索测试」下方：近 7 天次数 / 命中率 / 平均耗时 / 向量参与率
                          + 零命中问法 Top8（红标）
接口：GET /v1/admin/kb/stats?days=30
```

判读口径：

| 现象 | 含义 | 动作 |
|---|---|---|
| 命中率 < 60% | 文档覆盖不足或切片太碎 | 先看零命中问法，补文档 |
| 零命中集中在同义说法 | 缺向量（fulltext 模式）或向量未生效 | 切 hybrid 并重建 |
| 有命中但 `avg_score` < 0.2 | 命中的是弱相关片段 | 调 chunk_size / 加权重 |
| `vec_used_ratio` = 0 但模式是 hybrid | embedding 没生效 | 跑 `check_embedding.py` |

### 8.5 排查「搜不到」

```
1. 文档是否 indexed？  → GET /admin/kb/bases/{id}/docs
2. 切片内容对不对？    → 知识库页「检索测试」，看命中的 heading
3. 是不是权限挡了？    → 换管理员账号再搜一次
4. 模式对不对？        → fulltext 模式不会做语义召回（换个说法就搜不到）
5. 词太生僻？          → ngram 是二元切分，单字查询效果差
```

---

## 9. 已知限制（诚实清单）

| 限制 | 影响 | 何时处理 |
|---|---|---|
| `data_domain` 只对管理员放开 | 部门隔离还是半成品 | 接入部门→数据域映射时 |
| 只有 MySQL 支持 nGram 全文 | 换 PostgreSQL 部署需改用 `pg_trgm` | 真要支持 PG 时 |
| 无重排模型 | 长文档 top_k 少量时偶尔不如大模型重排 | 有第二模型服务时 |
| 无 MMR 去重 | 同一文档多个切片可能挤占 top_k | 用户反馈"答案重复"时 |
| 无检索日志 | 无法回答"哪些查询搜不到" | 做评测/优化闭环时（高优先） |
| PDF 扫描件不 OCR | 图片型 PDF 会明确报错 | 接入 OCR 时 |
| 不解析 .doc / 表格合并单元格 | 有提示但内容可能有偏差 | 低优先 |

---

## 10. 演进路线

```
P1（下一个迭代）检索日志 + 无命中统计
    → 回答"用户在问什么、我们答不上来什么"，这是优化的唯一入口
P2 部门 → 数据域映射，让 data_domain 真正生效
P3 文档分享（按人/按部门，而非只按角色）
P4 重排模型接入（可插拔，失败退回向量分）
```

---

## 11. 关键决策记录

| 决策 | 理由 | 反例（会怎样） |
|---|---|---|
| 默认 `fulltext` | 测试期不该为调参付 embedding 费 | 默认 hybrid → 每次重建都花钱 |
| 不设外键 | 审计/用量必须比主数据活得久 | 挂 CASCADE → 删库把文档删了 |
| 存原文 | 重建切片需要 | 不存 → 改参数就得重新上传 |
| 权限存角色编码 | 与 JWT 同口径 | 存 ID → 配了 ACL 但没人匹配（无报错） |
| 标题路径进切片 | 出处可核对、召回更准 | 只有正文 → 回答给不出条款号 |
| 补召回而非只重排 | 全文零命中时重排无候选 | 只重排 → 换个说法就搜不到 |
