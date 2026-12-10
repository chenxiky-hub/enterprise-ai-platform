# 成本核算：从"记 0 元"到"能对账"

> 这一页记录一次真实事故：平台上线一个月，账单显示 **¥0.09**，
> 实际用量 8800 万 token、真实成本 **¥179.03**——差三个数量级。

## 1. 事故复盘

```
现象   535 条用量里 519 条 cost = 0，price_id 为空
原因   这些调用发生在价格表建立之前（10-22 ~ 10-29，最早价格是 10-30）
       结算函数 resolve_price() 找不到生效价 → 记 0，且没有任何提示
更深   价格表里还有一条 0.0/0.0 的记录（note 写着 "1"），
       会把任何命中它的调用也算成 0——比"没价格"更危险，因为它伪装成正常结算
```

**为什么没被发现**：账单页只显示"合计 ¥0.09"，没有任何"多少笔未定价"的出口。

## 2. 现在怎么算（四种口径，必须区分）

| 口径 | 定义 | 用途 |
|---|---|---|
| 当时生效价 | `created_at` 之前最近一条价格 | 最准，正常结算走这条 |
| 最早已知价 | 该模型最早的一条价格 | **估算**：早期数据无价可查时用，必须标注 |
| 未定价 | 该模型整个价格表都没有记录 | 保持 0，账单页显示笔数 |
| 补算 | `backfilled_at IS NOT NULL` | 事后修正的历史行，可审计 |

**原则：估算必须露出来。** 账单页会显示"含 N 笔补算（按最早已知价估算）"，
不让人把估算当成当时的结算值。

## 3. 补算工具

```bash
python scripts/backfill_cost.py              # 演算（默认，不写库）
python scripts/backfill_cost.py --apply      # 真正写库
python scripts/backfill_cost.py --days 30    # 只补最近 30 天
python scripts/backfill_cost.py --no-fallback  # 不使用最早已知价（无价即跳过）
```

三条硬规则写在脚本里：

```
① 只补 price_id 为空的行 —— 已结算金额是历史事实，重算等于篡改账单
② 必须写 backfilled_at —— 账单要能区分原始结算与事后估算
③ 默认 dry-run —— 真金白银的动作不该静默执行
```

## 4. 三条防线（都在数据库或接口层，不靠自觉）

```
① 禁止 0/0 价格     POST /v1/admin/model-prices 返回 400
                    "确实免费请不建价格行（无价格即未定价）"
② 同刻唯一           UNIQUE(model_id, effective_from)
                    否则"取最近一条"在同刻两条时结果不确定
③ 未定价可见         /v1/admin/usage/by-app、/by-department 返回
                    unpriced_calls 与 backfilled_calls
```

## 5. 已知限制

```
① 补算用的是"最早已知价"，不是当时的真实价格；对 10-22~10-29 的金额只能算估算值
② 上游没返回 usage 的调用按字符数估算 token（estimated=True），金额同样是估算
③ 缓存命中档已支持（input_cache_per_mtok + cached_tokens，2026-11-26）；峰谷时段、批量折扣仍无法表达（TD-013 剩余半边）
④ 不能导出 Excel：财务对账仍要手工抄（未立项）
```

## 6. 月度账单（迭代 1「能算钱」）

```
GET /v1/admin/cost/bill?month=2026-11&group_by=dept|agent|entry|model|user
```

一道题："这个部门这个月该付多少钱。" 四个要点：

```
① 只认 llm_usage.cost —— 写入时按当时单价结算的事实，不按现价重算
   （否则改一次价，历史部门账单跟着变，对账永远对不上）
② 部门按**主部门**归属 —— 一人多部门不重复计费，否则部门加总会超过总花费
   三级回退：主部门 → 任一关联部门 → users.department 文本（钉钉同步字段）
③ 未配价笔数必须摆在明面上 —— 配了 3 个模型只有 1 个有价时，
   总成本会低得离谱还看起来很正常
④ 上月同口径对比 —— 只有一个数字也能看出趋势；上月为 0 时不编环比
⑤ 缓存命中率 —— totals 与每个维度行都带 cached_tokens / prompt_tokens /
   cache_hit_rate（命中率 = 命中输入 / 总输入）。历史行 cached_tokens=0，
   命中率自动按 0 计，不用迁移历史数据
```

前端入口：**成本**（左侧菜单，与"用量"同级，权限 `menu:usage` /
`admin:quota:read`）。页面上可按维度切换、看每日趋势、给部门内联设预算；
合计卡片含"缓存命中率"，表格含"缓存命中"列。

## 7. 部门预算（只告警，不拦截）

```
scope=dept + period=month + cost_limit（元）   → cx_eap_quota_rules
达标（默认 80% / 100%）→ 落 quota_alert + 推钉钉
```

为什么部门预算**不做硬拦截**：

```
预算被击穿时把整个部门停掉，是把"成本问题"升级成"业务事故"。
硬拦截用 vendor/user 的 token 额度（那是"用量"约束，不是"预算"约束）。
```

告警里带金额快照（`used_cost / limit_cost`），而不是 token：
财务问的是"花了多少钱"，不是"用了多少 token"。

## 8. 价目怎么填

```bash
python scripts/seed_prices.py              # 只打印计划（默认 dry-run）
python scripts/seed_prices.py --apply      # 写入已知单价
python scripts/backfill_cost.py            # 预演历史补算
python scripts/backfill_cost.py --apply    # 补算并标记 backfilled_at
```

内置价目表带**来源与口径**：DeepSeek 自 2026-08-17 起峰谷计价且输入分
「缓存命中/未命中」两档。价格表现有三档单价（输入/缓存命中输入/输出），
命中部分按缓存价结算；峰谷时段仍取高峰价，即**上限口径**——账单会偏高
不会偏低，适合做预算约束。要精确到时段需扩展价格表（见已知限制 ③）。
不知道价格的模型**不写**：无价格即未定价，账单会把它算进"未配价笔数"。
