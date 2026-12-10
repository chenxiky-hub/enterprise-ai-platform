import { useCallback, useEffect, useMemo, useState } from "react";
import { Search, RefreshCw, Folder, Plus } from "lucide-react";
import { api } from "../api/client";
import type { McpServerInfo, McpSystem, McpToolInfo } from "../api/types";
import { cn } from "../lib/cn";
import { PublishServer } from "./mcp/PublishServer";
import { ServerCard } from "./mcp/ServerCard";
import { ServerDetail } from "./mcp/ServerDetail";
import { SystemForm } from "./mcp/SystemForm";
import { ToolTrial } from "./mcp/ToolTrial";

export function McpView({ token, isAdmin = false }: { token: string; isAdmin?: boolean }) {
  const [servers, setServers] = useState<McpServerInfo[]>([]);
  const [systems, setSystems] = useState<McpSystem[]>([]);
  const [supportsSystemManagement, setSupportsSystemManagement] = useState<boolean | null>(null);
  const [supportsRestTools, setSupportsRestTools] = useState(false);
  const [editingSystem, setEditingSystem] = useState<McpSystem | "new" | null>(null);
  const [error, setError] = useState("");
  const [categories, setCategories] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("全部");
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState<McpServerInfo | null>(null);
  const [trial, setTrial] = useState<McpToolInfo | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [editingServer, setEditingServer] = useState<Record<string, unknown> | null>(null);

  const load = useCallback(async (foreground = true) => {
    if (foreground) setLoading(true);
    try {
      const d = await api.marketServers(token, isAdmin);
      setServers(d.items);
      setSystems(d.systems);
      setSupportsSystemManagement(d.supportsSystemManagement);
      setSupportsRestTools(d.supports_rest_tools === true);
      setCategories(d.categories);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, isAdmin]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => {
      if (!document.hidden) void load(false);
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const filtered = useMemo(() => {
    const kw = q.trim().toLowerCase();
    return servers.filter((s) => {
      const catOk = cat === "全部" || s.category === cat;
      if (!catOk) return false;
      if (!kw) return true;
      return (
        s.display_name.toLowerCase().includes(kw) ||
        s.name.toLowerCase().includes(kw) ||
        s.description.toLowerCase().includes(kw) ||
        s.tools.some((t) => t.name.toLowerCase().includes(kw))
      );
    });
  }, [servers, q, cat]);

  const canEditConnections = isAdmin && supportsSystemManagement !== null;
  const canManageSystems = isAdmin && supportsSystemManagement === true;

  const groups = [
    ...systems.map((system) => ({
      key: system.name,
      label: [system.display_name, system.environment].filter(Boolean).join(" · "),
      system,
      connections: filtered.filter((server) => server.system_name === system.name),
    })),
    {
      key: "",
      label: "未归属业务系统",
      system: null,
      connections: filtered.filter((server) => !server.system_name),
    },
  ];

  return (
    <div className="flex min-h-0 flex-1 gap-4 overflow-hidden p-4">
      {/* 左侧分类 */}
      <aside className="hidden w-48 shrink-0 flex-col rounded-xl border bg-card p-2 md:flex">
        <div className="px-2 py-1.5 text-[11px] font-medium text-muted-foreground">Categories</div>
        <div className="mt-0.5 space-y-0.5">
          {["全部", ...categories].map((c) => (
            <button
              key={c}
              onClick={() => setCat(c)}
              className={cn(
                "flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-left text-[12px]",
                cat === c ? "bg-brand/10 font-medium text-brand" : "text-muted-foreground hover:bg-secondary",
              )}
            >
              <Folder size={12} />
              <span className="truncate">{c}</span>
            </button>
          ))}
        </div>
      </aside>

      {/* 右侧内容 */}
      <section className="flex min-w-0 flex-1 flex-col rounded-xl border bg-card">
        <div className="flex items-center gap-2 border-b px-3 py-2.5">
          <div className="relative flex-1">
            <Search size={13} className="absolute left-2.5 top-2 text-muted-foreground" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索服务或工具，如 ifs / 订单"
              className="w-full rounded-md border bg-background py-1.5 pl-7 pr-2 text-[12px] outline-none focus:ring-2 focus:ring-brand/20"
            />
          </div>
          <button
            onClick={() => void load()}
            className="flex items-center gap-1 rounded-md border px-2 py-1.5 text-[11px] text-muted-foreground hover:text-foreground"
            title="重新探测在线状态"
          >
            <RefreshCw size={12} className={cn(loading && "animate-spin")} /> 刷新
          </button>
          {canManageSystems && (
            <button
              onClick={() => setEditingSystem("new")}
              className="rounded-md border px-2 py-1.5 text-[11px]"
            >
              新建业务系统
            </button>
          )}
          {canEditConnections && (
            <button
              onClick={() => setPublishing(true)}
              className="flex items-center gap-1 rounded-md bg-primary px-2 py-1.5 text-[11px] text-primary-foreground"
              title="发布一个新的 MCP 服务（填地址与鉴权）"
            >
              <Plus size={12} /> {supportsRestTools ? "添加连接" : canManageSystems ? "添加 MCP 连接" : "发布 MCP 服务"}
            </button>
          )}
        </div>

        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-3">
          {loading && <div className="py-12 text-center text-[12px] text-muted-foreground">探测中…</div>}
          {error && <p role="alert" className="mb-2 text-xs text-destructive">{error}</p>}
          {isAdmin && supportsSystemManagement === false && (
            <p role="status" className="mb-3 rounded-md border px-3 py-2 text-xs text-muted-foreground">
              当前网关支持发布 MCP 服务。升级网关后可按业务系统分组，并选择发布哪些工具。
            </p>
          )}
          {!loading && groups.every((group) => !group.connections.length && !(isAdmin && group.system)) && (
            <div className="rounded-lg border border-dashed px-3 py-12 text-center text-[12px] text-muted-foreground">
              没有匹配的 MCP 服务。检查上游是否在线，或在网关配置里添加。
            </div>
          )}
          {groups.filter(({ connections, system }) => connections.length || (isAdmin && system)).map((group) => (
            <section key={group.key} className="mb-5">
              <div className="mb-2 flex items-center gap-2">
                <h2 className="text-sm font-semibold">{group.label}</h2>
                <span className="text-xs text-muted-foreground">
                  {group.system?.enabled === false ? "系统已停用" :
                    `${group.connections.filter((server) => server.status === "online").length}/${group.connections.length} 个连接在线`}
                </span>
                {isAdmin && group.system && (
                  <button
                    onClick={() => setEditingSystem(group.system)}
                    className="ml-auto rounded-md border px-2 py-1 text-xs"
                  >
                    编辑系统
                  </button>
                )}
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
                {group.connections.map((s) => (
                  <ServerCard key={s.name} server={s} onClick={() => setSelected(s)} />
                ))}
              </div>
            </section>
          ))}
        </div>

        <div className="border-t px-3 py-2 text-[10.5px] text-muted-foreground">
          共 {filtered.length} 个服务 · 在线状态与工具清单来自实时探测
        </div>
      </section>

      {selected && (
        <ServerDetail
          server={servers.find((server) => server.name === selected.name) ?? selected}
          onClose={() => setSelected(null)}
          onTrial={(t) => setTrial(t)}
          onEdit={
            canEditConnections
              ? async () => {
                  const detail = await api.getMcpServer(token, selected.name);
                  setSelected(null);
                  setEditingServer(detail);
                }
              : undefined
          }
          onDelete={
            isAdmin
              ? async () => {
                  const name = selected.name;
                  const label = selected.display_name || name;
                  if (!confirm(`确定删除「${label}」？\n\n删除后工具列表会立即消失（审计会留痕）。`)) return;
                  try {
                    const r = await api.deleteMcpServer(token, name);
                    setSelected(null);
                    await load();
                    if (r.from_config) {
                      alert(
                        `已删除「${label}」。\n但该服务地址仍写在配置文件 EAP_MCP__UPSTREAMS 里，` +
                          `它会以默认名称重新出现 —— 要彻底移除请同时改配置。`,
                      );
                    }
                  } catch (e) {
                    alert(`删除失败：${(e as Error).message}`);
                  }
                }
              : undefined
          }
        />
      )}
      {trial && <ToolTrial token={token} tool={trial} onClose={() => setTrial(null)} />}
      {canManageSystems && editingSystem && (
        <SystemForm
          token={token}
          initial={editingSystem === "new" ? undefined : editingSystem}
          onClose={() => setEditingSystem(null)}
          onSaved={() => void load()}
        />
      )}
      {canEditConnections && publishing && (
        <PublishServer
          token={token}
          systems={systems}
          legacy={!canManageSystems}
          supportsRestTools={supportsRestTools}
          onClose={() => setPublishing(false)}
          onPublished={() => void load()}
        />
      )}
      {/* 编辑弹窗只渲染一次。曾经这里被复制粘贴成两份，
          点一次「编辑」会叠出两个一模一样的弹窗（用户看到"三个编辑"）。 */}
      {canEditConnections && editingServer && (
        <PublishServer
          token={token}
          initial={editingServer}
          systems={systems}
          legacy={!canManageSystems}
          supportsRestTools={supportsRestTools}
          onClose={() => setEditingServer(null)}
          onPublished={() => void load()}
        />
      )}
    </div>
  );
}
