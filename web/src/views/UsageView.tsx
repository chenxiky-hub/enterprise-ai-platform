import { useCallback, useEffect, useMemo, useState } from "react";
import { RefreshCw, Users, User as UserIcon } from "lucide-react";
import { api } from "../api/client";
import { CostCard } from "./CostCard";
import { QuotaPanel } from "./QuotaPanel";
import type { UsageOverview } from "../api/types";
import { cn } from "../lib/cn";

const RANGES = [7, 30, 90];

function fmt(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

/** 每日用量柱状图（手写 SVG，不引图表库，保持包体与主题一致） */
function DailyBars({ data }: { data: { group: string; tokens: number; calls: number }[] }) {
  const max = Math.max(1, ...data.map((d) => d.tokens));
  if (data.length === 0) return <div className="py-10 text-center text-[11px] text-muted-foreground">暂无数据</div>;
  return (
    <div className="flex h-40 items-end gap-1">
      {data.map((d) => {
        const h = Math.max(2, (d.tokens / max) * 100);
        return (
          <div key={d.group} className="group relative flex flex-1 flex-col items-center justify-end">
            <div
              className="w-full rounded-t bg-brand/70 transition group-hover:bg-brand"
              style={{ height: `${h}%` }}
              title={`${d.group}：${d.tokens} tokens / ${d.calls} 次`}
            />
            <div className="mt-1 h-3 truncate text-[8.5px] text-muted-foreground">
              {d.group.slice(5)}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** 横向条形：用于按模型/客户端/来源分组 */
function Bars({
  data,
  empty = "暂无数据",
}: {
  data: { group: string; tokens: number; calls: number; label?: string }[];
  empty?: string;
}) {
  const max = Math.max(1, ...data.map((d) => d.tokens));
  if (data.length === 0) return <div className="py-8 text-center text-[11px] text-muted-foreground">{empty}</div>;
  return (
    <div className="space-y-1.5">
      {data.slice(0, 8).map((d) => (
        <div key={d.group} className="flex items-center gap-2">
          <div className="w-28 shrink-0 truncate text-[10.5px] text-muted-foreground" title={`${d.label ?? d.group}（${d.group || "-"}）`}>
            {d.label ?? (d.group || "(空)")}
          </div>
          <div className="h-3 flex-1 overflow-hidden rounded bg-secondary">
            <div className="h-full rounded bg-brand/70" style={{ width: `${Math.max(2, (d.tokens / max) * 100)}%` }} />
          </div>
          <div className="w-16 shrink-0 text-right text-[10.5px] tabular-nums">{fmt(d.tokens)}</div>
          <div className="w-12 shrink-0 text-right text-[10px] text-muted-foreground">{d.calls}次</div>
        </div>
      ))}
    </div>
  );
}

export function UsageView({ token, isAdmin }: { token: string; isAdmin: boolean }) {
  const [days, setDays] = useState(30);
  const [all, setAll] = useState(false);
  const [data, setData] = useState<UsageOverview | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = all && isAdmin ? await api.adminUsage(token, days) : await api.myUsage(token, days);
      setData(d);
    } finally {
      setLoading(false);
    }
  }, [token, days, all, isAdmin]);

  useEffect(() => {
    void load();
  }, [load]);

  const avg = useMemo(() => {
    if (!data || data.total_calls === 0) return 0;
    return Math.round(data.total_tokens / data.total_calls);
  }, [data]);

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
      {/* 成本在最上面：回答"花了多少、一次任务多少钱"，比"多少 token"更接近决策 */}
      {isAdmin && (
        <div className="mb-3">
          <CostCard token={token} />
        </div>
      )}
      <div className="mb-3 flex items-center gap-2">
        <div className="text-[13px] font-medium">{all && isAdmin ? "全员用量" : "我的用量"}</div>
        <div className="text-[10.5px] text-muted-foreground">
          {all && isAdmin ? "统计全部成员（含外部接入）" : "仅统计你本人发起的调用"}
        </div>
        {isAdmin && (
          <div className="flex overflow-hidden rounded-md border text-[11px]">
            <button
              onClick={() => setAll(false)}
              className={cn("flex items-center gap-1 px-2 py-1", !all ? "bg-brand text-white" : "text-muted-foreground")}
            >
              <UserIcon size={11} /> 我的
            </button>
            <button
              onClick={() => setAll(true)}
              className={cn("flex items-center gap-1 px-2 py-1", all ? "bg-brand text-white" : "text-muted-foreground")}
            >
              <Users size={11} /> 全员
            </button>
          </div>
        )}
        <div className="ml-auto flex items-center gap-1">
          {RANGES.map((r) => (
            <button
              key={r}
              onClick={() => setDays(r)}
              className={cn(
                "rounded-md border px-2 py-1 text-[11px]",
                days === r ? "border-brand/40 bg-brand/10 text-brand" : "text-muted-foreground hover:bg-secondary",
              )}
            >
              {r} 天
            </button>
          ))}
          <button
            onClick={() => void load()}
            className="ml-1 rounded-md border p-1 text-muted-foreground hover:text-foreground"
            title="刷新"
          >
            <RefreshCw size={12} className={cn(loading && "animate-spin")} />
          </button>
        </div>
      </div>

      {loading && !data && <div className="py-16 text-center text-[12px] text-muted-foreground">加载中…</div>}

      {data && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <div className="rounded-xl border bg-card p-3">
              <div className="text-[10.5px] text-muted-foreground">总 Token</div>
              <div className="mt-0.5 text-[20px] font-semibold tabular-nums">{fmt(data.total_tokens)}</div>
            </div>
            <div className="rounded-xl border bg-card p-3">
              <div className="text-[10.5px] text-muted-foreground">调用次数</div>
              <div className="mt-0.5 text-[20px] font-semibold tabular-nums">{fmt(data.total_calls)}</div>
            </div>
            <div className="rounded-xl border bg-card p-3">
              <div className="text-[10.5px] text-muted-foreground">平均每次</div>
              <div className="mt-0.5 text-[20px] font-semibold tabular-nums">{fmt(avg)}</div>
            </div>
            <div className="rounded-xl border bg-card p-3">
              <div className="text-[10.5px] text-muted-foreground">估算占比</div>
              <div className="mt-0.5 text-[20px] font-semibold tabular-nums">
                {data.total_calls ? Math.round((data.estimated_calls / data.total_calls) * 100) : 0}%
              </div>
            </div>
          </div>

          <div className="mt-3 rounded-xl border bg-card p-3">
            <div className="mb-2 text-[11.5px] font-medium">每日用量</div>
            <DailyBars data={data.by_day} />
          </div>

          <div className="mt-3 grid gap-3 md:grid-cols-2">
            <div className="rounded-xl border bg-card p-3">
              <div className="mb-2 text-[11.5px] font-medium">按模型</div>
              <Bars data={data.by_model} />
            </div>
            <div className="rounded-xl border bg-card p-3">
              <div className="mb-2 text-[11.5px] font-medium">按来源</div>
              <Bars data={data.by_source} />
            </div>
            <div className="rounded-xl border bg-card p-3">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-[11.5px] font-medium">按客户端</span>
                <span className="text-[10.5px] text-muted-foreground">谁在调模型</span>
              </div>
              <Bars data={data.by_client} />
            </div>
            <div className="rounded-xl border bg-card p-3">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-[11.5px] font-medium">按接入 Key</span>
                <span className="text-[10.5px] text-muted-foreground">Dify / Claude Code / Cursor</span>
              </div>
              {data.by_key && data.by_key.length > 0 ? (
                <div className="space-y-1.5">
                  {data.by_key.map((k: { name: string; calls: number; total_tokens: number }) => {
                    const keys = data.by_key ?? [];
                    const max = Math.max(...keys.map((x: { total_tokens: number }) => x.total_tokens), 1);
                    return (
                      <div key={k.name} className="text-[11.5px]">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono">{k.name}</span>
                          <span className="shrink-0 tabular-nums text-muted-foreground">
                            {k.calls} 次 · {(k.total_tokens / 1000).toFixed(1)}k
                          </span>
                        </div>
                        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted">
                          <div
                            className="h-full rounded-full bg-primary/70"
                            style={{ width: `${Math.max(2, (k.total_tokens / max) * 100)}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="text-[11.5px] text-muted-foreground">暂无外部接入用量</div>
              )}
            </div>
            {all && data.by_user && (
              <div className="rounded-xl border bg-card p-3">
                <div className="mb-2 text-[11.5px] font-medium">按人</div>
                <Bars data={data.by_user} />
              </div>
            )}
          </div>
        </>
      )}
      <QuotaPanel token={token} isAdmin={isAdmin} />
    </div>
  );
}
