import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, ClipboardCheck, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import { api } from "../api/client";
import type { ApprovalItem, ApprovalSummary, GrantedPerm, SubscriptionRequest } from "../api/types";
import { formatTime } from "../lib/time";

const KIND_LABEL: Record<string, string> = {
  model_subscription: "模型订阅",
  model_key: "模型密钥",
  tool_grant: "工具 MCP",
  skill_grant: "技能",
  perm_grant: "权限点",
  write_action: "写操作",
  other: "其他",
};

/** 类型筛选：模型订阅在独立表（订阅区块），其余按 approvals.kind 过滤 */
const TYPE_FILTERS: { id: string; label: string }[] = [
  { id: "", label: "全部类型" },
  { id: "model_subscription", label: "模型订阅" },
  { id: "model_key", label: "模型密钥申请" },
  { id: "tool_grant", label: "工具 MCP 申请" },
  { id: "skill_grant", label: "技能申请" },
];

const STATUS_STYLE: Record<string, string> = {
  pending: "border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-300",
  approved: "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-300",
  rejected: "border-destructive/40 bg-destructive/10 text-destructive",
  cancelled: "border-border text-muted-foreground",
};

const STATUS_LABEL: Record<string, string> = {
  pending: "待审批",
  approved: "已通过",
  rejected: "已驳回",
  cancelled: "已撤销",
};

export function ApprovalsView({ token, userId }: { token: string; userId: string }) {
  const [scope, setScope] = useState<"pending" | "mine" | "all">("pending");
  const [items, setItems] = useState<ApprovalItem[]>([]);
  const [summary, setSummary] = useState<ApprovalSummary | null>(null);
  const [granted, setGranted] = useState<GrantedPerm[]>([]);
  // 模型订阅是历史流程（独立表），这里只做**聚合展示**：审批入口仍在原处，
  // 但"今天要批什么"应该在这一个页面上都能看见。
  const [subs, setSubs] = useState<SubscriptionRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [notice, setNotice] = useState("");
  const [degraded, setDegraded] = useState(false);
  const [scopeNote, setScopeNote] = useState("");
  const [typeFilter, setTypeFilter] = useState("");

  // 申请表单
  const [applying, setApplying] = useState(false);
  const [kind, setKind] = useState("tool_grant");
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const seqRef = useRef(0);

  const load = useCallback(
    async (scopeArg?: "pending" | "mine" | "all", kindArg?: string) => {
    const useScope = scopeArg ?? scope;
    const useKind = kindArg ?? typeFilter;
    // 快速切 tab/类型时，先发的请求可能后返回，把界面覆盖回旧数据 → 用序号丢掉过期响应
    const seq = ++seqRef.current;
    setLoading(true);
    setErr("");
    try {
      const [list, sum, mine] = await Promise.all([
        api.approvals(token, useScope, useKind),
        api.approvalSummary(token),
        api.myGrantedPerms(token),
      ]);
      if (seq !== seqRef.current) return; // 过期响应，丢弃
      setItems(list.items);
      setSummary(sum);
      setGranted(mine.items);
      setDegraded(Boolean((list as { degraded?: boolean }).degraded));
      setScopeNote((list as { scope_note?: string }).scope_note ?? "");

      // 订阅申请只有管理员接口；没权限就静默跳过（不是错误）。
      // 关键：待我审批看 pending，其余 tab 要看**全部状态**——
      // 否则一批准，"已通过"的订阅就从页面上消失了（用户会以为记录丢了）。
      if (sum.can_decide) {
        try {
          const status = useScope === "pending" ? "pending" : "all";
          const d = await api.adminSubscriptions(token, status);
          // 自己不审自己：自己提的不进"待我审批"区块（其余 tab 照常显示）
              const onlyModelSub = useKind === "model_subscription";
          const hideModelSub = useKind && !onlyModelSub;
          const base = useScope === "pending" ? d.items.filter((x) => x.user_id !== userId) : d.items;
          setSubs(hideModelSub ? [] : base);
        } catch {
          setSubs([]);
        }
      } else {
        setSubs([]);
      }
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
    },
    [token, scope, typeFilter, userId],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function decide(id: string, approve: boolean) {
    const note = window.prompt(approve ? "通过意见（可留空）" : "驳回理由（建议填写，申请人要看）", "");
    if (note === null) return;
    let days: number | undefined;
    if (approve) {
      const raw = window.prompt("有效天数（留空 = 长期有效）", "");
      if (raw === null) return;
      const n = Number(raw.trim());
      if (raw.trim() && (!Number.isFinite(n) || n < 1)) {
        setErr("有效天数必须是不小于 1 的整数");
        return;
      }
      days = raw.trim() ? n : undefined;
    }
    setBusy(true);
    try {
      await api.decideApproval(token, id, approve, note, days);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function decideSub(id: string, approve: boolean) {
    if (!window.confirm(approve ? "通过这条模型订阅申请？" : "驳回这条模型订阅申请？")) return;
    setBusy(true);
    try {
      await api.decideSubscription(token, id, approve);
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function submit() {
    if (!target.trim()) {
      setErr("请填写申请对象（如 ifs.pickup_receive_query）");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const res = await api.applyApproval(token, { kind, target: target.trim(), reason: reason.trim() });
      setApplying(false);
      setNotice(
        res.duplicated
          ? `这条申请之前已经提交过，等待审批：${target.trim()}`
          : `已提交，等待审批：${target.trim()}`,
      );
      setTarget("");
      setReason("");
      setScope("mine");
      // 显式传 scope：setScope 是异步的，这里若用闭包里的旧值会去查"待我审批"，
      // 而"待我审批"按规则**不含自己提的单** → 看起来像"提交后找不到"。
      await load("mine");
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b px-5 py-2.5">
        <ClipboardCheck size={15} className="text-brand" />
        <span className="text-[13px] font-semibold">审批与权限</span>
        <span className="text-[11px] text-muted-foreground">
          每一条申请、审批意见、授权结果都留痕，可追溯到人
        </span>
        <div className="ml-auto flex items-center gap-2">
          {summary && (
            <>
              <span className="rounded border px-2 py-0.5 text-[11px] text-muted-foreground">
                待我审 <b className={summary.pending_total ? "text-amber-600" : ""}>{summary.pending_total}</b>
                {summary.model_pending > 0 && (
                  <span className="text-muted-foreground/70">（订阅 {summary.model_pending}）</span>
                )}
              </span>
              <span className="rounded border px-2 py-0.5 text-[11px] text-muted-foreground">
                我提的待审 <b>{summary.mine_pending}</b>
              </span>
            </>
          )}
          <button
            onClick={() => void load()}
            className="flex items-center gap-1 rounded-md border px-2 py-1 text-[11.5px] text-muted-foreground hover:text-foreground"
          >
            <RefreshCw size={11} /> 刷新
          </button>
          <button
            onClick={() => setApplying((v) => !v)}
            className="rounded-md bg-primary px-2.5 py-1 text-[11.5px] font-medium text-primary-foreground"
          >
            发起申请
          </button>
        </div>
      </header>

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-5">
        {notice && (
          <div className="mb-3 rounded border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-[11.5px] text-emerald-700 dark:text-emerald-300">
            {notice}
          </div>
        )}

        {degraded && (
          <div className="mb-3 rounded border px-3 py-2 text-[11.5px] text-muted-foreground">
            你没有审批权限，这里只显示「我提的申请」。
          </div>
        )}

        {err && (
          <div className="mb-3 rounded border border-destructive/40 bg-destructive/10 px-3 py-2 text-[11.5px] text-destructive">
            {err}
          </div>
        )}

        {applying && (
          <div className="mb-4 rounded-lg border bg-card p-3.5">
            <div className="mb-2 text-[12px] font-medium">发起申请</div>
            <div className="grid gap-2 sm:grid-cols-[140px_1fr]">
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value)}
                className="rounded-md border bg-background px-2 py-1.5 text-[12px]"
              >
                <option value="tool_grant">工具权限（tool:xxx:call）</option>
                <option value="perm_grant">权限点（任意权限码）</option>
              </select>
              <input
                value={target}
                onChange={(e) => setTarget(e.target.value)}
                placeholder="申请对象：工具名（如 ifs.pickup_receive_query）或权限码（如 admin:trace:content）"
                className="rounded-md border bg-background px-2 py-1.5 text-[12px]"
              />
            </div>
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="理由（会进审批记录，审批人看这一行决定批不批）"
              rows={2}
              className="mt-2 w-full rounded-md border bg-background px-2 py-1.5 text-[12px]"
            />
            <div className="mt-2 flex gap-2">
              <button
                disabled={busy}
                onClick={() => void submit()}
                className="rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground disabled:opacity-50"
              >
                提交
              </button>
              <button
                onClick={() => setApplying(false)}
                className="rounded-md border px-3 py-1.5 text-[12px] text-muted-foreground"
              >
                取消
              </button>
            </div>
          </div>
        )}

        <div className="mb-3 flex gap-1.5">
          {(
            [
              ["pending", `待我审批${summary?.can_decide ? "" : "（需审批权限）"}`],
              ["mine", "我提的申请"],
              ["all", "全部记录"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setScope(id)}
              className={
                "rounded-md border px-2.5 py-1 text-[11.5px] " +
                (scope === id ? "border-brand/50 bg-brand/10 text-brand" : "text-muted-foreground hover:text-foreground")
              }
            >
              {label}
            </button>
          ))}
        </div>

        <div className="mb-3 flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-[11px] text-muted-foreground">类型</span>
          {TYPE_FILTERS.map((t) => (
            <button
              key={t.id || "all"}
              onClick={() => {
                setTypeFilter(t.id);
                // 显式传 scope+kind：setState 异步，立刻调用不能吃旧闭包
                void load(scope, t.id);
              }}
              className={
                "rounded-md border px-2 py-0.5 text-[11px] " +
                (typeFilter === t.id
                  ? "border-brand/50 bg-brand/10 text-brand"
                  : "text-muted-foreground hover:text-foreground")
              }
            >
              {t.label}
            </button>
          ))}
          {scopeNote && (
            <span className="ml-auto text-[10.5px] text-muted-foreground">可见范围：{scopeNote}</span>
          )}
        </div>

        {subs.length > 0 && (
          <div className="mb-4">
            <div className="mb-2 text-[12px] font-medium text-muted-foreground">
              模型订阅申请（{subs.length}）· 历史流程，审批后用户即可用该模型
            </div>
            <div className="space-y-2">
              {subs.map((sub) => (
                <div key={sub.id} className="rounded-lg border bg-card p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground">模型订阅</span>
                    <span className="font-mono text-[12px]">{sub.model_label || sub.model_id}</span>
                    <span
                      className={
                        "rounded border px-1.5 py-0.5 text-[10px] " +
                        (sub.status === "pending"
                          ? "border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-300"
                          : sub.status === "active"
                            ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-300"
                            : "border-destructive/40 text-destructive")
                      }
                    >
                      {sub.status === "pending" ? "待审批" : sub.status === "active" ? "已通过" : "已驳回"}
                    </span>
                    <span className="ml-auto text-[10.5px] text-muted-foreground">
                      {formatTime(sub.created_at)}
                    </span>
                  </div>
                  <div className="mt-1.5 text-[11.5px] text-muted-foreground">
                    申请人：{sub.user_name || sub.user_id}
                    {sub.department ? ` · ${sub.department}` : ""}
                    {sub.note ? ` · 理由：${sub.note}` : ""}
                  </div>
                  {sub.status === "pending" && (
                  <div className="mt-2 flex gap-2">
                    <button
                      disabled={busy}
                      onClick={() => void decideSub(sub.id, true)}
                      className="flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[11.5px] text-emerald-600 disabled:opacity-50 dark:text-emerald-300"
                    >
                      <CheckCircle2 size={12} /> 通过
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => void decideSub(sub.id, false)}
                      className="flex items-center gap-1 rounded-md border border-destructive/40 px-2 py-1 text-[11.5px] text-destructive disabled:opacity-50"
                    >
                      <XCircle size={12} /> 驳回
                    </button>
                  </div>
                  )}
                  {sub.status !== "pending" && sub.decided_by && (
                    <div className="mt-1 text-[11px] text-muted-foreground">
                      审批人：{sub.decided_by}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 切 tab/类型时不卸载列表：一旦换成"加载中…"，容器高度塌陷再撑开，
            视觉上就是"抖一下"。这里保留旧数据、降透明度，并在顶上放一条细进度条。 */}
        {loading && (
          <div className="mb-1 h-0.5 w-full overflow-hidden rounded bg-secondary">
            <div className="h-full w-1/3 animate-pulse rounded bg-brand/70" />
          </div>
        )}

        <div
          data-testid="approval-list"
          className={
            "min-h-[220px] transition-opacity duration-150 " + (loading ? "opacity-50" : "opacity-100")
          }
        >
        {items.length === 0 && !loading ? (
          <div className="rounded-lg border border-dashed px-4 py-8 text-center text-[12px] text-muted-foreground">
            没有记录
          </div>
        ) : (
          <div className="space-y-2">
            {items.map((a) => (
              <div key={a.id} className="rounded-lg border bg-card p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground">
                    {KIND_LABEL[a.kind] ?? a.kind}
                  </span>
                  <span className="font-mono text-[12px]">{a.target}</span>
                  <span
                    className={
                      "rounded border px-1.5 py-0.5 text-[10px] " + (STATUS_STYLE[a.status] ?? "")
                    }
                  >
                    {STATUS_LABEL[a.status] ?? a.status}
                  </span>
                  <span className="ml-auto text-[10.5px] text-muted-foreground">
                    {formatTime(a.created_at)}
                  </span>
                </div>

                <div className="mt-1.5 text-[11.5px] text-muted-foreground">
                  申请人：{a.requested_name || a.requested_by}
                  {a.reason ? ` · 理由：${a.reason}` : " · （未填写理由）"}
                </div>

                {a.status !== "pending" && (
                  <div className="mt-1 text-[11px] text-muted-foreground">
                    审批人：{a.decided_name || a.decided_by} · {formatTime(a.decided_at)}
                    {a.decision_note ? ` · 意见：${a.decision_note}` : ""}
                  </div>
                )}

                {a.trace_id && (
                  <div className="mt-1 font-mono text-[10px] text-muted-foreground/70">
                    链路 {a.trace_id.slice(0, 12)}…
                  </div>
                )}

                {a.status === "pending" && summary?.can_decide && a.requested_by !== userId && (
                  <div className="mt-2 flex gap-2">
                    <button
                      disabled={busy}
                      onClick={() => void decide(a.id, true)}
                      className="flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[11.5px] text-emerald-600 disabled:opacity-50 dark:text-emerald-300"
                    >
                      <CheckCircle2 size={12} /> 通过
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => void decide(a.id, false)}
                      className="flex items-center gap-1 rounded-md border border-destructive/40 px-2 py-1 text-[11.5px] text-destructive disabled:opacity-50"
                    >
                      <XCircle size={12} /> 驳回
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
        </div>

        {granted.length > 0 && (
          <div className="mt-6">
            <div className="mb-2 flex items-center gap-1.5 text-[12px] font-medium">
              <ShieldCheck size={13} className="text-brand" /> 我因审批额外获得的权限（{granted.length}）
            </div>
            <div className="space-y-1">
              {granted.map((g) => (
                <div
                  key={g.permission_code}
                  className="flex flex-wrap items-center gap-2 rounded border bg-card px-2.5 py-1.5 text-[11.5px]"
                >
                  <span className="font-mono">{g.permission_code}</span>
                  <span className="text-muted-foreground">
                    由 {g.granted_by} 授予 · {formatTime(g.created_at)}
                    {g.expires_at ? ` · ${formatTime(g.expires_at)} 到期` : " · 长期有效"}
                  </span>
                  {g.reason && <span className="text-muted-foreground">· {g.reason}</span>}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
