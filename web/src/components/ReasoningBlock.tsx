import { useState } from "react";
import { ChevronRight, Sparkles } from "lucide-react";
import { cn } from "../lib/cn";

export function ReasoningBlock({ text, count }: { text: string; count: number }) {
  const [open, setOpen] = useState(false);
  if (!text) return null;
  return (
    <div className="mb-2 overflow-hidden rounded-md border bg-secondary/40">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left text-[12px] text-muted-foreground hover:text-foreground"
      >
        <Sparkles size={12} />
        <span>深度思考 · 思考了 {count} 次</span>
        <ChevronRight size={12} className={cn("ml-auto transition", open && "rotate-90")} />
      </button>
      {open && (
        <div className="border-t px-2.5 py-2 text-[12px] leading-6 text-muted-foreground whitespace-pre-wrap">
          {text}
        </div>
      )}
    </div>
  );
}
