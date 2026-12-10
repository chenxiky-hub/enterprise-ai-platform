import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, Check, Code2, GitBranch, Loader2, Play, Upload } from "lucide-react";
import { api } from "../api/client";
import type { FlowItem, FlowRunResult } from "../api/types";
import { FlowCanvas } from "./flow/FlowCanvas";
import { NodeConfigPanel } from "./flow/NodeConfigPanel";
import { autoLayout, type CanvasNodeData, type FlowSpec, type RunStatus } from "./flow/graph";

/**
 * 服务编排：可拖拽画布 + 右侧配置 + 底部运行。
 *
 * 这一版替换了原来的"只能编辑 JSON"：
 *   拖节点 → 连线 → 点节点配参数 → 保存 → 发布 → 运行 → 节点直接显示 ok/失败/跳过。
 *   JSON 仍保留为「高级」开关，方便复制粘贴整张图，但不是唯一入口。
 */

const EMPTY_SPEC: FlowSpec = {
  nodes: [
    { id: "q", type: "input", name: "输入", config: { key: "query" }, ui: { x: 0, y: 80 } },
    { id: "out", type: "join", name: "输出", config: { mode: "first" }, ui: { x: 520, y: 80 } },
  ],
  edges: [{ source: "q", target: "out", when: "success" }],
  limits: { max_nodes: 16, max_concurrency: 4, max_seconds: 60 },
};

const WHEN_OPTIONS = ["success", "failure", "true", "false", "always"];

export function FlowsView({ token, onOpenTrace }: { token: string; onOpenTrace?: (traceId: string) => void }) {
  const [items, setItems] = useState<FlowItem[]>([]);
  const [active, setActive] = useState<FlowItem | null>(null);
  const [spec, setSpec] = useState<FlowSpec>(EMPTY_SPEC);
  const [graphKey, setGraphKey] = useState(0);
  const [selNode, setSelNode] = useState<string | null>(null);
  const [selEdge, setSelEdge] = useState<string | null>(null);
  const [jsonOpen, setJsonOpen] = useState(false);
  const [jsonText, setJsonText] = useState("");
  const [tools, setTools] = useState<string[]>([]);
  const [agents, setAgents] = useState<string[]>([]);
  const [statuses, setStatuses] = useState<Record<string, { status: RunStatus; elapsed?: number }>>({});
  const [result, setResult] = useState<FlowRunResult | null>(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [listOpen, setListOpen] = useState(true);
  const [dirty, setDirty] = useState(false);
  const [gateNote, setGateNote] = useState("");
  const [gateBusy, setGateBusy] = useState(false);
  const [runs, setRuns] = useState<{ id: string; status: string; mode?: string; elapsed_ms: number; started_at: string; failed_count: number }[]>([]);
  const [compare, setCompare] = useState<{ a: string; b: string }>({ a: "", b: "" });
  const [diff, setDiff] = useState<{ node: string; a: string; b: string; da: number; db: number; changed: boolean }[]>([]);
  const [testingNode, setTestingNode] = useState("");
  const hist = useRef<{ undo: FlowSpec[]; redo: FlowSpec[] }>({ undo: [], redo: [] });

  /** 所有改图动作都经过这里：写入历史，撤销才有东西可退 */
  // 审批卡点：通过则从卡点继续（已完成的节点不重跑），驳回则终止
  const decideGate = useCallback(
    async (approve: boolean) => {
      if (!result || gateBusy) return;
      setGateBusy(true);
      try {
        const updated = await api.decideFlowGate(token, result.run.id, approve, gateNote);
        setResult(updated);
        setStatuses(
          Object.fromEntries(
            updated.steps.map((x) => [x.node_id, { status: x.status as RunStatus, elapsed: x.elapsed_ms }]),
          ),
        );
        setMsg(approve ? "已通过：从卡点继续执行" : "已驳回：运行终止");
        setGateNote("");
        const after = await api.flowRuns(token, active?.id ?? "", 15);
        setRuns(after.items);
      } catch (e) {
        setMsg((e as Error).message);
      } finally {
        setGateBusy(false);
      }
    },
    // flowId 变化时重建即可；runs 刷新用显式调用，避免把整列表塞进依赖
    [result, gateBusy, token, gateNote, active?.id],
  );

  const applySpec = useCallback((next: FlowSpec) => {
    setSpec((prev) => {
      hist.current.undo = [...hist.current.undo.slice(-40), prev];
      hist.current.redo = [];
      return next;
    });
    setDirty(true);
  }, []);

  const undo = useCallback(() => {
    const prev = hist.current.undo.pop();
    if (!prev) return;
    setSpec((cur) => {
      hist.current.redo.push(cur);
      return prev;
    });
    setDirty(true);
    setGraphKey((k) => k + 1);
  }, []);

  const redo = useCallback(() => {
    const next = hist.current.redo.pop();
    if (!next) return;
    setSpec((cur) => {
      hist.current.undo.push(cur);
      return next;
    });
    setDirty(true);
    setGraphKey((k) => k + 1);
  }, []);

  /** 重新排版：按拓扑层从左到右重排，位置会随保存写入 spec.ui */
  const relayout = useCallback(() => {
    const pos = autoLayout(spec);
    const next: FlowSpec = {
      ...spec,
      nodes: spec.nodes.map((n) => {
        const p = pos.get(n.id);
        return p ? { ...n, ui: { x: p.x, y: p.y } } : n;
      }),
    };
    applySpec(next);
    setGraphKey((k) => k + 1);
    setMsg("已按拓扑层重新排版");
  }, [applySpec, spec]);

  // 快捷键：Ctrl/⌘+Z 撤销，Ctrl/⌘+Shift+Z（或 Ctrl+Y）重做
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
      const mod = e.ctrlKey || e.metaKey;
      if (!mod) return;
      const key = e.key.toLowerCase();
      if (key === "z" && !e.shiftKey) {
        e.preventDefault();
        undo();
      } else if ((key === "z" && e.shiftKey) || key === "y") {
        e.preventDefault();
        redo();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [redo, undo]);

  const inputKey = useMemo(() => {
    const n = spec.nodes.find((x) => x.type === "input");
    return (n?.config as { key?: string } | undefined)?.key || "query";
  }, [spec]);

  const selected = useMemo(() => spec.nodes.find((n) => n.id === selNode) ?? null, [spec.nodes, selNode]);

  const upstreamOf = useCallback(
    (id: string) => spec.edges.filter((e) => e.target === id).map((e) => e.source),
    [spec.edges],
  );

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.flows(token);
      setItems(r.items);
      if (!active && r.items.length) await open(r.items[0].id);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  const open = useCallback(
    async (id: string) => {
      try {
        const d = await api.flowDetail(token, id);
        setActive(d.item);
        const s = (d.item.spec ?? EMPTY_SPEC) as FlowSpec;
        setSpec(s);
        setJsonText(JSON.stringify(s, null, 2));
        setStatuses({});
        setResult(null);
        setSelNode(null);
        setSelEdge(null);
        setMsg("");
        setErr("");
        setGraphKey((k) => k + 1);
        setDirty(false);
        const history = await api.flowRuns(token, id, 15).catch(() => ({ items: [] }));
        setRuns(history.items);

        // 载入最近一次运行：打开流程图就能看到"上次跑成什么样"，
        // 而不是每次都要先自己跑一遍才知道。
        const latest = history.items[0];
        if (latest) {
          const detail = await api.flowRunDetail(token, latest.id).catch(() => null);
          if (detail) {
            setResult(detail);
            setStatuses(
              Object.fromEntries(
                detail.steps.map((x) => [x.node_id, { status: x.status as RunStatus, elapsed: x.elapsed_ms }]),
              ),
            );
            setMsg(`已载入最近一次运行（${latest.mode === "rerun" ? "重跑" : latest.mode === "node_test" ? "单节点" : "完整"} · ${latest.status} · ${latest.elapsed_ms}ms）`);
          }
        } else {
          setResult(null);
          setStatuses({});
        }
      } catch (e) {
        setErr((e as Error).message);
      }
    },
    [token],
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    // 工具/Agent 下拉候选：只拉一次，失败不阻塞画布
    void (async () => {
      try {
        const t = await api.toolList(token);
        setTools(t.items.map((x) => x.name));
      } catch {
        setTools([]);
      }
      try {
        const a = await api.listAgentsAdmin(token);
        setAgents(a.items.map((x: { name: string }) => x.name));
      } catch {
        setAgents([]);
      }
    })();
  }, [token]);

  async function createFlow() {
    const name = window.prompt("流程名称", "新流程");
    if (!name) return;
    try {
      const r = await api.createFlow(token, { name, spec: EMPTY_SPEC as unknown as Record<string, unknown> });
      setMsg("已创建草稿，拖节点开始编排");
      await load();
      await open(r.item.id);
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  async function save() {
    if (!active) return;
    setBusy("save");
    setErr("");
    try {
      await api.updateFlow(token, active.id, { spec: spec as unknown as Record<string, unknown> });
      setMsg("草稿已保存");
      setDirty(false);
      const r = await api.flows(token);
      setItems(r.items);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function publish() {
    if (!active) return;
    setBusy("publish");
    setErr("");
    try {
      await api.updateFlow(token, active.id, { spec: spec as unknown as Record<string, unknown> });
      const r = await api.publishFlow(token, active.id);
      setMsg(`已发布 v${r.version}`);
      await open(active.id);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function run() {
    if (!active) return;
    setBusy("run");
    setErr("");
    setResult(null);
    // 先把节点标成"运行中"，让画布立刻有反馈（不要让人盯着静态图等）
    setStatuses(Object.fromEntries(spec.nodes.map((n) => [n.id, { status: "running" as RunStatus }])));
    try {
      const r = await api.runFlow(token, active.id, { [inputKey]: query });
      setResult(r);
      setStatuses(
        Object.fromEntries(r.steps.map((s) => [s.node_id, { status: s.status as RunStatus, elapsed: s.elapsed_ms }])),
      );
      setMsg("");
      void api.flowRuns(token, active.id, 15).then((x) => setRuns(x.items)).catch(() => undefined);
    } catch (e) {
      setErr((e as Error).message);
      setStatuses({});
    } finally {
      setBusy("");
    }
  }

  async function rerunFromFailure() {
    if (!active || !result) return;
    setBusy("rerun");
    setErr("");
    try {
      const r = await api.rerunFlow(token, active.id, result.run.id, { [inputKey]: query });
      setResult(r);
      setStatuses(Object.fromEntries(r.steps.map((s) => [s.node_id, { status: s.status as RunStatus, elapsed: s.elapsed_ms }])));
      setMsg(`已重跑：复用 ${r.steps.length - r.run.ok_count + r.run.ok_count > 0 ? "上次成功节点" : ""}，仅失败节点及其下游重算`);
      void api.flowRuns(token, active.id, 15).then((x) => setRuns(x.items)).catch(() => undefined);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function testNode(nodeId: string) {
    if (!active || !result) return;
    setTestingNode(nodeId);
    setErr("");
    try {
      const r = await api.testFlowNode(token, active.id, nodeId, result.run.id, { [inputKey]: query });
      setResult(r);
      setStatuses(Object.fromEntries(r.steps.map((s) => [s.node_id, { status: s.status as RunStatus, elapsed: s.elapsed_ms }])));
      setSelNode(nodeId);
      setMsg(`已单独运行节点 ${nodeId}`);
      void api.flowRuns(token, active.id, 15).then((x) => setRuns(x.items)).catch(() => undefined);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setTestingNode("");
    }
  }

  async function loadDiff(a: string, b: string) {
    if (!a || !b || a === b) {
      setDiff([]);
      return;
    }
    try {
      const [ra, rb] = await Promise.all([api.flowRunDetail(token, a), api.flowRunDetail(token, b)]);
      const byA = new Map(ra.steps.map((s) => [s.node_id, s]));
      const rows = rb.steps.map((sb) => {
        const sa = byA.get(sb.node_id);
        const changed = !sa || sa.status !== sb.status || JSON.stringify(sa.output) !== JSON.stringify(sb.output);
        return {
          node: sb.node_id,
          a: sa ? sa.status : "—",
          b: sb.status,
          da: sa?.elapsed_ms ?? 0,
          db: sb.elapsed_ms,
          changed,
        };
      });
      setDiff(rows);
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  function applyJson() {
    try {
      const parsed = JSON.parse(jsonText) as FlowSpec;
      setSpec(parsed);
      setGraphKey((k) => k + 1);
      setMsg("已应用 JSON（记得保存草稿）");
      setErr("");
    } catch (e) {
      setErr(`JSON 解析失败：${(e as Error).message}`);
    }
  }

  if (loading && items.length === 0) {
    return (
      <div className="flex items-center gap-2 p-6 text-[12px] text-muted-foreground">
        <Loader2 size={13} className="animate-spin" /> 读取编排图…
      </div>
    );
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 gap-2 overflow-hidden p-2">
      {/* 流程列表 */}
      <div className={`${listOpen ? "flex w-52" : "hidden"} shrink-0 flex-col rounded-lg border bg-card`}>
        <div className="flex items-center gap-1.5 border-b px-2 py-1.5 text-[12px] font-semibold">
          <GitBranch size={13} /> 服务编排
          <button onClick={() => void createFlow()} className="ml-auto rounded border px-1.5 py-0.5 text-[10px] hover:border-brand/40 hover:text-brand">
            + 新建
          </button>
        </div>
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-1">
          {items.map((f) => (
            <button
              key={f.id}
              onClick={() => void open(f.id)}
              className={`mb-1 w-full rounded px-1.5 py-1 text-left ${f.id === active?.id ? "bg-accent" : "hover:bg-accent/50"}`}
            >
              <div className="truncate text-[11.5px]">{f.name}</div>
              <div className="flex items-center gap-1 text-[9.5px] text-muted-foreground">
                <span className={f.version > 0 ? "rounded bg-emerald-500/15 px-1 text-emerald-600" : "rounded bg-accent px-1"}>
                  {f.version > 0 ? `v${f.version}` : "未发布"}
                </span>
                {f.id === active?.id ? spec.nodes.length : (f.summary?.nodes ?? 0)} 节点 ·{" "}
                {f.summary?.layers ?? 0} 层
                {f.id === active?.id && dirty ? " · 未保存" : ""}
              </div>
            </button>
          ))}
        </div>
      </div>

      {active ? (
        <>
          <div className="flex min-w-0 flex-1 flex-col gap-2 overflow-hidden">
            {/* 工具栏 */}
            <div className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-lg border bg-card px-2 py-1.5">
              <button
                onClick={() => setListOpen((v) => !v)}
                title={listOpen ? "收起流程列表（给画布腾地方）" : "展开流程列表"}
                className="rounded border px-1.5 py-0.5 text-[10.5px] hover:border-brand/40"
              >
                {listOpen ? "«" : "»"}
              </button>
              <span className="text-[12.5px] font-semibold">{active.name}</span>
              <span className="rounded bg-accent px-1.5 py-0.5 text-[9.5px] text-muted-foreground">
                {active.status === "published" ? `已发布 v${active.version}` : "草稿"}
              </span>
              <span className="text-[9.5px] text-muted-foreground">
                {spec.nodes.length} 节点 / {spec.edges.length} 边
              </span>
              {dirty && (
                <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[9.5px] text-amber-600" title="画布内容与已发布版本不一致">
                  有未保存改动
                </span>
              )}
              <div className="ml-auto flex items-center gap-1">
                <button onClick={undo} title="撤销 (Ctrl+Z)" className="rounded border px-1.5 py-0.5 text-[10.5px] hover:border-brand/40">
                  撤销
                </button>
                <button onClick={redo} title="重做 (Ctrl+Shift+Z)" className="rounded border px-1.5 py-0.5 text-[10.5px] hover:border-brand/40">
                  重做
                </button>
                <button onClick={relayout} title="按拓扑层重新排版" className="rounded border px-1.5 py-0.5 text-[10.5px] hover:border-brand/40">
                  重新排版
                </button>
                <button onClick={() => setJsonOpen((v) => !v)} className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10.5px]">
                  <Code2 size={10} /> {jsonOpen ? "收起 JSON" : "高级 JSON"}
                </button>
                <button onClick={() => void save()} className="rounded border px-1.5 py-0.5 text-[10.5px]">
                  {busy === "save" ? "保存中…" : "保存草稿"}
                </button>
                <button onClick={() => void publish()} className="flex items-center gap-1 rounded border border-brand/40 px-1.5 py-0.5 text-[10.5px] text-brand">
                  <Upload size={10} /> {busy === "publish" ? "发布中…" : "发布"}
                </button>
              </div>
            </div>

            {err && (
              <div className="flex items-start gap-1.5 rounded border border-destructive/30 bg-destructive/5 px-2 py-1.5 text-[11px] text-destructive">
                <AlertCircle size={12} className="mt-0.5 shrink-0" /> {err}
              </div>
            )}
            {msg && (
              <div className="flex items-center gap-1.5 rounded border border-emerald-500/30 bg-emerald-500/5 px-2 py-1 text-[11px] text-emerald-600">
                <Check size={11} /> {msg}
              </div>
            )}

            {jsonOpen && (
              <div className="rounded-lg border bg-card p-1.5">
                <textarea
                  value={jsonText}
                  onChange={(e) => setJsonText(e.target.value)}
                  spellCheck={false}
                  className="scroll-thin h-32 w-full rounded border bg-background p-1.5 font-mono text-[10.5px]"
                />
                <button onClick={applyJson} className="mt-1 rounded border px-2 py-0.5 text-[10.5px]">
                  应用到画布
                </button>
              </div>
            )}

            <FlowCanvas
              key={graphKey}
              spec={spec}
              statuses={statuses}
              selectedNode={selNode}
              selectedEdge={selEdge}
              onChange={applySpec}
              onSelectNode={setSelNode}
              onSelectEdge={setSelEdge}
            />

            {/* 运行条 */}
            <div className="flex items-center gap-2 rounded-lg border bg-card px-2 py-1.5">
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={`运行输入（$input.${inputKey}）`}
                className="flex-1 rounded border bg-background px-2 py-1 text-[11.5px]"
              />
              <button
                onClick={() => void run()}
                disabled={active.version === 0}
                title={active.version === 0 ? "先发布版本才能运行（运行必须可复现）" : "运行已发布版本"}
                className="flex items-center gap-1 rounded bg-brand px-2.5 py-1 text-[11.5px] text-white disabled:opacity-40"
              >
                <Play size={11} /> {busy === "run" ? "运行中…" : `运行 v${active.version || "?"}`}
              </button>
            </div>

            {result && (
              <div className="scroll-thin max-h-44 overflow-y-auto rounded-lg border bg-card text-[10.5px]">
                <div className="sticky top-0 flex items-center gap-2 border-b bg-card px-2 py-1 font-medium">
                  运行追踪
                  <span className="text-[9px] font-normal text-muted-foreground">点某一行可在右侧看该节点的输入/输出</span>
                  <span className="ml-auto flex items-center gap-1">
                    <span className="rounded bg-accent px-1 text-[9px] text-muted-foreground">
                      {result.run.mode === "rerun" ? "重跑" : result.run.mode === "node_test" ? "单节点" : "完整"}
                    </span>
                    {result.run.failed_count > 0 && (
                      <button
                        onClick={() => void rerunFromFailure()}
                        className="rounded border border-amber-500/50 px-1.5 py-0.5 text-[9.5px] text-amber-600 hover:bg-amber-500/10"
                      >
                        {busy === "rerun" ? "重跑中…" : "从失败处重跑"}
                      </button>
                    )}
                  </span>
                </div>
                {result.steps.map((st) => (
                  <button
                    key={st.node_id}
                    onClick={() => {
                      setSelNode(st.node_id);
                      setSelEdge(null);
                    }}
                    className={`flex w-full items-center gap-2 px-2 py-0.5 text-left hover:bg-accent/60 ${
                      selNode === st.node_id ? "bg-accent" : ""
                    }`}
                  >
                    <span className="w-6 shrink-0 text-[9px] text-muted-foreground">L{st.layer}</span>
                    <span className="w-28 shrink-0 truncate">{st.node_id}</span>
                    <span className="w-16 shrink-0 text-[9px] text-muted-foreground">{st.type}</span>
                    <span
                      className={`w-16 shrink-0 ${
                        st.status === "ok"
                          ? "text-emerald-600"
                          : st.status === "failed"
                            ? "text-destructive"
                            : "text-muted-foreground"
                      }`}
                    >
                      {st.status === "gated" ? "跳过·条件" : st.status}
                    </span>
                    <span className="w-14 shrink-0 tabular-nums text-muted-foreground">{st.elapsed_ms}ms</span>
                    <span className="min-w-0 flex-1 truncate text-muted-foreground">
                      {st.error || compact(st.output)}
                    </span>
                  </button>
                ))}
              </div>
            )}

            {result && (
              <div className="rounded-lg border bg-card px-2 py-1.5 text-[11px]">
                {result.run.status === "waiting" && (
                  <div className="mb-1.5 flex flex-wrap items-center gap-1.5 rounded border border-amber-500/40 bg-amber-500/5 px-2 py-1.5">
                    <span className="text-[10px] font-medium text-amber-600">等待人工审批</span>
                    <span className="text-[10px] text-muted-foreground">
                      审批人请在「审批中心」处理；发起人不能自批
                    </span>
                    <input
                      value={gateNote}
                      onChange={(e) => setGateNote(e.target.value)}
                      placeholder="批注（驳回建议填写）"
                      className="ml-auto w-40 rounded border bg-background px-1.5 py-0.5 text-[10px]"
                    />
                    <button
                      disabled={gateBusy}
                      onClick={() => void decideGate(true)}
                      className="rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white disabled:opacity-50"
                    >
                      批准并继续
                    </button>
                    <button
                      disabled={gateBusy}
                      onClick={() => void decideGate(false)}
                      className="rounded border border-destructive/40 px-2 py-0.5 text-[10px] text-destructive disabled:opacity-50"
                    >
                      驳回
                    </button>
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold">运行 {result.run.id.slice(0, 12)}…</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[9.5px] ${
                      result.run.status === "succeeded"
                        ? "bg-emerald-500/15 text-emerald-600"
                        : result.run.status === "partial" || result.run.status === "waiting"
                          ? "bg-amber-500/15 text-amber-600"
                          : "bg-destructive/15 text-destructive"
                    }`}
                  >
                    {result.run.status === "waiting" ? "等待审批" : result.run.status}
                  </span>
                  <span className="text-[9.5px] text-muted-foreground">
                    v{result.run.version} · {result.run.elapsed_ms}ms · ok {result.run.ok_count} / 失败 {result.run.failed_count} / 跳过 {result.run.skipped_count}
                  </span>
                  {result.run.trace_id && (
                    <span className="ml-auto flex items-center gap-1">
                      <span className="select-all font-mono text-[9px] text-muted-foreground">
                        {result.run.trace_id.slice(0, 16)}…
                      </span>
                      <button
                        onClick={() => void navigator.clipboard?.writeText(String(result.run.trace_id))}
                        title="复制完整 trace_id，去链路页查这条运行"
                        className="rounded border px-1 py-0.5 text-[9px] hover:border-brand/40 hover:text-brand"
                      >
                        复制链路 ID
                      </button>
                      {onOpenTrace && (
                        <button
                          onClick={() => onOpenTrace(String(result.run.trace_id))}
                          className="rounded border px-1 py-0.5 text-[9px] text-brand hover:bg-brand/5"
                          title="跳到链路页查看这条运行的模型/工具调用"
                        >
                          去链路看 →
                        </button>
                      )}
                    </span>
                  )}
                </div>
                <div className="mt-1 max-h-24 min-w-0 overflow-y-auto whitespace-pre-wrap break-words text-[10.5px] text-muted-foreground">
                  {String((result.run.output as { text?: string })?.text ?? JSON.stringify(result.run.output)).slice(0, 600)}
                </div>
              </div>
            )}
            {runs.length > 0 && (
              <details className="rounded-lg border bg-card px-2 py-1 text-[10.5px]" open={diff.length > 0}>
                <summary className="cursor-pointer select-none py-0.5">
                  运行历史（{runs.length}）· 选两次可对比差异
                </summary>
                <div className="flex flex-wrap items-center gap-1 py-1">
                  <select
                    value={compare.a}
                    onChange={(e) => {
                      const next = { ...compare, a: e.target.value };
                      setCompare(next);
                      void loadDiff(next.a, next.b);
                    }}
                    className="rounded border bg-background px-1 py-0.5 text-[10px]"
                  >
                    <option value="">基线…</option>
                    {runs.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.id.slice(3, 11)} · {r.mode === "rerun" ? "重跑" : r.mode === "node_test" ? "单节点" : "完整"} · {r.status} · {r.elapsed_ms}ms
                      </option>
                    ))}
                  </select>
                  <span className="text-muted-foreground">vs</span>
                  <select
                    value={compare.b}
                    onChange={(e) => {
                      const next = { ...compare, b: e.target.value };
                      setCompare(next);
                      void loadDiff(next.a, next.b);
                    }}
                    className="rounded border bg-background px-1 py-0.5 text-[10px]"
                  >
                    <option value="">对比…</option>
                    {runs.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.id.slice(3, 11)} · {r.mode === "rerun" ? "重跑" : r.mode === "node_test" ? "单节点" : "完整"} · {r.status} · {r.elapsed_ms}ms
                      </option>
                    ))}
                  </select>
                  <button
                    onClick={() => {
                      setCompare({ a: "", b: "" });
                      setDiff([]);
                    }}
                    className="rounded border px-1.5 py-0.5 text-[9.5px]"
                  >
                    清除
                  </button>
                </div>
                {diff.length > 0 && (
                  <div className="max-h-32 overflow-y-auto border-t">
                    {diff
                      .filter((d) => d.changed || d.da !== d.db)
                      .map((d) => (
                        <div key={d.node} className="flex items-center gap-2 border-b border-dashed px-1 py-0.5 last:border-0">
                          <span className="w-24 shrink-0 truncate">{d.node}</span>
                          <span className="w-24 shrink-0 text-muted-foreground">
                            {d.a} → <b className={d.a !== d.b ? "text-amber-600" : ""}>{d.b}</b>
                          </span>
                          <span className="w-28 shrink-0 tabular-nums text-muted-foreground">
                            {d.da}ms → {d.db}ms
                            {d.db > d.da * 1.5 && d.da > 50 ? " ⚠ 变慢" : ""}
                          </span>
                          <span className="min-w-0 flex-1 truncate text-[9.5px] text-muted-foreground">
                            {d.changed ? "输出有变化" : "输出相同"}
                          </span>
                        </div>
                      ))}
                    {diff.filter((d) => !d.changed && d.da === d.db).length > 0 && (
                      <div className="px-1 py-0.5 text-[9px] text-muted-foreground">
                        其余 {diff.filter((d) => !d.changed && d.da === d.db).length} 个节点无差异
                      </div>
                    )}
                  </div>
                )}
              </details>
            )}

          </div>

          {/* 右侧：节点配置 / 连线条件 */}
          {selected ? (
            <NodeConfigPanel
              nodeId={selected.id}
              data={{ label: selected.name || selected.id, nodeType: selected.type, config: (selected.config ?? {}) as Record<string, unknown>, status: "idle" }}
              tools={tools}
              agents={agents}
              upstream={upstreamOf(selected.id)}
              lastRun={result?.steps.find((x) => x.node_id === selected.id)}
              onTest={result ? () => void testNode(selected.id) : undefined}
              testing={testingNode === selected.id}
              testHint={result ? "用上次运行的上游输出，只跑这一步" : "先完整运行一次才能单步试跑"}
              onChange={(patch: Partial<CanvasNodeData>) => {
                applySpec({
                  ...spec,
                  nodes: spec.nodes.map((n) =>
                    n.id === selected.id
                      ? {
                          ...n,
                          name: patch.label ?? n.name,
                          config: (patch.config ?? n.config) as Record<string, unknown>,
                        }
                      : n,
                  ),
                } as FlowSpec);
              }}
              onDelete={() => {
                applySpec({
                  ...spec,
                  nodes: spec.nodes.filter((n) => n.id !== selected.id),
                  edges: spec.edges.filter((e) => e.source !== selected.id && e.target !== selected.id),
                });
                setSelNode(null);
                setGraphKey((k) => k + 1);
              }}
              onClose={() => setSelNode(null)}
            />
          ) : selEdge ? (
            <div className="flex w-72 shrink-0 flex-col rounded-lg border bg-card">
              <div className="border-b px-2.5 py-2 text-[12px] font-semibold">连线条件</div>
              <div className="space-y-2 p-2.5 text-[11px]">
                <div className="text-muted-foreground">决定这条边在什么情况下生效</div>
                <select
                  value={(spec.edges.find((e) => `e_${e.source}_${e.target}` === selEdge || selEdge.includes(`${e.source}_${e.target}`))?.when) || "success"}
                  onChange={(e) => {
                    const when = e.target.value;
                    applySpec({
                      ...spec,
                      edges: spec.edges.map((x) => (selEdge.includes(`${x.source}_${x.target}`) ? { ...x, when } : x)),
                    });
                    setGraphKey((k) => k + 1);
                  }}
                  className="w-full rounded border bg-background px-1.5 py-1"
                >
                  {WHEN_OPTIONS.map((w) => (
                    <option key={w} value={w}>
                      {w}
                    </option>
                  ))}
                </select>
                <div className="rounded border border-dashed px-1.5 py-1 text-[9.5px] text-muted-foreground">
                  success：上游成功 · failure：上游失败 · true/false：条件分支 · always：无论上游状态
                </div>
              </div>
            </div>
          ) : null}
        </>
      ) : (
        <div className="grid flex-1 place-items-center rounded-lg border bg-card text-[12px] text-muted-foreground">
          选择或新建一个编排图
        </div>
      )}
    </div>
  );
}

/** 运行追踪里每行只显示一句摘要，完整内容点开节点看 */
function compact(output: unknown): string {
  if (output === null || output === undefined) return "";
  if (typeof output === "string") return output.slice(0, 120);
  try {
    const text = JSON.stringify(output);
    // 优先展示人看得懂的字段
    const obj = output as Record<string, unknown>;
    for (const key of ["text", "verdict", "answer", "value", "branch", "reason"]) {
      if (typeof obj[key] === "string") return String(obj[key]).slice(0, 120);
    }
    return text.slice(0, 120);
  } catch {
    return "";
  }
}
