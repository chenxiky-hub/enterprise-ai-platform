import { useCallback, useEffect, useMemo, useState } from "react";
import { Bot, Check, History, Loader2, Pencil, Plus, Trash2, Wrench, X } from "lucide-react";
import { api } from "../api/client";
import type { AgentAdmin, AgentObservability, AgentVersionsResp } from "../api/types";
import { cn } from "../lib/cn";
import { formatTime } from "../lib/time";

const input =
  "w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20";

const ROLE_LABEL: Record<string, string> = {
  planner: "编排",
  executor: "执行",
  reviewer: "复核",
};

const EMPTY = {
  name: "",
  display_name: "",
  role: "executor",
  description: "",
  system_prompt: "你是业务助手。\n规则：\n1. 涉及业务事实必须调用工具查证，禁止凭记忆回答。\n2. 查不到就明说「未查到」。",
  allowed_tools: [] as string[],
  max_rounds: 2,
  enabled: true,
  sort_order: 0,
};

type Draft = typeof EMPTY;

/** Agent 管理：多 Agent 协同的角色配置（工具白名单是硬约束）。 */
export function AgentsView({ token, isAdmin }: { token: string; isAdmin: boolean }) {
  const [items, setItems] = useState<AgentAdmin[]>([]);
  const [allTools, setAllTools] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  // ---- 观测（按 Agent 聚合执行/延迟/成本）----
  const [obs, setObs] = useState<AgentObservability | null>(null);
  const [obsDays, setObsDays] = useState(7);
  const [obsBusy, setObsBusy] = useState(false);
  // ---- 版本面板 ----
  const [verAgent, setVerAgent] = useState<AgentAdmin | null>(null);
  const [versions, setVersions] = useState<AgentVersionsResp | null>(null);
  const [verMsg, setVerMsg] = useState("");
  // 观测数据单独拉：它依赖时间窗口，和 Agent 列表的刷新节奏不同
  useEffect(() => {
    let alive = true;
    setObsBusy(true);
    api
      .agentObservability(token, obsDays)
      .then((d) => alive && setObs(d))
      .catch(() => alive && setObs(null))
      .finally(() => alive && setObsBusy(false));
    return () => {
      alive = false;
    };
  }, [token, obsDays]);
  const [diff, setDiff] = useState<{ a: number; b: number; changes: { field: string; before: unknown; after: unknown }[] } | null>(null);

  const openVersions = async (a: AgentAdmin) => {
    setVerAgent(a);
    setVersions(null);
    setDiff(null);
    setVerMsg("");
    try {
      setVersions(await api.agentVersions(token, a.name));
    } catch (e) {
      setVerMsg((e as Error).message);
    }
  };

  const refreshVersions = async (name: string) => {
    try {
      setVersions(await api.agentVersions(token, name));
    } catch (e) {
      setVerMsg((e as Error).message);
    }
  };

  const [draft, setDraft] = useState<Draft | null>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const r = await api.listAgentsAdmin(token);
      setItems(r.items);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      // 先把角色列表渲染出来，再补工具清单。
      // 之前两件事串在一起等：MCP 广场探测上游要 4 秒，
      // 结果整页 4 秒没有任何内容 —— 看起来就是"白屏"。
      setLoading(false);
    }

    // 工具清单只在"编辑白名单"时才需要，失败不影响主列表
    void api
      .marketServers(token)
      .then((m) => setAllTools(m.items.flatMap((sv) => sv.tools.map((t) => t.name)).sort()))
      .catch(() => setAllTools([]));
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  function openNew() {
    setDraft({ ...EMPTY });
    setEditing(false);
    setErr("");
  }

  function openEdit(a: AgentAdmin) {
    setDraft({ ...a });
    setEditing(true);
    setErr("");
  }

  async function save() {
    if (!draft) return;
    setBusy(true);
    setErr("");
    try {
      if (editing) {
        const { name: _n, ...patch } = draft;
        await api.updateAgent(token, draft.name, patch);
      } else {
        await api.createAgent(token, draft);
      }
      setDraft(null);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(a: AgentAdmin) {
    if (!confirm(`删除 Agent「${a.display_name}」？\n\n如果它还在被计划引用，任务会少一个可用角色。`)) return;
    try {
      await api.deleteAgent(token, a.name);
      await load();
    } catch (e) {
      alert((e as Error).message);
    }
  }

  const toolCount = useMemo(() => allTools.length, [allTools]);

  return (
    <div className="flex h-full flex-col">
      <header className="flex shrink-0 items-center gap-3 border-b px-5 py-2.5">
        <Bot size={15} className="text-brand" />
        <span className="text-[13px] font-semibold">Agent 角色</span>
        <span className="text-[11px] text-muted-foreground">
          任务模式下由这些角色分工完成；工具白名单是硬约束，不是提示
        </span>
        {isAdmin && (
          <button
            onClick={openNew}
            className="ml-auto flex items-center gap-1 rounded-md bg-primary px-2.5 py-1.5 text-[11px] text-primary-foreground"
          >
            <Plus size={12} /> 新建角色
          </button>
        )}
      </header>

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-5">
        {obs && obs.agents.length > 0 && (
          <section className="mb-4 rounded-lg border bg-card">
            <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2">
              <span className="text-[12px] font-semibold">Agent 观测</span>
              <span className="text-[10.5px] text-muted-foreground">
                近 {obs.window_days} 天 · 执行 {obs.totals.executions} 次 · 成功率{" "}
                {(obs.totals.success_rate * 100).toFixed(1)}% · P95 {(obs.totals.p95_ms / 1000).toFixed(1)}s ·
                token {obs.totals.tokens.toLocaleString()} · 成本 ¥{obs.totals.cost.toFixed(4)}
              </span>
              <div className="ml-auto flex items-center gap-1">
                {[1, 7, 30].map((d) => (
                  <button
                    key={d}
                    onClick={() => setObsDays(d)}
                    className={cn(
                      "rounded border px-1.5 py-0.5 text-[10px]",
                      obsDays === d ? "border-brand/50 bg-brand/10 text-brand" : "text-muted-foreground",
                    )}
                  >
                    {d === 1 ? "24 小时" : `${d} 天`}
                  </button>
                ))}
                {obsBusy && <Loader2 size={11} className="animate-spin text-muted-foreground" />}
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-[11px]">
                <thead className="text-[10px] text-muted-foreground">
                  <tr className="border-b">
                    <th className="px-3 py-1 text-left font-medium">Agent</th>
                    <th className="px-2 py-1 text-right font-medium">执行</th>
                    <th className="px-2 py-1 text-right font-medium">成功率</th>
                    <th className="px-2 py-1 text-right font-medium">P50</th>
                    <th className="px-2 py-1 text-right font-medium">P95</th>
                    <th className="px-2 py-1 text-right font-medium">token</th>
                    <th className="px-2 py-1 text-right font-medium">成本</th>
                    <th className="px-3 py-1 text-left font-medium">主要工具</th>
                    <th className="px-3 py-1 text-left font-medium">最近</th>
                  </tr>
                </thead>
                <tbody>
                  {obs.agents.map((a) => (
                    <tr key={a.agent} className="border-b last:border-0">
                      <td className="px-3 py-1 font-medium">{a.agent}</td>
                      <td className="px-2 py-1 text-right tabular-nums">{a.executions}</td>
                      <td
                        className={cn(
                          "px-2 py-1 text-right tabular-nums",
                          a.success_rate >= 0.98 ? "text-emerald-600" : a.success_rate >= 0.9 ? "text-amber-600" : "text-destructive",
                        )}
                      >
                        {(a.success_rate * 100).toFixed(1)}%
                      </td>
                      <td className="px-2 py-1 text-right tabular-nums text-muted-foreground">
                        {(a.p50_ms / 1000).toFixed(1)}s
                      </td>
                      <td className="px-2 py-1 text-right tabular-nums text-muted-foreground">
                        {(a.p95_ms / 1000).toFixed(1)}s
                      </td>
                      <td className="px-2 py-1 text-right tabular-nums text-muted-foreground">
                        {a.tokens.toLocaleString()}
                      </td>
                      <td className="px-2 py-1 text-right tabular-nums text-muted-foreground">
                        {a.cost > 0 ? `¥${a.cost.toFixed(4)}` : "—"}
                      </td>
                      <td className="max-w-[220px] truncate px-3 py-1 text-muted-foreground">
                        {a.top_tools.length ? a.top_tools.map((t) => `${t.tool}×${t.count}`).join(" · ") : "—"}
                      </td>
                      <td className="px-3 py-1 text-muted-foreground">
                        {a.last_at ? formatTime(a.last_at) : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {obs.agents.some((a) => a.cost === 0) && (
              <div className="border-t px-3 py-1 text-[10px] text-muted-foreground">
                成本为「—」表示这些调用发生在 v0.83.0 之前（当时未记录 Agent 归属），不是没花钱。
              </div>
            )}
          </section>
        )}

        {err && (
          <div className="mb-3 rounded border border-destructive/40 bg-destructive/10 px-3 py-2 text-[11.5px] text-destructive">
            加载失败：{err}
            <button onClick={() => void load()} className="ml-2 underline">重试</button>
          </div>
        )}
        {loading ? (
          <div className="flex items-center gap-2 text-[12px] text-muted-foreground">
            <Loader2 size={13} className="animate-spin" /> 加载中…
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {items.map((a) => (
              <div key={a.name} className="rounded-lg border bg-card p-3.5">
                <div className="flex items-start gap-2">
                  <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-md border bg-muted/40">
                    <Bot size={13} className="text-brand" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate text-[13px] font-medium">{a.display_name}</span>
                      <span className="shrink-0 rounded border px-1 text-[10px] text-muted-foreground">
                        {ROLE_LABEL[a.role] ?? a.role}
                      </span>
                      {!a.enabled && (
                        <span className="shrink-0 rounded bg-muted px-1 text-[10px] text-muted-foreground">停用</span>
                      )}
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] text-muted-foreground">{a.name}</div>
                  </div>
                  {isAdmin && (
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        onClick={() => void openVersions(a)}
                        className="text-muted-foreground hover:text-brand"
                        title="版本（发布 / 回滚 / 对比）"
                      >
                        <History size={13} />
                      </button>
                      <button onClick={() => openEdit(a)} className="text-muted-foreground hover:text-foreground" title="编辑">
                        <Pencil size={12} />
                      </button>
                      <button onClick={() => void remove(a)} className="text-muted-foreground hover:text-destructive" title="删除">
                        <Trash2 size={12} />
                      </button>
                    </div>
                  )}
                </div>

                <p className="mt-2 line-clamp-2 text-[11px] text-muted-foreground">{a.description || "（无说明）"}</p>

                <div className="mt-2 flex flex-wrap items-center gap-1">
                  <Wrench size={10} className="text-muted-foreground" />
                  {a.allowed_tools.length === 0 ? (
                    <span className="text-[10px] text-muted-foreground">不限制工具</span>
                  ) : (
                    a.allowed_tools.map((t) => (
                      <span
                        key={t}
                        className={cn(
                          "rounded px-1 py-0.5 font-mono text-[10px]",
                          allTools.includes(t) ? "bg-muted text-foreground" : "bg-destructive/10 text-destructive",
                        )}
                        title={allTools.includes(t) ? "" : "该工具当前不在广场里（可能已下线或拼写错误）"}
                      >
                        {t}
                      </span>
                    ))
                  )}
                  <span className="ml-auto text-[10px] text-muted-foreground">最多 {a.max_rounds} 轮</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {verAgent && (
          <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={() => setVerAgent(null)}>
            <div className="w-[680px] rounded-lg border bg-card p-4" onClick={(e) => e.stopPropagation()}>
              <div className="flex items-center gap-2">
                <span className="text-[14px] font-semibold">版本历史 · {verAgent.display_name}</span>
                <span className="text-[11px] text-muted-foreground">
                  生效中：{versions?.published_version ? `v${versions.published_version}` : "未发布（运行时用实时配置）"}
                </span>
                <button onClick={() => setVerAgent(null)} className="ml-auto text-muted-foreground hover:text-foreground">
                  <X size={14} />
                </button>
              </div>

              <div className="mt-2 flex items-center gap-2">
                <button
                  onClick={async () => {
                    const note = prompt("变更说明（写清为什么改，3 个月后你会感谢自己）", "");
                    if (note === null) return;
                    try {
                      const r = await api.agentCreateVersion(token, verAgent.name, note);
                      setVerMsg(r.created ? `已生成 v${r.version}` : r.note);
                      await refreshVersions(verAgent.name);
                    } catch (e) {
                      setVerMsg((e as Error).message);
                    }
                  }}
                  className="rounded border px-2 py-1 text-[11.5px] hover:bg-secondary"
                >
                  用当前配置生成版本
                </button>
                <span className="text-[10.5px] text-muted-foreground">
                  编辑配置会自动留草稿；只有「发布」才会被编排使用
                </span>
                {verMsg && <span className="text-[10.5px] text-emerald-600">{verMsg}</span>}
              </div>

              <div className="mt-2 max-h-72 overflow-y-auto rounded border">
                <table className="w-full text-[11.5px]">
                  <thead className="sticky top-0 bg-card text-muted-foreground">
                    <tr className="text-left">
                      <th className="px-2 py-1.5 font-medium">版本</th>
                      <th className="px-2 py-1.5 font-medium">状态</th>
                      <th className="px-2 py-1.5 font-medium">说明</th>
                      <th className="px-2 py-1.5 font-medium">时间</th>
                      <th className="px-2 py-1.5" />
                    </tr>
                  </thead>
                  <tbody>
                    {(versions?.items ?? []).map((v) => (
                      <tr key={v.id} className="border-t">
                        <td className="px-2 py-1.5 font-mono">v{v.version}</td>
                        <td className="px-2 py-1.5">
                          <span
                            className={
                              v.status === "published"
                                ? "rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-600"
                                : v.status === "draft"
                                  ? "rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-600"
                                  : "rounded bg-accent px-1.5 py-0.5 text-[10px] text-muted-foreground"
                            }
                          >
                            {v.status === "published" ? "生效中" : v.status === "draft" ? "草稿" : "历史"}
                          </span>
                        </td>
                        <td className="px-2 py-1.5 text-muted-foreground">{v.note || "—"}</td>
                        <td className="px-2 py-1.5 text-muted-foreground">{formatTime(v.created_at)}</td>
                        <td className="px-2 py-1.5 text-right whitespace-nowrap">
                          {v.status !== "published" && (
                            <>
                              <button
                                onClick={async () => {
                                  try {
                                    await api.agentPublish(token, verAgent.name, v.version);
                                    setVerMsg(`已发布 v${v.version}`);
                                    await refreshVersions(verAgent.name);
                                  } catch (e) {
                                    setVerMsg((e as Error).message);
                                  }
                                }}
                                className="mr-2 text-[10.5px] text-emerald-600 hover:underline"
                              >
                                发布
                              </button>
                              <button
                                onClick={async () => {
                                  try {
                                    const r = await api.agentRollback(token, verAgent.name, v.version);
                                    setVerMsg(`已回滚为 v${r.new_version}`);
                                    await refreshVersions(verAgent.name);
                                  } catch (e) {
                                    setVerMsg((e as Error).message);
                                  }
                                }}
                                className="mr-2 text-[10.5px] text-amber-600 hover:underline"
                              >
                                回滚到此版
                              </button>
                            </>
                          )}
                          <button
                            onClick={async () => {
                              const other = versions?.items.find((x) => x.version !== v.version);
                              if (!other) return;
                              try {
                                const r = await api.agentDiff(
                                  token,
                                  verAgent.name,
                                  Math.min(v.version, other.version),
                                  Math.max(v.version, other.version),
                                );
                                setDiff({ a: Math.min(v.version, other.version), b: Math.max(v.version, other.version), changes: r.changes });
                              } catch (e) {
                                setVerMsg((e as Error).message);
                              }
                            }}
                            className="text-[10.5px] text-muted-foreground hover:underline"
                          >
                            对比
                          </button>
                        </td>
                      </tr>
                    ))}
                    {(versions?.items ?? []).length === 0 && (
                      <tr>
                        <td colSpan={5} className="px-2 py-6 text-center text-[11px] text-muted-foreground">
                          还没有版本。点上方「用当前配置生成版本」。
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>

              {diff && (
                <div className="mt-2 max-h-52 overflow-y-auto rounded border bg-background p-2 text-[11px]">
                  <div className="mb-1 font-medium">
                    v{diff.a} → v{diff.b} 的差异（{diff.changes.length} 处）
                  </div>
                  {diff.changes.map((c) => (
                    <div key={c.field} className="mb-1.5">
                      <div className="font-mono text-[10.5px] text-muted-foreground">{c.field}</div>
                      <div className="text-destructive line-through">{(String(c.before) || "（空）").slice(0, 200)}</div>
                      <div className="text-emerald-600">{(String(c.after) || "（空）").slice(0, 200)}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}

      {draft && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={() => setDraft(null)}>
          <div
            className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="flex items-center gap-2 border-b px-5 py-3">
              <span className="text-[14px] font-semibold">{editing ? "编辑 Agent" : "新建 Agent"}</span>
              <span className="text-[11px] text-muted-foreground">
                提示词决定它怎么想，工具白名单决定它能做什么
              </span>
              <button onClick={() => setDraft(null)} className="ml-auto text-muted-foreground hover:text-foreground">
                <X size={16} />
              </button>
            </header>

            <div className="scroll-thin min-h-0 flex-1 space-y-3 overflow-y-auto p-5">
              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-muted-foreground">标识</span>
                  <input
                    className={cn(input, editing && "opacity-60")}
                    value={draft.name}
                    disabled={editing}
                    onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                    placeholder="purchase_analyst"
                  />
                  <span className="mt-0.5 block text-[10px] text-muted-foreground/80">
                    {editing ? "标识不可改（计划里按它引用）" : "小写字母开头，计划里按它引用"}
                  </span>
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-muted-foreground">显示名</span>
                  <input
                    className={input}
                    value={draft.display_name}
                    onChange={(e) => setDraft({ ...draft, display_name: e.target.value })}
                    placeholder="采购单分析"
                  />
                </label>
              </div>

              <div className="grid grid-cols-3 gap-3">
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-muted-foreground">角色</span>
                  <select
                    className={input}
                    value={draft.role}
                    onChange={(e) => setDraft({ ...draft, role: e.target.value })}
                  >
                    <option value="executor">执行</option>
                    <option value="reviewer">复核</option>
                    <option value="planner">编排</option>
                  </select>
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-muted-foreground">最多轮次</span>
                  <input
                    type="number"
                    min={1}
                    max={5}
                    className={input}
                    value={draft.max_rounds}
                    onChange={(e) => setDraft({ ...draft, max_rounds: Number(e.target.value) })}
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-muted-foreground">排序</span>
                  <input
                    type="number"
                    className={input}
                    value={draft.sort_order}
                    onChange={(e) => setDraft({ ...draft, sort_order: Number(e.target.value) })}
                  />
                </label>
              </div>

              <label className="block">
                <span className="mb-1 block text-[11px] font-medium text-muted-foreground">说明（给编排者看）</span>
                <input
                  className={input}
                  value={draft.description}
                  onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                  placeholder="查询采购订单状态、供应商、数量（需要调 IFS）"
                />
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] font-medium text-muted-foreground">系统提示词</span>
                <textarea
                  className={cn(input, "h-36 font-mono text-[11px] leading-5")}
                  value={draft.system_prompt}
                  onChange={(e) => setDraft({ ...draft, system_prompt: e.target.value })}
                />
              </label>

              <div>
                <span className="mb-1 block text-[11px] font-medium text-muted-foreground">
                  工具白名单（{toolCount} 个可选；全不选 = 不限制）
                </span>
                <div className="max-h-32 overflow-y-auto rounded-md border p-2">
                  {allTools.length === 0 && (
                    <span className="text-[11px] text-muted-foreground">广场里还没有工具</span>
                  )}
                  {allTools.map((t) => {
                    const on = draft.allowed_tools.includes(t);
                    return (
                      <label key={t} className="flex cursor-pointer items-center gap-1.5 py-0.5 text-[11px]">
                        <span
                          className={cn(
                            "grid h-3.5 w-3.5 place-items-center rounded border",
                            on && "border-brand bg-brand text-white",
                          )}
                        >
                          {on && <Check size={9} />}
                        </span>
                        <input
                          type="checkbox"
                          className="hidden"
                          checked={on}
                          onChange={() =>
                            setDraft({
                              ...draft,
                              allowed_tools: on
                                ? draft.allowed_tools.filter((x) => x !== t)
                                : [...draft.allowed_tools, t],
                            })
                          }
                        />
                        <span className="font-mono">{t}</span>
                      </label>
                    );
                  })}
                </div>
                <span className="mt-0.5 block text-[10px] text-muted-foreground/80">
                  留空表示不限制 —— 只有在"这个角色确实需要全部工具"时才这么配
                </span>
              </div>

              <label className="flex items-center gap-2 text-[12px]">
                <input
                  type="checkbox"
                  checked={draft.enabled}
                  onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })}
                />
                启用（停用后不参与编排）
              </label>

              {err && <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}
            </div>

            <footer className="flex items-center gap-2 border-t px-5 py-2.5">
              <button
                onClick={save}
                disabled={busy || !draft.display_name.trim() || (!editing && !draft.name.trim())}
                className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
              >
                {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} 保存
              </button>
              <span className="text-[10px] text-muted-foreground">保存即生效，编排层每次执行都会重新读取</span>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}
