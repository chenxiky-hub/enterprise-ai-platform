import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowRight, CheckCircle2, Loader2, MessagesSquare, RefreshCw, Search } from "lucide-react";
import { api } from "../api/client";
import type { TraceDetail, TraceItem } from "../api/types";
import { cn } from "../lib/cn";
import { formatTime } from "../lib/time";

function fmt(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

function timeOf(iso: string): string {
  // 之前是字符串切片：既没转本地时区（差 8 小时），也不处理跨天
  return formatTime(iso, { seconds: true }) || "-";
}

/** 层级配色：一眼看出是哪一层在耗时/出错 */
const LAYER_STYLE: Record<string, string> = {
  会话: "bg-sky-500/15 text-sky-600 dark:text-sky-300 border-sky-500/30",
  模型: "bg-violet-500/15 text-violet-600 dark:text-violet-300 border-violet-500/30",
  工具: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-300 border-emerald-500/30",
  执行: "bg-amber-500/15 text-amber-600 dark:text-amber-300 border-amber-500/30",
  步骤: "bg-amber-500/10 text-amber-600 dark:text-amber-300 border-amber-500/20",
  认证: "bg-slate-500/15 text-slate-600 dark:text-slate-300 border-slate-500/30",
  同步: "bg-cyan-500/15 text-cyan-600 dark:text-cyan-300 border-cyan-500/30",
  其他: "bg-muted text-muted-foreground border-border",
};

export function TracesView({
  token,
  isAdmin,
  focusTrace = "",
}: {
  token: string;
  isAdmin: boolean;
  /** 从其它页面带过来的 trace_id：自动选中并拉详情 */
  focusTrace?: string;
}) {
  const [days, setDays] = useState(7);
  const [onlyError, setOnlyError] = useState(false);
  const [items, setItems] = useState<TraceItem[]>([]);
  const [sel, setSel] = useState<string>("");
  const [total, setTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const PAGE = 50;
  // 游标：上一页最后一条的 started_at。用游标而不是 offset，
  // 否则翻页期间有新链路进来会出现"同一条重复两次"。
  const cursorRef = useRef({ before: "", id: "" });

  // 从编排页跳过来：直接定位到那条链路（找不到就保持原选择）
  useEffect(() => {
    if (!focusTrace) return;
    setSel(focusTrace);
  }, [focusTrace]);
  const [detail, setDetail] = useState<TraceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [q, setQ] = useState("");

  const load = useCallback(
    async (append = false) => {
      setLoading(true);
      try {
        const cur = append ? cursorRef.current : { before: "", id: "" };
        const d = await api.adminTraces(token, days, onlyError, PAGE, cur.before, cur.id);
        cursorRef.current = { before: d.next_before || "", id: d.next_id || "" };
        setTotal(d.total);
        setHasMore(d.has_more);
        setItems((prev) => {
          if (!append) return d.items;
          // 兜底去重：即使后端游标有边界误差，也不让同一 trace 出现两次
          const seen = new Set(prev.map((x) => x.trace_id));
          return [...prev, ...d.items.filter((x) => !seen.has(x.trace_id))];
        });
        if (!append && d.items.length > 0 && !d.items.some((x) => x.trace_id === sel)) {
          setSel(d.items[0].trace_id);
        }
      } finally {
        setLoading(false);
      }
    },
    [token, days, onlyError, sel],
  );

  useEffect(() => {
    setItems([]);
    setHasMore(false);
    cursorRef.current = { before: "", id: "" };
    void load(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [days, onlyError]);

  useEffect(() => {
    if (!sel) {
      setDetail(null);
      return;
    }
    let alive = true;
    setLoadingDetail(true);
    api
      .adminTraceDetail(token, sel)
      .then((d) => alive && setDetail(d))
      .finally(() => alive && setLoadingDetail(false));
    return () => {
      alive = false;
    };
  }, [token, sel]);

  const shown = items.filter((t) => {
    if (!q.trim()) return true;
    const s = q.trim().toLowerCase();
    return (
      t.trace_id.toLowerCase().includes(s) ||
      (t.session_id || "").toLowerCase().includes(s) ||
      (t.user_id || "").toLowerCase().includes(s) ||
      (t.entry || "").toLowerCase().includes(s)
    );
  });

  if (!isAdmin) {
    return (
      <div className="flex h-full items-center justify-center text-[12px] text-muted-foreground">
        链路追踪需要管理员权限
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1">
      {/* 左：链路列表 */}
      <div className="flex w-[380px] shrink-0 flex-col border-r">
        <div className="flex items-center gap-1.5 border-b px-3 py-2">
          <span className="text-[13px] font-medium">链路</span>
          <span className="text-[10.5px] text-muted-foreground">
            共 {total} 条（已显示 {items.length}）
          </span>
          <button
            onClick={() => setOnlyError((v) => !v)}
            className={cn(
              "ml-auto flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10.5px]",
              onlyError ? "border-destructive/40 bg-destructive/10 text-destructive" : "text-muted-foreground",
            )}
            title="只看有错误的链路"
          >
            <AlertTriangle size={10} /> 仅异常
          </button>
          <button
            onClick={() => setDays(days === 7 ? 1 : days === 1 ? 30 : 7)}
            className="rounded-md border px-1.5 py-0.5 text-[10.5px] text-muted-foreground"
            title="切换时间范围"
          >
            {days} 天
          </button>
          <button onClick={() => void load()} className="rounded-md border p-1 text-muted-foreground">
            <RefreshCw size={11} className={cn(loading && "animate-spin")} />
          </button>
        </div>

        <div className="flex items-center gap-1 border-b px-3 py-1.5">
          <Search size={11} className="text-muted-foreground" />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="搜 trace / 会话 / 用户 / 入口"
            className="w-full bg-transparent text-[11px] outline-none placeholder:text-muted-foreground/70"
          />
        </div>

        {hasMore && (
          <button
            onClick={() => void load(true)}
            disabled={loading}
            className="mx-2 mb-1 rounded border py-1 text-[10.5px] text-muted-foreground hover:border-brand/40 hover:text-brand disabled:opacity-50"
          >
            {loading ? "加载中…" : `加载更多（还有 ${total - items.length} 条）`}
          </button>
        )}
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
          {shown.length === 0 && !loading && (
            <div className="py-12 text-center text-[11px] text-muted-foreground">
              还没有链路数据 —— 去对话一次，或调一次工具
            </div>
          )}
          {shown.map((t) => (
            <button
              key={t.trace_id}
              onClick={() => setSel(t.trace_id)}
              className={cn(
                "flex w-full flex-col gap-1 border-b px-3 py-2 text-left hover:bg-secondary/60",
                sel === t.trace_id && "bg-secondary",
              )}
            >
              <div className="flex items-center gap-1.5">
                {t.status === "error" ? (
                  <AlertTriangle size={11} className="shrink-0 text-destructive" />
                ) : (
                  <CheckCircle2 size={11} className="shrink-0 text-emerald-500" />
                )}
                <span className="truncate font-mono text-[10.5px] text-muted-foreground" title={t.trace_id}>
                  {t.trace_id.slice(0, 12)}
                </span>
                <span className="ml-auto shrink-0 text-[10px] text-muted-foreground">{timeOf(t.started_at)}</span>
              </div>
              <div className="flex items-center gap-2 text-[10.5px] text-muted-foreground">
                <span className="rounded bg-muted px-1 py-[1px]">{t.entry || "内部"}</span>
                {t.model && <span className="truncate">{t.model}</span>}
                <span className="ml-auto shrink-0 tabular-nums">{fmt(t.tokens)} tok</span>
              </div>
              <div className="flex items-center gap-2 text-[10px] text-muted-foreground/80">
                <span>模型 {t.model_calls}</span>
                <span>事件 {t.events}</span>
                {t.runs > 0 && <span>任务 {t.runs}</span>}
                <span className="ml-auto tabular-nums">{t.duration_ms} ms</span>
              </div>
            </button>
          ))}
        </div>
      </div>

      {/* 右：链路详情 */}
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
        {!detail && !loadingDetail && (
          <div className="py-16 text-center text-[12px] text-muted-foreground">选一条链路看详情</div>
        )}
        {loadingDetail && (
          <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
            <Loader2 size={12} className="animate-spin" /> 加载链路…
          </div>
        )}

        {detail && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="select-all break-all font-mono text-[12px]">{detail.trace_id}</span>
              <button
                onClick={() => {
                  void navigator.clipboard?.writeText(detail.trace_id);
                }}
                className="rounded border px-1.5 py-0.5 text-[9.5px] hover:border-brand/40 hover:text-brand"
                title="复制完整 trace_id（32 位）"
              >
                复制完整 ID
              </button>
              <span className="rounded bg-muted px-1.5 py-0.5 text-[10.5px] text-muted-foreground">
                {detail.user_id || "未知用户"}
              </span>
              {detail.summary.errors > 0 ? (
                <span className="rounded bg-destructive/10 px-1.5 py-0.5 text-[10.5px] text-destructive">
                  {detail.summary.errors} 处错误
                </span>
              ) : (
                <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10.5px] text-emerald-600 dark:text-emerald-400">
                  全部成功
                </span>
              )}
              <span className="ml-auto text-[10.5px] text-muted-foreground">{timeOf(detail.summary.started_at)}</span>
            </div>

            <div className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-4">
              {[
                ["模型调用", `${detail.summary.model_calls} 次`],
                ["工具调用", `${detail.summary.tool_calls} 次`],
                ["Token", fmt(detail.summary.total_tokens)],
                ["跨度", `${detail.summary.spans} 段`],
              ].map(([k, v]) => (
                <div key={k} className="rounded-lg border bg-card px-2.5 py-2">
                  <div className="text-[10px] text-muted-foreground">{k}</div>
                  <div className="text-[15px] font-semibold tabular-nums">{v}</div>
                </div>
              ))}
            </div>

            {detail.session?.session_id && (
              <div className="mt-3 rounded-lg border bg-card p-2.5">
                <div className="flex items-center gap-1.5 text-[11px] font-medium">
                  <MessagesSquare size={12} /> 会话
                </div>
                <div className="mt-1 text-[11px] text-muted-foreground">
                  「{detail.session.title}」 · {detail.session.owner} · 模型 {detail.session.model} ·{" "}
                  {detail.session.message_count} 条消息
                </div>
              </div>
            )}

            <div className="mt-4">
              <div className="mb-2 text-[11.5px] font-medium">时间线</div>
              <div className="space-y-1.5">
                {detail.spans.map((s, i) => (
                  <>
                  <div key={i} className="rounded-lg border bg-card p-2.5">
                    <div className="flex items-center gap-2">
                      <span
                        className={cn(
                          "shrink-0 rounded border px-1.5 py-[1px] text-[10px]",
                          LAYER_STYLE[s.layer] ?? LAYER_STYLE["其他"],
                        )}
                      >
                        {s.layer}
                      </span>
                      <span className="truncate text-[11.5px]">{s.title}</span>
                      <span className="ml-auto shrink-0 text-[10px] tabular-nums text-muted-foreground">
                        {s.duration_ms > 0 ? `${s.duration_ms}ms` : ""} {s.tokens > 0 ? `${s.tokens}tok` : ""}
                      </span>
                      <span className="shrink-0 text-[10px] text-muted-foreground">{timeOf(s.at).slice(6)}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 pl-1 text-[10px] text-muted-foreground">
                      {Object.entries(s.detail || {})
                        .filter(([, v]) => v !== "" && v !== null && v !== undefined)
                        .slice(0, 6)
                        .map(([k, v]) => (
                          <span key={k}>
                            {k}=<span className="text-foreground/80">{String(v).slice(0, 60)}</span>
                          </span>
                        ))}
                    </div>
                  </div>
                  {s.detail?.workflow_run_id && (detail.dify_nodes || []).length > 0 && (
                    <div className="ml-4 mt-1 space-y-1 border-l-2 border-dashed border-border pl-3">
                      <div className="text-[10px] text-muted-foreground">
                        Dify 工作流节点（run {(s.detail.workflow_run_id as string).slice(0, 8)}）
                      </div>
                      {(detail.dify_nodes || [])
                        .filter((n) => n.run_id === s.detail?.workflow_run_id)
                        .map((n, k) => (
                          <div
                            key={k}
                            className="flex items-center gap-2 rounded-md border bg-card/60 px-2 py-1"
                            style={{ marginLeft: n.depth * 12 }}
                          >
                            <span
                              className={cn(
                                "shrink-0 rounded px-1 py-[1px] text-[9.5px]",
                                n.status === "ok"
                                  ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                                  : "bg-destructive/10 text-destructive",
                              )}
                            >
                              {n.node_type || "node"}
                            </span>
                            <span className="truncate text-[11px]">{n.name}</span>
                            <span className="ml-auto shrink-0 text-[10px] tabular-nums text-muted-foreground">
                              {n.duration_ms > 0 ? `${n.duration_ms}ms` : ""}
                              {n.tokens > 0 ? ` · ${n.tokens}tok` : ""}
                            </span>
                          </div>
                        ))}
                    </div>
                  )}
                  </>
                ))}
              </div>
            </div>

            <div className="mt-4">
              <div className="mb-2 flex items-center gap-2">
                <span className="text-[11.5px] font-medium">模型输入输出</span>
                {detail.content_visible === false ? (
                  <span className="text-[10px] text-muted-foreground">无权限查看内容（需 admin:trace:content）</span>
                ) : (
                  <span className="text-[10px] text-muted-foreground">
                    {(detail.contents || []).length} 条 · 已脱敏 · 超长自动截断
                  </span>
                )}
              </div>
              {(detail.contents || []).length === 0 ? (
                <div className="rounded-md border bg-card px-2 py-3 text-center text-[11px] text-muted-foreground">
                  {detail.content_visible === false ? "当前账号看不到内容" : "这条链路没有留存内容（可能是功能开启前的调用）"}
                </div>
              ) : (
                <div className="space-y-1.5">
                  {(detail.contents || []).map((c, i) => (
                    <div key={i} className="rounded-lg border bg-card p-2.5">
                      <div className="flex items-center gap-2 text-[10px] text-muted-foreground">
                        <span
                          className={cn(
                            "rounded px-1 py-[1px]",
                            c.role === "user"
                              ? "bg-sky-500/10 text-sky-600 dark:text-sky-400"
                              : "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400",
                          )}
                        >
                          {c.role === "user" ? "输入" : "输出"}
                        </span>
                        <span>{c.entry}</span>
                        <span>{c.model}</span>
                        <span className="ml-auto tabular-nums">
                          {c.chars} 字{c.truncated ? "（已截断）" : ""}
                          {c.redacted ? " · 含脱敏" : ""}
                        </span>
                      </div>
                      <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-[11px] text-foreground/90">
                        {c.content}
                      </pre>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {detail.messages.length > 0 && (
              <div className="mt-4">
                <div className="mb-2 text-[11.5px] font-medium">会话上下文（{detail.messages.length} 条）</div>
                <div className="space-y-1">
                  {detail.messages.slice(-10).map((m, i) => (
                    <div key={i} className="flex gap-2 rounded-md border bg-card px-2 py-1.5">
                      <span
                        className={cn(
                          "shrink-0 text-[10px]",
                          m.role === "user" ? "text-sky-600 dark:text-sky-400" : "text-emerald-600 dark:text-emerald-400",
                        )}
                      >
                        {m.role === "user" ? "用户" : "助手"}
                      </span>
                      <span className="line-clamp-2 text-[11px] text-muted-foreground">{m.content}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="mt-4 flex items-center gap-1 text-[10px] text-muted-foreground">
              <span>数据来源：llm_usage / audit_logs / runs / run_steps / messages</span>
              <ArrowRight size={10} />
              <span>按 trace_id 读时聚合，不额外存一份</span>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
