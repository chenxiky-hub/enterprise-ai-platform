import { useCallback, useEffect, useRef, useState } from "react";
import { Gauge, BookOpen, FileText, Loader2, Lock, Plus, RefreshCw, Search, Trash2, Upload } from "lucide-react";
import { api } from "../api/client";
import type { FeedbackStats, KbBase, KbDoc, KbHit, KbQuality, KbStatsResp } from "../api/types";
import { cn } from "../lib/cn";

/**
 * 知识库板块。
 *
 * 左：库列表（建库/删库）；中：文档（粘贴入库/删除）；右下：检索测试。
 * 放一个"检索测试"不是装饰——知识库上线后最常见的争论是
 * "为什么模型没引用我们那份文件"，有测试框才能当场定位是切片问题还是检索词问题。
 */
function fmtPct(v: number | null | undefined) {
  return v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`;
}

export function KnowledgeView({ token }: { token: string }) {
  const [bases, setBases] = useState<KbBase[]>([]);
  const [active, setActive] = useState<string>("");
  const [docs, setDocs] = useState<KbDoc[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");

  // 新建库
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({
    name: "",
    description: "",
    chunk_size: 700,
    chunk_overlap: 100,
    retrieval_mode: "fulltext" as "fulltext" | "hybrid" | "vector",
  });

  // 新增文档
  const [adding, setAdding] = useState(false);
  const [doc, setDoc] = useState({ title: "", content: "" });

  // 上传文件 / 重建 / 文档级权限
  const [uploading, setUploading] = useState(false);
  const [rebuilding, setRebuilding] = useState(false);
  const [aclDoc, setAclDoc] = useState<KbDoc | null>(null);
  const [roles, setRoles] = useState<{ code: string; name: string }[]>([]);
  const fileRef = useRef<HTMLInputElement | null>(null);

  // 检索测试
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<KbHit[]>([]);
  const [stats, setStats] = useState<KbStatsResp | null>(null);
  const [searching, setSearching] = useState(false);

  // 效果质量（近 30 天）：检索侧看命中/弱命中，回答侧看采纳率与重问率。
  // 无权限时静默隐藏（403），避免"看得到但点不动"。
  const [quality, setQuality] = useState<KbQuality | null>(null);
  const [fbStats, setFbStats] = useState<FeedbackStats | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const r = await api.kbBases(token);
      setBases(r.items);
      if (!active && r.items.length) setActive(r.items[0].id);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, active]);

  const loadDocs = useCallback(
    async (id: string) => {
      if (!id) return;
      try {
        const r = await api.kbDocs(token, id);
        setDocs(r.items);
      } catch (e) {
        setErr((e as Error).message);
      }
    },
    [token],
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void (async () => {
      try {
        const [q, f] = await Promise.all([api.kbQuality(token, 30), api.feedbackStats(token, 30)]);
        setQuality(q);
        setFbStats(f);
      } catch {
        // 质量面板是运营视图：无权限或接口异常都不该挡住正常使用
      }
    })();
  }, [token]);

  useEffect(() => {
    void loadDocs(active);
  }, [active, loadDocs]);

  useEffect(() => {
    void api
      .kbStats(token, 7)
      .then(setStats)
      .catch(() => setStats(null));
  }, [token, msg]);

  const createBase = async () => {
    if (!form.name.trim()) return;
    try {
      await api.kbCreateBase(token, form);
      setCreating(false);
      setForm({ name: "", description: "", chunk_size: 700, chunk_overlap: 100, retrieval_mode: "fulltext" });
      setMsg("知识库已创建");
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  const addDoc = async () => {
    if (!active || !doc.content.trim()) return;
    try {
      const r = await api.kbAddDoc(token, active, doc);
      setMsg(r.duplicated ? r.note : `已入库：${r.chunks} 个切片 / ${r.chars} 字`);
      setAdding(false);
      setDoc({ title: "", content: "" });
      await loadDocs(active);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  const removeDoc = async (id: string) => {
    try {
      await api.kbDeleteDoc(token, id);
      await loadDocs(active);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  const uploadFile = async (f: File) => {
    if (!active) return;
    setUploading(true);
    setMsg("");
    setErr("");
    try {
      const r = await api.kbUploadDoc(token, active, f);
      setMsg(
        r.duplicated
          ? "同内容已存在，未重复入库"
          : `已入库：${r.chunks} 个切片 / ${r.chars} 字${r.extract_note ? `（${r.extract_note}）` : ""}`,
      );
      await loadDocs(active);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setUploading(false);
    }
  };

  const rebuild = async () => {
    if (!active) return;
    setRebuilding(true);
    setMsg("");
    try {
      const r = await api.kbRebuild(token, active);
      setMsg(`已按当前参数重建：${r.docs} 篇文档 → ${r.chunks} 片（chunk ${r.chunk_size}/${r.chunk_overlap}）`);
      await loadDocs(active);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setRebuilding(false);
    }
  };

  const openAcl = async (d: KbDoc) => {
    setAclDoc(d);
    if (roles.length === 0) {
      try {
        const r = await api.adminRoles(token);
        setRoles((r.items as { code: string; name: string }[]).map((x) => ({ code: x.code, name: x.name })));
      } catch {
        /* 取不到角色就只显示输入框，不影响保存 */
      }
    }
  };

  const runSearch = async () => {
    if (!q.trim()) return;
    setSearching(true);
    setHits([]);
    try {
      const r = await api.kbSearch(token, { query: q, base_ids: active ? [active] : [], top_k: 5 });
      setHits(r.items);
      setMsg(r.count ? `命中 ${r.count} 条` : "没有命中：换一种说法，或确认文档已入库");
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setSearching(false);
    }
  };

  const current = bases.find((b) => b.id === active);

  if (loading) {
    return (
      <div className="flex items-center gap-2 p-6 text-[12px] text-muted-foreground">
        <Loader2 size={13} className="animate-spin" /> 读取知识库…
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 gap-3 p-3">
      {/* 左：库列表 */}
      <div className="flex w-56 shrink-0 flex-col rounded-lg border bg-card">
        <div className="flex items-center gap-1.5 border-b px-2.5 py-2 text-[12px] font-semibold">
          <BookOpen size={13} /> 知识库
          <button
            onClick={() => setCreating(true)}
            className="ml-auto rounded border px-1.5 py-0.5 text-[10.5px] hover:border-brand/40 hover:text-brand"
          >
            <Plus size={10} className="inline" /> 新建
          </button>
        </div>
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-1.5">
          {bases.length === 0 && <div className="px-1 py-2 text-[11px] text-muted-foreground">还没有知识库</div>}
          {bases.map((b) => (
            <button
              key={b.id}
              onClick={() => setActive(b.id)}
              className={cn(
                "mb-1 w-full rounded px-2 py-1.5 text-left",
                b.id === active ? "bg-accent" : "hover:bg-accent/50",
              )}
            >
              <div className="truncate text-[12px]">{b.name}</div>
              <div className="flex items-center gap-1 text-[10px] text-muted-foreground">
                {b.docs} 文档 · {b.chunks} 切片
                <span
                  className={
                    b.retrieval_mode === "fulltext"
                      ? "rounded bg-accent px-1"
                      : b.retrieval_mode === "hybrid"
                        ? "rounded bg-emerald-500/15 px-1 text-emerald-600"
                        : "rounded bg-amber-500/15 px-1 text-amber-600"
                  }
                >
                  {b.retrieval_mode === "fulltext" ? "全文" : b.retrieval_mode === "hybrid" ? "混合" : "向量库"}
                </span>
              </div>
            </button>
          ))}
        </div>
      </div>

      {/* 右：文档 + 检索 */}
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <div className="flex items-center gap-2">
          <div className="text-[12.5px] font-medium">{current?.name || "未选择"}</div>
          {current?.description && (
            <div className="truncate text-[11px] text-muted-foreground">{current.description}</div>
          )}
          <div className="ml-auto flex items-center gap-1.5">
            <input
              ref={fileRef}
              type="file"
              accept=".pdf,.docx,.txt,.md,.csv"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void uploadFile(f);
                e.target.value = "";
              }}
            />
            <button
              onClick={() => fileRef.current?.click()}
              disabled={!active || uploading}
              className="flex items-center gap-1 rounded border px-2 py-1 text-[11px] hover:border-brand/40 hover:text-brand disabled:opacity-40"
              title="支持 PDF / Word(.docx) / txt / md / csv，单个 ≤20MB"
            >
              {uploading ? <Loader2 size={11} className="animate-spin" /> : <Upload size={11} />} 上传文件
            </button>
            <button
              onClick={() => setAdding(true)}
              disabled={!active}
              className="flex items-center gap-1 rounded border px-2 py-1 text-[11px] hover:border-brand/40 hover:text-brand disabled:opacity-40"
            >
              <Plus size={11} /> 粘贴文本
            </button>
            <button
              onClick={() => void rebuild()}
              disabled={!active || rebuilding}
              className="flex items-center gap-1 rounded border px-2 py-1 text-[11px] hover:border-brand/40 hover:text-brand disabled:opacity-40"
              title="改了切片参数后必须重建，否则旧文档仍用老切片"
            >
              {rebuilding ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />} 重建切片
            </button>
          </div>
        </div>

        {msg && <div className="text-[11px] text-emerald-600">{msg}</div>}
        {err && <div className="text-[11px] text-destructive">{err}</div>}

        <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border bg-card">
          <table className="w-full text-[11.5px]">
            <thead className="sticky top-0 bg-card text-muted-foreground">
              <tr className="text-left">
                <th className="px-2 py-1.5 font-medium">文档</th>
                <th className="px-2 py-1.5 font-medium">字数</th>
                <th className="px-2 py-1.5 font-medium">切片</th>
                <th className="px-2 py-1.5 font-medium">状态</th>
                <th className="px-2 py-1.5" />
              </tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.id} className="border-t">
                  <td className="px-2 py-1.5">
                    <FileText size={11} className="mr-1 inline text-muted-foreground" />
                    {d.title}
                  </td>
                  <td className="px-2 py-1.5 text-muted-foreground">{d.chars}</td>
                  <td className="px-2 py-1.5 text-muted-foreground">{d.chunk_count}</td>
                  <td className="px-2 py-1.5">
                    <span className={d.status === "indexed" ? "text-emerald-600" : "text-destructive"}>
                      {d.status === "indexed" ? "已入库" : "失败"}
                    </span>
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    <button
                      onClick={() => void openAcl(d)}
                      className="mr-2 text-muted-foreground hover:text-brand"
                      title={d.restricted_roles?.length ? `仅 ${d.restricted_roles.join(",")} 可见` : "继承知识库可见性"}
                    >
                      <Lock size={11} className={d.restricted_roles?.length ? "text-amber-500" : ""} />
                    </button>
                    <button
                      onClick={() => void removeDoc(d.id)}
                      className="text-muted-foreground hover:text-destructive"
                      title="删除文档（连同切片）"
                    >
                      <Trash2 size={11} />
                    </button>
                  </td>
                </tr>
              ))}
              {docs.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-2 py-6 text-center text-[11px] text-muted-foreground">
                    这个库还没有文档。点右上「新增文档」，粘贴制度/流程/SOP 即可。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {/* 效果质量：把"好不好"放在知识库页里，而不是藏在运维文档里 */}
        {(quality || fbStats) && (
          <div className="mt-3 rounded-lg border bg-card p-2.5">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold">
              <Gauge size={12} /> 效果质量（近 30 天）
            </div>
            <div className="grid grid-cols-3 gap-2 text-[11px]">
              <div className="rounded border p-1.5">
                <div className="text-[10px] text-muted-foreground">检索强命中率</div>
                <div className="text-[13px] tabular-nums">{fmtPct(quality?.strong_rate)}</div>
              </div>
              <div className="rounded border p-1.5">
                <div className="text-[10px] text-muted-foreground">弱命中率（答不上）</div>
                <div className="text-[13px] tabular-nums text-amber-600">{fmtPct(quality?.weak_rate)}</div>
              </div>
              <div className="rounded border p-1.5">
                <div className="text-[10px] text-muted-foreground">零命中率</div>
                <div className="text-[13px] tabular-nums">{fmtPct(quality?.zero_rate)}</div>
              </div>
              <div className="rounded border p-1.5">
                <div className="text-[10px] text-muted-foreground">回答采纳率</div>
                <div className="text-[13px] tabular-nums">{fmtPct(fbStats?.adoption_rate)}</div>
              </div>
              <div className="rounded border p-1.5">
                <div className="text-[10px] text-muted-foreground">重问率（用脚投票）</div>
                <div className="text-[13px] tabular-nums text-amber-600">{fmtPct(fbStats?.reask?.reask_rate)}</div>
              </div>
              <div className="rounded border p-1.5">
                <div className="text-[10px] text-muted-foreground">检索 p95</div>
                <div className="text-[13px] tabular-nums">{quality?.latency_p95_ms ?? "—"} ms</div>
              </div>
            </div>
            {quality?.top_weak?.length ? (
              <div className="mt-2 text-[10.5px] text-muted-foreground">
                最常「答不上」的问题：
                {quality.top_weak.slice(0, 3).map((w) => (
                  <span key={w.query} className="ml-1 rounded bg-accent px-1">
                    {w.query}（{w.count}）
                  </span>
                ))}
              </div>
            ) : null}
            <div className="mt-1.5 text-[10px] text-muted-foreground/70">
              采纳率的分母是「被评价的回答」；重问率 = 同一会话 5 分钟内又问了一遍相似问题
            </div>
          </div>
        )}

        {/* 检索测试 */}
        <div className="rounded-lg border bg-card p-2.5">
          <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium">
            <Search size={11} /> 检索测试
            <span className="font-normal text-muted-foreground">模型调用 kb.search 时走的是同一套检索</span>
          </div>
          <div className="flex gap-1.5">
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void runSearch()}
              placeholder="比如：退货要几天内确认？"
              className="flex-1 rounded border bg-background px-2 py-1 text-[11.5px] outline-none focus:ring-2 focus:ring-brand/20"
            />
            <button
              onClick={() => void runSearch()}
              disabled={searching}
              className="rounded border px-2 py-1 text-[11px] hover:border-brand/40 hover:text-brand disabled:opacity-50"
            >
              {searching ? <Loader2 size={11} className="animate-spin" /> : "检索"}
            </button>
          </div>
          {stats && stats.total > 0 && (
            <div className="mt-2 rounded border bg-background p-2">
              <div className="mb-1 flex items-center gap-3 text-[10.5px] text-muted-foreground">
                <span>近 {stats.days} 天 {stats.total} 次检索</span>
                <span className={stats.hit_rate < 0.6 ? "text-amber-600" : "text-emerald-600"}>
                  命中率 {(stats.hit_rate * 100).toFixed(0)}%
                </span>
                <span>平均 {stats.avg_latency_ms}ms</span>
                <span>向量参与 {(stats.vec_used_ratio * 100).toFixed(0)}%</span>
              </div>
              {stats.zero_hit_queries.length > 0 && (
                <>
                  <div className="mt-1 text-[10.5px] font-medium">搜不到的问法（该补文档或调切片）</div>
                  <div className="mt-0.5 flex flex-wrap gap-1">
                    {stats.zero_hit_queries.slice(0, 8).map((z) => (
                      <span
                        key={z.query}
                        className="rounded bg-destructive/10 px-1.5 py-0.5 text-[10px] text-destructive"
                        title={`${z.count} 次零命中`}
                      >
                        {z.query.length > 18 ? `${z.query.slice(0, 18)}…` : z.query} ×{z.count}
                      </span>
                    ))}
                  </div>
                </>
              )}
            </div>
          )}

          {hits.length > 0 && (
            <div className="mt-2 max-h-52 space-y-1.5 overflow-y-auto">
              {hits.map((h) => (
                <div key={h.chunk_id} className="rounded border bg-background p-1.5">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-accent px-1 text-[10px]">{h.score.toFixed(3)}</span>
                    <span className="truncate text-[10.5px] text-muted-foreground">{h.citation}</span>
                  </div>
                  <div className="mt-0.5 line-clamp-3 text-[11px] leading-relaxed">{h.text}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* 新建库弹窗 */}
      {creating && (
        <Modal title="新建知识库" onClose={() => setCreating(false)}>
          <div className="space-y-2">
            <Field label="库名（唯一）">
              <input
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="采购制度库"
                className="w-full rounded border bg-background px-2 py-1.5 text-[12px]"
              />
            </Field>
            <Field label="说明">
              <input
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                placeholder="采购/退货/审批相关制度"
                className="w-full rounded border bg-background px-2 py-1.5 text-[12px]"
              />
            </Field>
            <Field label="检索模式">
              <select
                value={form.retrieval_mode}
                onChange={(e) => setForm({ ...form, retrieval_mode: e.target.value as never })}
                className="w-full rounded border bg-background px-2 py-1.5 text-[12px]"
              >
                <option value="fulltext">全文检索（零 token，测试用）</option>
                <option value="hybrid">混合：全文 + 向量（向量存 MySQL）</option>
                <option value="vector">向量库（外部 Qdrant，切片量大时用）</option>
              </select>
            </Field>
            <div className="text-[10.5px] text-muted-foreground">
              fulltext 入库与检索都不调用 embedding，不花 token；切换模式后需点「重建切片」。
            </div>
            <div className="grid grid-cols-2 gap-2">
              <Field label="切片大小（字）">
                <input
                  type="number"
                  value={form.chunk_size}
                  onChange={(e) => setForm({ ...form, chunk_size: Number(e.target.value) })}
                  className="w-full rounded border bg-background px-2 py-1.5 text-[12px]"
                />
              </Field>
              <Field label="切片重叠（字）">
                <input
                  type="number"
                  value={form.chunk_overlap}
                  onChange={(e) => setForm({ ...form, chunk_overlap: Number(e.target.value) })}
                  className="w-full rounded border bg-background px-2 py-1.5 text-[12px]"
                />
              </Field>
            </div>
            <button onClick={() => void createBase()} className="w-full rounded bg-primary py-1.5 text-[12px] text-primary-foreground">
              创建
            </button>
          </div>
        </Modal>
      )}

      {/* 文档级权限弹窗 */}
      {aclDoc && (
        <Modal title={`文档可见范围 · ${aclDoc.title}`} onClose={() => setAclDoc(null)}>
          <div className="space-y-2">
            <div className="text-[11px] text-muted-foreground">
              不勾选 = 继承知识库的可见范围；勾选后<b className="text-foreground">只有这些角色</b>能检索到本文档（按角色编码匹配登录令牌）。
            </div>
            <div className="max-h-52 space-y-1 overflow-y-auto rounded border p-2">
              {roles.length === 0 && <div className="text-[11px] text-muted-foreground">读取角色列表失败，可直接输入角色编码</div>}
              {roles.map((r) => {
                const checked = Boolean(aclDoc.restricted_roles?.includes(r.code));
                return (
                  <label key={r.code} className="flex items-center gap-2 text-[11.5px]">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(e) => {
                        const cur = new Set(aclDoc.restricted_roles ?? []);
                        if (e.target.checked) cur.add(r.code);
                        else cur.delete(r.code);
                        setAclDoc({ ...aclDoc, restricted_roles: [...cur] });
                      }}
                    />
                    {r.name} <span className="text-muted-foreground">{r.code}</span>
                  </label>
                );
              })}
            </div>
            <button
              onClick={async () => {
                try {
                  const r = await api.kbSetDocAcl(token, aclDoc.id, aclDoc.restricted_roles ?? []);
                  setMsg(r.restricted_roles.length ? `已限制为：${r.restricted_roles.join(", ")}` : "已恢复继承知识库可见性");
                  setAclDoc(null);
                  await loadDocs(active);
                } catch (e) {
                  setErr((e as Error).message);
                }
              }}
              className="w-full rounded bg-primary py-1.5 text-[12px] text-primary-foreground"
            >
              保存
            </button>
          </div>
        </Modal>
      )}

      {/* 新增文档弹窗 */}
      {adding && (
        <Modal title="新增文档" onClose={() => setAdding(false)}>
          <div className="space-y-2">
            <Field label="标题">
              <input
                value={doc.title}
                onChange={(e) => setDoc({ ...doc, title: e.target.value })}
                placeholder="采购退货管理制度"
                className="w-full rounded border bg-background px-2 py-1.5 text-[12px]"
              />
            </Field>
            <Field label="内容（支持 Markdown 标题，切片会按标题分节）">
              <textarea
                value={doc.content}
                onChange={(e) => setDoc({ ...doc, content: e.target.value })}
                rows={12}
                placeholder={"# 采购退货管理制度\n\n## 1. 适用范围\n……\n\n## 2. 退货时限\n供应商应在收到退货通知后 7 日内完成退货确认。"}
                className="w-full rounded border bg-background px-2 py-1.5 font-mono text-[11.5px] leading-relaxed"
              />
            </Field>
            <button onClick={() => void addDoc()} className="w-full rounded bg-primary py-1.5 text-[12px] text-primary-foreground">
              入库并切片
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-0.5 block text-[11px] text-muted-foreground">{label}</span>
      {children}
    </label>
  );
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className="w-full max-w-lg rounded-lg border bg-card p-3 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-2 text-[12.5px] font-semibold">{title}</div>
        {children}
      </div>
    </div>
  );
}
