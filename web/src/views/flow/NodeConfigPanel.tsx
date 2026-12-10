import { useMemo } from "react";
import { Trash2, X } from "lucide-react";
import type { CanvasNodeData, FlowNodeType } from "./graph";

/**
 * 节点配置面板：点画布上的节点，右侧按类型给表单。
 *
 * 为什么按类型给不同表单，而不是一个 JSON 框：
 *   配置一个工具节点要写 {"tool":"ifs.order_status","args":{"order_nos":["$q.value"]}}，
 *   写错一个引号就整张图跑不起来。表单把"必填项"变成下拉/输入框，
 *   把"引用上游"变成可点选的变量提示，出错的概率直接降一个数量级。
 *   JSON 编辑仍保留（作为高级模式），但不是唯一入口。
 */

export interface PanelProps {
  nodeId: string;
  data: CanvasNodeData;
  /** 上次运行该节点的结果：配置时最想知道"上次到底传了什么/返回了什么" */
  lastRun?: { status: string; elapsed_ms: number; output: unknown; error: string };
  tools: string[];
  agents: string[];
  upstream: string[];
  onChange: (patch: Partial<CanvasNodeData>) => void;
  onDelete: () => void;
  onClose: () => void;
  /** 只跑这一个节点（用上次运行的上游输出），调提示词时最常用 */
  onTest?: () => void;
  testing?: boolean;
  testHint?: string;
}

const OPS = ["gt", "gte", "lt", "lte", "eq", "ne"];
const JOIN_MODES = ["concat", "first", "summary", "verdict"];
const COND_OPS = ["not_empty", "contains", "equals", "gt", "lt"];

export function NodeConfigPanel({
  nodeId,
  data,
  tools,
  agents,
  upstream,
  lastRun,
  onChange,
  onDelete,
  onClose,
  onTest,
  testing,
  testHint,
}: PanelProps) {
  const cfg = data.config ?? {};
  const setCfg = (patch: Record<string, unknown>) => onChange({ config: { ...cfg, ...patch } });

  const refs = useMemo(() => upstream.map((u) => `$${u}`), [upstream]);

  return (
    <div className="flex w-72 shrink-0 flex-col rounded-lg border bg-card">
      <div className="flex items-center gap-1.5 border-b px-2.5 py-2">
        <span className="text-[12px] font-semibold">节点配置</span>
        <code className="rounded bg-accent px-1 text-[10px] text-muted-foreground">{nodeId}</code>
        <button onClick={onClose} className="ml-auto rounded p-0.5 hover:bg-accent" title="关闭">
          <X size={13} />
        </button>
      </div>

      <div className="scroll-thin min-h-0 flex-1 space-y-2.5 overflow-y-auto p-2.5 text-[11.5px]">
        <Field label="名称">
          <input
            value={data.label}
            onChange={(e) => onChange({ label: e.target.value })}
            className="w-full rounded border bg-background px-1.5 py-1"
          />
        </Field>

        <div className="text-[10px] text-muted-foreground">
          类型：{data.nodeType}（类型由左侧拖入时确定，不可改）
        </div>

        {data.nodeType === "input" && (
          <Field label="输入字段名" hint="运行时按这个名字传参，例如 po">
            <input
              value={String(cfg.key ?? "query")}
              onChange={(e) => setCfg({ key: e.target.value })}
              className="w-full rounded border bg-background px-1.5 py-1 font-mono"
            />
          </Field>
        )}

        {data.nodeType === "approval" && (
          <>
            <Field label="卡点标题" hint="审批人看到的标题，写清'批什么'">
              <input
                value={String(cfg.title ?? "需要人工确认")}
                onChange={(e) => setCfg({ title: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1"
              />
            </Field>
            <Field label="为什么需要审批" hint="会写进审批单理由，便于审批人判断">
              <textarea
                value={String(cfg.reason ?? "")}
                onChange={(e) => setCfg({ reason: e.target.value })}
                rows={3}
                placeholder="例如：涉及外部供应商数据 / 金额超过阈值"
                className="w-full rounded border bg-background px-1.5 py-1"
              />
            </Field>
            <div className="rounded border border-amber-500/40 bg-amber-500/5 px-2 py-1.5 text-[10px] text-muted-foreground">
              运行到这里会**暂停**，审批人在「审批中心」通过后才继续；已完成的节点不会重跑。
            </div>
          </>
        )}

        {data.nodeType === "tool" && (
          <>
            <Field label="工具" hint="从 MCP 网关已发现的工具里选">
              <input
                list="flow-tools"
                value={String(cfg.tool ?? "")}
                onChange={(e) => setCfg({ tool: e.target.value })}
                placeholder="ifs.order_status"
                className="w-full rounded border bg-background px-1.5 py-1 font-mono"
              />
              <datalist id="flow-tools">
                {tools.map((t) => (
                  <option key={t} value={t} />
                ))}
              </datalist>
            </Field>
            <Field label="参数（JSON）" hint="值可引用上游：$节点id.字段 或 $input">
              <JsonArea value={cfg.args} onChange={(v) => setCfg({ args: v })} rows={5} />
            </Field>
            {refs.length > 0 && <RefHints refs={refs} />}
          </>
        )}

        {data.nodeType === "agent" && (
          <>
            <Field label="Agent（发布快照）">
              <input
                list="flow-agents"
                value={String(cfg.agent ?? "")}
                onChange={(e) => setCfg({ agent: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1 font-mono"
              />
              <datalist id="flow-agents">
                {agents.map((a) => (
                  <option key={a} value={a} />
                ))}
              </datalist>
            </Field>
            <Field label="模型（可空）" hint="空则用注册表默认；建议显式指定，reasoner 会慢很多">
              <input
                value={String(cfg.model ?? "")}
                onChange={(e) => setCfg({ model: e.target.value })}
                placeholder="deepseek-v4-flash"
                className="w-full rounded border bg-background px-1.5 py-1 font-mono"
              />
            </Field>
            <Field label="任务提示词" hint="用 {input} 引用输入，{upstream} 引用上游内容">
              <textarea
                value={String(cfg.prompt ?? "")}
                onChange={(e) => setCfg({ prompt: e.target.value })}
                rows={5}
                className="scroll-thin w-full rounded border bg-background px-1.5 py-1 text-[11px]"
              />
            </Field>
            <RefHints refs={[...refs, "$input", "$upstream"]} />
          </>
        )}

        {data.nodeType === "compare" && (
          <>
            <Field label="左值" hint={'数字、$上游.字段，或 {"agg":{"ref":"$a.data","field":"qty"}}'}>
              <input
                value={asText(cfg.left)}
                onChange={(e) => setCfg({ left: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1 font-mono"
              />
            </Field>
            <Field label="比较符">
              <select
                value={String(cfg.op ?? "eq")}
                onChange={(e) => setCfg({ op: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1"
              >
                {OPS.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="右值" hint={'支持 {"sub":[a,b]} 与 {"agg":{"ref":"$a.data","field":"qty"}}'}>
              <input
                value={asText(cfg.right)}
                onChange={(e) => setCfg({ right: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1 font-mono"
              />
            </Field>
            <div className="grid grid-cols-2 gap-1.5">
              <Field label="通过文案">
                <input
                  value={String(cfg.ok_verdict ?? "一致")}
                  onChange={(e) => setCfg({ ok_verdict: e.target.value })}
                  className="w-full rounded border bg-background px-1.5 py-1"
                />
              </Field>
              <Field label="不通过文案">
                <input
                  value={String(cfg.fail_verdict ?? "不一致")}
                  onChange={(e) => setCfg({ fail_verdict: e.target.value })}
                  className="w-full rounded border bg-background px-1.5 py-1"
                />
              </Field>
            </div>
            <RefHints refs={refs} />
          </>
        )}

        {data.nodeType === "match" && (
          <>
            <Field label="左侧（应发）" hint="ref/key/value/minus/label 五个字段">
              <JsonArea value={cfg.left} onChange={(v) => setCfg({ left: v })} rows={6} />
            </Field>
            <Field label="右侧（实收）">
              <JsonArea value={cfg.right} onChange={(v) => setCfg({ right: v })} rows={6} />
            </Field>
            <label className="flex items-center gap-1.5 text-[11px]">
              <input
                type="checkbox"
                checked={Boolean(cfg.fail_on_extra ?? true)}
                onChange={(e) => setCfg({ fail_on_extra: e.target.checked })}
              />
              错发（多出应发清单外的货品）判不一致
            </label>
            <label className="flex items-center gap-1.5 text-[11px]">
              <input
                type="checkbox"
                checked={Boolean(cfg.fail_on_under ?? false)}
                onChange={(e) => setCfg({ fail_on_under: e.target.checked })}
              />
              欠收判不一致（部分接收场景通常不勾）
            </label>
            <RefHints refs={refs} />
          </>
        )}

        {data.nodeType === "join" && (
          <Field label="汇总方式" hint="verdict：把多个判定合成 一致/不一致/无法判定">
            <select
              value={String(cfg.mode ?? "concat")}
              onChange={(e) => setCfg({ mode: e.target.value })}
              className="w-full rounded border bg-background px-1.5 py-1"
            >
              {JOIN_MODES.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </Field>
        )}

        {data.nodeType === "condition" && (
          <>
            <Field label="左值">
              <input
                value={String(cfg.left ?? "")}
                onChange={(e) => setCfg({ left: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1 font-mono"
              />
            </Field>
            <Field label="判断">
              <select
                value={String(cfg.op ?? "not_empty")}
                onChange={(e) => setCfg({ op: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1"
              >
                {COND_OPS.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="右值">
              <input
                value={String(cfg.right ?? "")}
                onChange={(e) => setCfg({ right: e.target.value })}
                className="w-full rounded border bg-background px-1.5 py-1"
              />
            </Field>
            <RefHints refs={refs} />
          </>
        )}
        {lastRun && (
          <details className="rounded border bg-accent/30 px-1.5 py-1 text-[10px]">
            <summary className="cursor-pointer select-none">
              上次运行 · {lastRun.status} · {lastRun.elapsed_ms}ms
            </summary>
            {lastRun.error ? (
              <div className="mt-1 break-all text-destructive">{lastRun.error}</div>
            ) : (
              <pre className="scroll-thin mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all text-[9.5px] text-muted-foreground">
                {JSON.stringify(lastRun.output, null, 1)?.slice(0, 1200)}
              </pre>
            )}
          </details>
        )}
      </div>

      <div className="space-y-1 border-t p-2">
        <button
          onClick={onTest}
          disabled={!onTest || testing}
          title={testHint || "用上次运行的上游输出，只执行这个节点"}
          className="flex w-full items-center justify-center gap-1 rounded border border-brand/40 py-1 text-[11px] text-brand hover:bg-brand/5 disabled:opacity-40"
        >
          {testing ? "试运行中…" : "试运行此节点"}
        </button>
        <div className="text-center text-[9px] text-muted-foreground">{testHint || "需要先完整运行一次"}</div>
        <button
          onClick={onDelete}
          className="flex w-full items-center justify-center gap-1 rounded border border-destructive/40 py-1 text-[11px] text-destructive hover:bg-destructive/5"
        >
          <Trash2 size={11} /> 删除节点
        </button>
      </div>
    </div>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="mb-0.5 text-[10.5px] text-muted-foreground">{label}</div>
      {children}
      {hint && <div className="mt-0.5 text-[9.5px] text-muted-foreground/80">{hint}</div>}
    </div>
  );
}

function RefHints({ refs }: { refs: string[] }) {
  const unique = Array.from(new Set(refs)).slice(0, 6);
  if (!unique.length) return null;
  return (
    <div className="rounded border border-dashed px-1.5 py-1">
      <div className="mb-0.5 text-[9.5px] text-muted-foreground">可引用</div>
      <div className="flex flex-wrap gap-1">
        {unique.map((r) => (
          <code key={r} className="rounded bg-accent px-1 text-[9.5px]">
            {r}
          </code>
        ))}
      </div>
    </div>
  );
}

function JsonArea({
  value,
  onChange,
  rows,
}: {
  value: unknown;
  onChange: (v: Record<string, unknown>) => void;
  rows: number;
}) {
  return (
    <textarea
      defaultValue={JSON.stringify(value ?? {}, null, 2)}
      onChange={(e) => {
        try {
          const parsed = JSON.parse(e.target.value || "{}");
          onChange(typeof parsed === "object" && parsed !== null ? parsed : {});
        } catch {
          /* 编辑中不合法就暂不写回，避免把半截 JSON 存进去 */
        }
      }}
      rows={rows}
      className="scroll-thin w-full rounded border bg-background px-1.5 py-1 font-mono text-[10.5px]"
    />
  );
}

function asText(v: unknown): string {
  if (v === undefined || v === null) return "";
  return typeof v === "string" ? v : JSON.stringify(v);
}

export const NODE_TYPES: FlowNodeType[] = ["input", "tool", "agent", "compare", "match", "join", "condition"];