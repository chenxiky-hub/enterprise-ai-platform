import { useCallback, useEffect, useState } from "react";
import { X, KeyRound, Plus, Copy, Check, Trash2, AlertTriangle, Loader2 } from "lucide-react";
import { api } from "../../api/client";
import type { ApiKeyInfo } from "../../api/types";
import { cn } from "../../lib/cn";
import { formatTime } from "../../lib/time";

const input =
  "w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20";

/** 我的 API Key：给员工在自己电脑上的 AI 工具使用（Cursor / Cline / Continue）。 */
export function ApiKeysPanel({ token, onClose }: { token: string; onClose: () => void }) {
  const [keys, setKeys] = useState<ApiKeyInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState("");
  const [days, setDays] = useState(90);
  const [busy, setBusy] = useState(false);
  const [fresh, setFresh] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await api.listKeys(token);
      setKeys(d.items);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  async function create() {
    setBusy(true);
    try {
      const r = await api.createKey(token, name || "未命名", days);
      setFresh(r.key);
      setName("");
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: string) {
    setBusy(true);
    try {
      await api.revokeKey(token, id);
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    if (!fresh) return;
    await navigator.clipboard.writeText(fresh);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <div
        className="flex max-h-[86vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border bg-card shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-2 border-b px-5 py-3">
          <KeyRound size={15} className="text-brand" />
          <span className="text-[14px] font-semibold">我的 API Key</span>
          <span className="text-[11px] text-muted-foreground">给自己电脑上的 AI 工具用，不用真实厂商密钥</span>
          <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
            <X size={16} />
          </button>
        </header>

        <div className="scroll-thin min-h-0 flex-1 space-y-4 overflow-y-auto p-5">
          {fresh && (
            <div className="rounded-lg border border-amber-300 bg-amber-50/60 p-3">
              <div className="flex items-center gap-1.5 text-[12px] font-medium text-amber-800">
                <AlertTriangle size={13} /> 密钥只显示这一次，请立刻复制保存
              </div>
              <div className="mt-2 flex items-center gap-2">
                <code className="flex-1 overflow-x-auto rounded border bg-white px-2 py-1.5 font-mono text-[11.5px]">
                  {fresh}
                </code>
                <button
                  onClick={copy}
                  className="flex shrink-0 items-center gap-1 rounded-md bg-primary px-2 py-1.5 text-[11px] text-primary-foreground"
                >
                  {copied ? <Check size={11} /> : <Copy size={11} />} {copied ? "已复制" : "复制"}
                </button>
              </div>
              <div className="mt-2 text-[10.5px] text-amber-700">
                服务端只保存哈希，关闭后无法再查看完整密钥；丢了就吊销重建。
              </div>
            </div>
          )}

          <div className="rounded-lg border p-3">
            <div className="mb-2 text-[11px] font-medium text-muted-foreground">新建密钥</div>
            <div className="flex gap-2">
              <input className={input} placeholder="备注名，如 我的笔记本-Cursor" value={name} onChange={(e) => setName(e.target.value)} />
              <input
                className={cn(input, "w-24 shrink-0")}
                type="number"
                min={0}
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
                title="有效天数，0 表示长期"
              />
              <button
                onClick={create}
                disabled={busy}
                className="flex shrink-0 items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
              >
                {busy ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />} 生成
              </button>
            </div>
            <div className="mt-1 text-[10px] text-muted-foreground">有效天数（0=长期）</div>
          </div>

          <div>
            <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">已签发的密钥</div>
            {loading && <div className="py-6 text-center text-[11px] text-muted-foreground">加载中…</div>}
            {!loading && keys.length === 0 && (
              <div className="rounded border border-dashed px-3 py-6 text-center text-[11px] text-muted-foreground">
                还没有密钥。生成一把，填进 Cursor / Cline 的 API Key 即可。
              </div>
            )}
            {keys.map((k) => (
              <div key={k.id} className="flex items-center gap-2 border-b py-2 last:border-b-0">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <code className="font-mono text-[11.5px]">{k.prefix}…</code>
                    <span
                      className={cn(
                        "rounded border px-1 py-0.5 text-[9.5px]",
                        k.status === "active"
                          ? "border-emerald-200 text-emerald-700"
                          : "border-destructive/30 text-destructive",
                      )}
                    >
                      {k.status === "active" ? "可用" : "已吊销"}
                    </span>
                    {k.name && <span className="truncate text-[11px] text-muted-foreground">{k.name}</span>}
                  </div>
                  <div className="mt-0.5 text-[10px] text-muted-foreground">
                    最近使用：{formatTime(k.last_used_at) || "从未"}
                    {k.expires_at && ` · 到期 ${k.expires_at.slice(0, 10)}`}
                  </div>
                </div>
                {k.status === "active" && (
                  <button
                    onClick={() => revoke(k.id)}
                    disabled={busy}
                    className="flex shrink-0 items-center gap-1 rounded border px-2 py-1 text-[11px] text-muted-foreground hover:text-destructive"
                  >
                    <Trash2 size={10} /> 吊销
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>

        <footer className="border-t px-5 py-2.5 text-[10.5px] leading-relaxed text-muted-foreground">
          用法：把 base_url 设为 <code className="font-mono">http://本平台地址/v1</code>，API Key 填上面生成的
          <code className="font-mono"> sk-eap-…</code>。真实厂商密钥始终在平台侧，不会下发到员工电脑。
        </footer>
      </div>
    </div>
  );
}
