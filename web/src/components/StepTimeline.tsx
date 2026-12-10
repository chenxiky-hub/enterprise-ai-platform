import { useEffect, useState } from "react";
import { CheckCircle2, CircleDashed, Loader2, XCircle, Ban, GitBranch, ClipboardList, Search } from "lucide-react";
import type { TaskStep } from "../api/types";
import { cn } from "../lib/cn";

const KIND_META: Record<string, { icon: typeof GitBranch; label: string }> = {
  plan: { icon: ClipboardList, label: "拆解" },
  delegate: { icon: GitBranch, label: "分工" },
  review: { icon: Search, label: "复核" },
};

function StatusIcon({ status }: { status: TaskStep["status"] }) {
  if (status === "running") return <Loader2 size={12} className="animate-spin text-brand" />;
  if (status === "ok") return <CheckCircle2 size={12} className="text-emerald-600" />;
  if (status === "skipped") return <Ban size={12} className="text-muted-foreground" />;
  if (status === "error") return <XCircle size={12} className="text-destructive" />;
  return <CircleDashed size={12} className="text-muted-foreground" />;
}

function fmt(sec: number) {
  if (sec < 60) return `${sec}s`;
  return `${Math.floor(sec / 60)}m${String(sec % 60).padStart(2, "0")}s`;
}

/** 多 Agent 任务的步骤时间线：让用户看到"这件事是谁怎么做的"。 */
export function StepTimeline({ steps }: { steps: TaskStep[] }) {
  // 任务模式一跑就是 40~90 秒，只显示"进行中"等于没有信息；
  // 这里每秒 tick 一次，给出「已用 Xs」，用户才知道系统没卡死。
  const running = steps.some((s) => s.status === "running");
  const [, setTick] = useState(0);
  const [startedAt] = useState(() => Date.now());

  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [running]);

  if (!steps.length) return null;
  const elapsed = Math.max(0, Math.round((Date.now() - startedAt) / 1000));

  return (
    <ol className="mb-3 space-y-1.5 rounded-lg border bg-muted/20 p-2.5" data-eap-steps="">
      {running && (
        <li className="flex items-center gap-1.5 pb-0.5 text-[10px] text-muted-foreground">
          <Loader2 size={10} className="animate-spin text-brand" />
          <span>正在执行</span>
          <span className="font-mono tabular-nums text-foreground">已用 {fmt(elapsed)}</span>
          <span className="text-muted-foreground/70">
            · 当前步骤：{steps.find((s) => s.status === "running")?.title?.slice(0, 24) ?? "-"}
          </span>
        </li>
      )}
      {steps.map((s, i) => {
        const meta = KIND_META[s.kind] ?? { icon: GitBranch, label: s.kind };
        const Icon = meta.icon;
        return (
          <li key={`${i}-${s.agent}`} className="flex items-start gap-2 text-[11px]">
            <span className="mt-0.5 flex w-14 shrink-0 items-center gap-1 text-muted-foreground">
              <Icon size={11} />
              {meta.label}
            </span>
            <span className="mt-0.5 shrink-0">
              <StatusIcon status={s.status} />
            </span>
            <span className="min-w-0 flex-1">
              <span className="font-medium text-foreground">{s.agent}</span>
              <span className="ml-1.5 text-muted-foreground">{s.title}</span>
              {s.summary && (
                <span className="mt-0.5 block truncate text-[10px] text-muted-foreground/80">{s.summary}</span>
              )}
              {(s.tokens || s.latencyMs) && (
                <span className={cn("ml-1 text-[10px] text-muted-foreground/70")}>
                  {s.tokens ? `${s.tokens} tok` : ""}
                  {s.latencyMs ? ` · ${(s.latencyMs / 1000).toFixed(1)}s` : ""}
                </span>
              )}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
