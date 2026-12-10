import { useState } from "react";
import { X, Play, Loader2, CheckCircle2, XCircle } from "lucide-react";
import { api } from "../../api/client";
import type { McpToolInfo } from "../../api/types";
import { cn } from "../../lib/cn";

const input =
  "w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20";

type Schema = {
  properties?: Record<string, { type?: string; description?: string; default?: unknown }>;
  required?: string[];
};

/** 按 input_schema 生成参数表单并执行一次真实调用（走 MCP 网关，闸门全生效） */
export function ToolTrial({
  token, tool, onClose, previewConnection,
}: { token: string; tool: McpToolInfo; onClose: () => void; previewConnection?: string }) {
  const schema = (tool.input_schema ?? {}) as Schema;
  const props = schema.properties ?? {};
  const required = schema.required ?? [];

  const [args, setArgs] = useState<Record<string, unknown>>(() => {
    const init: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(props)) {
      if (v.default !== undefined) init[k] = v.default;
      else if (v.type === "boolean" && required.includes(k)) init[k] = false;
      else if (v.type === "array") init[k] = "";
      else if (v.type === "object") init[k] = "";
      else init[k] = "";
    }
    return init;
  });
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string; elapsed?: number } | null>(null);

  async function run() {
    setBusy(true);
    setResult(null);
    try {
      const payload: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(args)) {
        if (v === "") continue;
        const type = props[k]?.type;
        if (type === "array" || type === "object") {
          // 文本域里填的是 JSON，必须解析成真结构，否则上游会收到字符串
          try {
            payload[k] = JSON.parse(String(v));
          } catch {
            setResult({ ok: false, text: `${k} 不是合法 JSON，例如 ["PO123"]` });
            setBusy(false);
            return;
          }
        } else {
          payload[k] = v;
        }
      }
      const r = previewConnection
        ? await api.trialRestTool(token, previewConnection, payload)
        : await api.invokeTool(token, tool.name, payload);
      setResult({ ok: r.ok, text: JSON.stringify(r.result ?? r, null, 2), elapsed: r.elapsed_ms });
    } catch (e) {
      setResult({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className="flex max-h-[80vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-2 border-b px-4 py-2.5">
          <Play size={13} className="text-brand" />
          <span className="font-mono text-[12px]">{tool.name}</span>
          <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
            <X size={14} />
          </button>
        </header>

        <div className="scroll-thin min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
          <div className="text-[11px] text-muted-foreground">{tool.description}</div>

          {Object.keys(props).length === 0 && (
            <div className="rounded border border-dashed px-2 py-3 text-[11px] text-muted-foreground">
              该工具无需参数，直接执行。
            </div>
          )}

          {Object.entries(props).map(([k, v]) => {
            const type = v.type || "string";
            const numeric = type === "number" || type === "integer";
            return (
              <label key={k} className="block">
                <span className="mb-1 block text-[11px] font-medium text-muted-foreground">
                  {k}
                  {required.includes(k) && <span className="ml-1 text-destructive">*</span>}
                  <span className="ml-1 font-normal opacity-60">{type}</span>
                </span>
                {type === "boolean" && !required.includes(k) ? (
                  <select
                    className={input}
                    value={String(args[k] ?? "")}
                    onChange={(e) => {
                      const value = e.target.value;
                      setArgs({ ...args, [k]: value === "" ? "" : value === "true" });
                    }}
                  >
                    <option value="">不传</option>
                    <option value="true">true</option>
                    <option value="false">false</option>
                  </select>
                ) : type === "boolean" ? (
                  <input
                    type="checkbox"
                    checked={Boolean(args[k])}
                    onChange={(e) => setArgs({ ...args, [k]: e.target.checked })}
                  />
                ) : type === "array" || type === "object" ? (
                  <textarea
                    className={cn(input, "min-h-[64px] font-mono text-[11.5px]")}
                    rows={3}
                    value={String(args[k] ?? "")}
                    placeholder={type === "array" ? '["PO202403210003"]' : '{"key":"value"}'}
                    onChange={(e) => setArgs({ ...args, [k]: e.target.value })}
                  />
                ) : (
                  <input
                    className={input}
                    type={numeric ? "number" : "text"}
                    value={String(args[k] ?? "")}
                    placeholder={type === "array" ? "多个值用逗号分隔，如 A,B,C" : v.description || ""}
                    onChange={(e) => {
                      const value = e.target.value;
                      setArgs({ ...args, [k]: numeric && value !== "" ? Number(value) : value });
                    }}
                  />
                )}
              </label>
            );
          })}

          {result && (
            <div
              className={cn(
                "rounded-md border p-2",
                result.ok ? "border-emerald-200 bg-emerald-50/50" : "border-destructive/30 bg-destructive/5",
              )}
            >
              <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium">
                {result.ok ? (
                  <CheckCircle2 size={12} className="text-emerald-600" />
                ) : (
                  <XCircle size={12} className="text-destructive" />
                )}
                {result.ok ? "调用成功" : "调用失败"}
                {result.elapsed != null && (
                  <span className="font-normal text-muted-foreground">· {result.elapsed}ms</span>
                )}
              </div>
              <pre className="scroll-thin max-h-56 overflow-auto whitespace-pre-wrap break-all font-mono text-[10.5px] text-muted-foreground">
                {result.text}
              </pre>
            </div>
          )}
        </div>

        <footer className="flex items-center gap-2 border-t px-4 py-2">
          <button
            onClick={run}
            disabled={busy}
            className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />} 执行
          </button>
          <span className="text-[10px] text-muted-foreground">
            走真实 MCP 网关：权限、参数、限流、审计都会生效
          </span>
        </footer>
      </div>
    </div>
  );
}
