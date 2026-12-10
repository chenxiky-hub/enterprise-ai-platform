import { useCallback, useEffect, useMemo, useState } from "react";
import { Check, ChevronRight, Gauge, Loader2, Plus, Search, Shield, ShieldCheck, UserCog, Users, X } from "lucide-react";
import { api } from "../api/client";
import { ProtectionPanel } from "./ProtectionPanel";
import { CreateUserModal } from "./UserModals";
import { cn } from "../lib/cn";
import { formatTime } from "../lib/time";

interface RoleRef {
  id: string;
  code: string;
  name: string;
  source?: string;
}

interface AdminUser {
  id: string;
  username: string;
  display_name: string;
  user_type: string;
  department: string;
  mobile: string;
  status: string;
  is_superuser: boolean;
  last_login_at: string | null;
  roles: RoleRef[];
}

interface AdminRole {
  id: string;
  code: string;
  name: string;
  description: string;
  users: number;
  permissions: string[];
}

interface PermGroup {
  group: string;
  items: { code: string; description: string }[];
}

/** 系统管理：用户 / 角色 / 权限。 */
export function SystemView({ token, meId }: { token: string; meId: string }) {
  const [tab, setTab] = useState<"users" | "roles" | "perms" | "protection">("users");
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [roles, setRoles] = useState<AdminRole[]>([]);
  const [groups, setGroups] = useState<PermGroup[]>([]);
  const [q, setQ] = useState("");
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [editingUser, setEditingUser] = useState<AdminUser | null>(null);
  const [editingRole, setEditingRole] = useState<AdminRole | null>(null);
  const [creating, setCreating] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const [u, r, p] = await Promise.all([
        api.adminUsers(token, q),
        api.adminRoles(token),
        api.adminPermissions(token),
      ]);
      setUsers(u.items as AdminUser[]);
      setRoles(r.items as AdminRole[]);
      setGroups(p.groups as PermGroup[]);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [token, q]);

  useEffect(() => {
    void load();
  }, [load]);

  const allPerms = useMemo(() => groups.flatMap((g) => g.items), [groups]);

  if (loading && users.length === 0) {
    return (
      <div className="flex flex-1 items-center justify-center text-[12px] text-muted-foreground">
        <Loader2 size={14} className="mr-2 animate-spin" /> 加载中…
      </div>
    );
  }

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">
      <div className="mb-3 flex items-center gap-2">
        <Shield size={14} className="text-brand" />
        <span className="text-[13px] font-medium">系统管理</span>
        <div className="flex overflow-hidden rounded-md border text-[11px]">
          {(
            [
              ["users", "用户", Users],
              ["roles", "角色", ShieldCheck],
              ["perms", "权限目录", UserCog],
              ["protection", "运行时保护", Gauge],
            ] as const
          ).map(([id, label, Icon]) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={cn(
                "flex items-center gap-1 px-2.5 py-1",
                tab === id ? "bg-accent font-medium" : "text-muted-foreground hover:bg-accent/50",
              )}
            >
              <Icon size={11} /> {label}
            </button>
          ))}
        </div>
        {tab === "protection" && <ProtectionPanel token={token} />}

      {tab === "users" && (
          <button
            onClick={() => setCreating(true)}
            className="ml-auto flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] hover:border-brand/40 hover:text-brand"
          >
            <Plus size={10} /> 新建用户
          </button>
        )}
        {tab === "users" && (
          <div className="flex items-center gap-1 rounded-md border px-2 py-0.5">
            <Search size={11} className="text-muted-foreground" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="账号 / 姓名 / 手机号"
              className="w-44 bg-transparent text-[11px] outline-none"
            />
          </div>
        )}
      </div>

      {err && <div className="mb-3 rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}
      {msg && <div className="mb-3 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-2 text-[11px]">{msg}</div>}

      {tab === "users" && (
        <div className="overflow-hidden rounded-xl border bg-card">
          <table className="w-full text-[11.5px]">
            <thead className="bg-muted/40 text-muted-foreground">
              <tr>
                <th className="px-3 py-2 text-left font-medium">用户</th>
                <th className="px-3 py-2 text-left font-medium">类型 / 部门</th>
                <th className="px-3 py-2 text-left font-medium">角色</th>
                <th className="px-3 py-2 text-left font-medium">状态</th>
                <th className="px-3 py-2 text-left font-medium">最后登录</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id} className="border-t align-top">
                  <td className="px-3 py-2">
                    <div className="font-medium">{u.display_name || u.username}</div>
                    <div className="text-[10.5px] text-muted-foreground">{u.username}</div>
                  </td>
                  <td className="px-3 py-2">
                    <div className="text-[10.5px] text-muted-foreground">
                      {u.user_type === "external" ? "外部" : "钉钉员工"}
                    </div>
                    <div>{u.department || "—"}</div>
                  </td>
                  <td className="px-3 py-2">
                    <div className="flex flex-wrap gap-1">
                      {u.is_superuser && (
                        <span className="rounded bg-destructive/10 px-1 text-[10px] text-destructive">超管</span>
                      )}
                      {u.roles.map((r) => (
                        <span
                          key={r.id}
                          className={cn(
                            "rounded px-1 text-[10px]",
                            r.source === "dingtalk"
                              ? "bg-brand/10 text-brand"
                              : "bg-muted text-muted-foreground",
                          )}
                          title={r.source === "dingtalk" ? "由部门映射自动授予" : "手工授予"}
                        >
                          {r.name}
                        </span>
                      ))}
                      {u.roles.length === 0 && !u.is_superuser && (
                        <span className="text-[10.5px] text-muted-foreground">无角色</span>
                      )}
                    </div>
                  </td>
                  <td className="px-3 py-2">
                    <span
                      className={cn(
                        "rounded px-1 text-[10px]",
                        u.status === "active" ? "bg-emerald-500/10 text-emerald-600" : "bg-muted text-muted-foreground",
                      )}
                    >
                      {u.status === "active" ? "启用" : "停用"}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-[10.5px] text-muted-foreground">
                    {formatTime(u.last_login_at) || "从未"}
                  </td>
                  <td className="px-3 py-2 text-right">
                    <button
                      onClick={() => setEditingUser(u)}
                      className="flex items-center gap-0.5 text-[11px] text-muted-foreground hover:text-brand"
                    >
                      权限 <ChevronRight size={11} />
                    </button>
                  </td>
                </tr>
              ))}
              {users.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-3 py-6 text-center text-muted-foreground">
                    没有匹配的用户
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {tab === "roles" && (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {roles.map((r) => (
            <div key={r.id} className="rounded-xl border bg-card p-3">
              <div className="flex items-center gap-2">
                <ShieldCheck size={13} className="text-brand" />
                <span className="text-[12.5px] font-medium">{r.name}</span>
                <span className="rounded bg-muted px-1 text-[10px] text-muted-foreground">{r.code}</span>
                <button
                  onClick={() => setEditingRole(r)}
                  className="ml-auto text-[11px] text-muted-foreground hover:text-brand"
                >
                  编辑
                </button>
              </div>
              <div className="mt-1 text-[10.5px] text-muted-foreground">{r.description || "—"}</div>
              <div className="mt-2 flex items-center gap-3 text-[10.5px] text-muted-foreground">
                <span>{r.users} 人持有</span>
                <span>{r.permissions.length} 项权限</span>
              </div>
              <div className="mt-2 flex flex-wrap gap-1">
                {r.permissions.slice(0, 8).map((p) => (
                  <span key={p} className="rounded bg-muted px-1 text-[9.5px] text-muted-foreground">
                    {p}
                  </span>
                ))}
                {r.permissions.length > 8 && (
                  <span className="text-[9.5px] text-muted-foreground">+{r.permissions.length - 8}</span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {tab === "perms" && (
        <div className="space-y-3">
          {groups.map((g) => (
            <div key={g.group} className="rounded-xl border bg-card">
              <div className="border-b px-3 py-2 text-[11.5px] font-medium">
                {g.group} <span className="text-[10px] text-muted-foreground">{g.items.length} 项</span>
              </div>
              <div className="grid gap-x-4 gap-y-1 p-3 md:grid-cols-2">
                {g.items.map((p) => (
                  <div key={p.code} className="flex items-baseline gap-2 text-[11px]">
                    <code className="shrink-0 rounded bg-muted px-1 text-[10px]">{p.code}</code>
                    <span className="text-muted-foreground">{p.description}</span>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {editingUser && (
        <UserRoleModal
          token={token}
          user={editingUser}
          roles={roles}
          meId={meId}
          groups={groups}
          onClose={() => setEditingUser(null)}
          onSaved={(m) => {
            setMsg(m);
            setEditingUser(null);
            void load();
          }}
        />
      )}

      {creating && (
        <CreateUserModal
          token={token}
          roles={roles.map((r) => ({ id: r.id, code: r.code, name: r.name }))}
          onClose={() => setCreating(false)}
          onCreated={(m) => {
            setMsg(m);
            void load();
          }}
        />
      )}

      {editingRole && (
        <RolePermModal
          token={token}
          role={editingRole}
          groups={groups}
          total={allPerms.length}
          onClose={() => setEditingRole(null)}
          onSaved={(m) => {
            setMsg(m);
            setEditingRole(null);
            void load();
          }}
        />
      )}
    </div>
  );
}

/* ---------------------------------------------------------------- 用户角色弹窗 */
function UserRoleModal({
  token,
  user,
  roles,
  meId,
  groups,
  onClose,
  onSaved,
}: {
  token: string;
  user: AdminUser;
  roles: AdminRole[];
  meId: string;
  groups: PermGroup[];
  onClose: () => void;
  onSaved: (msg: string) => void;
}) {
  const manual = user.roles.filter((r) => r.source !== "dingtalk").map((r) => r.id);
  const auto = user.roles.filter((r) => r.source === "dingtalk");
  const [picked, setPicked] = useState<string[]>(manual);
  const [status, setStatus] = useState(user.status);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const preview = useMemo(() => {
    const codes = new Set<string>();
    for (const r of roles) {
      if (picked.includes(r.id) || auto.some((a) => a.id === r.id)) r.permissions.forEach((p) => codes.add(p));
    }
    if (user.is_superuser) return ["*"];
    return Array.from(codes).sort();
  }, [picked, roles, auto, user.is_superuser]);

  const permDesc = useMemo(() => {
    const m = new Map<string, string>();
    groups.forEach((g) => g.items.forEach((i) => m.set(i.code, i.description)));
    return m;
  }, [groups]);

  async function save() {
    setBusy(true);
    setErr("");
    try {
      await api.setUserRoles(token, user.id, picked);
      if (status !== user.status) await api.patchUser(token, user.id, { status });
      onSaved(`${user.display_name || user.username} 的权限已更新`);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className="flex max-h-[86vh] w-full max-w-lg flex-col overflow-hidden rounded-xl border bg-card shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-2 border-b px-4 py-2.5">
          <span className="text-[13px] font-semibold">{user.display_name || user.username}</span>
          <span className="text-[10.5px] text-muted-foreground">{user.username}</span>
          <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
            <X size={15} />
          </button>
        </header>

        <div className="scroll-thin flex-1 space-y-3 overflow-y-auto p-4">
          {err && <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}

          <div>
            <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">手工授予的角色</div>
            <div className="space-y-1">
              {roles.map((r) => (
                <label key={r.id} className="flex items-center gap-2 rounded px-1 py-0.5 text-[12px]">
                  <input
                    type="checkbox"
                    checked={picked.includes(r.id)}
                    onChange={(e) =>
                      setPicked((prev) => (e.target.checked ? [...prev, r.id] : prev.filter((x) => x !== r.id)))
                    }
                  />
                  <span>{r.name}</span>
                  <span className="text-[10px] text-muted-foreground">{r.code}</span>
                  <span className="ml-auto text-[10px] text-muted-foreground">{r.permissions.length} 权限</span>
                </label>
              ))}
            </div>
          </div>

          {auto.length > 0 && (
            <div className="rounded-md border border-brand/30 bg-brand/5 p-2">
              <div className="text-[10.5px] font-medium text-brand">由钉钉部门自动授予（不在这里改）</div>
              <div className="mt-1 flex flex-wrap gap-1">
                {auto.map((r) => (
                  <span key={r.id} className="rounded bg-brand/10 px-1 text-[10px] text-brand">
                    {r.name}
                  </span>
                ))}
              </div>
              <div className="mt-1 text-[10px] text-muted-foreground">
                调整「组织 → 部门 → 角色」映射，下次同步生效
              </div>
            </div>
          )}

          <div>
            <div className="mb-1 text-[11px] font-medium text-muted-foreground">
              生效权限（{preview.length} 项{preview[0] === "*" ? "，含通配" : ""}）
            </div>
            <div className="flex max-h-32 flex-wrap gap-1 overflow-y-auto rounded border p-1.5">
              {preview.map((p) => (
                <span key={p} className="rounded bg-muted px-1 text-[9.5px]" title={permDesc.get(p) ?? ""}>
                  {p}
                </span>
              ))}
              {preview.length === 0 && <span className="text-[10.5px] text-muted-foreground">无</span>}
            </div>
          </div>

          <label className="flex items-center gap-2 text-[12px]">
            <input
              type="checkbox"
              checked={status === "active"}
              disabled={user.id === meId}
              onChange={(e) => setStatus(e.target.checked ? "active" : "disabled")}
            />
            账号启用
            {user.id === meId && <span className="text-[10px] text-muted-foreground">（不能停用自己）</span>}
          </label>
        </div>

        <footer className="flex items-center gap-2 border-t px-4 py-2.5">
          <button
            onClick={() => void save()}
            disabled={busy}
            className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} 保存
          </button>
          <span className="text-[10px] text-muted-foreground">立即生效</span>
        </footer>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- 角色权限弹窗 */
function RolePermModal({
  token,
  role,
  groups,
  onClose,
  onSaved,
}: {
  token: string;
  role: AdminRole;
  groups: PermGroup[];
  total: number;
  onClose: () => void;
  onSaved: (msg: string) => void;
}) {
  const [picked, setPicked] = useState<string[]>(role.permissions);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  async function save() {
    setBusy(true);
    setErr("");
    try {
      await api.patchRole(token, role.id, { permissions: picked });
      onSaved(`角色「${role.name}」权限已更新（${picked.length} 项）`);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className="flex max-h-[86vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-2 border-b px-4 py-2.5">
          <ShieldCheck size={13} className="text-brand" />
          <span className="text-[13px] font-semibold">{role.name}</span>
          <span className="rounded bg-muted px-1 text-[10px] text-muted-foreground">{role.code}</span>
          <span className="ml-auto text-[10.5px] text-muted-foreground">{role.users} 人持有</span>
          <button onClick={onClose} className="text-muted-foreground hover:text-foreground">
            <X size={15} />
          </button>
        </header>

        <div className="scroll-thin flex-1 space-y-3 overflow-y-auto p-4">
          {err && <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}
          {groups.map((g) => {
            const codes = g.items.map((i) => i.code);
            const allOn = codes.every((c) => picked.includes(c));
            return (
              <div key={g.group} className="rounded-lg border">
                <label className="flex cursor-pointer items-center gap-2 border-b bg-muted/30 px-2.5 py-1.5">
                  <input
                    type="checkbox"
                    checked={allOn}
                    onChange={(e) =>
                      setPicked((prev) =>
                        e.target.checked ? Array.from(new Set([...prev, ...codes])) : prev.filter((c) => !codes.includes(c)),
                      )
                    }
                  />
                  <span className="text-[11.5px] font-medium">{g.group}</span>
                  <span className="text-[10px] text-muted-foreground">{codes.length} 项</span>
                </label>
                <div className="grid gap-1 p-2 md:grid-cols-2">
                  {g.items.map((i) => (
                    <label key={i.code} className="flex items-start gap-1.5 text-[11px]">
                      <input
                        type="checkbox"
                        className="mt-0.5"
                        checked={picked.includes(i.code)}
                        onChange={(e) =>
                          setPicked((prev) => (e.target.checked ? [...prev, i.code] : prev.filter((c) => c !== i.code)))
                        }
                      />
                      <span>
                        <code className="rounded bg-muted px-1 text-[10px]">{i.code}</code>
                        <span className="ml-1 text-muted-foreground">{i.description}</span>
                      </span>
                    </label>
                  ))}
                </div>
              </div>
            );
          })}
        </div>

        <footer className="flex items-center gap-2 border-t px-4 py-2.5">
          <button
            onClick={() => void save()}
            disabled={busy}
            className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} 保存（{picked.length} 项）
          </button>
          <span className="text-[10px] text-muted-foreground">保存后持有该角色的人立刻生效</span>
        </footer>
      </div>
    </div>
  );
}
