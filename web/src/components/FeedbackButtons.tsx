import { useState } from "react";
import { ThumbsUp, ThumbsDown, Check } from "lucide-react";
import { api, tokenStore } from "../api/client";

/**
 * 回答反馈按钮（👍 / 👎）。
 *
 * 三个设计取舍：
 * ① 差评必须选原因：没有原因的差评只能统计比例，不能指导改进；
 * ② 允许改票：同一条回答只有一票，重复点击是覆盖（后端 upsert 保证）；
 * ③ 锚点二选一：历史消息用 message_id，刚生成的回答用 traceId——
 *    SSE 完成事件里没有消息主键，但界面上看得见链路 ID，能用它评价才不会"想点却点不了"。
 */
const REASONS: { key: string; label: string }[] = [
  { key: "inaccurate", label: "答案不对" },
  { key: "incomplete", label: "答案不全" },
  { key: "not_answer", label: "答非所问" },
  { key: "too_long", label: "太长太绕" },
  { key: "outdated", label: "信息过时" },
  { key: "other", label: "其它" },
];

export function FeedbackButtons({ messageId, traceId }: { messageId?: number; traceId?: string }) {
  const [rating, setRating] = useState<0 | 1 | -1>(0);
  const [picking, setPicking] = useState(false);
  const [saved, setSaved] = useState("");
  const [err, setErr] = useState("");

  if (!messageId && !traceId) return null;

  async function send(next: 1 | -1, reason = "") {
    const token = tokenStore.get();
    if (!token) return;
    setErr("");
    try {
      await api.submitFeedback(token, {
        ...(messageId ? { message_id: messageId } : {}),
        ...(traceId ? { trace_id: traceId } : {}),
        rating: next,
        reason,
      });
      setRating(next);
      setPicking(false);
      setSaved(next === 1 ? "已记录：有帮助" : "已记录：没帮助");
      window.setTimeout(() => setSaved(""), 2500);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "提交失败");
    }
  }

  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
      <button
        onClick={() => void send(1)}
        title="这条回答有用"
        className={`flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] transition-colors ${
          rating === 1
            ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-500"
            : "text-muted-foreground hover:text-foreground"
        }`}
      >
        <ThumbsUp size={11} /> 有用
      </button>
      <button
        onClick={() => setPicking((v) => !v)}
        title="这条回答没用（需要选原因）"
        className={`flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] transition-colors ${
          rating === -1
            ? "border-destructive/40 bg-destructive/10 text-destructive"
            : "text-muted-foreground hover:text-foreground"
        }`}
      >
        <ThumbsDown size={11} /> 没用
      </button>

      {picking && (
        <div className="flex flex-wrap items-center gap-1 rounded border bg-card px-2 py-1">
          <span className="text-[10px] text-muted-foreground">原因：</span>
          {REASONS.map((r) => (
            <button
              key={r.key}
              onClick={() => void send(-1, r.key)}
              className="rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground hover:border-destructive/40 hover:text-foreground"
            >
              {r.label}
            </button>
          ))}
        </div>
      )}

      {saved && (
        <span className="flex items-center gap-1 text-[10px] text-emerald-500">
          <Check size={11} /> {saved}
        </span>
      )}
      {err && <span className="text-[10px] text-destructive">{err}</span>}
    </div>
  );
}
