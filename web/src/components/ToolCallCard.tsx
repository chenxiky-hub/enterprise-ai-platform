import { Wrench, CheckCircle2, XCircle, Loader2 } from "lucide-react";
import type { ToolState } from "../api/types";
import { cn } from "../lib/cn";

const STATUS = {
  running: { icon: Loader2, cls: "text-brand animate-spin", label: "MCP 调用中…" },
  ok: { icon: CheckCircle2, cls: "text-emerald-600", label: "MCP 调用完成" },
  error: { icon: XCircle, cls: "text-destructive", label: "MCP 调用失败" },
} as const;

export function ToolCallCard({ tool }: { tool: ToolState }) {
  const s = STATUS[tool.status];
  const Icon = s.icon;
  // args 可能缺失（历史事件/不同链路字段名不同）：不能让 Object.keys(undefined) 崩掉整条消息
  const argObj = tool.args ?? {};
  const args = Object.keys(argObj).length ? JSON.stringify(argObj) : "{}";

  return (
    <div className="mb-2 rounded-md border bg-card px-2.5 py-2">
      <div className="flex items-center gap-1.5 text-[12px]">
        <Wrench size={12} className="text-muted-foreground" />
        <span className="font-mono text-[12px]">{tool.tool}</span>
        {tool.cached && (
          <span
            className="rounded bg-muted px-1 text-[9px] text-muted-foreground"
            title="同一参数已查过，直接复用结果（未再调用网关）"
          >
            缓存
          </span>
        )}
        <span className={cn("ml-auto flex items-center gap-1", s.cls)}>
          <Icon size={12} />
          {s.label}
        </span>
      </div>
      <div className="mt-1 truncate font-mono text-[11px] text-muted-foreground">{args}</div>
      {tool.elapsedMs !== undefined && (
        <div className="mt-0.5 text-[10px] text-muted-foreground">{tool.elapsedMs} ms</div>
      )}
    </div>
  );
}
