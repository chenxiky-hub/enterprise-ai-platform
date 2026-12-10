import { X, Play, Lock, ShieldAlert, Pencil, Trash2 } from "lucide-react";
import type { McpServerInfo, McpToolInfo } from "../../api/types";
import { cn } from "../../lib/cn";

/** 服务详情：工具清单 + 是否能试用 */
export function ServerDetail({
  server,
  onClose,
  onTrial,
  onEdit,
  onDelete,
}: {
  server: McpServerInfo;
  onClose: () => void;
  onTrial: (tool: McpToolInfo) => void;
  onEdit?: () => void;
  onDelete?: () => void;
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <div
        className="flex max-h-[82vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border bg-card shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-start gap-3 border-b px-5 py-3">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="text-[14px] font-semibold">{server.display_name}</span>
              <span
                className={cn(
                  "rounded border px-1.5 py-0.5 text-[10px]",
                  server.status === "online"
                    ? "border-emerald-200 text-emerald-700"
                    : "border-destructive/30 text-destructive",
                )}
              >
                {server.status === "online" ? "在线" : server.status === "disabled" ? "已停用" : server.status === "unknown" ? "未探测" : "离线"}
              </span>
              <span className="rounded bg-secondary px-1.5 py-0.5 text-[10px]">{server.category}</span>
              {server.version && <span className="text-[10px] text-muted-foreground">v{server.version}</span>}
            </div>
            <p className="mt-1 text-[11px] text-muted-foreground">{server.description || "（未填写说明）"}</p>
            {server.health_error && <p className="mt-1 text-xs text-destructive">{server.health_error}</p>}
            <div className="mt-1 flex gap-3 text-[10px] text-muted-foreground">
              <span>标识 {server.name}</span>
              {server.owner && <span>负责人 {server.owner}</span>}
              {server.docs_url && (
                <a href={server.docs_url} target="_blank" rel="noreferrer" className="text-brand underline">
                  文档
                </a>
              )}
            </div>
          </div>
          {/* 操作区：编辑 / 删除 / 关闭。
              曾经这里叠了三个「编辑」按钮（复制粘贴累积），点哪个都干同一件事。 */}
          <div className="flex shrink-0 items-center gap-1.5">
            {onEdit && (
              <button
                onClick={onEdit}
                className="flex items-center gap-1 rounded border px-2 py-1 text-[11px] text-muted-foreground hover:bg-secondary hover:text-foreground"
                title="编辑地址、鉴权方式与凭据"
              >
                <Pencil size={11} /> 编辑
              </button>
            )}
            {onDelete && (
              <button
                onClick={onDelete}
                className="flex items-center gap-1 rounded border border-destructive/30 px-2 py-1 text-[11px] text-destructive hover:bg-destructive/5"
                title="删除这个服务（地址来自配置时会重新出现）"
              >
                <Trash2 size={11} /> 删除
              </button>
            )}
            <button
              onClick={onClose}
              className="ml-1 text-muted-foreground hover:text-foreground"
              title="关闭"
            >
              <X size={16} />
            </button>
          </div>
        </header>

        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
          {server.tools.length === 0 && (
            <div className="px-5 py-8 text-center text-[11px] text-muted-foreground">
              该服务当前没有可用工具（可能离线或未暴露）。
            </div>
          )}
          {server.tools.map((t) => (
            <div key={t.name} className="flex items-start gap-3 border-b px-5 py-2.5 last:border-b-0">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-[12px]">{t.name}</span>
                  <span
                    className={cn(
                      "rounded border px-1 py-0.5 text-[10px]",
                      t.risk === "read" ? "text-muted-foreground" : "border-amber-300 text-amber-700",
                    )}
                  >
                    {t.risk === "read" ? "只读" : "写操作"}
                  </span>
                  {!t.callable && (
                    <span className="flex items-center gap-0.5 text-[10px] text-muted-foreground">
                      <Lock size={9} /> 需申请权限
                    </span>
                  )}
                </div>
                <p className="mt-0.5 text-[11px] text-muted-foreground">{t.description}</p>
              </div>
              {t.callable && t.risk === "read" ? (
                <button
                  onClick={() => onTrial(t)}
                  className="flex shrink-0 items-center gap-1 rounded border px-2 py-1 text-[11px] hover:bg-secondary"
                >
                  <Play size={10} /> 试用
                </button>
              ) : (
                <span
                  className="flex shrink-0 items-center gap-1 rounded border px-2 py-1 text-[11px] text-muted-foreground"
                  title={t.risk === "write" ? "写操作需人工审批，暂不支持直接试用" : "无调用权限"}
                >
                  {t.risk === "write" ? <ShieldAlert size={10} /> : <Lock size={10} />}
                  {t.risk === "write" ? "需审批" : "无权"}
                </span>
              )}
            </div>
          ))}
        </div>

        <footer className="border-t px-5 py-2 text-[10.5px] text-muted-foreground">
          模型自己调用工具时，同样经过网关的权限、参数与风险校验。
        </footer>
      </div>
    </div>
  );
}
