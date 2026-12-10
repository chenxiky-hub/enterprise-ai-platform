import { useCallback, useEffect, useState } from "react";
import { FlaskConical, Loader2, Play, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api } from "../api/client";
import type { AgentAdmin, EvalCaseItem, EvalRunItem } from "../api/types";
import { cn } from "../lib/cn";
import { hasPerm } from "../lib/perms";

const SCORER_OPTIONS = [
  { v: "contains", label: "关键词包含", hint: "期望每行一个关键词，全部命中才算过（推荐冒烟用）" },
  { v: "exact", label: "全文一致", hint: "输出与期望去空白后全等（事实型答案）" },
  { v: "llm", label: "LLM 判定", hint: "期望写判定标准，由判定模型按标准打分（会额外花一次模型调用）" },
];

const LEVEL_OPTIONS = [
  { v: "L1", label: "L1 门禁", hint: "发布前必须全过的冒烟用例（少而精）" },
  { v: "L2", label: "L2 回归", hint: "全量回归用例，出得分报告做版本对比" },
];

function fmtPct(v: number): string {
  return `${(v * 100).toFixed(0)}%`;
}

function fmtTime(t: string | null): string {
  return t ? t.replace("T", " ").slice(0, 19) : "-";
}

export function EvalsView({
  token,
  permissions,
  onOpenTrace,
}: {
  token: string;
  permissions: string[];
  onOpenTrace?: (traceId: string) => void;
}) {
  const canWrite = hasPerm(permissions, "admin:eval:write");

  const [agents, setAgents] = useState<AgentAdmin[]>([]);
  const [agentName, setAgentName] = useState("");
  const [cases, setCases] = useState<EvalCaseItem[]>([]);
  const [runs, setRuns] = useState<EvalRunItem[]>([]);
  const [selectedRun, setSelectedRun] = useState<EvalRunItem | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const [a, c, r] = await Promise.all([
        api.listAgentsAdmin(token),
        api.evalCases(token, agentName),
        api.evalRuns(token, agentName),
      ]);
      setAgents(a.items);
      if (!agentName && a.items.length > 0) setAgentName((cur) => cur || a.items[0].name);
      setCases(c.items);
      setRuns(r.items);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [token, agentName]);

  useEffect(() => {
    void load();
  }, [load]);

  const runEval = async (level: "L1" | "L2") => {
    if (!agentName) return;
    setRunning(true);
    setError("");
    setNotice("");
    try {
      const resp = await api.triggerEvalRun(token, agentName, level);
      setSelectedRun(resp.run);
      setNotice(
        resp.run.total === 0
          ? "没有该级别的用例，评测空跑（门禁不会拦截）——先建用例"
          : `评测完成：${resp.run.passed}/${resp.run.total} 通过（${fmtPct(resp.run.pass_rate)}）`,
      );
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRunning(false);
    }
  };

  const current = agents.find((a) => a.name === agentName);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      {/* Agent 选择与操作条 */}
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <span className="text-xs text-muted-foreground">Agent</span>
        <select
          value={agentName}
          onChange={(e) => setAgentName(e.target.value)}
          className="rounded-md border bg-background px-2 py-1 text-xs"
        >
          {agents.length === 0 && <option value="">（暂无 Agent）</option>}
          {agents.map((a) => (
            <option key={a.name} value={a.name}>
              {a.display_name || a.name}
              {a.published_version ? ` · v${a.published_version}` : " · 未发布"}
            </option>
          ))}
        </select>
        {current && (
          <span className="text-xs text-muted-foreground">
            发布版本 v{current.published_version || 0}（评测测的是发布快照）
          </span>
        )}
        {canWrite && agentName && (
          <div className="ml-auto flex gap-1">
            <button
              type="button"
              disabled={running}
              onClick={() => void runEval("L1")}
              className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs hover:bg-secondary disabled:opacity-50"
            >
              {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />} 跑 L1 冒烟
            </button>
            <button
              type="button"
              disabled={running}
              onClick={() => void runEval("L2")}
              className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs hover:bg-secondary disabled:opacity-50"
            >
              跑 L2 全量
            </button>
            <button
              type="button"
              onClick={() => setShowCreate(true)}
              className="inline-flex items-center gap-1 rounded-md bg-primary px-2.5 py-1 text-xs text-primary-foreground"
            >
              <Plus className="h-3.5 w-3.5" /> 新建用例
            </button>
          </div>
        )}
      </div>

      {error && <div className="px-4 py-2 text-xs text-red-600">{error}</div>}
      {notice && <div className="px-4 py-2 text-xs text-emerald-600">{notice}</div>}

      {/* 评测报告（最近） */}
      <div className="px-4 py-3">
        <div className="mb-2 flex items-center gap-2">
          <FlaskConical className="h-4 w-4 text-muted-foreground" />
          <h3 className="text-sm font-medium">评测报告</h3>
          <span className="text-xs text-muted-foreground">trigger=gate 是发布门禁产物；L1 全过才放行发布</span>
          <button
            type="button"
            onClick={() => void load()}
            className="ml-auto inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs hover:bg-secondary"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 刷新
          </button>
        </div>
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th className="py-1.5 pr-3">时间</th>
              <th className="py-1.5 pr-3">级别</th>
              <th className="py-1.5 pr-3">触发</th>
              <th className="py-1.5 pr-3">版本</th>
              <th className="py-1.5 pr-3">结果</th>
              <th className="py-1.5 pr-3">耗时</th>
              <th className="py-1.5 pr-3">模型</th>
              <th className="py-1.5 pr-3" />
            </tr>
          </thead>
          <tbody>
            {runs.slice(0, 30).map((r) => (
              <tr key={r.id} className={cn("border-b last:border-0", selectedRun?.id === r.id && "bg-secondary/40")}>
                <td className="py-1.5 pr-3">{fmtTime(r.created_at)}</td>
                <td className="py-1.5 pr-3">{r.level}</td>
                <td className="py-1.5 pr-3">{r.trigger === "gate" ? "门禁" : "手动"}</td>
                <td className="py-1.5 pr-3">{r.version ? `v${r.version}` : "-"}</td>
                <td className="py-1.5 pr-3">
                  {r.status !== "completed" ? (
                    <span className="text-red-600">异常</span>
                  ) : r.total === 0 ? (
                    <span className="text-muted-foreground">无用例</span>
                  ) : r.failed === 0 ? (
                    <span className="font-medium text-emerald-600">{r.passed}/{r.total} 通过</span>
                  ) : (
                    <span className="font-medium text-red-600">{r.passed}/{r.total} 通过</span>
                  )}
                </td>
                <td className="py-1.5 pr-3">{(r.duration_ms / 1000).toFixed(1)}s</td>
                <td className="py-1.5 pr-3 text-muted-foreground">{r.model_id || "-"}</td>
                <td className="py-1.5 pr-3">
                  <button
                    type="button"
                    onClick={() => setSelectedRun(r)}
                    className="rounded-md border px-2 py-0.5 hover:bg-secondary"
                  >
                    明细
                  </button>
                </td>
              </tr>
            ))}
            {runs.length === 0 && (
              <tr>
                <td colSpan={8} className="py-3 text-center text-muted-foreground">
                  还没有评测记录——先建几条 L1 用例，发布 Agent 版本时门禁会自动跑
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {/* 失败明细（点开报告后） */}
      {selectedRun && (
        <div className="border-t px-4 py-3">
          <div className="mb-2 flex items-center gap-2">
            <h3 className="text-sm font-medium">报告明细 {selectedRun.id.slice(0, 14)}…</h3>
            {selectedRun.detail?.error && (
              <span className="text-xs text-red-600">{selectedRun.detail.error}</span>
            )}
            <button
              type="button"
              onClick={() => setSelectedRun(null)}
              className="ml-auto rounded-md border px-2 py-0.5 text-xs hover:bg-secondary"
            >
              收起
            </button>
          </div>
          <div className="space-y-2">
            {(selectedRun.detail?.warnings ?? []).map((w) => (
              <div key={w} className="rounded-lg border border-amber-300 bg-amber-50 p-2 text-xs text-amber-800">
                {w}
              </div>
            ))}
            {(selectedRun.detail?.cases ?? []).map((c) => (
              <div key={c.case_id} className="rounded-lg border bg-card p-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={cn("rounded px-1.5 py-0.5", c.passed ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-700")}>
                    {c.passed ? "通过" : "失败"}
                  </span>
                  <span className="font-medium">{c.name}</span>
                  <span className="text-muted-foreground">
                    {c.level} · {SCORER_OPTIONS.find((s) => s.v === c.scorer)?.label ?? c.scorer} · {c.latency_ms}ms
                  </span>
                </div>
                {!c.passed && <div className="mt-1 text-red-600">{c.reason}</div>}
                {!c.passed && c.actual && (
                  <details className="mt-1">
                    <summary className="cursor-pointer text-muted-foreground">Agent 实际输出</summary>
                    <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-secondary/60 p-2">{c.actual}</pre>
                  </details>
                )}
                {onOpenTrace && c.trace_id && (
                  <button type="button" onClick={() => onOpenTrace(c.trace_id)} className="mt-1 text-blue-600 hover:underline">
                    查看链路 {c.trace_id.slice(0, 12)}…
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 用例清单 */}
      <div className="border-t px-4 py-3">
        <div className="mb-2 flex items-center gap-2">
          <h3 className="text-sm font-medium">用例（{cases.length}）</h3>
          <span className="text-xs text-muted-foreground">L1 = 门禁冒烟 · L2 = 全量回归</span>
        </div>
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th className="py-1.5 pr-3">名称</th>
              <th className="py-1.5 pr-3">级别</th>
              <th className="py-1.5 pr-3">判分</th>
              <th className="py-1.5 pr-3">输入</th>
              <th className="py-1.5 pr-3">期望</th>
              <th className="py-1.5 pr-3">状态</th>
              <th className="py-1.5 pr-3" />
            </tr>
          </thead>
          <tbody>
            {cases.map((c) => (
              <tr key={c.id} className="border-b last:border-0">
                <td className="py-1.5 pr-3 font-medium">{c.name}</td>
                <td className="py-1.5 pr-3">{c.level}</td>
                <td className="py-1.5 pr-3">{SCORER_OPTIONS.find((s) => s.v === c.scorer)?.label ?? c.scorer}</td>
                <td className="max-w-[200px] truncate py-1.5 pr-3 text-muted-foreground" title={c.input}>{c.input}</td>
                <td className="max-w-[200px] truncate py-1.5 pr-3 text-muted-foreground" title={c.expected}>{c.expected}</td>
                <td className="py-1.5 pr-3">
                  {c.enabled ? <span className="text-emerald-600">启用</span> : <span className="text-muted-foreground">停用</span>}
                </td>
                <td className="py-1.5 pr-3">
                  {canWrite && (
                    <button
                      type="button"
                      onClick={async () => {
                        await api.deleteEvalCase(token, c.id);
                        await load();
                      }}
                      className="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 hover:bg-secondary"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {cases.length === 0 && (
              <tr>
                <td colSpan={7} className="py-3 text-center text-muted-foreground">
                  还没有用例——建议先给核心能力建 2~3 条 L1（关键词包含判分），发布门禁立即生效
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {showCreate && (
        <CreateCaseDialog
          token={token}
          agentName={agentName}
          onClose={() => setShowCreate(false)}
          onCreated={() => {
            setShowCreate(false);
            void load();
          }}
        />
      )}
    </div>
  );
}

function CreateCaseDialog({
  token,
  agentName,
  onClose,
  onCreated,
}: {
  token: string;
  agentName: string;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [level, setLevel] = useState("L1");
  const [scorer, setScorer] = useState("contains");
  const [input, setInput] = useState("");
  const [expected, setExpected] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const scorerHint = SCORER_OPTIONS.find((s) => s.v === scorer)?.hint ?? "";
  const levelHint = LEVEL_OPTIONS.find((l) => l.v === level)?.hint ?? "";

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      await api.createEvalCase(token, {
        agent_name: agentName,
        name,
        level,
        scorer,
        input,
        expected,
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
      <div className="w-full max-w-lg rounded-xl border bg-card p-5 shadow-xl" onClick={(ev) => ev.stopPropagation()}>
        <h3 className="mb-3 text-sm font-medium">新建评测用例（{agentName}）</h3>
        <div className="space-y-3 text-xs">
          <label className="block">
            <span className="text-muted-foreground">用例名</span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="如：采购查询-带单号"
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5"
            />
          </label>
          <label className="block">
            <span className="text-muted-foreground">级别</span>
            <select value={level} onChange={(e) => setLevel(e.target.value)} className="mt-1 w-full rounded-md border bg-background px-2 py-1.5">
              {LEVEL_OPTIONS.map((l) => (
                <option key={l.v} value={l.v}>{l.label}</option>
              ))}
            </select>
            <span className="text-muted-foreground">{levelHint}</span>
          </label>
          <label className="block">
            <span className="text-muted-foreground">判分器</span>
            <select value={scorer} onChange={(e) => setScorer(e.target.value)} className="mt-1 w-full rounded-md border bg-background px-2 py-1.5">
              {SCORER_OPTIONS.map((s) => (
                <option key={s.v} value={s.v}>{s.label}</option>
              ))}
            </select>
            <span className="text-muted-foreground">{scorerHint}</span>
          </label>
          <label className="block">
            <span className="text-muted-foreground">用户输入</span>
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              rows={3}
              placeholder="发给 Agent 的问题，如：PO202403210003 到哪了"
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5"
            />
          </label>
          <label className="block">
            <span className="text-muted-foreground">
              期望{scorer === "contains" ? "（每行一个关键词）" : scorer === "exact" ? "（期望全文）" : "（判定标准描述）"}
            </span>
            <textarea
              value={expected}
              onChange={(e) => setExpected(e.target.value)}
              rows={3}
              placeholder={scorer === "contains" ? "如：\n在途\nPO202403210003" : "输出应包含单号、当前状态节点与预计到达时间"}
              className="mt-1 w-full rounded-md border bg-background px-2 py-1.5"
            />
          </label>
          {error && <div className="text-red-600">{error}</div>}
          <div className="flex justify-end gap-2 pt-1">
            <button type="button" onClick={onClose} className="rounded-md border px-3 py-1.5 hover:bg-secondary">
              取消
            </button>
            <button
              type="button"
              disabled={busy || !name.trim() || !input.trim() || (scorer !== "llm" && !expected.trim())}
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
