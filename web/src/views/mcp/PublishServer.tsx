import { useState } from "react";
import { X, Server, Loader2, CheckCircle2, XCircle } from "lucide-react";
import { api } from "../../api/client";
import type { McpSystem, McpToolInfo, RestToolDefinition } from "../../api/types";
import { cn } from "../../lib/cn";
import { OpenApiImport } from "./OpenApiImport";
import { RestToolFields } from "./RestToolFields";
import { ToolTrial } from "./ToolTrial";

const input =
  "w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20";

const AUTH_TYPES = [
  { v: "passthrough", label: "透传调用方令牌（我方适配器）" },
  { v: "bearer", label: "Bearer 凭据（第三方 appKey）" },
  { v: "header", label: "自定义请求头" },
  { v: "none", label: "不需要鉴权" },
];

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[11px] font-medium text-muted-foreground">{label}</span>
      {children}
      {hint && <span className="mt-0.5 block text-[10px] text-muted-foreground/80">{hint}</span>}
    </label>
  );
}

/**
 * 发布 / 编辑 MCP 服务。
 * 传 `initial` 即编辑模式：字段预填，凭据永不回填明文（留空 = 保持不变）。
 */
export function PublishServer({
  token,
  initial,
  systems,
  legacy,
  supportsRestTools,
  onClose,
  onPublished,
}: {
  token: string;
  initial?: Record<string, unknown>;
  systems: McpSystem[];
  legacy: boolean;
  supportsRestTools: boolean;
  onClose: () => void;
  onPublished: () => void;
}) {
  const [savedName, setSavedName] = useState(String(initial?.name ?? ""));
  const editing = Boolean(savedName);
  const [tools, setTools] = useState<Omit<McpToolInfo, "callable">[]>([]);
  const [trialTool, setTrialTool] = useState<McpToolInfo | null>(null);
  const [importing, setImporting] = useState(false);
  const [transport, setTransport] = useState(initial?.transport === "rest" ? "rest" : "http");
  const rest = transport === "rest";
  const [restTool, setRestTool] = useState<RestToolDefinition>(() =>
    (initial?.rest_tool as RestToolDefinition | undefined) ??
    { name: "", description: "", response_path: "", health_path: "", parameters: [] },
  );
  const [published, setPublished] = useState<string[] | null>(
    Array.isArray(initial?.published_tools) ? initial.published_tools : initial ? null : [],
  );
  const [f, setF] = useState({
    name: String(initial?.name ?? ""),
    display_name: String(initial?.display_name ?? ""),
    description: String(initial?.description ?? ""),
    category: String(initial?.category ?? ""),
    owner: String(initial?.owner ?? ""),
    docs_url: String(initial?.docs_url ?? ""),
    endpoint_url: legacy ? String(initial?.base_url ?? "") : initial?.endpoint_url
      ? String(initial.endpoint_url)
      : initial?.base_url ? `${String(initial.base_url).replace(/\/$/, "")}/mcp` : "",
    system_name: String(initial?.system_name ?? ""),
    enabled: initial?.enabled === false ? "false" : "true",
    auth_type: String(initial?.auth_type ?? "bearer"),
    auth_header_name: String(initial?.auth_header_name ?? "X-Api-Key"),
    auth_secret: "",
  });
  const secretHint = String(initial?.auth_secret_hint ?? "");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const set = (k: keyof typeof f, v: string) => {
    setF({ ...f, [k]: v });
    if (rest) setTools([]);
  };

  async function submit() {
    setBusy(true);
    setMsg(null);
    try {
      const payload: Record<string, unknown> = {
        name: f.name.trim(),
        display_name: f.display_name.trim() || f.name.trim(),
        description: f.description,
        category: f.category,
        owner: f.owner,
        docs_url: f.docs_url,
        auth_type: f.auth_type,
        enabled: f.enabled === "true",
      };
      if (legacy) {
        payload.base_url = f.endpoint_url.trim();
      } else {
        payload.endpoint_url = f.endpoint_url.trim();
        payload.system_name = f.system_name;
        if (rest) {
          payload.transport = "rest";
          payload.rest_tool = restTool;
        }
      }
      if (f.auth_type === "header") payload.auth_header_name = f.auth_header_name;
      // 编辑模式下凭据留空 = 不改；填了才轮换
      if ((f.auth_type === "bearer" || f.auth_type === "header") && f.auth_secret) {
        payload.auth_secret = f.auth_secret;
      }
      const name = savedName || f.name.trim();
      if (editing) {
        delete payload.name;
        const updated = await api.updateMcpServer(token, name, payload);
        if (rest) setPublished(updated.published_tools ?? []);
      } else {
        await api.publishMcpServer(token, legacy ? payload : { ...payload, published_tools: [] });
        setSavedName(name);
      }
      setF((current) => ({ ...current, auth_secret: "" }));
      setTools([]);
      onPublished();
      if (legacy) {
        setMsg({ ok: true, text: "服务已保存。可以在广场查看在线状态和发现的工具。" });
        return;
      }
      if (f.enabled === "false" || systems.some((system) => system.name === f.system_name && !system.enabled)) {
        setMsg({ ok: true, text: "连接已保存。启用业务系统和连接后可测试。" });
        return;
      }
      const result = await api.testMcpServer(token, name);
      setTools(result.tools);
      setMsg({
        ok: result.ok || (rest && result.status === "unknown"),
        text: result.ok
          ? `连接在线，发现 ${result.tool_count} 个工具。请选择要发布的工具。`
          : `连接已保存。${result.error || result.status}`,
      });
      onPublished();
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function publishTools() {
    setBusy(true);
    try {
      await api.updateMcpServer(token, savedName, { published_tools: published });
      onPublished();
      setMsg({ ok: true, text: "工具发布范围已更新。" });
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const secretHintText = editing
    ? secretHint
      ? `当前：${secretHint}（留空 = 保持不变，填入 = 轮换）`
      : "当前未设置（留空 = 不修改）"
    : "只写不读：保存后加密入库，任何接口都不会回显明文";

  return (
    <>
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-2 border-b px-5 py-3">
          <Server size={15} className="text-brand" />
          <span className="text-[14px] font-semibold">
            {rest ? (editing ? "编辑 HTTP API 连接" : "添加 HTTP API 连接") :
              legacy ? (editing ? "编辑 MCP 服务" : "发布 MCP 服务") : (editing ? "编辑连接" : "添加连接")}
          </span>
          <span className="text-[11px] text-muted-foreground">
            {editing ? "凭据留空表示保持不变" : legacy ? "保存后自动发现工具" : "保存连接后，选择需要发布的工具"}
          </span>
          <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
            <X size={16} />
          </button>
        </header>

        <div className="scroll-thin min-h-0 flex-1 space-y-3 overflow-y-auto p-5">
          {!legacy && supportsRestTools && !editing && (
            <Field label="连接类型">
              <select className={input} value={transport} onChange={(e) => {
                setTransport(e.target.value);
                if (e.target.value === "rest" && f.auth_type === "passthrough") set("auth_type", "bearer");
              }}>
                <option value="http">MCP Server</option>
                <option value="rest">HTTP API（只读 GET）</option>
              </select>
            </Field>
          )}
          <div className="grid grid-cols-2 gap-3">
            <Field
              label="服务标识"
              hint={editing ? "标识不可改" : "小写字母开头，如 oms_orders"}
            >
              <input
                className={cn(input, editing && "opacity-60")}
                value={f.name}
                disabled={editing}
                onChange={(e) => set("name", e.target.value)}
                placeholder="ifs"
              />
            </Field>
            <Field label="显示名" hint="广场卡片上展示，如 IFS 采购系统">
              <input
                className={input}
                value={f.display_name}
                onChange={(e) => set("display_name", e.target.value)}
                placeholder="IFS 采购系统"
              />
            </Field>
          </div>

          {!legacy && <Field label="所属业务系统">
            <select className={input} value={f.system_name} onChange={(e) => set("system_name", e.target.value)}>
              <option value="">{rest ? "选择业务系统" : "未归属"}</option>
              {systems.map((system) => (
                <option key={system.name} value={system.name}>
                  {[system.display_name, system.environment].filter(Boolean).join(" · ")}
                </option>
              ))}
            </select>
          </Field>}

          {(!legacy || editing) && <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={f.enabled === "true"} onChange={(e) => set("enabled", String(e.target.checked))} />
            启用连接
          </label>}

          <Field label="说明" hint="一句话讲清这个服务能做什么">
            <input className={input} value={f.description} onChange={(e) => set("description", e.target.value)} />
          </Field>

          <div className="grid grid-cols-2 gap-3">
            <Field label="分类" hint="广场按分类分组，如 采购 / 仓储">
              <input className={input} value={f.category} onChange={(e) => set("category", e.target.value)} placeholder="仓储" />
            </Field>
            <Field label="负责人" hint="出问题找谁">
              <input className={input} value={f.owner} onChange={(e) => set("owner", e.target.value)} placeholder="IFS 团队" />
            </Field>
          </div>

          <Field
            label={legacy ? "服务根地址" : rest ? "HTTP API 地址" : "MCP 端点"}
            hint={legacy ? "网关会在此地址后添加 /mcp" : "填写完整的 HTTP(S) 地址及路径"}
          >
            <input
              className={input}
              value={f.endpoint_url}
              onChange={(e) => set("endpoint_url", e.target.value)}
              placeholder={legacy ? "http://10.0.0.8:8080/ifs" : rest ? "https://oms.example.com/api/orders" : "http://10.0.0.8:8080/ifs/mcp"}
            />
          </Field>

          <Field label="下游鉴权" hint={rest ? "使用业务接口的独立凭据" : "第三方服务通常只认自己的 appKey；我方适配器用透传"}>
            <select className={input} value={f.auth_type} onChange={(e) => set("auth_type", e.target.value)}>
              {AUTH_TYPES.filter((a) => !rest || a.v !== "passthrough").map((a) => (
                <option key={a.v} value={a.v}>
                  {a.label}
                </option>
              ))}
            </select>
          </Field>

          {f.auth_type === "header" && (
            <Field label="请求头名称">
              <input
                className={input}
                value={f.auth_header_name}
                onChange={(e) => set("auth_header_name", e.target.value)}
                placeholder="X-Api-Key"
              />
            </Field>
          )}

          {(f.auth_type === "bearer" || f.auth_type === "header") && (
            <Field label="凭据" hint={secretHintText}>
              <input
                className={input}
                type="password"
                value={f.auth_secret}
                onChange={(e) => set("auth_secret", e.target.value)}
                placeholder={editing ? "留空表示不修改" : "对方发给你的 appKey / token"}
              />
            </Field>
          )}

          {rest && (
            <>
              {importing ? (
                <OpenApiImport
                  systemName={f.system_name || f.name}
                  onClose={() => setImporting(false)}
                  onImport={(endpoint, tool) => {
                    set("endpoint_url", endpoint);
                    setRestTool({ ...tool, health_path: restTool.health_path });
                    setImporting(false);
                    setMsg({ ok: true, text: "已填入接口配置。请确认业务系统、下游鉴权和工具名称后保存。" });
                  }}
                />
              ) : (
                <button type="button" className="rounded-md border px-2 py-1 text-xs"
                  onClick={() => setImporting(true)}>从 OpenAPI JSON 导入</button>
              )}
              <RestToolFields value={restTool} onChange={(value) => { setRestTool(value); setTools([]); }} />
            </>
          )}

          {tools.length > 0 && (
            <fieldset className="space-y-2 rounded-md border p-3" disabled={busy}>
              <legend className="px-1 text-xs font-medium">工具发布范围</legend>
              {published === null && <p className="text-xs text-muted-foreground">当前连接自动发布发现的工具。取消勾选可改为指定范围。</p>}
              {tools.map((tool) => (
                <label key={tool.name} className="flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={published === null || published.includes(tool.name)}
                    onChange={(e) => {
                      const selected = published ?? tools.map((item) => item.name);
                      setPublished(e.target.checked ? [...selected, tool.name] : selected.filter((name) => name !== tool.name));
                    }}
                  />
                  <span className="break-all">{tool.name}</span>
                  <span className="text-muted-foreground">{tool.risk === "read" ? "只读" : "写操作"}</span>
                </label>
              ))}
              <div className="flex gap-2">
                {rest && <button type="button" className="rounded-md border px-2 py-1 text-xs"
                  onClick={() => setTrialTool({ ...tools[0], callable: true })}>试用已保存工具</button>}
                <button type="button" className="rounded-md border px-2 py-1 text-xs" onClick={publishTools}>
                  保存工具发布范围
                </button>
              </div>
            </fieldset>
          )}

          {msg && (
            <div
              className={cn(
                "flex items-start gap-1.5 rounded-md border p-2 text-[11px]",
                msg.ok ? "border-emerald-200 bg-emerald-50/60 text-emerald-800" : "border-destructive/30 bg-destructive/5",
              )}
            >
              {msg.ok ? <CheckCircle2 size={13} className="mt-0.5" /> : <XCircle size={13} className="mt-0.5" />}
              <span>{msg.text}</span>
            </div>
          )}
        </div>

        <footer className="flex items-center gap-2 border-t px-5 py-2.5">
          <button
            onClick={submit}
            disabled={busy || (!editing && (!f.endpoint_url.trim() || !f.name.trim())) ||
              (rest && (!f.system_name || !restTool.name.trim() || !restTool.description.trim()))}
            className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Server size={12} />}
            {legacy ? "保存服务" : "保存并测试连接"}
          </button>
          {!legacy && <span className="text-[10px] text-muted-foreground">新连接默认无已发布工具</span>}
        </footer>
      </div>
    </div>
    {trialTool && <ToolTrial token={token} tool={trialTool} previewConnection={savedName} onClose={() => setTrialTool(null)} />}
    </>
  );
}
