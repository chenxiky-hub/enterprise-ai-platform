# 模型降级设计（FALLBACK）

> 面向生产的降级方案：分级链 + 能力过滤 + 场景差异化 + deadline 预算 + 会话粘性 + L4 分流。
> 代码：`src/eap/chat/stream_guard.py`（机制）、`fallback.py`（选路）、`stickiness.py`（粘性）、
> `service.py`（编排）、`runtime_config_api.py`（配置与校验）。

## 1. 核心前提：上下文主权在平台

OpenAI 兼容 Chat API 是**无状态**的——"上下文"就是请求里的 `messages` 数组。
会话历史存在平台 MySQL，每轮由网关组装重放。所以切换厂商**不需要迁移上下文**，
只需换 `base_url` + `api_key` + `model` 重放同一份 messages。

会丢的只有厂商侧的 KV cache（性能与成本影响），不是内容。

## 2. 四级降级链

| 级别 | 目标 | 说明 |
|---|---|---|
| L1 | 主模型（如官网 DeepSeek） | 重试 + 熔断 |
| L2 | 同模型的其他部署（如百炼托管的 DS） | 行为差异最小，**首选降级目标** |
| L3 | 跨模型（如智谱 GLM） | 风格与能力不同，工具场景必须先过评测 |
| L4 | 静态兜底 | 仅对话类请求；工具类请求**直接失败** |

L4 文案必须包含"未执行任何业务操作"——给假"已完成"比报错严重得多。

## 3. 六条硬约束

1. **流已吐字，不重试、不降级**：用户已看到半句话，重来会出现重复文字 → 如实报错。
2. **整条链共享 deadline**（`fallback_deadline_s`，默认 30s）：预算不足 2s 不再尝试下一级。
3. **能力矩阵过滤**：带工具的请求绝不切到 `supports_tools=false` 的模型——它不报错，而是编造工具结果。
4. **场景差异化**：对话走 `fallback_chain`，工具请求走 `fallback_chain_tools`（默认只降 L2）。
5. **降级选择跨工具轮保持**：第 1 轮降级后，后续轮沿用降级模型（否则回退主模型会撞上还开着的熔断器）。
6. **会话粘性**：降级过的会话在 `sticky_ttl_s` 内直接用降级模型，避免每轮重付重试延迟；TTL 到期自然回切，回切探测由熔断器半开兜底。

## 4. 可观测性

- SSE 事件 `degraded`：前端气泡显示"降级应答"角标（含降级说明）
- `DONE` 事件：`degraded` / `served_vendor` / `served_model`
- 审计 `chat.turn`：`model`（请求）与 `served_model`（实际）分列，附 `degraded` / `static`
- 指标 `llm_degraded_total{vendor}` + **ALERT 级日志** `ALERT model_degraded ...`（供告警系统按关键字采集）
- 用量记账按**实际服务**的模型入账；静态兜底记为 `static`，不占用主厂商成本

## 5. 配置

`.env`（默认值）→ 数据库运行时配置（5 秒热生效，界面可改）：

```
EAP_CHAT__FALLBACK_CHAIN=["deepseek-chat-bailian","glm-4-plus"]
EAP_CHAT__FALLBACK_CHAIN_TOOLS=["deepseek-chat-bailian"]
EAP_CHAT__FALLBACK_DEADLINE_S=30
EAP_CHAT__STICKY_TTL_S=900
```

保存时**预解析校验**：链上任何 id 不在模型目录中 → 422 并提示可选值。
（写错的模型名如果等真降级那一刻才暴露，等于没有降级。）

## 6. 已知边界（诚实声明）

| 边界 | 影响 | 何时解决 |
|---|---|---|
| 熔断状态是进程内存 | 多实例时各自熔断，A 熔断 B 不知情 | 启用 Redis 时共享 |
| 粘性是进程内存 | 多实例/重启后粘性丢失（只是多付一次重试） | 同上，迁 Redis |
| 无主动探活巡检 | 回切依赖熔断半开 + 粘性 TTL | 多实例前补 |
| 无成本护栏 | 长时间降级可能推高备用厂商账单 | 多实例前补（降级期预算上限 + 告警） |
| 未做混沌演练 | 链路"写完"≠"能切" | 上线前用断网演练验证 |

单机 + 1000 人规模下，前四项都不构成阻塞；它们是多实例演进时的清单。

## 7. 测试

- `tests/unit/test_fallback_chain.py`：链序、deadline、L4 分流、能力过滤、粘性 TTL
- `tests/integration/test_chat_degrade.py`：真实 ChatService 走一遍——degraded 事件、DONE 标注、落库名、第二轮粘性
- `tests/unit/test_resilience.py`：舱壁、熔断、重试、吐字后不重试
