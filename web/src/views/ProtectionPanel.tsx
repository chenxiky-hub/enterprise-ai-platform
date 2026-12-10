import { useCallback, useEffect, useState } from "react";
import { Database, Gauge, Loader2, RefreshCw, Save, ShieldAlert, Sparkles } from "lucide-react";
import { api } from "../api/client";
import type { EmbeddingConfigResp, ResilienceConfig, RuntimeConfigResp, VectorStoreResp } from "../api/types";
import { cn } from "../lib/cn";

/**
 * 运行时保护参数：界面可改、5 秒热生效。
 *
 * 为什么这些参数必须在界面上：
 *   它们只在"出事那一刻"才会调（上游抖动、供应商限流）。
 *   要求值班同学登服务器改 .env 再重启，等于让事故多持续十分钟。
 */
export function ProtectionPanel({ token }: { token: string }) {
  const [data, setData] = useState<RuntimeConfigResp | null>(null);
  const [form, setForm] = useState<ResilienceConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  // 只读展示：唯一可编辑入口在「厂商配置」，这里不再提供输入框
  const [emb, setEmb] = useState<EmbeddingConfigResp | null>(null);
  const [vstore, setVstore] = useState<VectorStoreResp | null>(null);
  const [vstoreKey, setVstoreKey] = useState("");
  const [vstoreMsg, setVstoreMsg] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const d = await api.runtimeConfig(token);
      setData(d);
      setForm(d.config);
      // 向量模型/向量库：这里只读展示，编辑入口在「厂商配置」与下方向量库卡片
      try {
        setEmb(await api.embeddingConfig(token));
      } catch {
        /* 权限不足时忽略 */
      }
      try {
        setVstore(await api.vectorStoreConfig(token));
      } catch {
        /* 同上 */
      }
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  const save = async () => {
    if (!form) return;
    setSaving(true);
    setMsg("");
    setErr("");
    try {
      const r = await api.saveRuntimeConfig(token, form);
      setMsg(r.note || "已保存");
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const num = (key: keyof ResilienceConfig, label: string, hint: string, min: number, max: number, step = 1) =>
    form && (
      <label className="flex flex-col gap-1">
        <span className="text-[11.5px] font-medium">{label}</span>
        <input
          type="number"
          min={min}
          max={max}
          step={step}
          value={String(form[key] ?? "")}
          onChange={(e) => setForm({ ...form, [key]: Number(e.target.value) } as ResilienceConfig)}
          className="w-full rounded border bg-background px-2 py-1.5 text-[12px] outline-none focus:ring-2 focus:ring-brand/20"
        />
        <span className="text-[10.5px] leading-tight text-muted-foreground">{hint}</span>
      </label>
    );

  if (loading) {
    return (
      <div className="flex items-center gap-2 p-6 text-[12px] text-muted-foreground">
        <Loader2 size={13} className="animate-spin" /> 读取运行时参数…
      </div>
    );
  }

  return (
    <div className="space-y-3 p-3">
      <div className="flex items-start gap-2 rounded-lg border bg-card p-3">
        <ShieldAlert size={15} className="mt-0.5 shrink-0 text-brand" />
        <div className="text-[11.5px] leading-relaxed text-muted-foreground">
          <b className="text-foreground">这些参数保护的是"上游抖动时平台还活着"。</b>
          <br />
          上游一次 503 不会让整站卡死：超出的请求排队、连续失败熔断、主模型不可用自动降级。
          改完 <b className="text-foreground">5 秒内生效</b>，不需要重启。
        </div>
      </div>

      {form && (
        <div className="rounded-lg border bg-card p-3">
          <div className="mb-2 flex items-center gap-1.5 text-[12px] font-semibold">
            <Gauge size={13} /> 保护参数
          </div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
            {num("concurrency_per_vendor", "并发上限 / 厂商", "同时在飞的请求数，超了排队", 1, 64)}
            {num("queue_timeout_s", "排队超时（秒）", "等这么久还没轮到就快速失败", 1, 300, 1)}
            {num("breaker_fail_threshold", "熔断阈值（次）", "连续失败这么多次就熔断", 2, 50)}
            {num("breaker_cooldown_s", "熔断冷却（秒）", "熔断后多久放一个请求试探", 5, 600, 1)}
            {num("retry_max", "重试次数", "只对幂等调用；写操作永不重试", 0, 5)}
            {num("retry_base_ms", "重试基础间隔（ms）", "指数退避 1x/2x/4x，带抖动", 100, 5000, 100)}
            <label className="flex flex-col gap-1">
              <span className="text-[11.5px] font-medium">降级模型</span>
              <input
                value={form.fallback_model}
                onChange={(e) => setForm({ ...form, fallback_model: e.target.value })}
                placeholder="如 GLM-5.3-Flash（留空=不降级）"
                className="w-full rounded border bg-background px-2 py-1.5 text-[12px] outline-none focus:ring-2 focus:ring-brand/20"
              />
              <span className="text-[10.5px] leading-tight text-muted-foreground">
                主模型熔断时切到它，响应里会标"已降级"
              </span>
            </label>
          </div>

          <div className="mt-3 flex items-center gap-2">
            <button
              onClick={() => void save()}
              disabled={saving}
              className="flex items-center gap-1 rounded bg-primary px-2.5 py-1.5 text-[11.5px] text-primary-foreground disabled:opacity-50"
            >
              {saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />} 保存并生效
            </button>
            <button
              onClick={() => void load()}
              className="flex items-center gap-1 rounded border px-2 py-1.5 text-[11px] text-muted-foreground hover:text-foreground"
            >
              <RefreshCw size={11} /> 重新读取
            </button>
            {msg && <span className="text-[11px] text-emerald-600">{msg}</span>}
            {err && <span className="text-[11px] text-destructive">{err}</span>}
          </div>
        </div>
      )}

      {/* 向量检索：唯一可编辑入口在「厂商配置」，这里只做状态展示（避免两处都能改） */}
      {emb && (
        <div className="rounded-lg border bg-card p-3">
          <div className="mb-1.5 flex items-center gap-2 text-[12px] font-semibold">
            <Sparkles size={12} className="text-brand" /> 向量检索（embedding）
            <span
              className={cn(
                "rounded px-1.5 py-0.5 text-[10px] font-normal",
                emb.ready ? "bg-emerald-500/15 text-emerald-600" : "bg-accent text-muted-foreground",
              )}
            >
              {emb.ready ? "已就绪" : "未启用"}
            </span>
            <button
              onClick={() => setMsg("向量模型请在「厂商配置」页修改（同源配置，改完 5 秒生效）")}
              className="ml-auto text-[10.5px] font-normal text-muted-foreground underline decoration-dotted hover:text-brand"
            >
              去厂商配置修改 →
            </button>
          </div>
          <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
            <div>
              模型：<span className="text-foreground">{emb.model || "—"}</span>
            </div>
            <div>
              维度：<span className="text-foreground">{emb.dim || "—"}</span>
            </div>
            <div>
              权重：<span className="text-foreground">{emb.weight}</span>
            </div>
            <div>
              Key：<span className="text-foreground">{emb.api_key_masked || "未配置"}</span>
            </div>
            <div className="col-span-2 truncate">Base URL：{emb.base_url || "—"}</div>
          </div>
          <div className="mt-1.5 text-[10.5px] text-muted-foreground">
            这里只读：同一份配置若有两处可改，出问题时分不清是谁改的。
          </div>
        </div>
      )}

      {/* 外部向量库 */}
      {vstore && (
        <div className="rounded-lg border bg-card p-3">
          <div className="mb-2 flex items-center gap-2 text-[12px] font-semibold">
            <Database size={12} className="text-brand" /> 外部向量库（vector 模式）
            <span className="ml-auto text-[10.5px] font-normal text-muted-foreground">
              {vstore.ready ? `已就绪 · ${vstore.collection}` : "未配置：vector 模式的库会退化为全文"}
            </span>
          </div>
          <div className="grid grid-cols-2 gap-2 text-[11px]">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={vstore.enabled} onChange={(e) => setVstore({ ...vstore, enabled: e.target.checked })} />
              启用
            </label>
            <label>
              <span className="text-muted-foreground">集合</span>
              <input
                value={vstore.collection}
                onChange={(e) => setVstore({ ...vstore, collection: e.target.value })}
                className="mt-0.5 w-full rounded border bg-background px-2 py-1"
              />
            </label>
            <label className="col-span-2">
              <span className="text-muted-foreground">Base URL（Qdrant 兼容）</span>
              <input
                value={vstore.base_url}
                onChange={(e) => setVstore({ ...vstore, base_url: e.target.value })}
                placeholder="http://127.0.0.1:6333"
                className="mt-0.5 w-full rounded border bg-background px-2 py-1"
              />
            </label>
            <label>
              <span className="text-muted-foreground">维度</span>
              <input
                type="number"
                value={vstore.dim}
                onChange={(e) => setVstore({ ...vstore, dim: Number(e.target.value) })}
                className="mt-0.5 w-full rounded border bg-background px-2 py-1"
              />
            </label>
            <label>
              <span className="text-muted-foreground">API Key（{vstore.api_key_masked || "无"}）</span>
              <input
                type="password"
                value={vstoreKey}
                onChange={(e) => setVstoreKey(e.target.value)}
                placeholder="留空=不修改"
                className="mt-0.5 w-full rounded border bg-background px-2 py-1"
              />
            </label>
            <div className="col-span-2 flex items-center gap-2">
              <button
                onClick={async () => {
                  setVstoreMsg("");
                  try {
                    const r = await api.testVectorStore(token);
                    setVstoreMsg(r.ok ? `连接正常：${r.collection} · ${r.dim} 维` : `失败：${r.error}`);
                  } catch (e) {
                    setVstoreMsg((e as Error).message);
                  }
                }}
                className="rounded border px-2 py-1 hover:border-brand/40 hover:text-brand"
              >
                测试连接
              </button>
              <button
                onClick={async () => {
                  setVstoreMsg("");
                  try {
                    const body: Record<string, unknown> = {
                      enabled: vstore.enabled,
                      base_url: vstore.base_url,
                      collection: vstore.collection,
                      dim: vstore.dim,
                    };
                    if (vstoreKey.trim()) body.api_key = vstoreKey.trim();
                    await api.saveVectorStore(token, body as never);
                    setVstore(await api.vectorStoreConfig(token));
                    setVstoreKey("");
                    setVstoreMsg("已保存，5 秒内生效");
                  } catch (e) {
                    setVstoreMsg((e as Error).message);
                  }
                }}
                className="rounded bg-primary px-2 py-1 text-primary-foreground"
              >
                保存
              </button>
              {vstoreMsg && <span className="text-[10.5px] text-muted-foreground">{vstoreMsg}</span>}
            </div>
          </div>
        </div>
      )}

      {data && Object.keys(data.vendors).length > 0 && (
        <div className="rounded-lg border bg-card p-3">
          <div className="mb-2 text-[12px] font-semibold">厂商实时状态</div>
          <table className="w-full text-[11.5px]">
            <thead className="text-muted-foreground">
              <tr className="text-left">
                <th className="py-1 font-medium">厂商</th>
                <th className="py-1 font-medium">在飞 / 上限</th>
                <th className="py-1 font-medium">连续失败</th>
                <th className="py-1 font-medium">熔断</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.vendors).map(([name, v]) => (
                <tr key={name} className="border-t">
                  <td className="py-1 font-mono text-[11px]">{name}</td>
                  <td className="py-1">
                    {v.inflight} / {v.limit}
                  </td>
                  <td className="py-1">{v.failures}</td>
                  <td className="py-1">
                    <span className={cn(v.breaker_open ? "text-destructive" : "text-emerald-600")}>
                      {v.breaker_open ? `熔断中（${v.recover_in_s}s 后试探）` : "正常"}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-1.5 text-[10.5px] text-muted-foreground">
            没有调用过的厂商不会出现在这里（首次调用时才建立舱壁与熔断状态）。
          </div>
        </div>
      )}
    </div>
  );
}
