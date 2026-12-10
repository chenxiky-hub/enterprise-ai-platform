import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  KeyRound,
  Loader2,
  Power,
  RefreshCw,
  Workflow,
} from "lucide-react";
import { api } from "../api/client";
import type { DifyAppItem } from "../api/types";
import { cn } from "../lib/cn";
import { formatTime } from "../lib/time";

function fmtTime(iso: string): string {
  if (!iso) return "从未";
  return formatTime(iso);
}

export function WorkflowsView({ token }: { token: string }) {
  const [items, setItems] = useState<DifyAppItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [editing, setEditing] = useState<string>(""); // app_id
  const [draftKey, setDraftKey] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await api.difyApps(token);
      setItems(d.items);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  const doSync = async () => {
    setSyncing(true);
    setMsg(null);
    try {
      const r = await api.difySync(token);
      if (!r.ok) {
        setMsg({ kind: "err", text: r.reason || "同步失败" });
      } else {
        const parts = [`新增 ${r.created}`, `更新 ${r.updated}`];
        if (r.need_key.length) parts.push(`缺 Key ${r.need_key.length}`);
        if (r.errors.length) parts.push(`异常 ${r.errors.length}`);
        setMsg({ kind: r.errors.length || r.need_key.length ? "err" : "ok", text: `同步完成：${parts.join(" / ")}` });
      }
      await load();
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setSyncing(false);
    }
  };

  const saveKey = async (app: DifyAppItem) => {
    const key = draftKey.trim();
    if (!key) return;
    try {
      await api.difyPatchApp(token, app.app_id, { api_key: key });
      // 补了 key 立刻取一次入参 schema，否则工具描述里没有参数，模型只能猜
      try {
        await api.difyRefreshSchema(token, app.app_id);
      } catch {
        /* schema 取不到不阻塞保存，同步时会再试 */
      }
      setEditing("");
      setDraftKey("");
      setMsg({ kind: "ok", text: `「${app.name}」的 Key 已保存` });
      await load();
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : String(e) });
    }
  };

  const toggle = async (app: DifyAppItem) => {
    try {
      await api.difyPatchApp(token, app.app_id, { enabled: !app.enabled });
      await load();
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : String(e) });
    }
  };

  const usable = items.filter((i) => i.has_key && !i.sync_error).length;

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="text-[13px] font-medium">工作流</div>
        <div className="text-[10.5px] text-muted-foreground">
          Dify 里每个已发布工作流 = 平台一个工具（模型可直接调用）
        </div>
        <div className="ml-auto flex items-center gap-1.5">
          <span className="rounded bg-muted px-1.5 py-0.5 text-[10.5px] text-muted-foreground">
            可用 {usable} / 共 {items.length}
          </span>
          <button
            onClick={() => void doSync()}
            disabled={syncing}
            className="flex items-center gap-1 rounded-md border border-brand/40 bg-brand/10 px-2 py-1 text-[11px] text-brand disabled:opacity-50"
          >
            {syncing ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />}
            同步目录
          </button>
        </div>
      </div>

      {msg && (
        <div
          className={cn(
            "mt-2 flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[11px]",
            msg.kind === "ok"
              ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
              : "border-destructive/30 bg-destructive/10 text-destructive",
          )}
        >
          {msg.kind === "ok" ? <CheckCircle2 size={12} /> : <AlertTriangle size={12} />}
          {msg.text}
        </div>
      )}

      {loading && items.length === 0 && (
        <div className="py-16 text-center text-[12px] text-muted-foreground">加载中…</div>
      )}

      {!loading && items.length === 0 && (
        <div className="mt-6 rounded-xl border bg-card p-6 text-center">
          <Workflow size={22} className="mx-auto text-muted-foreground" />
          <div className="mt-2 text-[12px] font-medium">还没有工作流</div>
          <div className="mx-auto mt-1 max-w-md text-[11px] text-muted-foreground">
            先在 Dify 里建好工作流并<b>发布</b>，然后点「同步目录」。
            同步会读取每个工作流的入参定义，自动生成工具描述——模型不用猜参数名。
          </div>
          <a
            href="http://127.0.0.1:10000/apps"
            target="_blank"
            rel="noreferrer"
            className="mt-3 inline-flex items-center gap-1 text-[11px] text-brand hover:underline"
          >
            打开 Dify <ExternalLink size={10} />
          </a>
        </div>
      )}

      <div className="mt-3 space-y-2">
        {items.map((app) => {
          const vars = Object.keys(app.input_schema?.properties || {});
          const required = app.input_schema?.required || [];
          const bad = !app.has_key || !!app.sync_error;
          return (
            <div key={app.app_id} className="rounded-xl border bg-card p-3">
              <div className="flex flex-wrap items-center gap-2">
                {bad ? (
                  <AlertTriangle size={13} className="shrink-0 text-amber-500" />
                ) : (
                  <CheckCircle2 size={13} className="shrink-0 text-emerald-500" />
                )}
                <span className="text-[12.5px] font-medium">{app.name}</span>
                <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                  {app.tool_name}
                </code>
                <span className="rounded border px-1 py-[1px] text-[9.5px] text-muted-foreground">{app.mode}</span>
                {app.enabled ? (
                  <span className="rounded bg-emerald-500/10 px-1 py-[1px] text-[9.5px] text-emerald-600 dark:text-emerald-400">
                    已对模型开放
                  </span>
                ) : (
                  <span className="rounded bg-muted px-1 py-[1px] text-[9.5px] text-muted-foreground">已停用</span>
                )}

                <div className="ml-auto flex items-center gap-1.5">
                  <span className="font-mono text-[10px] text-muted-foreground">
                    {app.has_key ? app.api_key_masked : "未配置 Key"}
                  </span>
                  <button
                    onClick={() => {
                      setEditing(editing === app.app_id ? "" : app.app_id);
                      setDraftKey("");
                    }}
                    className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10.5px] text-muted-foreground hover:text-foreground"
                    title="填入 Dify 应用的访问 API Key"
                  >
                    <KeyRound size={10} /> {app.has_key ? "改 Key" : "补 Key"}
                  </button>
                  <button
                    onClick={() => void toggle(app)}
                    className={cn(
                      "flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10.5px]",
                      app.enabled ? "text-muted-foreground hover:text-foreground" : "text-brand",
                    )}
                    title={app.enabled ? "停用（不再暴露给模型）" : "启用"}
                  >
                    <Power size={10} /> {app.enabled ? "停用" : "启用"}
                  </button>
                </div>
              </div>

              <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 pl-5 text-[10.5px] text-muted-foreground">
                <span>
                  入参：
                  {vars.length === 0 ? (
                    <span className="text-muted-foreground/70">无（不需要输入）</span>
                  ) : (
                    vars.map((v) => (
                      <code key={v} className="ml-1 rounded bg-muted px-1 py-[1px] font-mono">
                        {v}
                        {required.includes(v) ? "*" : ""}
                      </code>
                    ))
                  )}
                </span>
                <span>最近同步 {fmtTime(app.last_sync_at)}</span>
              </div>

              {app.sync_error && (
                <div className="mt-1.5 ml-5 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[10.5px] text-amber-600 dark:text-amber-400">
                  {app.sync_error}
                </div>
              )}

              {editing === app.app_id && (
                <div className="mt-2 ml-5 rounded-lg border bg-background p-2">
                  <div className="text-[10.5px] text-muted-foreground">
                    在 Dify 打开该应用 → 左侧「访问 API」→ 复制 API Key（<code>app-</code> 开头）
                  </div>
                  <div className="mt-1.5 flex items-center gap-1.5">
                    <input
                      autoFocus
                      value={draftKey}
                      onChange={(e) => setDraftKey(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && void saveKey(app)}
                      placeholder="app-xxxxxxxxxxxxxxxx"
                      className="w-full rounded border bg-background px-2 py-1 font-mono text-[11px] outline-none focus:border-brand/50"
                    />
                    <button
                      onClick={() => void saveKey(app)}
                      className="shrink-0 rounded bg-brand px-2 py-1 text-[11px] text-white"
                    >
                      保存
                    </button>
                    <button
                      onClick={() => {
                        setEditing("");
                        setDraftKey("");
                      }}
                      className="shrink-0 rounded border px-2 py-1 text-[11px] text-muted-foreground"
                    >
                      取消
                    </button>
                  </div>
                  <div className="mt-1 text-[10px] text-muted-foreground/80">
                    Key 加密入库，界面只显示末 4 位；保存后会自动读取入参定义。
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {items.length > 0 && (
        <div className="mt-4 rounded-lg border bg-card/50 p-2.5 text-[10.5px] text-muted-foreground">
          提示：新建工作流后一定要在 Dify 里<b>发布</b>，未发布的应用会显示「应用未发布」且不会下发给模型；
          Dify 加了工作流后点一次「同步目录」，模型下次对话就能看到新工具（适配器缓存 60 秒）。
        </div>
      )}
    </div>
  );
}
