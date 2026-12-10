/**
 * 节点元信息：分类、图标、颜色、说明。
 *
 * 参考 Dify 的做法：
 *   ① 按"用途"分类（输入输出 / 数据 / 智能 / 判断），而不是按数据结构分类——
 *      用户找节点时想的是"我要查数据"还是"我要判断"，不是"我要个 compare"
 *   ② 每类一个色系：扫一眼就知道这步属于哪种工作
 *   ③ 一句话说明"它干什么"，而不是"它是什么"
 */

import type { FlowNodeType } from "./graph";

export type NodeCategory = "input" | "data" | "ai" | "logic" | "human";

export const CATEGORIES: { id: NodeCategory; label: string }[] = [
  { id: "input", label: "输入输出" },
  { id: "data", label: "取数" },
  { id: "ai", label: "智能处理" },
  { id: "logic", label: "判断与汇总" },
  { id: "human", label: "人工卡点" },
];

export interface NodeMeta {
  label: string;
  hint: string;
  category: NodeCategory;
  /** tailwind 类：边框/底色/文字 */
  tone: string;
  /** 节点卡片左侧色条 */
  accent: string;
  /** 图标实心徽章（白图标 + 实底）：比浅底更醒目 */
  badge: string;
  icon: string;
}

export const NODE_META: Record<FlowNodeType, NodeMeta> = {
  input: {
    label: "输入",
    hint: "接收运行参数，可限定格式",
    category: "input",
    tone: "border-sky-500/50 bg-sky-500/10 text-sky-700 dark:text-sky-300",
    accent: "bg-sky-500",
    badge: "bg-sky-500 text-white",
    icon: "inbox",
  },
  tool: {
    label: "工具",
    hint: "调 MCP 工具取真实数据",
    category: "data",
    tone: "border-emerald-500/50 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
    accent: "bg-emerald-500",
    badge: "bg-emerald-500 text-white",
    icon: "wrench",
  },
  agent: {
    label: "Agent",
    hint: "单轮模型调用（用发布快照）",
    category: "ai",
    tone: "border-violet-500/50 bg-violet-500/10 text-violet-700 dark:text-violet-300",
    accent: "bg-violet-500",
    badge: "bg-violet-500 text-white",
    icon: "sparkles",
  },
  condition: {
    label: "条件",
    hint: "按字段分流，走不同分支",
    category: "logic",
    tone: "border-cyan-500/50 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300",
    accent: "bg-cyan-500",
    badge: "bg-cyan-500 text-white",
    icon: "git-fork",
  },
  compare: {
    label: "判定",
    hint: "数值比较，结论由代码算",
    category: "logic",
    tone: "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-300",
    accent: "bg-amber-500",
    badge: "bg-amber-500 text-white",
    icon: "scale",
  },
  match: {
    label: "行级核对",
    hint: "按 key 对齐两列表逐行比",
    category: "logic",
    tone: "border-orange-500/50 bg-orange-500/10 text-orange-700 dark:text-orange-300",
    accent: "bg-orange-500",
    badge: "bg-orange-500 text-white",
    icon: "list-checks",
  },
  approval: {
    label: "审批",
    hint: "跑到这里暂停，等人批过再继续",
    category: "human",
    tone: "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-300",
    accent: "bg-amber-500",
    badge: "bg-amber-500 text-white",
    icon: "user-check",
  },
  join: {
    label: "汇总",
    hint: "合并多路上游结果",
    category: "logic",
    tone: "border-slate-500/50 bg-slate-500/10 text-slate-700 dark:text-slate-300",
    accent: "bg-slate-500",
    badge: "bg-slate-500 text-white",
    icon: "merge",
  },
};