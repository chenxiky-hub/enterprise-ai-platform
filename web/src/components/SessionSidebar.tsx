import { useState } from "react";
import { MessageSquarePlus, Pencil, Trash2, Check, X, LogOut } from "lucide-react";
import type { Session, User } from "../api/types";
import { cn } from "../lib/cn";

interface Props {
  sessions: Session[];
  activeId: string | null;
  user: User;
  onNew: () => void;
  onSelect: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
  onLogout: () => void;
}

export function SessionSidebar({ sessions, activeId, user, onNew, onSelect, onRename, onDelete, onLogout }: Props) {
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");

  return (
    <aside className="flex h-full w-[248px] shrink-0 flex-col border-r bg-secondary/30">
      <div className="p-3">
        <button
          onClick={onNew}
          className="flex w-full items-center justify-center gap-1.5 rounded-md border bg-card px-3 py-2 text-[13px] font-medium shadow-sm transition hover:border-brand/40 hover:text-brand"
        >
          <MessageSquarePlus size={14} />
          新建对话
        </button>
      </div>

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-2">
        {sessions.length === 0 && (
          <div className="px-2 py-6 text-center text-xs text-muted-foreground">暂无历史会话</div>
        )}
        {sessions.map((s) => (
          <div
            key={s.id}
            onClick={() => onSelect(s.id)}
            className={cn(
              "group mb-0.5 cursor-pointer rounded-md px-2 py-2 text-[13px] transition",
              activeId === s.id ? "bg-card shadow-sm ring-1 ring-border" : "hover:bg-card/70",
            )}
          >
            {editing === s.id ? (
              <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                <input
                  autoFocus
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") { onRename(s.id, draft); setEditing(null); }
                    if (e.key === "Escape") setEditing(null);
                  }}
                  className="min-w-0 flex-1 rounded border bg-background px-1.5 py-0.5 text-[12px] outline-none"
                />
                <button onClick={() => { onRename(s.id, draft); setEditing(null); }} className="text-muted-foreground hover:text-foreground">
                  <Check size={13} />
                </button>
                <button onClick={() => setEditing(null)} className="text-muted-foreground hover:text-foreground">
                  <X size={13} />
                </button>
              </div>
            ) : (
              <div className="flex items-center gap-1.5">
                <span className="min-w-0 flex-1 truncate">{s.title || "未命名会话"}</span>
                <span className="shrink-0 text-[10px] text-muted-foreground opacity-0 transition group-hover:opacity-100">
                  {s.message_count}
                </span>
                <button
                  onClick={(e) => { e.stopPropagation(); setEditing(s.id); setDraft(s.title); }}
                  className="shrink-0 text-muted-foreground opacity-0 transition hover:text-foreground group-hover:opacity-100"
                  title="重命名"
                >
                  <Pencil size={12} />
                </button>
                <button
                  onClick={(e) => { e.stopPropagation(); onDelete(s.id); }}
                  className="shrink-0 text-muted-foreground opacity-0 transition hover:text-destructive group-hover:opacity-100"
                  title="删除"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="border-t p-3">
        <div className="flex items-center justify-between gap-2">
          <div className="min-w-0">
            <div className="truncate text-[13px] font-medium">{user.display_name || user.username}</div>
            <div className="truncate text-[11px] text-muted-foreground">
              {user.user_type === "dingtalk_employee" ? "钉钉员工" : "外部用户"}
              {user.data_scope ? ` · ${user.data_scope}` : ""}
            </div>
          </div>
          <button onClick={onLogout} className="shrink-0 text-muted-foreground hover:text-foreground" title="退出">
            <LogOut size={15} />
          </button>
        </div>
      </div>
    </aside>
  );
}
