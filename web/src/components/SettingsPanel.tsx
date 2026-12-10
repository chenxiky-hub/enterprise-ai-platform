import { useCallback, useEffect, useState } from "react";
import { X, Plus, Trash2, PlugZap, Loader2, KeyRound, CheckCircle2, XCircle, Sparkles } from "lucide-react";
import { api } from "../api/client";
import type { ModelAdmin, VendorAdmin, EmbeddingConfigResp } from "../api/types";
import { cn } from "../lib/cn";

interface Props {
  token: string;
  onClose: () => void;
  /** 保存后回调：让 App 重新拉一次 /v1/models，模型下拉立即更新 */
  onChanged: () => void;
}

const EMPTY_VENDOR = { name: "", base_url: "", api_key: "", timeout_s: 120, enabled: true };
const EMPTY_MODEL = { id: "", vendor_id: "", model_name: "", label: "", aliases: "", reasoning: false };

/**
 * 带可见标签的字段。
 * 只用 placeholder 当标签是坑：字段一旦有值，placeholder 就消失，
 * 用户看到的就是一个没有说明的裸数字（比如超时 150）。
 */
function Field({
  label,
  hint,
  children,
  className,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <label className={cn("block", className)}>
      <span className="mb-1 block text-[11px] font-medium text-muted-foreground">{label}</span>
      {children}
      {hint && <span className="mt-0.5 block text-[10px] leading-tight text-muted-foreground/70">{hint}</span>}
    </label>
  );
}

export function SettingsPanel({ token, onClose, onChanged }: Props) {
  const [vendors, setVendors] = useState<VendorAdmin[]>([]);
  // 向量模型（embedding）不属于"聊天厂商"，但用户直觉会在厂商页找它，所以放这里一份
  const [emb, setEmb] = useState<EmbeddingConfigResp | null>(null);
  const [embKey, setEmbKey] = useState("");
  const [embMsg, setEmbMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [embBusy, setEmbBusy] = useState(false);
  const [models, setModels] = useState<ModelAdmin[]>([]);
  const [tab, setTab] = useState<"vendor" | "model">("vendor");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const [vForm, setVForm] = useState({ ...EMPTY_VENDOR });
  const [mForm, setMForm] = useState({ ...EMPTY_MODEL });

  // 内联编辑
  const [editVendor, setEditVendor] = useState<string | null>(null);
  const [vEdit, setVEdit] = useState({ base_url: "", api_key: "", timeout_s: 120 });
  const [editModel, setEditModel] = useState<string | null>(null);
  const [mEdit, setMEdit] = useState({ model_name: "", label: "", aliases: "", reasoning: false, sort_order: 0 });

  const reload = useCallback(async () => {
    const [v, m] = await Promise.all([api.adminVendors(token), api.adminModels(token)]);
    try {
      setEmb(await api.embeddingConfig(token));
    } catch {
      /* 权限不足时静默忽略 */
    }
    setVendors(v.items);
    setModels(m.items);
    onChanged();
  }, [token, onChanged]);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function guard(fn: () => Promise<void>) {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const createVendor = () =>
    guard(async () => {
      await api.createVendor(token, { ...vForm });
      setVForm({ ...EMPTY_VENDOR });
      await reload();
      setMsg({ ok: true, text: "厂商已保存（Key 已加密存储）" });
    });

  const toggleVendor = (v: VendorAdmin) =>
    guard(async () => {
      await api.updateVendor(token, v.id, { enabled: !v.enabled });
      await reload();
    });

  const testVendor = (v: VendorAdmin) =>
    guard(async () => {
      const r = await api.testVendor(token, v.id);
      setMsg({ ok: r.ok, text: r.ok ? `连接正常（模型 ${r.model}）` : `失败 ${r.status}: ${r.detail}` });
    });

  const removeVendor = (v: VendorAdmin) =>
    guard(async () => {
      await api.deleteVendor(token, v.id);
      await reload();
      setMsg({ ok: true, text: `已删除厂商 ${v.name}（其下模型一并删除）` });
    });

  const startEditVendor = (v: VendorAdmin) => {
    setEditVendor(v.id);
    setEditModel(null);
    // api_key 留空表示"保持不变"，绝不把旧 key 回填到输入框
    setVEdit({ base_url: v.base_url, api_key: "", timeout_s: v.timeout_s });
  };

  const saveVendor = () =>
    guard(async () => {
      if (!editVendor) return;
      await api.updateVendor(token, editVendor, {
        base_url: vEdit.base_url,
        timeout_s: vEdit.timeout_s,
        ...(vEdit.api_key ? { api_key: vEdit.api_key } : {}),
      });
      setEditVendor(null);
      await reload();
      setMsg({ ok: true, text: vEdit.api_key ? "已保存，API Key 已更新" : "已保存" });
    });

  const createModel = () =>
    guard(async () => {
      await api.createModel(token, {
        id: mForm.id,
        vendor_id: mForm.vendor_id,
        model_name: mForm.model_name || mForm.id,
        label: mForm.label,
        aliases: mForm.aliases
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        reasoning: mForm.reasoning,
      });
      setMForm({ ...EMPTY_MODEL });
      await reload();
      setMsg({ ok: true, text: "模型已加入目录" });
    });

  const toggleModel = (m: ModelAdmin) =>
    guard(async () => {
      await api.updateModel(token, m.id, { enabled: !m.enabled });
      await reload();
    });

  const togglePublished = (m: ModelAdmin) =>
    guard(async () => {
      await api.updateModel(token, m.id, { published: !m.published });
      await reload();
    });

  const makeDefault = (m: ModelAdmin) =>
    guard(async () => {
      await api.setDefaultModel(token, m.id);
      await reload();
      setMsg({ ok: true, text: `默认模型已设为 ${m.label || m.id}` });
    });

  const startEditModel = (m: ModelAdmin) => {
    setEditModel(m.id);
    setEditVendor(null);
    setMEdit({
      model_name: m.model_name,
      label: m.label,
      aliases: m.aliases.join(","),
      reasoning: m.reasoning,
      sort_order: m.sort_order,
    });
  };

  const saveModel = () =>
    guard(async () => {
      if (!editModel) return;
      await api.updateModel(token, editModel, {
        model_name: mEdit.model_name,
        label: mEdit.label,
        aliases: mEdit.aliases.split(",").map((s) => s.trim()).filter(Boolean),
        reasoning: mEdit.reasoning,
        sort_order: Number(mEdit.sort_order) || 0,
      });
      setEditModel(null);
      await reload();
      setMsg({ ok: true, text: "模型已更新" });
    });

  const removeModel = (m: ModelAdmin) =>
    guard(async () => {
      await api.deleteModel(token, m.id);
      await reload();
    });

  const input =
    "w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <div
        className="flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border bg-card shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-3 border-b px-5 py-3">
          <div className="text-[14px] font-semibold">模型设置</div>
          <div className="flex gap-1 rounded-md bg-secondary p-0.5">
            {(["vendor", "model"] as const).map((t) => (
              <button
                key={t}
                onClick={() => setTab(t)}
                className={cn(
                  "rounded px-2.5 py-1 text-[12px] transition",
                  tab === t ? "bg-card shadow-sm" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {t === "vendor" ? "厂商与 Key" : "模型目录"}
              </button>
            ))}
          </div>
          <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
            <X size={16} />
          </button>
        </header>

        {msg && (
          <div
            className={cn(
              "flex items-start gap-1.5 border-b px-5 py-2 text-[12px]",
              msg.ok ? "bg-emerald-50 text-emerald-700" : "bg-destructive/5 text-destructive",
            )}
          >
            {msg.ok ? <CheckCircle2 size={13} className="mt-0.5" /> : <XCircle size={13} className="mt-0.5" />}
            {msg.text}
          </div>
        )}

        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-5">
          {tab === "vendor" ? (
            <div className="space-y-5">
              {/* 向量模型：和聊天厂商共用一套运行时配置，两处都能改 */}
              <section>
                <div className="mb-2 flex items-center gap-2 text-[12px] font-medium text-muted-foreground">
                  <Sparkles size={11} /> 向量模型（embedding）
                  <span className="text-[10.5px] font-normal">
                    知识库「混合 / 向量库」模式用；「全文」模式不调用，不计费
                  </span>
                </div>
                {emb && (
                  <div className="rounded-lg border p-3">
                    <div className="grid grid-cols-2 gap-2 text-[11.5px]">
                      <label className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={emb.enabled}
                          onChange={(e) => setEmb({ ...emb, enabled: e.target.checked })}
                        />
                        启用向量检索
                      </label>
                      <label className="flex items-center gap-2">
                        权重
                        <input
                          type="number"
                          step="0.1"
                          min={0}
                          max={1}
                          value={emb.weight}
                          onChange={(e) => setEmb({ ...emb, weight: Number(e.target.value) })}
                          className="w-16 rounded border bg-background px-1.5 py-0.5"
                        />
                        <span className="text-muted-foreground">0=纯全文 / 1=纯向量</span>
                      </label>
                      <label className="col-span-2">
                        <span className="text-muted-foreground">Base URL（OpenAI 兼容 /embeddings）</span>
                        <input
                          value={emb.base_url}
                          onChange={(e) => setEmb({ ...emb, base_url: e.target.value })}
                          placeholder="https://.../compatible-mode/v1"
                          className="mt-0.5 w-full rounded border bg-background px-2 py-1"
                        />
                      </label>
                      <label>
                        <span className="text-muted-foreground">模型</span>
                        <input
                          value={emb.model}
                          onChange={(e) => setEmb({ ...emb, model: e.target.value })}
                          placeholder="text-embedding-v4"
                          className="mt-0.5 w-full rounded border bg-background px-2 py-1"
                        />
                      </label>
                      <label>
                        <span className="text-muted-foreground">
                          API Key（{emb.api_key_masked || "未配置"}）
                        </span>
                        <input
                          type="password"
                          value={embKey}
                          onChange={(e) => setEmbKey(e.target.value)}
                          placeholder="留空=不修改"
                          className="mt-0.5 w-full rounded border bg-background px-2 py-1"
                        />
                      </label>
                    </div>
                    <div className="mt-2 flex items-center gap-2">
                      <button
                        disabled={embBusy}
                        onClick={async () => {
                          setEmbBusy(true);
                          setEmbMsg(null);
                          try {
                            const r = await api.testEmbedding(token);
                            setEmbMsg(
                              r.ok
                                ? { ok: true, text: `连接正常：${r.model} · ${r.dim} 维` }
                                : { ok: false, text: `失败：${r.error}` },
                            );
                          } catch (e) {
                            setEmbMsg({ ok: false, text: (e as Error).message });
                          } finally {
                            setEmbBusy(false);
                          }
                        }}
                        className="rounded border px-2 py-1 text-[11.5px] hover:bg-secondary disabled:opacity-50"
                      >
                        测试连接
                      </button>
                      <button
                        disabled={embBusy}
                        onClick={async () => {
                          setEmbBusy(true);
                          setEmbMsg(null);
                          try {
                            const body: Record<string, unknown> = {
                              enabled: emb.enabled,
                              base_url: emb.base_url,
                              model: emb.model,
                              weight: emb.weight,
                              dim: emb.dim || undefined,
                            };
                            if (embKey.trim()) body.api_key = embKey.trim();
                            const r = await api.saveEmbeddingConfig(token, body as never);
                            setEmb(r as EmbeddingConfigResp);
                            setEmbKey("");
                            setEmbMsg({ ok: true, text: "已保存，5 秒内生效（无需重启）" });
                          } catch (e) {
                            setEmbMsg({ ok: false, text: (e as Error).message });
                          } finally {
                            setEmbBusy(false);
                          }
                        }}
                        className="rounded bg-primary px-2.5 py-1 text-[11.5px] text-primary-foreground disabled:opacity-50"
                      >
                        保存
                      </button>
                      {embMsg && (
                        <span className={cn("text-[11px]", embMsg.ok ? "text-emerald-600" : "text-destructive")}>
                          {embMsg.text}
                        </span>
                      )}
                    </div>
                    <div className="mt-1.5 text-[10.5px] text-muted-foreground">
                      改完后对知识库点「重建切片」，旧文档才会补上向量。
                    </div>
                  </div>
                )}
              </section>

              <section>
                <div className="mb-2 text-[12px] font-medium text-muted-foreground">已配置厂商</div>
                {vendors.length === 0 && (
                  <div className="rounded-md border border-dashed px-3 py-6 text-center text-[12px] text-muted-foreground">
                    还没有厂商。先在下面添加一个（填 Base URL 和 API Key）。
                  </div>
                )}
                <div className="space-y-2">
                  {vendors.map((v) => (
                    <div key={v.id} className="rounded-lg border">
                      <div className="flex items-center gap-3 px-3 py-2">
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="text-[13px] font-medium">{v.name}</span>
                            <span className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground">
                              <KeyRound size={10} />
                              {v.has_key ? v.api_key_hint : "未配置 Key"}
                            </span>
                            <span className="rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground">
                              超时 {v.timeout_s}s
                            </span>
                            {!v.enabled && <span className="text-[10px] text-muted-foreground">已停用</span>}
                          </div>
                          <div className="truncate text-[11px] text-muted-foreground">{v.base_url}</div>
                        </div>
                        <button
                          onClick={() => (editVendor === v.id ? setEditVendor(null) : startEditVendor(v))}
                          className="rounded border px-2 py-1 text-[11px] hover:bg-secondary"
                        >
                          {editVendor === v.id ? "取消" : "编辑"}
                        </button>
                        <button
                          onClick={() => testVendor(v)}
                          disabled={busy}
                          className="flex items-center gap-1 rounded border px-2 py-1 text-[11px] hover:bg-secondary"
                          title="真连一次厂商"
                        >
                          <PlugZap size={11} /> 测试
                        </button>
                        <button
                          onClick={() => toggleVendor(v)}
                          className="rounded border px-2 py-1 text-[11px] hover:bg-secondary"
                        >
                          {v.enabled ? "停用" : "启用"}
                        </button>
                        <button
                          onClick={() => removeVendor(v)}
                          className="rounded border px-2 py-1 text-[11px] text-destructive hover:bg-destructive/5"
                        >
                          <Trash2 size={11} />
                        </button>
                      </div>

                      {editVendor === v.id && (
                        <div className="grid grid-cols-2 gap-3 border-t bg-secondary/20 px-3 py-3">
                          <Field label="Base URL" hint="OpenAI 兼容端点，通常以 /v1 结尾；内部网关可能带路径前缀">
                            <input
                              className={input}
                              value={vEdit.base_url}
                              onChange={(e) => setVEdit({ ...vEdit, base_url: e.target.value })}
                            />
                          </Field>
                          <Field label="新 API Key" hint="留空则保持原 Key 不变；填入即替换。只填 key 本身，不要带 Bearer 前缀">
                            <input
                              className={input}
                              type="password"
                              placeholder="留空=保持不变"
                              value={vEdit.api_key}
                              onChange={(e) => setVEdit({ ...vEdit, api_key: e.target.value })}
                            />
                          </Field>
                          <Field label="请求超时（秒）" hint="单次请求最长等待时间。推理模型或长回答建议 120–300">
                            <input
                              className={input}
                              type="number"
                              min={5}
                              max={600}
                              value={vEdit.timeout_s}
                              onChange={(e) => setVEdit({ ...vEdit, timeout_s: Number(e.target.value) })}
                            />
                          </Field>
                          <div className="flex items-end gap-2">
                            <button
                              onClick={saveVendor}
                              disabled={busy}
                              className="rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
                            >
                              保存
                            </button>
                            <span className="pb-1.5 text-[10px] text-muted-foreground">
                              厂商标识 {v.name} 不可改（模型按它引用）
                            </span>
                          </div>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </section>

              <section className="rounded-lg border bg-secondary/20 p-3">
                <div className="mb-2 text-[12px] font-medium">新增厂商</div>
                <div className="grid grid-cols-2 gap-3">
                  <Field label="厂商标识" hint="小写字母开头，模型引用的键。如 deepseek / qwen / zhipu">
                    <input
                      className={input}
                      placeholder="deepseek"
                      value={vForm.name}
                      onChange={(e) => setVForm({ ...vForm, name: e.target.value })}
                    />
                  </Field>
                  <Field label="Base URL" hint="如 https://api.deepseek.com/v1">
                    <input
                      className={input}
                      placeholder="https://api.deepseek.com/v1"
                      value={vForm.base_url}
                      onChange={(e) => setVForm({ ...vForm, base_url: e.target.value })}
                    />
                  </Field>
                  <Field label="API Key" hint="只填 key 本身（不要带 Bearer / Authorization:)；加密存储，只回末 4 位">
                    <input
                      className={input}
                      type="password"
                      placeholder="sk-..."
                      value={vForm.api_key}
                      onChange={(e) => setVForm({ ...vForm, api_key: e.target.value })}
                    />
                  </Field>
                  <Field label="请求超时（秒）" hint="默认 120；推理模型建议 180 以上">
                    <input
                      className={input}
                      type="number"
                      min={5}
                      max={600}
                      value={vForm.timeout_s}
                      onChange={(e) => setVForm({ ...vForm, timeout_s: Number(e.target.value) })}
                    />
                  </Field>
                </div>
                <button
                  onClick={createVendor}
                  disabled={busy || !vForm.name || !vForm.base_url}
                  className="mt-3 flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
                >
                  {busy ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />} 保存厂商
                </button>
              </section>
            </div>
          ) : (
            <div className="space-y-5">
              <section>
                <div className="mb-2 text-[12px] font-medium text-muted-foreground">模型目录</div>
                {models.length === 0 && (
                  <div className="rounded-md border border-dashed px-3 py-6 text-center text-[12px] text-muted-foreground">
                    还没有模型。先在「厂商与 Key」里加厂商。
                  </div>
                )}
                <div className="space-y-2">
                  {models.map((m) => (
                    <div key={m.id} className="rounded-lg border">
                      <div className="flex items-center gap-3 px-3 py-2">
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-[12px]">{m.id}</span>
                            <span className="text-[13px]">{m.label}</span>
                            {m.is_default && (
                              <span className="rounded bg-brand/10 px-1 py-0.5 text-[10px] text-brand">默认</span>
                            )}
                            {m.reasoning && (
                              <span className="rounded border px-1 py-0.5 text-[10px] text-brand">思考</span>
                            )}
                            {!m.enabled && <span className="text-[10px] text-muted-foreground">已停用</span>}
                          </div>
                          <div className="truncate text-[11px] text-muted-foreground">
                            {m.vendor} · {m.model_name}
                            {m.aliases.length > 0 && ` · 别名 ${m.aliases.join("/")}`}
                          </div>
                        </div>
                        {!m.is_default && (
                          <button
                            onClick={() => makeDefault(m)}
                            disabled={busy || !m.enabled}
                            className="rounded border px-2 py-1 text-[11px] hover:bg-secondary disabled:opacity-40"
                            title={m.enabled ? "设为新会话默认选中项" : "停用的模型不能设为默认"}
                          >
                            设为默认
                          </button>
                        )}
                        <button
                          onClick={() => togglePublished(m)}
                          className={
                            m.published
                              ? "rounded border border-brand/40 bg-brand/10 px-2 py-1 text-[11px] text-brand"
                              : "rounded border px-2 py-1 text-[11px] text-muted-foreground hover:bg-secondary"
                          }
                          title={m.published ? "已发布给员工（在模型订阅里可申请），点击取消发布" : "点击发布给员工申请"}
                        >
                          {m.published ? "已发布" : "发布"}
                        </button>
                        <button
                          onClick={() => (editModel === m.id ? setEditModel(null) : startEditModel(m))}
                          className="rounded border px-2 py-1 text-[11px] hover:bg-secondary"
                        >
                          {editModel === m.id ? "取消" : "编辑"}
                        </button>
                        <button
                          onClick={() => toggleModel(m)}
                          className="rounded border px-2 py-1 text-[11px] hover:bg-secondary"
                        >
                          {m.enabled ? "停用" : "启用"}
                        </button>
                        <button
                          onClick={() => removeModel(m)}
                          className="rounded border px-2 py-1 text-[11px] text-destructive hover:bg-destructive/5"
                        >
                          <Trash2 size={11} />
                        </button>
                      </div>

                      {editModel === m.id && (
                        <div className="grid grid-cols-2 gap-3 border-t bg-secondary/20 px-3 py-3">
                          <Field label="厂商真实模型名" hint="发给厂商的 model 值，通常与标识相同">
                            <input
                              className={input}
                              value={mEdit.model_name}
                              onChange={(e) => setMEdit({ ...mEdit, model_name: e.target.value })}
                            />
                          </Field>
                          <Field label="显示名" hint="下拉与列表里展示的名字">
                            <input
                              className={input}
                              value={mEdit.label}
                              onChange={(e) => setMEdit({ ...mEdit, label: e.target.value })}
                            />
                          </Field>
                          <Field label="别名" hint="逗号分隔，如 fast,default；别名全局唯一">
                            <input
                              className={input}
                              placeholder="fast,default"
                              value={mEdit.aliases}
                              onChange={(e) => setMEdit({ ...mEdit, aliases: e.target.value })}
                            />
                          </Field>
                          <Field label="排序" hint="数字越小越靠前">
                            <input
                              className={input}
                              type="number"
                              value={mEdit.sort_order}
                              onChange={(e) => setMEdit({ ...mEdit, sort_order: Number(e.target.value) })}
                            />
                          </Field>
                          <label className="flex items-end gap-2 pb-1.5 text-[12px] text-muted-foreground">
                            <input
                              type="checkbox"
                              checked={mEdit.reasoning}
                              onChange={(e) => setMEdit({ ...mEdit, reasoning: e.target.checked })}
                            />
                            输出思考内容（界面显示思考块）
                          </label>
                          <div className="flex items-end gap-2">
                            <button
                              onClick={saveModel}
                              disabled={busy}
                              className="rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
                            >
                              保存
                            </button>
                            <span className="pb-1.5 text-[10px] text-muted-foreground">
                              标识 {m.id} / 厂商 {m.vendor} 不可改
                            </span>
                          </div>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </section>

              <section className="rounded-lg border bg-secondary/20 p-3">
                <div className="mb-2 text-[12px] font-medium">新增模型</div>
                <div className="grid grid-cols-2 gap-3">
                  <Field label="所属厂商">
                    <select
                      className={input}
                      value={mForm.vendor_id}
                      onChange={(e) => setMForm({ ...mForm, vendor_id: e.target.value })}
                    >
                      <option value="">选择厂商…</option>
                      {vendors.map((v) => (
                        <option key={v.id} value={v.id}>
                          {v.name}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="模型标识" hint="前端传给后端的值，全局唯一，如 deepseek-chat">
                    <input
                      className={input}
                      placeholder="deepseek-chat"
                      value={mForm.id}
                      onChange={(e) => setMForm({ ...mForm, id: e.target.value })}
                    />
                  </Field>
                  <Field label="厂商真实模型名" hint="留空则与标识相同">
                    <input
                      className={input}
                      placeholder="deepseek-chat"
                      value={mForm.model_name}
                      onChange={(e) => setMForm({ ...mForm, model_name: e.target.value })}
                    />
                  </Field>
                  <Field label="显示名" hint="如 DeepSeek V3">
                    <input
                      className={input}
                      placeholder="DeepSeek V3"
                      value={mForm.label}
                      onChange={(e) => setMForm({ ...mForm, label: e.target.value })}
                    />
                  </Field>
                  <Field label="别名" hint="逗号分隔，可留空">
                    <input
                      className={input}
                      placeholder="fast,default"
                      value={mForm.aliases}
                      onChange={(e) => setMForm({ ...mForm, aliases: e.target.value })}
                    />
                  </Field>
                  <label className="flex items-end gap-2 pb-1.5 text-[12px] text-muted-foreground">
                    <input
                      type="checkbox"
                      checked={mForm.reasoning}
                      onChange={(e) => setMForm({ ...mForm, reasoning: e.target.checked })}
                    />
                    输出思考内容
                  </label>
                </div>
                <button
                  onClick={createModel}
                  disabled={busy || !mForm.id || !mForm.vendor_id}
                  className="mt-3 flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
                >
                  {busy ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />} 加入目录
                </button>
              </section>
            </div>
          )}
        </div>

        <footer className="border-t px-5 py-2 text-[11px] text-muted-foreground">
          API Key 以 AES-GCM 加密存库，接口只回传末 4 位；保存后模型下拉立即生效，无需重启服务。
        </footer>
      </div>
    </div>
  );
}
