import { useCallback, useEffect, useState } from "react";
import { X, Check, Clock, Plus, Minus, ShieldCheck, Loader2 } from "lucide-react";
import { api } from "../../api/client";
import type { AvailableModel, SubscriptionRequest } from "../../api/types";
import { cn } from "../../lib/cn";

interface Props {
  token: string;
  isAdmin: boolean;
  onClose: () => void;
  /** 订阅变化后通知外层刷新可用模型列表 */
  onChanged: () => void;
}

/** 对话右侧的「模型订阅」面板：员工申请使用权，管理员审批。 */
export function ModelDrawer({ token, isAdmin, onClose, onChanged }: Props) {
  const [models, setModels] = useState<AvailableModel[]>([]);
  const [requests, setRequests] = useState<SubscriptionRequest[]>([]);
  const [tab, setTab] = useState<"models" | "requests">("models");
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await api.availableModels(token);
      setModels(d.items);
      if (isAdmin) {
        const r = await api.adminSubscriptions(token, "pending");
        setRequests(r.items);
      }
    } finally {
      setLoading(false);
    }
  }, [token, isAdmin]);

  useEffect(() => {
    void load();
  }, [load]);

  async function subscribe(m: AvailableModel) {
    setBusy(m.id);
    try {
      await api.subscribeModel(token, m.id);
      await load();
      onChanged();
    } finally {
      setBusy("");
    }
  }

  async function unsubscribe(m: AvailableModel) {
    setBusy(m.id);
    try {
      await api.unsubscribeModel(token, m.id);
      await load();
      onChanged();
    } finally {
      setBusy("");
    }
  }

  async function decide(id: string, approve: boolean) {
    setBusy(id);
    try {
      await api.decideSubscription(token, id, approve);
      await load();
      onChanged();
    } finally {
      setBusy("");
    }
  }

  const byVendor = models.reduce<Record<string, AvailableModel[]>>((acc, m) => {
    (acc[m.vendor_display] ||= []).push(m);
    return acc;
  }, {});

  return (
    <aside className="flex w-72 shrink-0 flex-col border-l bg-card">
      <header className="flex h-11 items-center gap-2 border-b px-3">
        <span className="text-[13px] font-medium">模型订阅</span>
        <button onClick={onClose} className="ml-auto text-muted-foreground hover:text-foreground">
          <X size={15} />
        </button>
      </header>

      {isAdmin && (
        <div className="flex border-b text-[11px]">
          <button
            onClick={() => setTab("models")}
            className={cn("flex-1 py-1.5", tab === "models" ? "border-b-2 border-brand font-medium text-brand" : "text-muted-foreground")}
          >
            模型
          </button>
          <button
            onClick={() => setTab("requests")}
            className={cn(
              "flex-1 py-1.5",
              tab === "requests" ? "border-b-2 border-brand font-medium text-brand" : "text-muted-foreground",
            )}
          >
            待审批 {requests.length > 0 && <span className="ml-0.5 text-destructive">{requests.length}</span>}
          </button>
        </div>
      )}

      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {loading && <div className="py-10 text-center text-[11px] text-muted-foreground">加载中…</div>}

        {tab === "models" &&
          Object.entries(byVendor).map(([vendor, list]) => (
            <div key={vendor} className="border-b last:border-b-0">
              <div className="bg-secondary/40 px-3 py-1 text-[10.5px] font-medium text-muted-foreground">{vendor}</div>
              {list.map((m) => {
                const active = m.status === "active";
                const pending = m.status === "pending";
                return (
                  <div key={m.id} className="flex items-start gap-2 px-3 py-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-[12px]">{m.label}</span>
                        {m.is_default && (
                          <span className="rounded bg-brand/10 px-1 text-[9px] text-brand">默认</span>
                        )}
                        {m.reasoning && <span className="rounded bg-secondary px-1 text-[9px] text-muted-foreground">思考</span>}
                      </div>
                      <div className="font-mono text-[10px] text-muted-foreground">{m.model_name}</div>
                    </div>
                    {active ? (
                      <button
                        onClick={() => unsubscribe(m)}
                        disabled={busy === m.id}
                        className="flex shrink-0 items-center gap-0.5 rounded border px-1.5 py-0.5 text-[10.5px] text-muted-foreground hover:text-destructive"
                        title="取消订阅"
                      >
                        <Check size={10} className="text-emerald-600" /> 已开通
                      </button>
                    ) : pending ? (
                      <span className="flex shrink-0 items-center gap-0.5 rounded border px-1.5 py-0.5 text-[10.5px] text-amber-700">
                        <Clock size={10} /> 审批中
                      </span>
                    ) : (
                      <button
                        onClick={() => subscribe(m)}
                        disabled={busy === m.id}
                        className="flex shrink-0 items-center gap-0.5 rounded border px-1.5 py-0.5 text-[10.5px] hover:bg-secondary"
                      >
                        {busy === m.id ? <Loader2 size={10} className="animate-spin" /> : <Plus size={10} />} 订阅
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          ))}

        {tab === "models" && !loading && models.length === 0 && (
          <div className="px-3 py-10 text-center text-[11px] text-muted-foreground">
            还没有发布给员工的模型。联系管理员在「模型设置」里发布。
          </div>
        )}

        {tab === "requests" &&
          (requests.length === 0 ? (
            <div className="px-3 py-10 text-center text-[11px] text-muted-foreground">没有待审批的申请</div>
          ) : (
            requests.map((r) => (
              <div key={r.id} className="border-b px-3 py-2 last:border-b-0">
                <div className="text-[12px]">
                  <span className="font-mono text-[11px]">{r.user_id}</span> 申请使用{" "}
                  <span className="font-medium">{r.model_label}</span>
                </div>
                {r.note && <div className="mt-0.5 text-[10.5px] text-muted-foreground">理由：{r.note}</div>}
                <div className="mt-1 flex gap-1.5">
                  <button
                    onClick={() => decide(r.id, true)}
                    disabled={busy === r.id}
                    className="flex items-center gap-0.5 rounded bg-primary px-2 py-0.5 text-[10.5px] text-primary-foreground disabled:opacity-40"
                  >
                    <ShieldCheck size={10} /> 通过
                  </button>
                  <button
                    onClick={() => decide(r.id, false)}
                    disabled={busy === r.id}
                    className="flex items-center gap-0.5 rounded border px-2 py-0.5 text-[10.5px] text-muted-foreground disabled:opacity-40"
                  >
                    <Minus size={10} /> 驳回
                  </button>
                </div>
              </div>
            ))
          ))}
      </div>

      <footer className="border-t px-3 py-2 text-[10px] leading-relaxed text-muted-foreground">
        订阅的是<strong>使用权</strong>，不是密钥。厂商 Key 由平台统一托管，员工看不到也不需要。
      </footer>
    </aside>
  );
}
