import { useCallback, useEffect, useState } from "react";
import { Building2, Loader2, Plus, RefreshCw, Search, ShieldCheck, Trash2, Users, X } from "lucide-react";
import { api } from "../api/client";
import type { DeptRoleMap } from "../api/types";
import { cn } from "../lib/cn";
import { hasPerm } from "../lib/perms";
import { FeishuDirectory } from "./FeishuDirectory";

interface Dept {
  dept_id: string;
  parent_id: string;
  name: string;
  path: string;
  members: number;
}

interface OrgUser {
  id: string;
  username: string;
  display_name: string;
  department: string;
  mobile: string;
  status: string;
  dept_ids: string[];
}

interface Status {
  configured: boolean;
  enabled: boolean;
  base_url: string;
  app_key_tail: string;
  default_role: string;
  users: number;
  departments: number;
  last_sync: {
    status: string;
    triggered_by: string;
    depts: number;
    created: number;
    updated: number;
    disabled: number;
    error: string;
    started_at: string | null;
  } | null;
}

export function OrgView({ token, permissions }: { token: string; permissions: string[] }) {
  const [provider, setProvider] = useState<"dingtalk" | "feishu">("dingtalk");
  // 查看需要 admin:org:read（有 menu:org 即授），同步/维护映射才需要 write。
  // 无写权限时不渲染按钮，而不是渲染后 403——后者看起来像功能坏了。
  const canWrite = hasPerm(permissions, "admin:org:write");
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-1 border-b px-4 py-2">
        {(["dingtalk", "feishu"] as const).map((id) => (
          <button
            type="button"
            key={id}
            aria-pressed={provider === id}
            className={cn("rounded-md px-3 py-1 text-xs", provider === id ? "bg-secondary font-medium" : "text-muted-foreground")}
            onClick={() => setProvider(id)}
          >
            {id === "dingtalk" ? "钉钉" : "飞书"}
          </button>
        ))}
      </div>
      {provider === "dingtalk" ? (
        <DingTalkOrgView token={token} canWrite={canWrite} />
      ) : (
        <FeishuDirectory token={token} canWrite={canWrite} />
      )}
    </div>
  );
}

function DingTalkOrgView({ token, canWrite }: { token: string; canWrite: boolean }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [depts, setDepts] = useState<Dept[]>([]);
  const [users, setUsers] = useState<OrgUser[]>([]);
  const [q, setQ] = useState("");
  // 当前选中范围：空 id = 全部人员
  const [sel, setSel] = useState<{ id: string; name: string }>({ id: "", name: "全部人员" });
  const [withChildren, setWithChildren] = useState(true);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [syncHint, setSyncHint] = useState<{ reason: string; action: string; egress_ip: string; not_related_to?: string } | null>(null);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [maps, setMaps] = useState<DeptRoleMap[]>([]);
  const [roles, setRoles] = useState<{ id: string; code: string; label: string }[]>([]);
  const [mapping, setMapping] = useState<{ dept_id: string; role_id: string; include_children: boolean } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const s = await api.dingtalkStatus(token);
      setStatus(s as unknown as Status);
      if (s.configured) {
        const [d, u, m] = await Promise.all([
          api.dingtalkDepartments(token),
          api.dingtalkUsers(token, q, sel.id, withChildren),
          api.deptRoles(token),
        ]);
        setDepts(d.items);
        setUsers(u.items);
        setMaps(m.items);
        setRoles(m.roles);
      }
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, q, sel.id, withChildren]);

  useEffect(() => {
    void load();
  }, [load]);

  async function doSync() {
    setSyncing(true);
    setErr("");
    setMsg("");
    try {
      const r = await api.dingtalkSync(token);
      setSyncHint((r as { hint?: typeof syncHint }).hint ?? null);
      setMsg(
        r.status === "failed"
          ? `同步失败：${(r.errors && r.errors[0]) || "未知原因"}`
          : `同步完成：${r.depts_synced} 个部门，新建 ${r.users_created} 人，更新 ${r.users_updated} 人，停用 ${r.users_disabled} 人`,
      );
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setSyncing(false);
    }
  }

  async function saveMapping() {
    if (!mapping?.dept_id || !mapping.role_id) return;
    try {
      await api.createDeptRole(token, mapping);
      setMapping(null);
      setMsg("映射已保存，点「立即同步」立刻生效");
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  async function removeMapping(m: DeptRoleMap) {
    if (!confirm(`删除「${m.dept_name} → ${m.role_label}」的映射？`)) return;
    try {
      await api.deleteDeptRole(token, m.id);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
      <div className="mb-3 flex items-center gap-2">
        <Building2 size={14} className="text-brand" />
        <span className="text-[13px] font-medium">组织架构</span>
        <span className="text-[11px] text-muted-foreground">从钉钉通讯录同步部门与人员</span>
        {canWrite ? (
          <button
            onClick={() => void doSync()}
            disabled={syncing || !status?.configured}
            className="ml-auto flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] hover:border-brand/40 hover:text-brand disabled:opacity-40"
          >
            {syncing ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />}
            立即同步
          </button>
        ) : (
          <span className="ml-auto text-[10.5px] text-muted-foreground" title="同步通讯录需要「组织架构：同步」权限">
            只读视图
          </span>
        )}
      {syncHint && (
        <div className="mx-3 mt-2 rounded border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[11px] leading-relaxed text-amber-700">
          <div className="font-medium">{syncHint.reason}</div>
          <div className="mt-1">{syncHint.action}</div>
          {syncHint.not_related_to && (
            <div className="mt-1 text-[10.5px] opacity-80">不是这个原因：{syncHint.not_related_to}</div>
          )}
          <button onClick={() => setSyncHint(null)} className="mt-1 underline">知道了</button>
        </div>
      )}
      </div>

      {err && <div className="mb-3 rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}
      {msg && <div className="mb-3 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-2 text-[11px]">{msg}</div>}

      {loading ? (
        <div className="flex items-center gap-2 text-[12px] text-muted-foreground">
          <Loader2 size={13} className="animate-spin" /> 加载中…
        </div>
      ) : !status?.configured ? (
        <div className="rounded-xl border bg-card p-4 text-[12px]">
          <div className="mb-2 font-medium">钉钉未配置</div>
          <div className="space-y-1 text-[11px] text-muted-foreground">
            <div>在 `.env` 里补上（secret 只走环境变量，别提交到 git）：</div>
            <pre className="mt-1 overflow-x-auto rounded bg-muted p-2 text-[10.5px] leading-relaxed">{`EAP_DINGTALK__ENABLED=true
EAP_DINGTALK__APP_KEY=<钉钉应用 AppKey>
EAP_DINGTALK__APP_SECRET=<钉钉应用 AppSecret>
EAP_DINGTALK__AGENT_ID=<微应用 AgentId>
EAP_DINGTALK__DEFAULT_ROLE=viewer`}</pre>
            <div className="pt-1 space-y-1">
              <div>
                第 1 步 · 打开
                <a href="https://open-dev.dingtalk.com/#/corpeapp" target="_blank" rel="noreferrer"
                   className="mx-1 text-brand underline">钉钉开发者后台</a>
                →「企业内部开发」→ 你的应用
              </div>
              <div>
                第 2 步 · 「权限管理 → 通讯录管理」勾选：
                <b>通讯录部门信息读权限</b>、<b>通讯录成员信息读权限</b>、
                <b>企业员工手机号信息</b>、<b>邮箱等个人信息</b>
              </div>
              <div>
                第 3 步 · 「登录与分享」添加回调：
                <code className="rounded bg-muted px-1">/v1/auth/dingtalk/callback</code>
              </div>
              <div>
                完整清单与错误码对照：
                <a href="/docs/DINGTALK.md" target="_blank" rel="noreferrer" className="text-brand underline">
                  docs/DINGTALK.md
                </a>
              </div>
            </div>
            <div>
              想先本地验证？跑假钉钉服务：<code className="rounded bg-muted px-1">python -m uvicorn scripts.mock_dingtalk:app --port 9200</code>
              ，再把 <code className="rounded bg-muted px-1">EAP_DINGTALK__BASE_URL</code> 指到它。
            </div>
          </div>
        </div>
      ) : (
        <>
          <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="部门" value={status.departments} />
            <Stat label="钉钉员工" value={status.users} />
            <Stat label="默认角色" value={status.default_role} mono />
            <Stat label="AppKey 尾号" value={status.app_key_tail || "—"} mono />
          </div>

          {status.last_sync && (
            <div className="mb-3 rounded-lg border bg-card px-3 py-2 text-[11px]">
              <span className="text-muted-foreground">上次同步</span>{" "}
              <span
                className={cn(
                  "font-medium",
                  status.last_sync.status === "ok" ? "text-emerald-600" : "text-destructive",
                )}
              >
                {status.last_sync.status}
              </span>{" "}
              <span className="text-muted-foreground">
                由 {status.last_sync.triggered_by} 触发 · {status.last_sync.depts} 部门 · 新建{" "}
                {status.last_sync.created} · 更新 {status.last_sync.updated} · 停用 {status.last_sync.disabled}
              </span>
              {status.last_sync.error && (
                <span className="ml-2 text-destructive">{status.last_sync.error}</span>
              )}
            </div>
          )}

          <div className="grid gap-3 lg:grid-cols-[280px_1fr]">
            <div className="rounded-xl border bg-card">
              <div className="border-b px-3 py-2 text-[11.5px] font-medium">部门树</div>
              <div className="max-h-[60vh] overflow-y-auto p-2">
                <button
                  onClick={() => setSel({ id: "", name: "全部人员" })}
                  className={cn(
                    "mb-1 flex w-full items-center gap-1.5 rounded px-1.5 py-1 text-left text-[11.5px] hover:bg-accent",
                    sel.id === "" && "bg-accent font-medium",
                  )}
                >
                  <Users size={11} className="shrink-0 text-muted-foreground" />
                  <span className="truncate">全部人员</span>
                  <span className="ml-auto shrink-0 text-[10px] text-muted-foreground">{status.users}</span>
                </button>
                {depts.length === 0 ? (
                  <div className="p-2 text-[11px] text-muted-foreground">
                    {canWrite ? "还没有部门，先点「立即同步」" : "还没有同步过部门数据"}
                  </div>
                ) : (
                  [...depts]
                    .sort((a, b) => (a.path || a.name).localeCompare(b.path || b.name))
                    .map((d) => {
                      const depth = (d.path || d.name).split("/").length - 1;
                      const active = sel.id === d.dept_id;
                      return (
                        <button
                          key={d.dept_id}
                          onClick={() => setSel({ id: d.dept_id, name: d.name })}
                          className={cn(
                            "flex w-full items-center gap-1.5 rounded px-1.5 py-1 text-left text-[11.5px] hover:bg-accent",
                            active && "bg-accent font-medium",
                          )}
                          style={{ paddingLeft: 6 + depth * 12 }}
                        >
                          <Building2 size={11} className="shrink-0 text-muted-foreground" />
                          <span className="truncate">{d.name}</span>
                          <span className="ml-auto shrink-0 text-[10px] text-muted-foreground">{d.members}</span>
                        </button>
                      );
                    })
                )}
              </div>
            </div>

            <div className="rounded-xl border bg-card">
              <div className="flex items-center gap-2 border-b px-3 py-2">
                <Users size={12} className="text-muted-foreground" />
                <span className="text-[11.5px] font-medium">{sel.name}</span>
                <span className="rounded bg-muted px-1 text-[10px] text-muted-foreground">{users.length} 人</span>
                {sel.id && (
                  <label className="flex items-center gap-1 text-[10.5px] text-muted-foreground">
                    <input
                      type="checkbox"
                      checked={withChildren}
                      onChange={(e) => setWithChildren(e.target.checked)}
                    />
                    含子部门
                  </label>
                )}
                <div className="ml-auto flex items-center gap-1 rounded-md border px-2 py-0.5">
                  <Search size={11} className="text-muted-foreground" />
                  <input
                    value={q}
                    onChange={(e) => setQ(e.target.value)}
                    placeholder="姓名 / 工号 / 手机号"
                    className="w-40 bg-transparent text-[11px] outline-none"
                  />
                </div>
              </div>
              <div className="max-h-[60vh] overflow-y-auto">
                <table className="w-full text-[11px]">
                  <thead className="sticky top-0 bg-muted/40 text-muted-foreground">
                    <tr>
                      <th className="px-3 py-1.5 text-left font-medium">姓名</th>
                      <th className="px-3 py-1.5 text-left font-medium">登录名</th>
                      <th className="px-3 py-1.5 text-left font-medium">部门</th>
                      <th className="px-3 py-1.5 text-left font-medium">手机号</th>
                      <th className="px-3 py-1.5 text-left font-medium">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {users.map((u) => (
                      <tr key={u.id} className="border-t">
                        <td className="px-3 py-1.5">{u.display_name}</td>
                        <td className="px-3 py-1.5 text-muted-foreground">{u.username}</td>
                        <td className="px-3 py-1.5">
                          {u.department || "—"}
                          {u.dept_ids.length > 1 && (
                            <span className="ml-1 rounded bg-muted px-1 text-[9.5px] text-muted-foreground">
                              +{u.dept_ids.length - 1}
                            </span>
                          )}
                          {u.dept_ids.length === 0 && (
                            <span
                              className="ml-1 rounded bg-amber-500/10 px-1 text-[9.5px] text-amber-600"
                              title="该账号不是从钉钉同步来的（或在钉钉里没有部门），因此按部门筛选时不会出现"
                            >
                              未关联部门
                            </span>
                          )}
                        </td>
                        <td className="px-3 py-1.5 text-muted-foreground">{u.mobile || "—"}</td>
                        <td className="px-3 py-1.5">
                          <span
                            className={cn(
                              "rounded px-1 text-[10px]",
                              u.status === "active"
                                ? "bg-emerald-500/10 text-emerald-600"
                                : "bg-muted text-muted-foreground",
                            )}
                          >
                            {u.status === "active" ? "在职" : "已停用"}
                          </span>
                        </td>
                      </tr>
                    ))}
                    {users.length === 0 && (
                      <tr>
                        <td colSpan={5} className="px-3 py-4 text-center text-muted-foreground">
                          没有人员
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </>
      )}

      {status?.configured && (
        <section className="mt-3 rounded-xl border bg-card">
          <header className="flex items-center gap-2 border-b px-3 py-2">
            <ShieldCheck size={12} className="text-brand" />
            <span className="text-[11.5px] font-medium">部门 → 角色</span>
            <span className="text-[10.5px] text-muted-foreground">
              同步时按部门自动授角色；手工授予的角色不受影响
            </span>
            {canWrite && (
              <button
                onClick={() => setMapping({ dept_id: "", role_id: "", include_children: true })}
                className="ml-auto flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] hover:border-brand/40 hover:text-brand"
              >
                <Plus size={10} /> 新增映射
              </button>
            )}          </header>
          <div className="p-2">
            {maps.length === 0 ? (
              <div className="px-2 py-2 text-[11px] text-muted-foreground">
                还没有映射 —— 同步进来的人只有默认角色（{status.default_role}）
              </div>
            ) : (
              <table className="w-full text-[11px]">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="px-2 py-1 text-left font-medium">部门</th>
                    <th className="px-2 py-1 text-left font-medium">授予角色</th>
                    <th className="px-2 py-1 text-left font-medium">含子部门</th>
                    <th className="px-2 py-1" />
                  </tr>
                </thead>
                <tbody>
                  {maps.map((m) => (
                    <tr key={m.id} className="border-t">
                      <td className="px-2 py-1.5">
                        {m.dept_name}
                        {m.dept_path && <span className="ml-1 text-[10px] text-muted-foreground">{m.dept_path}</span>}
                      </td>
                      <td className="px-2 py-1.5">
                        <span className="rounded bg-muted px-1 text-[10px]">{m.role_code}</span> {m.role_label}
                      </td>
                      <td className="px-2 py-1.5 text-muted-foreground">{m.include_children ? "是" : "否"}</td>
                      <td className="px-2 py-1.5 text-right">
                        {canWrite && (
                          <button onClick={() => void removeMapping(m)} className="text-muted-foreground hover:text-destructive">
                            <Trash2 size={11} />
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
      )}

      {mapping && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={() => setMapping(null)}>
          <div className="w-full max-w-sm rounded-xl border bg-card shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <header className="flex items-center justify-between border-b px-4 py-2.5">
              <span className="text-[13px] font-semibold">新增部门映射</span>
              <button onClick={() => setMapping(null)} className="text-muted-foreground hover:text-foreground">
                <X size={15} />
              </button>
            </header>
            <div className="space-y-3 p-4">
              <label className="block">
                <span className="mb-1 block text-[11px] text-muted-foreground">部门</span>
                <select
                  value={mapping.dept_id}
                  onChange={(e) => setMapping({ ...mapping, dept_id: e.target.value })}
                  className="w-full rounded-md border bg-background px-2 py-1.5 text-[12px]"
                >
                  <option value="">选择部门…</option>
                  {depts.map((d) => (
                    <option key={d.dept_id} value={d.dept_id}>
                      {d.path || d.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="mb-1 block text-[11px] text-muted-foreground">授予角色</span>
                <select
                  value={mapping.role_id}
                  onChange={(e) => setMapping({ ...mapping, role_id: e.target.value })}
                  className="w-full rounded-md border bg-background px-2 py-1.5 text-[12px]"
                >
                  <option value="">选择角色…</option>
                  {roles.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.label}（{r.code}）
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2 text-[12px]">
                <input
                  type="checkbox"
                  checked={mapping.include_children}
                  onChange={(e) => setMapping({ ...mapping, include_children: e.target.checked })}
                />
                对子部门同样生效
              </label>
            </div>
            <footer className="flex items-center gap-2 border-t px-4 py-2.5">
              <button
                onClick={() => void saveMapping()}
                disabled={!mapping.dept_id || !mapping.role_id}
                className="rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
              >
                保存
              </button>
              <span className="text-[10px] text-muted-foreground">保存后点「立即同步」立刻应用</span>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, mono }: { label: string; value: number | string; mono?: boolean }) {
  return (
    <div className="rounded-lg border bg-card px-3 py-2">
      <div className="text-[10.5px] text-muted-foreground">{label}</div>
      <div className={cn("text-[15px] font-semibold tabular-nums", mono && "font-mono text-[13px]")}>{value}</div>
    </div>
  );
}
