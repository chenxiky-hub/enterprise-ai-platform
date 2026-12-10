import { Handle, Position, type NodeProps } from "@xyflow/react";
import {
  AlertCircle,
  Check,
  GitFork,
  Inbox,
  ListChecks,
  Loader2,
  Merge,
  MinusCircle,
  Scale,
  Sparkles,
  UserCheck,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { NODE_META, type CanvasNodeData } from "./graph";

/**
 * 画布节点卡片（对齐 Dify 的视觉语言）。
 *
 * 三件事让"一眼看懂"成立：
 * ① 左侧色条 + 图标：类型不用读文字就知道
 * ② 主体只留两个信息：名字 + 最关键的那个参数（工具名 / Agent 名 / 比较符）
 * ③ 运行状态画在右上角，失败时整张卡片描红边——不用点开就知道哪步炸了
 */

const ICONS: Record<string, LucideIcon> = {
  inbox: Inbox,
  wrench: Wrench,
  "user-check": UserCheck,
  sparkles: Sparkles,
  "git-fork": GitFork,
  scale: Scale,
  "list-checks": ListChecks,
  merge: Merge,
};

export function FlowNode({ data, selected }: NodeProps) {
  const d = data as CanvasNodeData;
  const meta = NODE_META[d.nodeType] ?? NODE_META.join;
  const Icon = ICONS[meta.icon] ?? Merge;
  const cfg = d.config ?? {};

  const detail = (() => {
    switch (d.nodeType) {
      case "tool":
        return String(cfg.tool ?? "未选工具");
      case "agent":
        return String(cfg.agent ?? "未选 Agent");
      case "compare":
        return `${String(cfg.op ?? "eq")} ${short(cfg.right)}`;
      case "match":
        return "按 key 逐行比对";
      case "join":
        return String(cfg.mode ?? "concat");
      case "condition":
        return String(cfg.op ?? "not_empty");
      case "input":
        return `$${String(cfg.key ?? "query")}`;
      default:
        return "";
    }
  })();

  return (
    <div
      className={`group relative w-[176px] overflow-hidden rounded-xl border bg-card shadow-sm transition-shadow hover:shadow-md ${
        selected
          ? "border-brand ring-[3px] ring-brand/30 shadow-md"
          : statusBorder(d.status)
      }`}
    >
      <Handle type="target" position={Position.Left} className="!h-3 !w-3 !border-2 !border-card !bg-slate-400" />

      <div className={`absolute inset-y-0 left-0 w-1 ${meta.accent}`} />

      <div className="flex items-start gap-1.5 py-1.5 pl-2.5 pr-1.5">
        <span className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-md ${meta.badge}`}>
          <Icon size={11.5} strokeWidth={2.2} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1">
            <span className="truncate text-[11.5px] font-medium">{d.label}</span>
            <span className="ml-auto shrink-0">{statusIcon(d.status)}</span>
          </div>
          <div className="truncate text-[10px] text-muted-foreground" title={detail}>
            {meta.label} · {detail}
          </div>
          {typeof d.elapsed === "number" && d.status !== "idle" && (
            <div className="mt-0.5 text-[9.5px] tabular-nums text-muted-foreground">
              {statusText(d.status)} · {d.elapsed}ms
            </div>
          )}
        </div>
      </div>

      <Handle type="source" position={Position.Right} className="!h-3 !w-3 !border-2 !border-card !bg-brand" />
    </div>
  );
}

function short(value: unknown): string {
  if (value === undefined || value === null) return "?";
  if (typeof value === "string") return value.length > 12 ? `${value.slice(0, 12)}…` : value;
  return JSON.stringify(value).slice(0, 12);
}

function statusBorder(status: string): string {
  if (status === "ok") return "border-emerald-500/70";
  if (status === "failed") return "border-destructive ring-1 ring-destructive/30";
  if (status === "running") return "border-sky-500";
  if (status === "skipped" || status === "gated") return "border-dashed border-border";
  return "border-border";
}

function statusText(status: string): string {
  if (status === "ok") return "ok";
  if (status === "failed") return "失败";
  if (status === "gated") return "跳过·条件";
  if (status === "skipped") return "跳过";
  return status;
}

function statusIcon(status: string) {
  if (status === "ok") return <Check size={11} className="text-emerald-600" />;
  if (status === "failed") return <AlertCircle size={11} className="text-destructive" />;
  if (status === "running") return <Loader2 size={11} className="animate-spin text-sky-600" />;
  if (status === "skipped" || status === "gated") return <MinusCircle size={11} className="text-muted-foreground" />;
  return null;
}