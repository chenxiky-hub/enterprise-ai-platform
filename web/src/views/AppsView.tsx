import { useEffect, useState } from "react";
import { useTransition } from "react";
import { Boxes, Plus, RefreshCw, Loader2, AlertCircle } from "lucide-react";
import { api } from "../api/client";
import type { AppItem, AppUsageRow, CatalogResp, DeptCost } from "../api/types";

/**
 * 应用维度（B 路线）：谁在调平台。
 *
 * 这一页要回答三个问题（也是中台化的三个前提）：
 *   ① 有哪些系统接进来了（注册表）
 *   ② 每个系统用了多少、花了多少（按应用用量）
 *   ③ 有没有系统停用了却还在试图调用（key 状态 + 应用状态）
 *
 * 刻意的取舍：这里不提供"删除应用"。应用一旦接过流量，它就有历史账单；
 * 删掉会让历史数据变成孤儿。只提供停用。
 */
export function AppsView({ token }: { token: string }) {
  const [apps, setApps] = useState<AppItem[]>([]);
  const [usage, setUsage] = useState<AppUsageRow[]>([]);
  const [total, setTotal] = useState(0);
  const [days, setDays] = useState(30);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ code: "", name: "", description: "", department: "" });
  const [msg, setMsg] = useState("");
  const [dept, setDept] = useState<DeptCost | null>(null);
  const [basis, setBasis] = useState<"app" | "user">("app");
  const [cat, setCat] = useState<CatalogResp | null>(null);
  const [, startTransition] = useTransition();

  async function load() {
    setLoading(true);
    setErr("");
    try {
      const [a, u, d, c] = await Promise.all([
        api.apps(token),
        api.usageByApp(token, days),
        api.usageByDept(token, days, "app"),
        api.catalog(token),
      ]);
      startTransition(() => {
        setApps(a.items);
        setUsage(u.items);
        setTotal(u.total_cost);
        setDept(d);
        setCat(c);
      });
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, days]);

  // 切换口径只重拉部门这一块：切个 tab 不该把整页都刷新一遍
  useEffect(() => {
    void (async () => {
      try {
        setDept(await api.usageByDept(token, days, basis));
      } catch {
        /* 无权限时保持上一次数据，不打断 */
      }
    })();
  }, [basis, days, token]);

  async function submit() {
    setMsg("");
    try {
      await api.createApp(token, form);
      setCreating(false);
      setForm({ code: "", name: "", description: "", department: "" });
      setMsg("应用已注册");
      await load();
    } catch (e) {
      setMsg((e as Error).message);
    }
  }

  async function toggle(app: AppItem) {
    const next = app.status === "active" ? "disabled" : "active";
    await api.patchApp(token, app.id, { status: next });
    await load();
  }

  if (loading && apps.length === 0) {
    return (
      <div className="flex items-center gap-2 p-6 text-[12px] text-muted-foreground">
        <Loader2 size={13} className="animate-spin" /> 读取应用注册表…
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 p-3">
      <div className="flex items-center gap-2">
        <Boxes size={15} className="text-brand" />
        <span className="text-[13px] font-semibold">应用注册表</span>
        <span className="text-[11px] text-muted-foreground">
          每个系统一张身份证：密钥绑定应用，配额与账单按应用归因
        </span>
        <div className="ml-auto flex items-center gap-1.5">
          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="rounded border bg-card px-1.5 py-1 text-[11px]"
          >
            <option value={7}>近 7 天</option>
            <option value={30}>近 30 天</option>
            <option value={90}>近 90 天</option>
          </select>
          <button onClick={() => void load()} className="rounded border px-2 py-1 text-[11px] hover:border-brand/40">
            <RefreshCw size={11} className={loading ? "animate-spin" : ""} />
          </button>
          <button
            onClick={() => setCreating(true)}
            className="flex items-center gap-1 rounded bg-brand px-2 py-1 text-[11px] text-white"
          >
            <Plus size={11} /> 注册应用
          </button>
        </div>
      </div>

      {err && (
        <div className="flex items-center gap-1.5 rounded border border-destructive/30 bg-destructive/5 px-2.5 py-2 text-[12px] text-destructive">
          <AlertCircle size={13} /> {err}
        </div>
      )}
      {msg && <div className="rounded border border-brand/30 bg-brand/5 px-2.5 py-2 text-[12px]">{msg}</div>}

      <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border bg-card">
        <table className="w-full text-[12px]">
          <thead className="sticky top-0 bg-card">
            <tr className="border-b text-left text-[11px] text-muted-foreground">
              <th className="px-2.5 py-2">应用</th>
              <th className="px-2 py-2">编码</th>
              <th className="px-2 py-2">部门</th>
              <th className="px-2 py-2 text-right">密钥</th>
              <th className="px-2 py-2 text-right">调用</th>
              <th className="px-2 py-2 text-right">Token</th>
              <th className="px-2 py-2 text-right">成本</th>
              <th className="px-2 py-2 text-center">状态</th>
              <th className="px-2 py-2 text-right">操作</th>
            </tr>
          </thead>
          <tbody>
            {apps.length === 0 && (
              <tr>
                <td colSpan={9} className="px-3 py-6 text-center text-[11px] text-muted-foreground">
                  还没有应用。业务系统要接入时，先在这里注册一个，再给它签一把 key。
                </td>
              </tr>
            )}
            {apps.map((a) => (
              <tr key={a.id} className="border-b last:border-0 hover:bg-accent/40">
                <td className="px-2.5 py-1.5">{a.name}</td>
                <td className="px-2 py-1.5 font-mono text-[11px] text-muted-foreground">{a.code}</td>
                <td className="px-2 py-1.5 text-muted-foreground">{a.department || "—"}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{a.keys}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{a.usage_30d.calls}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{a.usage_30d.tokens.toLocaleString()}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">¥{a.usage_30d.cost.toFixed(2)}</td>
                <td className="px-2 py-1.5 text-center">
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] ${
                      a.status === "active"
                        ? "bg-emerald-500/15 text-emerald-600"
                        : "bg-muted text-muted-foreground"
                    }`}
                  >
                    {a.status === "active" ? "启用" : "已停用"}
                  </span>
                </td>
                <td className="px-2 py-1.5 text-right">
                  <button onClick={() => void toggle(a)} className="rounded border px-1.5 py-0.5 text-[10px]">
                    {a.status === "active" ? "停用" : "启用"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* 按应用用量：这是中台化的第一个可交付证据 */}
      <div className="rounded-lg border bg-card p-2.5">
        <div className="mb-1.5 flex items-center gap-2 text-[12px] font-semibold">
          按应用归因（近 {days} 天）
          <span className="text-[11px] font-normal text-muted-foreground">
            合计 ¥{total.toFixed(2)} · 金额按写入时单价结算，不随调价变动
          </span>
        </div>
        <table className="w-full text-[11.5px]">
          <thead>
            <tr className="text-left text-[10.5px] text-muted-foreground">
              <th className="py-1">应用</th>
              <th className="py-1 text-right">调用</th>
              <th className="py-1 text-right">Token</th>
              <th className="py-1 text-right">成本</th>
              <th className="py-1 text-right">单次均价</th>
              <th className="py-1 text-right">最后活跃</th>
            </tr>
          </thead>
          <tbody>
            {usage.length === 0 && (
              <tr>
                <td colSpan={6} className="py-3 text-center text-muted-foreground">
                  这段时间没有调用记录
                </td>
              </tr>
            )}
            {usage.map((u) => (
              <tr key={u.app_id || "none"} className="border-t">
                <td className="py-1">
                  {u.name}
                  {u.code && <span className="ml-1 font-mono text-[10px] text-muted-foreground">{u.code}</span>}
                </td>
                <td className="py-1 text-right tabular-nums">{u.calls}</td>
                <td className="py-1 text-right tabular-nums">{u.tokens.toLocaleString()}</td>
                <td className="py-1 text-right tabular-nums">¥{u.cost.toFixed(2)}</td>
                <td className="py-1 text-right tabular-nums text-muted-foreground">¥{u.avg_cost.toFixed(4)}</td>
                <td className="py-1 text-right text-[10.5px] text-muted-foreground">
                  {u.last_at ? new Date(u.last_at.endsWith("Z") ? u.last_at : `${u.last_at}Z`).toLocaleString() : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* 按部门分摊：财务问"采购部这个月花了多少"时的答案 */}
      <div className="rounded-lg border bg-card p-2.5">
        <div className="mb-1.5 flex items-center gap-2 text-[12px] font-semibold">
          按部门分摊（近 {days} 天 · 合计 ¥{(dept?.total_cost ?? 0).toFixed(2)}）
          <div className="ml-auto flex items-center gap-1 text-[10.5px] font-normal">
            <button
              onClick={() => setBasis("app")}
              className={`rounded border px-1.5 py-0.5 ${basis === "app" ? "border-brand/50 text-brand" : "text-muted-foreground"}`}
              title="按应用归属部门：适合系统预算"
            >
              按应用
            </button>
            <button
              onClick={() => setBasis("user")}
              className={`rounded border px-1.5 py-0.5 ${basis === "user" ? "border-brand/50 text-brand" : "text-muted-foreground"}`}
              title="按使用人部门：适合人力预算"
            >
              按使用人
            </button>
          </div>
        </div>
        {dept?.backfilled_calls ? (
          <div className="mb-1.5 rounded border border-sky-500/30 bg-sky-500/5 px-2 py-1 text-[10.5px] text-sky-600">
            含 {dept.backfilled_calls} 笔补算：写于配价之前的历史调用，按最早已知价估算（非当时结算值）
          </div>
        ) : null}
        {dept?.unpriced_calls ? (
          <div className="mb-1.5 rounded border border-amber-500/30 bg-amber-500/5 px-2 py-1 text-[10.5px] text-amber-600">
            {dept.unpriced_calls} 次调用未配单价，成本按 0 计 —— 不是免费，是没算清楚
          </div>
        ) : null}
        <table className="w-full text-[11.5px]">
          <thead>
            <tr className="text-left text-[10.5px] text-muted-foreground">
              <th className="py-1">部门</th>
              <th className="py-1 text-right">调用</th>
              <th className="py-1 text-right">Token</th>
              <th className="py-1 text-right">成本</th>
              <th className="py-1 text-right">占比</th>
            </tr>
          </thead>
          <tbody>
            {(dept?.items ?? []).length === 0 && (
              <tr>
                <td colSpan={5} className="py-3 text-center text-muted-foreground">
                  这段时间没有调用记录
                </td>
              </tr>
            )}
            {(dept?.items ?? []).map((d) => (
              <tr key={d.department} className="border-t">
                <td className="py-1">{d.department}</td>
                <td className="py-1 text-right tabular-nums">{d.calls}</td>
                <td className="py-1 text-right tabular-nums">{d.tokens.toLocaleString()}</td>
                <td className="py-1 text-right tabular-nums">¥{d.cost.toFixed(2)}</td>
                <td className="py-1 text-right tabular-nums text-muted-foreground">
                  {(d.share * 100).toFixed(1)}%
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="mt-1 text-[10px] text-muted-foreground/70">
          两个口径回答不同问题：按应用=系统成本（跨部门共建的系统归到负责人部门）；按使用人=人力成本
        </div>
      </div>

      {/* 能力目录：接入方的入口 */}
      <div className="rounded-lg border bg-card p-2.5">
        <div className="mb-1 flex items-center gap-2 text-[12px] font-semibold">
          能力目录
          <span className="rounded bg-accent px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
            v{cat?.catalog_version ?? "—"}
          </span>
          <button
            onClick={() => void navigator.clipboard?.writeText(`${window.location.origin}/v1/catalog`)}
            className="ml-auto rounded border px-1.5 py-0.5 text-[10.5px] font-normal text-muted-foreground hover:text-foreground"
          >
            复制目录地址
          </button>
        </div>
        <div className="flex flex-wrap gap-2 text-[11px]">
          {[
            ["模型", cat?.sections.models.length ?? 0],
            ["工具", cat?.sections.tools.length ?? 0],
            ["知识库", cat?.sections.knowledge.length ?? 0],
            ["工作流", cat?.sections.workflows.length ?? 0],
            ["Agent", cat?.sections.agents.length ?? 0],
          ].map(([label, n]) => (
            <span key={String(label)} className="rounded border px-2 py-1">
              {label} <span className="tabular-nums text-brand">{n}</span>
            </span>
          ))}
          <span className="ml-auto self-center font-mono text-[10px] text-muted-foreground">
            etag {cat?.etag ?? "—"}
          </span>
        </div>
        <div className="mt-1 text-[10px] text-muted-foreground/70">
          GET /v1/catalog 带 ETag，接入方可轮询「契约变了没有」；新增能力升级 minor，删除或改签名升级 major
        </div>
      </div>

      {creating && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4" onClick={() => setCreating(false)}>
          <div className="w-[420px] rounded-lg border bg-card p-4" onClick={(e) => e.stopPropagation()}>
            <div className="mb-2 text-[13px] font-semibold">注册应用</div>
            <div className="space-y-2 text-[12px]">
              <label className="block">
                <div className="mb-0.5 text-[11px] text-muted-foreground">应用编码（唯一，注册后不可改）</div>
                <input
                  value={form.code}
                  onChange={(e) => setForm({ ...form, code: e.target.value })}
                  placeholder="purchase-system"
                  className="w-full rounded border bg-background px-2 py-1.5 font-mono"
                />
              </label>
              <label className="block">
                <div className="mb-0.5 text-[11px] text-muted-foreground">名称</div>
                <input
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder="采购系统"
                  className="w-full rounded border bg-background px-2 py-1.5"
                />
              </label>
              <label className="block">
                <div className="mb-0.5 text-[11px] text-muted-foreground">归属部门（成本分摊口径）</div>
                <input
                  value={form.department}
                  onChange={(e) => setForm({ ...form, department: e.target.value })}
                  placeholder="采购部"
                  className="w-full rounded border bg-background px-2 py-1.5"
                />
              </label>
              <label className="block">
                <div className="mb-0.5 text-[11px] text-muted-foreground">用途说明</div>
                <input
                  value={form.description}
                  onChange={(e) => setForm({ ...form, description: e.target.value })}
                  placeholder="采购订单与交付查询"
                  className="w-full rounded border bg-background px-2 py-1.5"
                />
              </label>
            </div>
            <div className="mt-3 flex justify-end gap-1.5 text-[12px]">
              <button onClick={() => setCreating(false)} className="rounded border px-2.5 py-1">
                取消
              </button>
              <button onClick={() => void submit()} className="rounded bg-brand px-2.5 py-1 text-white">
                注册
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
