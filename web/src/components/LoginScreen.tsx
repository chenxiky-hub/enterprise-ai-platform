import { useEffect, useState } from "react";
import { Loader2, LockKeyhole, QrCode } from "lucide-react";
import { api, tokenStore } from "../api/client";
import type { LoginResult } from "../api/types";

const DEMO = [
  { u: "planner", p: "Planner@123", who: "钉钉员工 · 采购计划员" },
  { u: "supplier_demo", p: "Supplier@123", who: "外部用户 · 只读" },
  { u: "admin", p: "Admin@12345", who: "平台管理员" },
];


type Provider = "dingtalk" | "feishu";
const LOGIN_OPTIONS: { id: Provider; label: string }[] = [
  { id: "dingtalk", label: "钉钉扫码登录" },
  { id: "feishu", label: "飞书登录" },
];

let providers: ReturnType<typeof api.loginProviders> | undefined;

function loadProviders() {
  providers ??= api.loginProviders().catch((error: unknown) => {
    providers = undefined;
    throw error;
  });
  return providers;
}

export function warmLoginProviders() {
  void loadProviders().catch(() => undefined);
}

export function LoginScreen({
  onLogin,
  initialError,
}: {
  onLogin: (r: LoginResult) => void;
  initialError?: string | null;
}) {
  const [username, setUsername] = useState("planner");
  const [password, setPassword] = useState("Planner@123");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(initialError ?? null);
  const [enabled, setEnabled] = useState<Record<Provider, boolean> | null>(null);
  const [pendingProvider, setPendingProvider] = useState<Provider | null>(null);

  useEffect(() => {
    let active = true;
    void loadProviders().then((result) => {
      if (active) setEnabled(result);
    }).catch(() => {
      if (active) setEnabled({ dingtalk: false, feishu: false });
    });
    return () => { active = false; };
  }, []);

  async function providerLogin(provider: Provider) {
    setPendingProvider(provider);
    setErr(null);
    try {
      const result = await (provider === "feishu" ? api.feishuAuthorize() : api.dingtalkQrcode());
      window.location.href = result.authorize_url;
    } catch (e) {
      setErr((e as Error).message);
      setPendingProvider(null);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const r = await api.login(username, password);
      tokenStore.set(r.access_token);
      onLogin(r);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full items-center justify-center bg-secondary/40 p-6">
      <div className="w-full max-w-sm rounded-xl border bg-card p-7 shadow-sm animate-fade-up">
        <div className="mb-6 flex items-center gap-2.5">
          <div className="grid h-9 w-9 place-items-center rounded-lg bg-primary text-primary-foreground">
            <LockKeyhole size={17} />
          </div>
          <div>
            <div className="text-[15px] font-semibold leading-tight">Enterprise AI Platform</div>
            <div className="text-xs text-muted-foreground">企业 AI 平台 · 登录</div>
          </div>
        </div>

        <form onSubmit={submit} className="space-y-3">
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">账号</span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              className="w-full rounded-md border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-brand/30"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-muted-foreground">口令</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              className="w-full rounded-md border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-brand/30"
            />
          </label>

          {err && <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">{err}</div>}

          <button
            type="submit"
            disabled={busy}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-50"
          >
            {busy && <Loader2 size={14} className="animate-spin" />}
            {busy ? "登录中…" : "登录"}
          </button>
        </form>

        {enabled && LOGIN_OPTIONS.some(({ id }) => enabled[id]) && (
          <div>
            <div className="my-4 flex items-center gap-2 text-[10.5px] text-muted-foreground">
              <span className="h-px flex-1 bg-border" /> 或 <span className="h-px flex-1 bg-border" />
            </div>
            <div className="space-y-2">
              {LOGIN_OPTIONS.filter(({ id }) => enabled[id]).map(({ id, label }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => void providerLogin(id)}
                  disabled={busy || pendingProvider !== null}
                  className="flex w-full items-center justify-center gap-1.5 rounded-md border px-3 py-2 text-[12.5px] hover:border-brand/50 hover:text-brand disabled:opacity-50"
                >
                  {pendingProvider === id ? <Loader2 size={14} className="animate-spin" /> : <QrCode size={14} />}
                  {label}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="mt-5 border-t pt-4">
          <div className="mb-2 text-[11px] uppercase tracking-wide text-muted-foreground">演示账号</div>
          <div className="space-y-1">
            {DEMO.map((d) => (
              <button
                key={d.u}
                onClick={() => { setUsername(d.u); setPassword(d.p); }}
                className="flex w-full items-center justify-between rounded px-1.5 py-1 text-left text-xs hover:bg-secondary"
              >
                <span className="font-mono">{d.u} / {d.p}</span>
                <span className="text-muted-foreground">{d.who}</span>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
