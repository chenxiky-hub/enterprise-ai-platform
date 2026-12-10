import { useCallback, useEffect, useMemo, useState } from "react";
import { Coins, RefreshCw } from "lucide-react";
import { api } from "../api/client";
import type { CostBill, QuotaRule } from "../api/types";
import { cn } from "../lib/cn";

const GROUPS = [
  { v: "dept", l: "部门" },
  { v: "agent", l: "Agent" },
  { v: "entry", l: "入口" },
  { v: "model", l: "模型" },
] as const;

const input =
  "rounded-md border bg-background px-2 py-1 text-[12px] outline-none focus:ring-2 focus:ring-brand/20";

function currentMonth() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function recentMonths(n = 6) {
  const out: string[] = [];
  const d = new Date();
  for (let i = 0; i < n; i += 1) {
    out.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
    d.setMonth(d.getMonth() - 1);
  }
  return out;
}

function money(n: number) {
  if (n >= 100) return `¥${n.toFixed(2)}`;
  if (n >= 1) return `¥${n.toFixed(3)}`;
  return `¥${n.toFixed(4)}`;
}

function fmtTokens(n: number) {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

/** 成本账单：一个月的钱按部门/Agent/入口/模型摊开，并支持给部门设月度预算。 */
export function CostBillView({ token }: { token: string }) {
  const [month, setMonth] = useState(currentMonth);
  const [groupBy, setGroupBy] = useState<(typeof GROUPS)[number]["v"]>("dept");
  const [data, setData] = useState<CostBill | null>(null);
  const [budgetMap, setBudgetMap] = useState<Record<string, QuotaRule>>({});
  const [deptIds, setDeptIds] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState<{ key: string; value: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [saving, setSaving] = useState(false);

  const months = useMemo(() => recentMonths(), []);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const bill = await api.costBill(token, month, groupBy);
      setData(bill);
      // 预算与部门列表是"增强信息"：拿不到也不该让账单页整体失败
      const [q, d] = await Promise.all([
        api.listQuotas(token).catch(() => null),
        api.dingtalkDepartments(token).catch(() => null),
      ]);
      const map: Record<string, QuotaRule> = {};
      for (const r of q?.items ?? []) {
        if (r.scope === "dept" && r.period === "month") map[r.scope_id] = r;
      }
      setBudgetMap(map);
      setDeptIds(new Set((d?.items ?? []).map((x) => x.dept_id)));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, month, groupBy]);

  useEffect(() => {
    void load();
  }, [load]);

  async function saveBudget(key: string) {
    if (!editing) return;
    const value = Number(editing.value);
    if (!Number.isFinite(value) || value < 0) {
      setErr("预算需为非负数字（0 表示取消预算）");
      return;
    }
    setSaving(true);
    setErr("");
    try {
      const existing = budgetMap[key];
      if (existing) {
        await api.updateQuota(token, existing.id, { cost_limit: value });
      } else {
        await api.createQuota(token, {
          scope: "dept",
          scope_id: key,
          period: "month",
          cost_limit: value,
          alert_pcts: [80, 100],
          note: "部门月度预算",
        });
      }
      setEditing(null);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const maxDaily = Math.max(1e-9, ...(data?.daily ?? []).map((d) => d.cost));
  const delta = data?.cost_delta ?? null;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-1.5 text-[13px] font-medium">
          <Coins size={14} /> 成本账单
        </div>
        <select className={input} value={month} onChange={(e) => setMonth(e.target.value)}>
          {months.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <div className="flex overflow-hidden rounded-md border">
          {GROUPS.map((g) => (
            <button
              key={g.v}
              type="button"
              onClick={() => setGroupBy(g.v)}
              className={cn(
                "px-2.5 py-1 text-[12px] transition-colors",
                groupBy === g.v ? "bg-secondary font-medium" : "hover:bg-secondary/60",
              )}
            >
              {g.l}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => void load()}
          className="ml-auto flex items-center gap-1 rounded-md border px-2 py-1 text-[12px] hover:bg-secondary"
        >
          <RefreshCw size={12} className={cn(loading && "animate-spin")} /> 刷新
        </button>
      </div>

      {err && <div className="rounded-md border border-destructive/40 bg-destructive/5 px-2.5 py-1.5 text-[12px] text-destructive">{err}</div>}

      <div className="grid grid-cols-2 gap-2 lg:grid-cols-5">
        <div className="rounded-lg border bg-card p-2.5">
          <div className="text-[11px] text-muted-foreground">本月花费</div>
          <div className="mt-0.5 text-[20px] font-semibold tabular-nums">{data ? money(data.totals.cost) : "—"}</div>
          {delta !== null && (
            <div className={cn("text-[11px]", delta > 0 ? "text-red-600" : "text-emerald-600")}>
              环比 {delta > 0 ? "+" : ""}
              {(delta * 100).toFixed(1)}%
            </div>
          )}
        </div>
        <div className="rounded-lg border bg-card p-2.5">
          <div className="text-[11px] text-muted-foreground">调用 / Token</div>
          <div className="mt-0.5 text-[20px] font-semibold tabular-nums">{data ? data.totals.calls : "—"}</div>
          <div className="text-[11px] text-muted-foreground">{data ? fmtTokens(data.totals.tokens) : ""}</div>
        </div>
        <div className="rounded-lg border bg-card p-2.5">
          <div className="text-[11px] text-muted-foreground">缓存命中率</div>
          <div className="mt-0.5 text-[20px] font-semibold tabular-nums">
            {data && data.totals.prompt_tokens ? `${((data.totals.cache_hit_rate ?? 0) * 100).toFixed(1)}%` : "—"}
          </div>
          <div className="text-[11px] text-muted-foreground">
            {data && data.totals.prompt_tokens ? `命中 ${fmtTokens(data.totals.cached_tokens ?? 0)} / 输入 ${fmtTokens(data.totals.prompt_tokens)}` : "暂无输入数据"}
          </div>
        </div>
        <div className="rounded-lg border bg-card p-2.5">
          <div className="text-[11px] text-muted-foreground">未配价笔数</div>
          <div
            className={cn(
              "mt-0.5 text-[20px] font-semibold tabular-nums",
              (data?.totals.unpriced_calls ?? 0) > 0 && "text-amber-600",
            )}
          >
            {data ? data.totals.unpriced_calls : "—"}
          </div>
          <div className="text-[11px] text-muted-foreground">
            {data ? `已配价 ${(data.totals.priced_ratio * 100).toFixed(0)}%` : ""}
          </div>
        </div>
        <div className="rounded-lg border bg-card p-2.5">
          <div className="text-[11px] text-muted-foreground">花在哪（Top 1）</div>
          <div className="mt-0.5 truncate text-[15px] font-medium">{data?.rows[0]?.label ?? "—"}</div>
          <div className="text-[11px] text-muted-foreground">
            {data?.rows[0] ? `${money(data.rows[0].cost)} · ${(data.rows[0].share * 100).toFixed(0)}%` : ""}
          </div>
        </div>
      </div>

      {data && data.daily.length > 0 && (
        <div className="rounded-lg border bg-card p-2.5">
          <div className="mb-1.5 text-[11px] text-muted-foreground">每日花费（{data.month}）</div>
          <div className="flex h-16 items-end gap-[3px]">
            {data.daily.map((d) => (
              <div
                key={d.date}
                title={`${d.date} ${money(d.cost)} / ${d.calls} 次`}
                className="min-w-[4px] flex-1 rounded-sm bg-brand/70"
                style={{ height: `${Math.max(3, (d.cost / maxDaily) * 60)}px` }}
              />
            ))}
          </div>
        </div>
      )}

      <div className="overflow-hidden rounded-lg border bg-card">
        <table className="w-full text-[12px]">
          <thead className="bg-secondary/60 text-[11px] text-muted-foreground">
            <tr>
              <th className="px-3 py-1.5 text-left font-medium">{data?.label ?? "维度"}</th>
              <th className="px-3 py-1.5 text-right font-medium">花费</th>
              <th className="px-3 py-1.5 text-right font-medium">占比</th>
              <th className="px-3 py-1.5 text-right font-medium">调用</th>
              <th className="px-3 py-1.5 text-right font-medium">Token</th>
              <th className="px-3 py-1.5 text-right font-medium">缓存命中</th>
              <th className="px-3 py-1.5 text-right font-medium">未配价</th>
              {groupBy === "dept" && <th className="px-3 py-1.5 text-left font-medium">月度预算</th>}
            </tr>
          </thead>
          <tbody>
            {(data?.rows ?? []).map((r) => {
              const rule = budgetMap[r.key];
              const pct = rule?.cost_limit ? Math.min(999, (r.cost / rule.cost_limit) * 100) : 0;
              const canBudget = groupBy === "dept" && deptIds.has(r.key);
              return (
                <tr key={r.key || "(empty)"} className="border-t">
                  <td className="px-3 py-1.5">{r.label}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums">{money(r.cost)}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums text-muted-foreground">{(r.share * 100).toFixed(1)}%</td>
                  <td className="px-3 py-1.5 text-right tabular-nums">{r.calls}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums text-muted-foreground">{fmtTokens(r.tokens)}</td>
                  <td
                    className="px-3 py-1.5 text-right tabular-nums text-muted-foreground"
                    title={r.prompt_tokens ? `命中 ${fmtTokens(r.cached_tokens ?? 0)} / 输入 ${fmtTokens(r.prompt_tokens)}` : ""}
                  >
                    {r.prompt_tokens ? `${((r.cache_hit_rate ?? 0) * 100).toFixed(0)}%` : "—"}
                  </td>
                  <td className={cn("px-3 py-1.5 text-right tabular-nums", r.unpriced_calls > 0 && "text-amber-600")}>
                    {r.unpriced_calls || "—"}
                  </td>
                  {groupBy === "dept" && (
                    <td className="px-3 py-1.5">
                      {editing?.key === r.key ? (
                        <div className="flex items-center gap-1">
                          <input
                            autoFocus
                            className={cn(input, "w-20")}
                            value={editing.value}
                            onChange={(e) => setEditing({ key: r.key, value: e.target.value })}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") void saveBudget(r.key);
                              if (e.key === "Escape") setEditing(null);
                            }}
                          />
                          <button
                            type="button"
                            disabled={saving}
                            onClick={() => void saveBudget(r.key)}
                            className="rounded border px-1.5 py-0.5 text-[11px] hover:bg-secondary disabled:opacity-50"
                          >
                            {saving ? "保存中…" : "保存"}
                          </button>
                          <button type="button" onClick={() => setEditing(null)} className="text-[11px] text-muted-foreground">
                            取消
                          </button>
                        </div>
                      ) : rule?.cost_limit ? (
                        <div className="flex items-center gap-1.5">
                          <div className="h-1.5 w-16 overflow-hidden rounded-full bg-muted">
                            <div
                              className={cn(
                                "h-full",
                                pct >= 100 ? "bg-destructive" : pct >= 80 ? "bg-amber-500" : "bg-emerald-500",
                              )}
                              style={{ width: `${Math.min(100, pct)}%` }}
                            />
                          </div>
                          <span className={cn("tabular-nums text-[11px]", pct >= 100 && "text-destructive")}>
                            {money(rule.cost_limit)} · {pct.toFixed(0)}%
                          </span>
                          <button
                            type="button"
                            onClick={() => setEditing({ key: r.key, value: String(rule.cost_limit) })}
                            className="text-[11px] text-muted-foreground underline-offset-2 hover:underline"
                          >
                            改
                          </button>
                        </div>
                      ) : canBudget ? (
                        <button
                          type="button"
                          onClick={() => setEditing({ key: r.key, value: "100" })}
                          className="text-[11px] text-muted-foreground underline-offset-2 hover:underline"
                        >
                          设预算
                        </button>
                      ) : (
                        <span className="text-[11px] text-muted-foreground">—</span>
                      )}
                    </td>
                  )}
                </tr>
              );
            })}
            {(data?.rows ?? []).length === 0 && (
              <tr>
                <td colSpan={groupBy === "dept" ? 8 : 7} className="px-3 py-6 text-center text-[12px] text-muted-foreground">
                  {loading ? "加载中…" : "本月还没有调用记录"}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="text-[11px] leading-relaxed text-muted-foreground">
        金额口径：写入时按当时生效价结算（改价不影响历史账单）；未配价的调用计 0 并单独计数。
        缓存命中部分按"缓存命中输入单价"结算（未配置该档的按输入单价，偏高不偏低）；
        峰谷时段暂无法表达，统一取高峰价，属**上限口径**。
        部门按主部门归属，一人多部门不重复计费。
      </div>
    </div>
  );
}
