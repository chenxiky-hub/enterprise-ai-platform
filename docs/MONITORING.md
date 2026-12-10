# 监控与告警（对照 HLD 3.2）

> 对应能力：监控流程 = 采集 → 聚合 → 处置。本文讲"聚合"和"处置"怎么用、怎么配。

## 1. 一句话

指标页回答"**现在**服务正不正常"（分钟级窗口的 QPS/P95/错误率/单位成本），
告警把"不正常"变成**一条有责任人、有状态的记录**（open → ack → closed），
而不是一条看了就沉底的群消息。

## 2. 数据从哪来

唯一事实表 `cx_eap_llm_usage`（一次模型调用一行）：
trace_id / agent / **agent_version** / app_id / 模型 / token / 金额 / latency / status / error_code / **error_class**。
**不需要额外埋点**——对话、编排、Dify、外部 Key 的调用都在这张表里。

首因分类（error_class，HLD 3.5）：失败行按 error_code 自动聚成
`upstream_timeout / upstream_5xx / quota_exceeded / auth_denied / bad_args /
tool_not_found / empty_result / model_refused / loop_detected / degraded / other`。
规则刻意简单可解释（`src/eap/observability/error_class.py`）：它是聚类维度，
不是智能判断。价值：1 万条日志 → Top 5 问题。

口径实现只有一份：`src/eap/observability/window_metrics.py`。
监控页和告警引擎共用它，不会出现"页面 2%、告警 5%"的对不上。

指标定义：

| 指标 | 含义 | 典型阈值 |
|---|---|---|
| `error_rate` | 窗口内 error 占比（0~1） | 0.05~0.1 |
| `p95_ms` | P95 端到端延迟 | 5000~10000 |
| `calls_per_min` | 每分钟调用量 | 按基线 ×2（流量异常） |
| `cost_per_call` | 窗口总成本 ÷ 成功调用数 | 按模型定价定 |

单位成本的分母是**成功调用**：失败也花钱，摊进分母会失真放大。

## 3. 监控页（前端"监控"菜单）

- 窗口切换：1 分钟 / 5 分钟 / 15 分钟 / 1 小时 / 24 小时
- 分组维度：模型 / Agent / **版本** / 应用 / 厂商 / 入口 / **首因分类**（可多选）
- 指标卡 + 分组表；错误率 ≥5% 标红
- 告警事件区：30 秒自动刷新；待处理（open）/ 处理中（ack）/ 已关闭（closed）
- 事件上的"查看链路"直接跳转链路页并定位到 trace

## 4. 告警规则

每条规则 = 指标 + 阈值（≥）+ 窗口 + 最小样本量 + 可选过滤（厂商/模型/Agent/应用）。

两个防误报设计：
- **min_calls**：窗口内调用数不足不评估——凌晨 3 次调用错 1 次不该叫醒任何人
- **去重**：同一规则存在 open/ack 事件时不重复触发；**事件不关掉就不刷屏**。
  所以处理完必须点"关闭"，否则复发也不会再报（这是故意的：关掉 = 处理完）。

## 5. 钉钉推送

配置（环境变量，不入 git）：

```
EAP_DINGTALK__ALERT_WEBHOOK=https://oapi.dingtalk.com/robot/send?access_token=xxx
EAP_DINGTALK__ALERT_SECRET=SECxxxxxxxx        # 加签模式的密钥
```

机器人建在值班群里（加签模式）。没配置时事件照常落库，只少推送——
"没配钉钉"永远不该把告警链路搞挂。

## 6. 引擎

- 跑在平台网关进程里（单机部署下网关唯一，另开进程多一种"引擎没起来"的可能）
- 周期默认 30 秒（`EAP_ALERT__INTERVAL_S`），验收标准即"30 秒内收到告警"
- `EAP_ALERT__ENABLED=0` 可停（测试/排障用）

## 7. 处置流程（值班的人做什么）

1. 收到钉钉推送（或看到事件 open）→ 点"查看链路"定位 → **认领**（ack，记责任人）
2. 处理完（熔断恢复/上游修复）→ **关闭**（closed）
3. 历史事件永不删除：删规则不清事件（rule_name 冗余快照），"上个月为什么熔断过"要能查

## 8. 验收记录（2026-11-18）

集成测试 `tests/integration/test_alerts_api.py::test_acceptance_alert_within_30s`：
建规则 → 灌 10 次调用（6 次上游 5xx）→ 评估循环 1 秒一轮
→ **事件在 30 秒内 open 且带失败 trace_id** → 认领 → 关闭，全程通过。

## 9. 归因接线（M1，2026-11-24）

三条调用链路统一走 `record_usage`，归因维度在唯一写入点落库：

| 链路 | agent | agent_version | error_class |
|---|---|---|---|
| 平台对话（chat） | `platform-gateway` | 0（对话不绑 Agent） | 降级轮=degraded；失败轮按 error_code 自动分类 |
| 多 Agent 编排（orchestrator） | agent 名 | `_load_agents` 的发布快照版本 | 自动分类 |
| 工作流节点（flows） | 节点 config.agent | `published_snapshot` 版本 | 自动分类 |

配套修正：**chat 失败轮从"不记账"改为记账**（status=error + error_code）——
上游可能已计费，且错误没有数据行，首因聚类就是空谈。

验收：`tests/integration/test_attribution.py` —— 任取一条调用答六问
（谁 / 哪个应用 / 哪个版本 / 多久 / 多少钱 / 成没成）。
