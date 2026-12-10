import { useCallback, useEffect, useState } from "react";
import { Bell, BellOff, CheckCircle2, CircleAlert, Loader2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api } from "../api/client";
import type { AlertEventItem, AlertEventList, AlertRuleItem, MetricSummary } from "../api/types";
import { cn } from "../lib/cn";
import { hasPerm } from "../lib/perms";

/** 窗口口径与后端 metrics_api.WINDOWS 对齐 */
const WINDOWS = [
  { v: 60, label: "1 分钟" },
  { v: 300, label: "5 分钟" },
  { v: 900, label: "15 分钟" },
  { v: 3600, label: "1 小时" },
  { v: 86400, label: "24 小时" },
];

const DIM_OPTIONS = [
  { v: "model", label: "模型" },
  { v: "agent", label: "Agent" },
  { v: "agent_version", label: "版本" },
  { v: "app", label: "应用" },
  { v: "vendor", label: "厂商" },
  { v: "error_class", label: "错误分类" },
];

const METRIC_OPTIONS = [
  { v: "error_rate", label: "错误率（0~1）", hint: "如 0.05 = 错误率 5%" },
  { v: "p95_ms", label: "P95 延迟（毫秒）", hint: "如 5000 = 5 秒" },
  { v: "calls_per_min", label: "每分钟调用数", hint: "如 100 = 流量异常放大" },
  { v: "cost_per_call", label: "单次成本（元）", hint: "如 0.5 = 单次超过 5 毛" },
];

function fmtCost(v: number): string {
  if (v === 0) return "0";
  return v >= 1 ? v.toFixed(2) : v.toFixed(4);
}

function fmtPct(v: number): string {
  return `${(v * 100).toFixed(1)}%`;
}

function stateChip(state: AlertEventItem["state"]): { label: string; cls: string } {
  if (state === "open") return { label: "待处理", cls: "bg-red-100 text-red-700" };
  if (state === "ack") return { label: "处理中", cls: "bg-amber-100 text-amber-700" };
  return { label: "已关闭", cls: "bg-emerald-100 text-emerald-700" };
}

export function MonitoringView({
  token,
  permissions,
  onOpenTrace,
}: {
  token: string;
  permissions: string[];
  onOpenTrace?: (traceId: string) => void;
}) {
  const canWrite = hasPerm(permissions, "admin:alert:write");

  const [windowS, setWindowS] = useState(300);
  const [dims, setDims] = useState<string[]>(["model", "agent"]);
  const [summary, setSummary] = useState<MetricSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [rules, setRules] = useState<AlertRuleItem[]>([]);
  const [events, setEvents] = useState<AlertEventList | null>(null);
  const [eventFilter, setEventFilter] = useState<"all" | "open" | "ack" | "closed">("all");
  const [showCreate, setShowCreate] = useState(false);

  const loadSummary = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setSummary(await api.metricsSummary(token, windowS, dims.join(",")));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, windowS, dims]);

  const loadAlerts = useCallback(async () => {
    try {
      const [r, e] = await Promise.all([api.alertRules(token), api.alertEvents(token, "", 100)]);
      setRules(r.rules);
      setEvents(e);
    } catch {
      /* 告警区失败不拖垮指标区 */
    }
  }, [token]);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);
  useEffect(() => {
    void loadAlerts();
    const t = window.setInterval(() => void loadAlerts(), 30_000); // 与引擎评估周期一致
    return () => window.clearInterval(t);
  }, [loadAlerts]);

  const visibleEvents = (events?.events ?? []).filter((e) => eventFilter === "all" || e.state === eventFilter);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      {/* 窗口与维度选择 */}
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <span className="text-xs text-muted-foreground">窗口</span>
        {WINDOWS.map((w) => (
          <button
            type="button"
            key={w.v}
            aria-pressed={windowS === w.v}
            onClick={() => setWindowS(w.v)}
            className={cn("rounded-md px-2.5 py-1 text-xs", windowS === w.v ? "bg-secondary font-medium" : "text-muted-foreground hover:bg-secondary/60")}
          >
            {w.label}
          </button>
        ))}
        <span className="ml-3 text-xs text-muted-foreground">分组</span>
        {DIM_OPTIONS.map((d) => (
          <button
            type="button"
            key={d.v}
            aria-pressed={dims.includes(d.v)}
            onClick={() => setDims((cur) => (cur.includes(d.v) ? cur.filter((x) => x !== d.v) : [...cur, d.v]))}
            className={cn("rounded-md px-2.5 py-1 text-xs", dims.includes(d.v) ? "bg-secondary font-medium" : "text-muted-foreground hover:bg-secondary/60")}
          >
            {d.label}
          </button>
        ))}
        <button
          type="button"
          onClick={() => void loadSummary()}
          className="ml-auto inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs hover:bg-secondary"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> 刷新
        </button>
      </div>

      {error && <div className="px-4 py-2 text-xs text-red-600">{error}</div>}

      {/* 指标卡 */}
      <div className="grid grid-cols-2 gap-3 px-4 py-3 md:grid-cols-5">
        {[
          { label: "调用数", value: String(summary?.totals.calls ?? 0), hint: `QPM ${summary?.totals.calls_per_min ?? 0}` },
          { label: "错误数", value: String(summary?.totals.errors ?? 0), hint: fmtPct(summary?.totals.error_rate ?? 0) },
          { label: "P50 延迟", value: `${summary?.totals.p50_ms ?? 0} ms` },
          { label: "P95 延迟", value: `${summary?.totals.p95_ms ?? 0} ms` },
          { label: "总成本", value: `¥${fmtCost(summary?.totals.cost ?? 0)}`, hint: `单次 ¥${fmtCost(summary?.totals.cost_per_call ?? 0)}` },
        ].map((c) => (
          <div key={c.label} className="rounded-lg border bg-card p-3">
            <div className="text-xs text-muted-foreground">{c.label}</div>
            <div className="mt-1 text-lg font-medium">{c.value}</div>
            {c.hint && <div className="text-xs text-muted-foreground">{c.hint}</div>}
          </div>
        ))}
      </div>
      {summary?.truncated && (
        <div className="px-4 pb-2 text-xs text-amber-600">窗口内数据超过 2 万行，聚合只取最近 2 万行，结果略有低估。</div>
      )}

      {/* 分组表 */}
      <div className="px-4 pb-4">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              {dims.map((d) => (
                <th key={d} className="py-1.5 pr-3">{DIM_OPTIONS.find((o) => o.v === d)?.label ?? d}</th>
              ))}
              <th className="py-1.5 pr-3">调用</th>
              <th className="py-1.5 pr-3">错误率</th>
              <th className="py-1.5 pr-3">P95</th>
              <th className="py-1.5 pr-3">成本</th>
              <th className="py-1.5 pr-3">单次</th>
              <th className="py-1.5 pr-3">错误 Top</th>
            </tr>
          </thead>
          <tbody>
            {(summary?.groups ?? []).slice(0, 50).map((g, i) => (
              <tr key={i} className="border-b last:border-0">
                {dims.map((d) => (
                  <td key={d} className="py-1.5 pr-3 font-medium">{String((g as unknown as Record<string, string>)[d] ?? "-")}</td>
                ))}
                <td className="py-1.5 pr-3">{g.calls}</td>
                <td className={cn("py-1.5 pr-3", g.error_rate >= 0.05 && "text-red-600")}>{fmtPct(g.error_rate)}</td>
                <td className="py-1.5 pr-3">{g.p95_ms} ms</td>
                <td className="py-1.5 pr-3">¥{fmtCost(g.cost)}</td>
                <td className="py-1.5 pr-3">¥{fmtCost(g.cost_per_call)}</td>
                <td className="py-1.5 pr-3 text-muted-foreground">
                  {g.top_errors.map((e) => `${e.code}×${e.count}`).join("、") || "-"}
                </td>
              </tr>
            ))}
            {summary && summary.groups.length === 0 && (
              <tr><td colSpan={dims.length + 6} className="py-4 text-center text-muted-foreground">窗口内没有调用记录</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {/* 告警事件 */}
      <div className="border-t px-4 py-3">
        <div className="mb-2 flex items-center gap-2">
          <CircleAlert className="h-4 w-4 text-muted-foreground" />
          <h3 className="text-sm font-medium">告警事件</h3>
          {events && (
            <span className="text-xs text-muted-foreground">
              待处理 {events.counts.open} · 处理中 {events.counts.ack} · 已关闭 {events.counts.closed}
            </span>
          )}
          <div className="ml-auto flex gap-1">
            {(["all", "open", "ack", "closed"] as const).map((f) => (
              <button
                type="button"
                key={f}
                aria-pressed={eventFilter === f}
                onClick={() => setEventFilter(f)}
                className={cn("rounded-md px-2 py-0.5 text-xs", eventFilter === f ? "bg-secondary font-medium" : "text-muted-foreground")}
              >
                {f === "all" ? "全部" : stateChip(f as AlertEventItem["state"]).label}
              </button>
            ))}
          </div>
        </div>
        <div className="space-y-2">
          {visibleEvents.slice(0, 20).map((e) => (
            <div key={e.id} className="rounded-lg border bg-card p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className={cn("rounded px-1.5 py-0.5 text-xs", stateChip(e.state).cls)}>{stateChip(e.state).label}</span>
                <span className="text-sm font-medium">{e.rule_name}</span>
                <span className="text-xs text-muted-foreground">
                  {e.metric_label} = {e.value}（阈值 {e.threshold}，{e.sample_calls} 次调用 / {e.window_s}s）
                </span>
                <span className="text-xs text-muted-foreground">{e.created_at?.replace("T", " ").slice(0, 19)}</span>
                {e.owner && <span className="text-xs text-muted-foreground">责任人 {e.owner}</span>}
                <div className="ml-auto flex gap-1">
                  {canWrite && e.state === "open" && (
                    <button
                      type="button"
                      onClick={async () => { await api.ackAlertEvent(token, e.id); await loadAlerts(); }}
                      className="rounded-md border px-2 py-0.5 text-xs hover:bg-secondary"
                    >
                      认领
                    </button>
                  )}
                  {canWrite && e.state !== "closed" && (
                    <button
                      type="button"
                      onClick={async () => { await api.closeAlertEvent(token, e.id); await loadAlerts(); }}
                      className="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs hover:bg-secondary"
                    >
                      <CheckCircle2 className="h-3 w-3" /> 关闭
                    </button>
                  )}
                </div>
              </div>
              {e.detail.top_errors && e.detail.top_errors.length > 0 && (
                <div className="mt-1 text-xs text-muted-foreground">
                  错误：{e.detail.top_errors.map((x) => `${x.code}×${x.count}`).join("、")}
                </div>
              )}
              {e.trace_id && onOpenTrace && (
                <button
                  type="button"
                  onClick={() => onOpenTrace(e.trace_id)}
                  className="mt-1 text-xs text-blue-600 hover:underline"
                >
                  查看链路 {e.trace_id}
                </button>
              )}
            </div>
          ))}
          {visibleEvents.length === 0 && (
            <div className="py-3 text-center text-xs text-muted-foreground">没有符合条件的告警事件</div>
          )}
        </div>
      </div>

      {/* 告警规则 */}
      <div className="border-t px-4 py-3">
        <div className="mb-2 flex items-center gap-2">
          <Bell className="h-4 w-4 text-muted-foreground" />
          <h3 className="text-sm font-medium">告警规则</h3>
          {canWrite && (
            <button
              type="button"
              onClick={() => setShowCreate(true)}
              className="ml-auto inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs hover:bg-secondary"
            >
              <Plus className="h-3.5 w-3.5" /> 新建规则
            </button>
          )}
        </div>
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th className="py-1.5 pr-3">名称</th>
              <th className="py-1.5 pr-3">指标</th>
              <th className="py-1.5 pr-3">阈值</th>
              <th className="py-1.5 pr-3">窗口</th>
              <th className="py-1.5 pr-3">最少样本</th>
              <th className="py-1.5 pr-3">推送</th>
              <th className="py-1.5 pr-3">状态</th>
              <th className="py-1.5 pr-3" />
            </tr>
          </thead>
          <tbody>
            {rules.map((r) => (
              <tr key={r.id} className="border-b last:border-0">
                <td className="py-1.5 pr-3 font-medium">{r.name}</td>
                <td className="py-1.5 pr-3">{METRIC_OPTIONS.find((m) => m.v === r.metric)?.label ?? r.metric}</td>
                <td className="py-1.5 pr-3">{r.threshold}</td>
                <td className="py-1.5 pr-3">{r.window_s}s</td>
                <td className="py-1.5 pr-3">{r.min_calls}</td>
                <td className="py-1.5 pr-3">{r.notify ? "钉钉" : "-"}</td>
                <td className="py-1.5 pr-3">
                  {r.enabled ? (
                    <span className="text-emerald-600">启用</span>
                  ) : (
                    <span className="text-muted-foreground">停用</span>
                  )}
                </td>
                <td className="py-1.5 pr-3">
                  {canWrite && (
                    <div className="flex gap-1">
                      <button
                        type="button"
                        onClick={async () => { await api.patchAlertRule(token, r.id, { enabled: !r.enabled }); await loadAlerts(); }}
                        className="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 hover:bg-secondary"
                      >
                        {r.enabled ? <BellOff className="h-3 w-3" /> : <Bell className="h-3 w-3" />}
                        {r.enabled ? "停用" : "启用"}
                      </button>
                      <button
                        type="button"
                        onClick={async () => { await api.deleteAlertRule(token, r.id); await loadAlerts(); }}
                        className="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 hover:bg-secondary"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
            {rules.length === 0 && (
              <tr><td colSpan={8} className="py-3 text-center text-muted-foreground">还没有规则——建议先建一条"错误率 ≥ 10%（5 分钟）"</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {showCreate && (
        <CreateRuleDialog
          token={token}
          onClose={() => setShowCreate(false)}
          onCreated={() => { setShowCreate(false); void loadAlerts(); }}
        />
      )}
    </div>
  );
}

function CreateRuleDialog({
  token,
  onClose,
  onCreated,
}: {
  token: string;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [metric, setMetric] = useState("error_rate");
  const [threshold, setThreshold] = useState("0.1");
  const [windowS, setWindowS] = useState(300);
  const [minCalls, setMinCalls] = useState(5);
  const [notify, setNotify] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const hint = METRIC_OPTIONS.find((m) => m.v === metric)?.hint ?? "";

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      await api.createAlertRule(token, {
        name,
        metric,
        threshold: Number(threshold),
        window_s: windowS,
        min_calls: minCalls,
        notify,
      });
      onCreated();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4" onClick={onClose} role="presentation">
      <div
        className="w-full max-w-md rounded-xl border bg-card p-5 shadow-xl"
        onClick={(ev) => ev.stopPropagation()}
      >
        <h3 className="mb-3 text-sm font-medium">新建告警规则</h3>
        <div className="space-y-3 text-xs">
          <label className="block">
            <span className="text-muted-foreground">规则名</span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="如：DeepSeek 错误率过高"
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5"
            />
          </label>
          <label className="block">
            <span className="text-muted-foreground">指标</span>
            <select value={metric} onChange={(e) => setMetric(e.target.value)} className="mt-1 w-full rounded-md border bg-background px-2 py-1.5">
              {METRIC_OPTIONS.map((m) => (
                <option key={m.v} value={m.v}>{m.label}</option>
              ))}
            </select>
            <span className="text-muted-foreground">{hint}</span>
          </label>
          <div className="grid grid-cols-3 gap-2">
            <label className="block">
              <span className="text-muted-foreground">阈值 ≥</span>
              <input
                value={threshold}
                onChange={(e) => setThreshold(e.target.value)}
                className="mt-1 w-full rounded-md border bg-background px-2 py-1.5"
              />
            </label>
            <label className="block">
              <span className="text-muted-foreground">窗口</span>
              <select value={windowS} onChange={(e) => setWindowS(Number(e.target.value))} className="mt-1 w-full rounded-md border bg-background px-2 py-1.5">
                {WINDOWS.map((w) => (
                  <option key={w.v} value={w.v}>{w.label}</option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="text-muted-foreground">最少样本</span>
              <input
                type="number"
                value={minCalls}
                min={1}
                onChange={(e) => setMinCalls(Number(e.target.value))}
                className="mt-1 w-full rounded-md border bg-background px-2 py-1.5"
              />
            </label>
          </div>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} />
            <span>触发时推送钉钉群机器人（需配置 EAP_DINGTALK__ALERT_WEBHOOK）</span>
          </label>
          {error && <div className="text-red-600">{error}</div>}
          <div className="flex justify-end gap-2 pt-1">
            <button type="button" onClick={onClose} className="rounded-md border px-3 py-1.5 hover:bg-secondary">
              取消
            </button>
            <button
              type="button"
              disabled={busy || !name.trim()}
              onClick={() => void submit()}
              className="inline-flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-primary-foreground disabled:opacity-50"
            >
              {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />} 创建
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
