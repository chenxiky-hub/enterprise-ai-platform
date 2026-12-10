import { useEffect, useState } from "react";
import { Copy, KeyRound, ShieldCheck, UserCircle2, X } from "lucide-react";
import { api } from "../api/client";
import type { GrantedPerm, User } from "../api/types";
import { formatDateTime } from "../lib/time";
import { isSuper } from "../lib/perms";

/**
 * 个人信息弹窗。
 *
 * 为什么要有：页脚只能显示一个名字，用户看不到"我是谁、我有什么权限、为什么有"。
 * 排查问题时最常见的一句是"我明明有权限啊"——所以这里把
 * 角色 / 权限数 / 因审批获得的单项授权（含到期时间）全部摊开。
 *
 * 不显示口令、不显示令牌：这个弹窗只用于"确认我是谁"。
 */

const TYPE_LABEL: Record<string, string> = {
  dingtalk_employee: "钉钉员工",
  external: "外部用户",
  local: "本地账号",
};

export function ProfileDialog({
  token,
  user,
  roles,
  permissions,
  onClose,
}: {
  token: string;
  user: User;
  roles: string[];
  permissions: string[];
  onClose: () => void;
}) {
  const [granted, setGranted] = useState<GrantedPerm[]>([]);
  const [copied, setCopied] = useState("");

  useEffect(() => {
    let alive = true;
    void api
      .myGrantedPerms(token)
      .then((d) => {
        if (alive) setGranted(d.items);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [token]);

  async function copy(text: string, tag: string) {
    try {
      await navigator.clipboard?.writeText(text);
      setCopied(tag);
      window.setTimeout(() => setCopied(""), 1500);
    } catch {
      /* 剪贴板不可用时静默失败，不影响查看 */
    }
  }

  const isAll = isSuper(permissions);

  return (
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="w-full max-w-md rounded-xl border bg-card p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-start gap-3">
          <div className="grid h-11 w-11 shrink-0 place-items-center rounded-full border bg-background">
            <UserCircle2 size={20} className="text-brand" />
          </div>
          <div className="min-w-0">
            <div className="text-[15px] font-semibold">
              {user.display_name || user.username}
              {user.is_superuser && (
                <span className="ml-2 rounded border border-brand/40 bg-brand/10 px-1.5 py-0.5 text-[10px] text-brand">
                  超级管理员
                </span>
              )}
            </div>
            <div className="mt-0.5 text-[11.5px] text-muted-foreground">
              {TYPE_LABEL[user.user_type] ?? user.user_type}
              {user.department ? ` · ${user.department}` : ""}
            </div>
          </div>
          <button
            onClick={onClose}
            className="ml-auto rounded-md border p-1 text-muted-foreground hover:text-foreground"
            title="关闭"
          >
            <X size={14} />
          </button>
        </div>

        <dl className="grid grid-cols-[76px_1fr] gap-y-2 text-[12px]">
          <dt className="text-muted-foreground">账号</dt>
          <dd className="font-mono">{user.username}</dd>

          <dt className="text-muted-foreground">用户 ID</dt>
          <dd className="flex items-center gap-1.5 font-mono">
            {user.id}
            <button
              onClick={() => void copy(user.id, "id")}
              className="rounded border px-1 text-[10px] text-muted-foreground hover:text-foreground"
              title="复制用户 ID（报问题给我时要这个）"
            >
              <Copy size={10} />
            </button>
            {copied === "id" && <span className="text-[10px] text-emerald-600">已复制</span>}
          </dd>

          {user.company_name && (
            <>
              <dt className="text-muted-foreground">公司</dt>
              <dd>{user.company_name}</dd>
            </>
          )}
          {user.email && (
            <>
              <dt className="text-muted-foreground">邮箱</dt>
              <dd>{user.email}</dd>
            </>
          )}
          {user.mobile && (
            <>
              <dt className="text-muted-foreground">手机</dt>
              <dd>{user.mobile}</dd>
            </>
          )}

          <dt className="text-muted-foreground">角色</dt>
          <dd className="flex flex-wrap gap-1">
            {roles.length === 0 ? (
              <span className="text-muted-foreground">未分配</span>
            ) : (
              roles.map((r) => (
                <span key={r} className="rounded border px-1.5 py-0.5 font-mono text-[10.5px]">
                  {r}
                </span>
              ))
            )}
          </dd>

          <dt className="text-muted-foreground">权限</dt>
          <dd>{isAll ? "全部（超级管理员）" : `${permissions.length} 项`}</dd>
        </dl>

        {!isAll && permissions.length > 0 && (
          <details className="mt-3">
            <summary className="cursor-pointer text-[11.5px] text-muted-foreground">
              展开看具体权限（{permissions.length}）
            </summary>
            <div className="scroll-thin mt-2 max-h-40 overflow-y-auto rounded border bg-background p-2">
              <div className="flex flex-wrap gap-1">
                {permissions.map((p) => (
                  <span key={p} className="rounded bg-secondary px-1.5 py-0.5 font-mono text-[10px]">
                    {p}
                  </span>
                ))}
              </div>
            </div>
          </details>
        )}

        <div className="mt-4">
          <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium">
            <ShieldCheck size={12} className="text-brand" />
            因审批额外获得的权限（{granted.length}）
          </div>
          {granted.length === 0 ? (
            <div className="text-[11px] text-muted-foreground">暂无（角色权限之外的单项授权）</div>
          ) : (
            <div className="space-y-1">
              {granted.map((g) => (
                <div
                  key={g.permission_code}
                  className="rounded border bg-background px-2 py-1.5 text-[11px]"
                >
                  <div className="font-mono">{g.permission_code}</div>
                  <div className="mt-0.5 text-muted-foreground">
                    {g.granted_by} 授予 · {formatDateTime(g.created_at)}
                    {g.expires_at ? ` · ${formatDateTime(g.expires_at)} 到期` : " · 长期有效"}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="mt-4 flex items-center justify-between border-t pt-3 text-[11px] text-muted-foreground">
          <span className="flex items-center gap-1">
            <KeyRound size={11} /> API Key 在右上角「API Key」里管理
          </span>
          <button onClick={onClose} className="rounded-md border px-2.5 py-1 text-[11.5px] hover:text-foreground">
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
