import { ChevronRight, Server, Lock } from "lucide-react";
import type { McpServerInfo } from "../../api/types";
import { cn } from "../../lib/cn";

/** 服务卡片：对齐参考站点的"卡片网格"风格 */
export function ServerCard({ server, onClick }: { server: McpServerInfo; onClick: () => void }) {
  const online = server.status === "online";
  const statusLabel = online ? "在线" : server.status === "disabled" ? "已停用" : server.status === "unknown" ? "未探测" : "离线";
  return (
    <button
      onClick={onClick}
      className="flex h-full flex-col rounded-xl border bg-card p-3.5 text-left transition hover:border-brand/40 hover:shadow-sm"
    >
      <div className="flex items-start gap-2.5">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-secondary text-brand">
          <Server size={16} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-[13px] font-semibold">{server.display_name}</span>
            <span
              className={cn(
                "inline-block h-1.5 w-1.5 shrink-0 rounded-full",
                online ? "bg-emerald-500" : server.status === "offline" ? "bg-destructive" : "bg-muted-foreground",
              )}
              title={server.health_error || statusLabel}
            />
          </div>
          <div className="mt-0.5 flex items-center gap-1 text-[10px] text-muted-foreground">
            <span className="rounded bg-secondary px-1.5 py-0.5">{server.category}</span>
            {server.transport === "rest" && <span>HTTP API</span>}
            <span>{statusLabel}</span>
            {server.version && <span>v{server.version}</span>}
          </div>
        </div>
        <ChevronRight size={14} className="mt-1 shrink-0 text-muted-foreground" />
      </div>

      <p className="mt-2 line-clamp-2 min-h-[32px] text-[11.5px] leading-[1.45] text-muted-foreground">
        {server.description || "（未填写说明）"}
      </p>

      <div className="mt-2.5 flex items-center gap-2 border-t pt-2 text-[10.5px] text-muted-foreground">
        <span>工具 {server.tool_count}</span>
        <span className="opacity-40">·</span>
        <span>可调 {server.callable_count}</span>
        {server.owner && (
          <>
            <span className="opacity-40">·</span>
            <span className="truncate">{server.owner}</span>
          </>
        )}
        {server.callable_count < server.tool_count && (
          <span className="ml-auto flex items-center gap-0.5">
            <Lock size={9} /> 部分需申请
          </span>
        )}
      </div>
    </button>
  );
}
