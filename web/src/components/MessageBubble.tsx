import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Bot, User as UserIcon, AlertCircle } from "lucide-react";
import type { ChatMessage } from "../api/types";
import { ReasoningBlock } from "./ReasoningBlock";
import { ToolCallCard } from "./ToolCallCard";
import { StepTimeline } from "./StepTimeline";
import { formatTime } from "../lib/time";
import { FeedbackButtons } from "./FeedbackButtons";

export function MessageBubble({ msg }: { msg: ChatMessage }) {
  if (msg.role === "user") {
    return (
      <div className="flex justify-end gap-2.5 animate-fade-up">
        <div className="max-w-[80%] rounded-2xl rounded-tr-sm bg-secondary px-3.5 py-2.5 text-sm leading-6 whitespace-pre-wrap">
          {msg.content}
        </div>
        <div className="flex shrink-0 flex-col items-center">
          {formatTime(msg.createdAt) && (
            <span className="mb-0.5 text-[10px] tabular-nums text-muted-foreground/70">
              {formatTime(msg.createdAt)}
            </span>
          )}
          <div className="grid h-7 w-7 place-items-center rounded-full border bg-card">
            <UserIcon size={13} className="text-muted-foreground" />
          </div>
        </div>
      </div>
    );
  }

  const empty = !msg.content && !msg.reasoning && msg.tools.length === 0 && !(msg.steps?.length);

  return (
    <div className="flex gap-2.5 animate-fade-up">
      <div className="flex shrink-0 flex-col items-center">
        {formatTime(msg.createdAt) && (
          <span className="mb-0.5 text-[10px] tabular-nums text-muted-foreground/70">
            {formatTime(msg.createdAt)}
          </span>
        )}
        <div className="grid h-7 w-7 place-items-center rounded-full border bg-card">
          <Bot size={13} className="text-brand" />
        </div>
      </div>
      <div className="min-w-0 flex-1">
        {msg.steps?.length ? <StepTimeline steps={msg.steps} /> : null}
        {(msg.provider || msg.traceId) && (
          <div className="mb-1 flex flex-wrap items-center gap-1.5">
            {msg.provider && (
              <span className="rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {msg.provider === "replay"
                  ? "契约回放（未接真实模型）"
                  : [msg.vendor, msg.modelName].filter(Boolean).join(" · ") || "openai 兼容端点"}
              </span>
            )}
            {msg.traceId && (
              <button
                onClick={() => {
                  void navigator.clipboard?.writeText(msg.traceId ?? "");
                }}
                className="rounded border px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground hover:text-foreground"
                title={`链路 ID：${msg.traceId}\n点击复制，可在「链路」页按它检索`}
              >
                链路 {msg.traceId.slice(0, 8)}…（点击复制）
              </button>
            )}
            {msg.degraded && (
              <span
                className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-600 dark:text-amber-300"
                title={msg.degradedNote || "主模型不可用，本条回答由备用模型或系统兜底生成"}
              >
                降级应答
              </span>
            )}
          </div>
        )}
        <ReasoningBlock text={msg.reasoning} count={msg.reasoningCount} />
        {msg.tools.map((t, i) => (
          <ToolCallCard key={`${t.tool}-${i}`} tool={t} />
        ))}

        {msg.content ? (
          <div className="md text-sm leading-7">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
          </div>
        ) : (
          msg.streaming && empty && (
            <div className="flex items-center gap-1 py-1">
              <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-muted-foreground" />
              <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-muted-foreground [animation-delay:.2s]" />
              <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-muted-foreground [animation-delay:.4s]" />
            </div>
          )
        )}

        {!msg.streaming && !msg.error && (
          <FeedbackButtons messageId={msg.id} traceId={msg.traceId} />
        )}

        {msg.error && (
          <div className="mt-2 flex items-start gap-1.5 rounded-md border border-destructive/30 bg-destructive/5 px-2.5 py-2 text-[12px] text-destructive">
            <AlertCircle size={13} className="mt-0.5 shrink-0" />
            {msg.error}
          </div>
        )}
      </div>
    </div>
  );
}
