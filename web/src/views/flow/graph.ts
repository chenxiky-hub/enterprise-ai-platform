/**
 * spec ⇄ React Flow 图的双向转换。
 *
 * 为什么需要这一层：
 *   后端只认 spec（nodes/edges/limits），画布只认 React Flow 的 nodes/edges。
 *   两边字段名、坐标、边的条件表示都不同，直接在组件里来回转会把逻辑搅成一团，
 *   也会让"保存后布局丢失"这种问题反复出现。
 *
 * 布局规则（老数据没有 ui 字段时）：
 *   按拓扑层从左到右排，同层从上到下。这样打开旧流程不会所有节点堆在原点。
 */

import type { Edge, Node } from "@xyflow/react";
import { MarkerType } from "@xyflow/react";

export type FlowNodeType = "input" | "tool" | "agent" | "compare" | "match" | "join" | "condition" | "approval";

export interface SpecNode {
  id: string;
  type: FlowNodeType;
  name?: string;
  config?: Record<string, unknown>;
  ui?: { x?: number; y?: number };
}

export interface SpecEdge {
  source: string;
  target: string;
  when?: string;
}

export interface FlowSpec {
  nodes: SpecNode[];
  edges: SpecEdge[];
  limits?: { max_nodes?: number; max_concurrency?: number; max_seconds?: number };
  output?: string;
}

export type RunStatus = "idle" | "ok" | "failed" | "skipped" | "gated" | "running" | "waiting";

export interface CanvasNodeData extends Record<string, unknown> {
  label: string;
  nodeType: FlowNodeType;
  config: Record<string, unknown>;
  status: RunStatus;
  elapsed?: number;
}

const COL = 260;
const ROW = 132;

/** 按拓扑层算位置（同层竖排） */
export function autoLayout(spec: FlowSpec): Map<string, { x: number; y: number }> {
  const indeg = new Map<string, number>();
  const adj = new Map<string, string[]>();
  for (const n of spec.nodes) {
    indeg.set(n.id, 0);
    adj.set(n.id, []);
  }
  for (const e of spec.edges) {
    if (!indeg.has(e.target) || !adj.has(e.source)) continue;
    indeg.set(e.target, (indeg.get(e.target) ?? 0) + 1);
    adj.get(e.source)?.push(e.target);
  }
  const pos = new Map<string, { x: number; y: number }>();
  let layer = spec.nodes.filter((n) => (indeg.get(n.id) ?? 0) === 0).map((n) => n.id);
  let depth = 0;
  while (layer.length) {
    layer.sort().forEach((id, i) => pos.set(id, { x: depth * COL, y: i * ROW }));
    const next: string[] = [];
    for (const id of layer) {
      for (const t of adj.get(id) ?? []) {
        indeg.set(t, (indeg.get(t) ?? 1) - 1);
        if ((indeg.get(t) ?? 0) === 0) next.push(t);
      }
    }
    layer = next;
    depth += 1;
  }
  for (const n of spec.nodes) if (!pos.has(n.id)) pos.set(n.id, { x: 0, y: 0 });
  return pos;
}

export function specToGraph(spec: FlowSpec, statuses: Record<string, { status: RunStatus; elapsed?: number }> = {}) {
  const auto = autoLayout(spec);
  const nodes: Node<CanvasNodeData>[] = spec.nodes.map((n) => {
    const home = auto.get(n.id) ?? { x: 0, y: 0 };
    const saved = n.ui ?? {};
    return {
      id: n.id,
      type: "flowNode",
      position: {
        x: typeof saved.x === "number" ? saved.x : home.x,
        y: typeof saved.y === "number" ? saved.y : home.y,
      },
      data: {
        label: n.name || n.id,
        nodeType: n.type,
        config: n.config ?? {},
        status: statuses[n.id]?.status ?? "idle",
        elapsed: statuses[n.id]?.elapsed,
      },
    };
  });

  const edges: Edge[] = spec.edges.map((e, i) => ({
    id: `e_${e.source}_${e.target}_${i}`,
    source: e.source,
    target: e.target,
    // 只给"有分支含义"的边打标签：success/always 是常态，全标出来等于满屏噪音
    label: e.when && !["success", "always"].includes(e.when) ? e.when : undefined,
    data: { when: e.when ?? "success" },
    markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
    style: { strokeWidth: 1.4 },
    labelStyle: { fontSize: 10 },
  }));

  return { nodes, edges };
}

export function graphToSpec(nodes: Node<CanvasNodeData>[], edges: Edge[], base: FlowSpec): FlowSpec {
  return {
    ...base,
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.data.nodeType,
      name: n.data.label,
      config: n.data.config ?? {},
      ui: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
    })),
    edges: edges.map((e) => ({
      source: e.source,
      target: e.target,
      when: (e.data?.when as string) || "success",
    })),
  };
}

export { NODE_META, CATEGORIES } from "./meta";
export type { NodeMeta, NodeCategory } from "./meta";
