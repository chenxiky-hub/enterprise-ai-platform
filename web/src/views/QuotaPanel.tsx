import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Bell, Check, Gauge, Loader2, Pencil, Plus, ShieldAlert, Trash2, X } from "lucide-react";
import { api } from "../api/client";
import type { QuotaAlert, QuotaRule } from "../api/types";
import { cn } from "../lib/cn";

const input =
  "w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20";

const scopeLabel = (s: string) =>
  s === "vendor" ? "厂商" : s === "dept" ? "部门" : s === "app" ? "应用" : "个人";

function Bar({ pct }: { pct: number }) {
  const clamped = Math.min(100, Math.max(0, pct));
  const tone =
    pct >= 100 ? "bg-destructive" : pct >= 80 ? "bg-amber-500" : pct >= 50 ? "bg-brand/70" : "bg-emerald-500";
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
      <div className={cn("h-full transition-all", tone)} style={{ width: `${clamped}%` }} />
    </div>
  );
}

/** 配额与成本告警：厂商级 + 个人级，两级同时生效。 */
export function QuotaPanel({ token, isAdmin }: { token: string; isAdmin: boolean }) {
  const [mine, setMine] = useState<QuotaRule[]>([]);
  const [rules, setRules] = useState<QuotaRule[]>([]);
  const [alerts, setAlerts] = useState<QuotaAlert[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<Partial<QuotaRule> | null>(null);
  const [busy, setBusy] = useState(false);
  const [targets, setTargets] = useState<{ vendors: string[]; users: string[] }>({ vendors: [], users: [] });

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const m = await api.myQuotas(token);
      setMine(m.items);
      if (isAdmin) {
        const r = await api.listQuotas(token);
        setRules(r.items);
        const a = await api.listQuotaAlerts(token, "open");
        setAlerts(a.items);
        setTargets({
          vendors: Array.from(new Set(r.items.filter((x) => x.scope === "vendor").map((x) => x.scope_id))),
          users: Array.from(new Set(r.items.filter((x) => x.scope === "user").map((x) => x.scope_id))),
        });
      }
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, isAdmin]);

  useEffect(() => {
    void load();
  }, [load]);

  async function save() {
    if (!editing) return;
    setBusy(true);
    setErr("");
    try {
      const body = {
        scope: editing.scope ?? "vendor",
        scope_id: (editing.scope_id ?? "").trim(),
        period: editing.period ?? "day",
        token_limit: Number(editing.token_limit ?? 0),
        alert_pcts: editing.alert_pcts?.length ? editing.alert_pcts : [80, 100],
        enabled: editing.enabled ?? true,
        note: editing.note ?? "",
      };
      if (editing.id) await api.updateQuota(token, editing.id, body);
      else await api.createQuota(token, body);
      setEditing(null);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(r: QuotaRule) {
    if (!confirm(`删除「${r.scope_label}」的${r.period === "day" ? "日" : "月"}额度规则？`)) return;
    try {
      await api.deleteQuota(token, r.id);
      await load();
    } catch (e) {
      alert((e as Error).message);
    }
  }

  async function ack(a: QuotaAlert) {
    try {
      await api.ackQuotaAlert(token, a.id);
      await load();
    } catch (e) {
      alert((e as Error).message);
    }
  }

  const fmt = (n: number) => n.toLocaleString("zh-CN");

  return (
    <section className="mt-6 rounded-xl border bg-card">
      <header className="flex items-center gap-2 border-b px-4 py-2.5">
        <Gauge size={14} className="text-brand" />
        <span className="text-[13px] font-semibold">额度与告警</span>
        <span className="text-[11px] text-muted-foreground">厂商级与个人级同时生效，任一超限即拒绝（429）</span>
        {isAdmin && (
          <button
            onClick={() => setEditing({ scope: "vendor", period: "day", token_limit: 1000000, alert_pcts: [80, 100] })}
            className="ml-auto flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] hover:border-brand/40 hover:text-brand"
          >
            <Plus size={11} /> 新建额度
          </button>
        )}
      </header>

      <div className="space-y-4 p-4">
        {loading ? (
          <div className="flex items-center gap-2 text-[12px] text-muted-foreground">
            <Loader2 size={13} className="animate-spin" /> 加载中…
          </div>
        ) : (
          <>
            {err && <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}

            {/* 我的额度 */}
            <div>
              <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">我的额度</div>
              {mine.length === 0 ? (
                <div className="text-[11px] text-muted-foreground">没有设置额度（不限制）</div>
              ) : (
                <div className="space-y-2">
                  {mine.map((r) => (
                    <div key={r.id} className="rounded-lg border p-2.5">
                      <div className="flex items-center gap-2 text-[12px]">
                        <span className="font-medium">{r.scope_label}</span>
                        <span className="rounded bg-muted px-1 text-[10px] text-muted-foreground">
                          {scopeLabel(r.scope)} · {r.period === "day" ? "日" : "月"}
                        </span>
                        {!r.enabled && <span className="text-[10px] text-muted-foreground">已停用</span>}
                        <span className="ml-auto tabular-nums text-muted-foreground">
                          {fmt(r.used_tokens)} / {fmt(r.token_limit)}
                        </span>
                        <span
                          className={cn(
                            "w-12 text-right tabular-nums",
                            r.used_pct >= 100 ? "text-destructive" : r.used_pct >= 80 ? "text-amber-600" : "",
                          )}
                        >
                          {r.used_pct}%
                        </span>
                      </div>
                      <div className="mt-1.5">
                        <Bar pct={r.used_pct} />
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* 管理员：全部规则 */}
            {isAdmin && (
              <div>
                <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">全部规则</div>
                <div className="overflow-hidden rounded-lg border">
                  <table className="w-full text-[11px]">
                    <thead className="bg-muted/40 text-muted-foreground">
                      <tr>
                        <th className="px-2 py-1.5 text-left font-medium">对象</th>
                        <th className="px-2 py-1.5 text-left font-medium">周期</th>
                        <th className="px-2 py-1.5 text-right font-medium">已用 / 上限</th>
                        <th className="px-2 py-1.5 text-right font-medium">比例</th>
                        <th className="px-2 py-1.5 text-right font-medium">估算</th>
                        <th className="px-2 py-1.5" />
                      </tr>
                    </thead>
                    <tbody>
                      {rules.map((r) => (
                        <tr key={r.id} className="border-t">
                          <td className="px-2 py-1.5">
                            <span className="font-medium">{r.scope_label}</span>
                            <span className="ml-1 text-[10px] text-muted-foreground">
                              {scopeLabel(r.scope)}
                            </span>
                          </td>
                          <td className="px-2 py-1.5">{r.period === "day" ? "日" : "月"}</td>
                          <td className="px-2 py-1.5 text-right tabular-nums">
                            {fmt(r.used_tokens)} / {fmt(r.token_limit)}
                          </td>
                          <td
                            className={cn(
                              "px-2 py-1.5 text-right tabular-nums",
                              r.used_pct >= 100 ? "text-destructive" : "",
                            )}
                          >
                            {r.used_pct}%
                          </td>
                          <td className="px-2 py-1.5 text-right tabular-nums text-muted-foreground">
                            ¥{r.used_cost.toFixed(2)}
                          </td>
                          <td className="px-2 py-1.5">
                            <div className="flex items-center justify-end gap-1.5 text-muted-foreground">
                              <button onClick={() => setEditing(r)} title="编辑">
                                <Pencil size={11} />
                              </button>
                              <button onClick={() => void remove(r)} title="删除">
                                <Trash2 size={11} />
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                      {rules.length === 0 && (
                        <tr>
                          <td colSpan={6} className="px-2 py-3 text-center text-muted-foreground">
                            还没有规则 —— 现在等于"不设上限"
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* 告警 */}
            {isAdmin && (
              <div>
                <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
                  <Bell size={11} /> 未处理告警{alerts.length > 0 ? `（${alerts.length}）` : ""}
                </div>
                {alerts.length === 0 ? (
                  <div className="text-[11px] text-muted-foreground">暂无</div>
                ) : (
                  <div className="space-y-1.5">
                    {alerts.map((a) => (
                      <div
                        key={a.id}
                        className={cn(
                          "flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-[11px]",
                          a.level === "block"
                            ? "border-destructive/40 bg-destructive/5"
                            : "border-amber-500/40 bg-amber-500/5",
                        )}
                      >
                        {a.level === "block" ? (
                          <ShieldAlert size={12} className="shrink-0 text-destructive" />
                        ) : (
                          <AlertTriangle size={12} className="shrink-0 text-amber-600" />
                        )}
                        <span className="font-medium">{a.scope_label}</span>
                        <span className="text-muted-foreground">
                          {a.period_key} 达到 {a.threshold_pct}%（
                          {a.limit_cost > 0
                            ? `¥${a.used_cost.toFixed(2)} / ¥${a.limit_cost.toFixed(2)}`
                            : `${fmt(a.used_tokens)} / ${fmt(a.limit_tokens)}`}
                          ）
                        </span>
                        <button
                          onClick={() => void ack(a)}
                          className="ml-auto flex shrink-0 items-center gap-1 text-muted-foreground hover:text-foreground"
                        >
                          <Check size={11} /> 确认
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </div>

      {editing && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={() => setEditing(null)}>
          <div
            className="w-full max-w-md overflow-hidden rounded-xl border bg-card shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="flex items-center gap-2 border-b px-4 py-2.5">
              <span className="text-[13px] font-semibold">{editing.id ? "编辑额度" : "新建额度"}</span>
              <button onClick={() => setEditing(null)} className="ml-auto text-muted-foreground hover:text-foreground">
                <X size={15} />
              </button>
            </header>
            <div className="space-y-3 p-4">
              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="mb-1 block text-[11px] text-muted-foreground">限制对象</span>
                  <select
                    className={input}
                    value={editing.scope ?? "vendor"}
                    disabled={!!editing.id}
                    onChange={(e) => setEditing({ ...editing, scope: e.target.value as QuotaRule["scope"], scope_id: "" })}
                  >
                    <option value="vendor">厂商</option>
                    <option value="user">个人</option>
                  </select>
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] text-muted-foreground">周期</span>
                  <select
                    className={input}
                    value={editing.period ?? "day"}
                    onChange={(e) => setEditing({ ...editing, period: e.target.value as QuotaRule["period"] })}
                  >
                    <option value="day">每日</option>
                    <option value="month">每月</option>
                  </select>
                </label>
              </div>

              <label className="block">
                <span className="mb-1 block text-[11px] text-muted-foreground">
                  {editing.scope === "user" ? "用户 ID（如 u_planner）" : "厂商标识（如 glm / deepseek）"}
                </span>
                <input
                  className={cn(input, editing.id && "opacity-60")}
                  disabled={!!editing.id}
                  value={editing.scope_id ?? ""}
                  onChange={(e) => setEditing({ ...editing, scope_id: e.target.value })}
                  placeholder={editing.scope === "user" ? "u_planner" : "glm"}
                />
                {targets.vendors.length > 0 && editing.scope === "vendor" && (
                  <span className="mt-1 block text-[10px] text-muted-foreground">
                    已有：{targets.vendors.join("、")}
                  </span>
                )}
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] text-muted-foreground">token 上限（0 = 不限制，只告警）</span>
                <input
                  type="number"
                  min={0}
                  className={input}
                  value={editing.token_limit ?? 0}
                  onChange={(e) => setEditing({ ...editing, token_limit: Number(e.target.value) })}
                />
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] text-muted-foreground">告警阈值 %（逗号分隔）</span>
                <input
                  className={input}
                  value={(editing.alert_pcts ?? [80, 100]).join(",")}
                  onChange={(e) =>
                    setEditing({
                      ...editing,
                      alert_pcts: e.target.value
                        .split(/[,，\s]+/)
                        .map((x) => Number(x.trim()))
                        .filter((n) => Number.isFinite(n) && n > 0),
                    })
                  }
                />
                <span className="mt-1 block text-[10px] text-muted-foreground">
                  达到阈值就落一条告警，同一周期同一阈值只报一次
                </span>
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] text-muted-foreground">备注</span>
                <input
                  className={input}
                  value={editing.note ?? ""}
                  onChange={(e) => setEditing({ ...editing, note: e.target.value })}
                  placeholder="为什么设这个额度"
                />
              </label>

              <label className="flex items-center gap-2 text-[12px]">
                <input
                  type="checkbox"
                  checked={editing.enabled ?? true}
                  onChange={(e) => setEditing({ ...editing, enabled: e.target.checked })}
                />
                启用（停用后不拦截，也不告警）
              </label>
            </div>
            <footer className="flex items-center gap-2 border-t px-4 py-2.5">
              <button
                onClick={save}
                disabled={busy || !(editing.scope_id ?? "").trim()}
                className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
              >
                {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} 保存
              </button>
              <span className="text-[10px] text-muted-foreground">保存后立刻生效，并即时评估一次告警</span>
            </footer>
          </div>
        </div>
      )}
    </section>
  );
}
