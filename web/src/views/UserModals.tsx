import { useState } from "react";
import { Check, KeyRound, Loader2, Plus, X } from "lucide-react";
import { api } from "../api/client";

const field = "w-full rounded-md border bg-background px-2 py-1.5 text-[12px] outline-none focus:ring-2 focus:ring-brand/20";
const label = "mb-1 block text-[11px] text-muted-foreground";

/** 新建用户：表单按 user_type 切换字段（三类主体的必填项本来就不同）。 */
export function CreateUserModal({
  token,
  roles,
  onClose,
  onCreated,
}: {
  token: string;
  roles: { id: string; code: string; name: string }[];
  onClose: () => void;
  onCreated: (msg: string) => void;
}) {
  const [type, setType] = useState<"dingtalk_employee" | "external" | "local">("local");
  const [form, setForm] = useState({
    username: "",
    display_name: "",
    password: "",
    mobile: "",
    email: "",
    department: "",
    dingtalk_user_id: "",
    company_name: "",
    data_scope: "",
  });
  const [roleIds, setRoleIds] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [result, setResult] = useState<{ username: string; password: string } | null>(null);

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  async function submit() {
    setBusy(true);
    setErr("");
    try {
      const r = await api.createUser(token, {
        user_type: type,
        ...form,
        role_ids: roleIds,
      });
      setResult({ username: form.username, password: r.initial_password ?? "" });
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const canSubmit =
    form.username.trim().length >= 2 &&
    form.display_name.trim().length >= 1 &&
    (type !== "external" || form.company_name.trim().length > 0) &&
    (type !== "dingtalk_employee" || form.dingtalk_user_id.trim().length > 0);

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className="flex max-h-[88vh] w-full max-w-md flex-col overflow-hidden rounded-xl border bg-card shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-2 border-b px-4 py-2.5">
          <Plus size={13} className="text-brand" />
          <span className="text-[13px] font-semibold">新建用户</span>
          <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
            <X size={15} />
          </button>
        </header>

        {result ? (
          <div className="space-y-3 p-4">
            <div className="rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
              <div className="text-[12px] font-medium">账号已创建</div>
              <div className="mt-2 space-y-1 text-[12px]">
                <div>
                  账号：<code className="rounded bg-muted px-1">{result.username}</code>
                </div>
                <div>
                  初始口令：<code className="rounded bg-muted px-1">{result.password}</code>
                </div>
              </div>
              <div className="mt-2 text-[10.5px] text-muted-foreground">
                口令只显示这一次。对方首次登录会被强制要求改密。
              </div>
            </div>
            <div className="text-[11px] text-muted-foreground">
              新建账号默认没有配菜单权限——去「用户 → 权限」给他勾角色，否则登录后只有对话入口。
            </div>
            <button
              onClick={() => {
                onCreated(`${result.username} 已创建`);
                onClose();
              }}
              className="rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground"
            >
              完成
            </button>
          </div>
        ) : (
          <>
            <div className="flex gap-1 border-b px-4 py-2">
              {(
                [
                  ["local", "本地账号", "无钉钉的服务/测试账号"],
                  ["external", "外部用户", "供应商、合作方"],
                  ["dingtalk_employee", "钉钉员工", "一般走同步"],
                ] as const
              ).map(([id, name, tip]) => (
                <button
                  key={id}
                  onClick={() => setType(id)}
                  title={tip}
                  className={
                    type === id
                      ? "rounded-md bg-accent px-2 py-1 text-[11.5px] font-medium"
                      : "rounded-md px-2 py-1 text-[11.5px] text-muted-foreground hover:bg-accent/50"
                  }
                >
                  {name}
                </button>
              ))}
            </div>

            <div className="scroll-thin flex-1 space-y-2.5 overflow-y-auto p-4">
              {err && (
                <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>
              )}

              {type === "dingtalk_employee" && (
                <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2 text-[10.5px] text-amber-700">
                  钉钉员工建议由「组织 → 立即同步」带进来。手工建需要填钉钉 userid，
                  否则下次同步不会认这个账号。
                </div>
              )}

              <label className="block">
                <span className={label}>账号（登录名）*</span>
                <input className={field} value={form.username} onChange={set("username")} placeholder="zhangsan" />
              </label>
              <label className="block">
                <span className={label}>姓名 *</span>
                <input className={field} value={form.display_name} onChange={set("display_name")} placeholder="张三" />
              </label>

              {type === "dingtalk_employee" && (
                <label className="block">
                  <span className={label}>钉钉 userid *</span>
                  <input
                    className={field}
                    value={form.dingtalk_user_id}
                    onChange={set("dingtalk_user_id")}
                    placeholder="从通讯录同步日志或钉钉后台复制"
                  />
                </label>
              )}

              {type === "external" && (
                <>
                  <label className="block">
                    <span className={label}>所属公司 *</span>
                    <input
                      className={field}
                      value={form.company_name}
                      onChange={set("company_name")}
                      placeholder="某某供应商"
                    />
                  </label>
                </>
              )}

              <div className="grid grid-cols-2 gap-2">
                <label className="block">
                  <span className={label}>手机号</span>
                  <input className={field} value={form.mobile} onChange={set("mobile")} />
                </label>
                <label className="block">
                  <span className={label}>部门</span>
                  <input className={field} value={form.department} onChange={set("department")} />
                </label>
              </div>
              <label className="block">
                <span className={label}>邮箱</span>
                <input className={field} value={form.email} onChange={set("email")} />
              </label>
              <label className="block">
                <span className={label}>数据范围（如 warehouse=NB）</span>
                <input className={field} value={form.data_scope} onChange={set("data_scope")} />
              </label>

              <label className="block">
                <span className={label}>初始口令（留空自动生成 16 位）</span>
                <input
                  className={field}
                  type="text"
                  value={form.password}
                  onChange={set("password")}
                  placeholder="留空更安全"
                />
              </label>

              <div>
                <span className={label}>角色（可后配）</span>
                <div className="space-y-1">
                  {roles.map((r) => (
                    <label key={r.id} className="flex items-center gap-2 text-[11.5px]">
                      <input
                        type="checkbox"
                        checked={roleIds.includes(r.id)}
                        onChange={(e) =>
                          setRoleIds((p) => (e.target.checked ? [...p, r.id] : p.filter((x) => x !== r.id)))
                        }
                      />
                      {r.name}
                      <span className="text-[10px] text-muted-foreground">{r.code}</span>
                    </label>
                  ))}
                </div>
              </div>
            </div>

            <footer className="flex items-center gap-2 border-t px-4 py-2.5">
              <button
                onClick={() => void submit()}
                disabled={busy || !canSubmit}
                className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
              >
                {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} 创建
              </button>
              <span className="text-[10px] text-muted-foreground">创建后强制首次登录改密</span>
            </footer>
          </>
        )}
      </div>
    </div>
  );
}

/** 首次登录 / 强制改密弹窗（不可关闭）。 */
export function ChangePasswordModal({
  token,
  forced,
  onDone,
  onCancel,
}: {
  token: string;
  forced: boolean;
  onDone: (msg: string) => void;
  onCancel?: () => void;
}) {
  const [oldPwd, setOldPwd] = useState("");
  const [newPwd, setNewPwd] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  async function submit() {
    if (newPwd !== again) {
      setErr("两次输入的新口令不一致");
      return;
    }
    if (newPwd.length < 8) {
      setErr("新口令至少 8 位");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      await api.changePassword(token, oldPwd, newPwd);
      onDone("口令已修改，请用新口令重新登录");
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/50 p-4">
      <div className="w-full max-w-sm rounded-xl border bg-card shadow-2xl">
        <header className="flex items-center gap-2 border-b px-4 py-2.5">
          <KeyRound size={13} className="text-brand" />
          <span className="text-[13px] font-semibold">{forced ? "首次登录：请修改初始口令" : "修改口令"}</span>
          {!forced && onCancel && (
            <button onClick={onCancel} className="ml-auto text-muted-foreground hover:text-foreground">
              <X size={15} />
            </button>
          )}
        </header>
        <div className="space-y-2.5 p-4">
          {forced && (
            <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2 text-[10.5px] text-amber-700">
              初始口令是管理员设置的，改掉之前别人也能用它登录。
            </div>
          )}
          {err && <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-[11px]">{err}</div>}
          <label className="block">
            <span className={label}>当前口令</span>
            <input className={field} type="password" value={oldPwd} onChange={(e) => setOldPwd(e.target.value)} />
          </label>
          <label className="block">
            <span className={label}>新口令（至少 8 位）</span>
            <input className={field} type="password" value={newPwd} onChange={(e) => setNewPwd(e.target.value)} />
          </label>
          <label className="block">
            <span className={label}>再输一次</span>
            <input className={field} type="password" value={again} onChange={(e) => setAgain(e.target.value)} />
          </label>
        </div>
        <footer className="flex items-center gap-2 border-t px-4 py-2.5">
          <button
            onClick={() => void submit()}
            disabled={busy || !oldPwd || !newPwd}
            className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-40"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />} 提交
          </button>
          <span className="text-[10px] text-muted-foreground">改完需重新登录</span>
        </footer>
      </div>
    </div>
  );
}
