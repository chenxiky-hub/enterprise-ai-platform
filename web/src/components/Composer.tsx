import { useEffect, useRef, useState } from "react";
import { ArrowUp, Square, Paperclip } from "lucide-react";

interface Props {
  disabled: boolean;
  streaming: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  /** 外部带入的草稿（技能广场"在对话中使用"），消费后回调清空 */
  initialText?: string;
  onConsumed?: () => void;
}

export function Composer({ disabled, streaming, onSend, onStop, initialText, onConsumed }: Props) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (!initialText) return;
    setText(initialText);
    onConsumed?.();
    requestAnimationFrame(() => ref.current?.focus());
  }, [initialText, onConsumed]);

  function submit() {
    const v = text.trim();
    if (!v || disabled || streaming) return;
    onSend(v);
    setText("");
    if (ref.current) ref.current.style.height = "auto";
  }

  return (
    <div className="border-t bg-background px-4 py-3">
      <div className="mx-auto max-w-3xl">
        <div className="rounded-xl border bg-card shadow-sm transition focus-within:ring-2 focus-within:ring-brand/20">
          <textarea
            ref={ref}
            value={text}
            rows={1}
            placeholder="问点什么…… Enter 发送，Shift+Enter 换行"
            onChange={(e) => {
              setText(e.target.value);
              const el = e.target;
              el.style.height = "auto";
              el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
            className="max-h-[200px] w-full resize-none bg-transparent px-3.5 py-3 text-sm outline-none placeholder:text-muted-foreground"
          />
          <div className="flex items-center gap-1 px-2.5 pb-2">
            <button
              disabled
              title="附件上传：后端契约未完成（POST /v1/files）"
              className="rounded p-1.5 text-muted-foreground/50"
            >
              <Paperclip size={15} />
            </button>
            <span className="text-[11px] text-muted-foreground/70">附件与工具选择待后端契约</span>
            <div className="ml-auto">
              {streaming ? (
                <button
                  onClick={onStop}
                  className="flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-[12px] hover:bg-secondary"
                >
                  <Square size={11} />
                  停止
                </button>
              ) : (
                <button
                  onClick={submit}
                  disabled={disabled || !text.trim()}
                  className="grid h-8 w-8 place-items-center rounded-md bg-primary text-primary-foreground transition hover:opacity-90 disabled:opacity-30"
                  title="发送"
                >
                  <ArrowUp size={15} />
                </button>
              )}
            </div>
          </div>
        </div>
        <div className="mt-1.5 text-center text-[11px] text-muted-foreground">
          业务事实以工具返回为准；写操作需人工审批
        </div>
      </div>
    </div>
  );
}
