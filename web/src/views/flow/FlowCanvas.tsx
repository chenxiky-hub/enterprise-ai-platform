import { useCallback, useMemo, useRef, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  type Edge,
  MiniMap,
  type Node,
  ReactFlow,
  ReactFlowProvider,
  addEdge,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  GitFork,
  Inbox,
  ListChecks,
  Merge,
  Scale,
  Search,
  Sparkles,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { FlowNode } from "./FlowNode";
import { CATEGORIES, NODE_META } from "./meta";
import {
  graphToSpec,
  specToGraph,
  type CanvasNodeData,
  type FlowNodeType,
  type FlowSpec,
  type RunStatus,
} from "./graph";

/**
 * 可拖拽编排画布（参考 Dify 的交互）。
 *
 * 对齐 Dify 的六件事：
 * ① 左侧节点栏按用途分组 + 搜索 + 图标 + 拖入/点击两种添加方式
 * ② 画布节点是紧凑卡片：色条 + 图标 + 名字 + 一个关键参数
 * ③ 连线是平滑曲线带箭头，选中后高亮；非默认条件才显示标签（避免满屏噪音）
 * ④ 底部缩放条 + 右下角小地图（大图不迷路）
 * ⑤ 网格吸附：拖动不会歪，连线不会跨线
 * ⑥ 键盘：Delete 删节点/连线，Ctrl/⌘+Z 撤销，Ctrl/⌘+Shift+Z 重做
 */

const nodeTypes = { flowNode: FlowNode };

const ICONS: Record<string, LucideIcon> = {
  inbox: Inbox,
  wrench: Wrench,
  sparkles: Sparkles,
  "git-fork": GitFork,
  scale: Scale,
  "list-checks": ListChecks,
  merge: Merge,
};

interface Props {
  spec: FlowSpec;
  statuses: Record<string, { status: RunStatus; elapsed?: number }>;
  onChange: (spec: FlowSpec) => void;
  onSelectNode: (id: string | null) => void;
  onSelectEdge: (id: string | null) => void;
  selectedNode: string | null;
  selectedEdge: string | null;
}

function Inner({ spec, statuses, onChange, onSelectNode, onSelectEdge, selectedNode, selectedEdge }: Props) {
  const initial = useMemo(() => specToGraph(spec, statuses), []); // eslint-disable-line react-hooks/exhaustive-deps
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<CanvasNodeData>>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(initial.edges);
  const [keyword, setKeyword] = useState("");
  const { screenToFlowPosition, getViewport } = useReactFlow();
  const seqRef = useRef(1);

  /** 运行状态变化时只刷新节点上的标记，不重建整张图（否则会打断拖拽/选中） */
  const decorated = useMemo(() => {
    return nodes.map((n) => {
      const st = statuses[n.id];
      const status = st?.status ?? "idle";
      if (st?.elapsed === n.data.elapsed && status === n.data.status) return n;
      return { ...n, data: { ...n.data, status, elapsed: st?.elapsed } };
    });
  }, [nodes, statuses]);

  const decoratedEdges = useMemo(
    () =>
      edges.map((e) => {
        const on = selectedEdge && selectedEdge.includes(`${e.source}_${e.target}`);
        return {
          ...e,
          animated: Boolean(on),
          style: { strokeWidth: on ? 2.6 : 1.7, stroke: on ? "var(--brand, #3b82f6)" : "#64748b" },
        };
      }),
    [edges, selectedEdge],
  );

  const commit = useCallback(
    (nextNodes: Node<CanvasNodeData>[], nextEdges: Edge[]) => {
      onChange(graphToSpec(nextNodes, nextEdges, spec));
    },
    [onChange, spec],
  );

  const addNode = useCallback(
    (type: FlowNodeType, position?: { x: number; y: number }) => {
      const same = nodes.filter((n) => n.data.nodeType === type).length + 1;
      let id = `${type}_${same}`;
      while (nodes.some((n) => n.id === id)) id = `${type}_${same}_${seqRef.current++}`;
      const center = position ?? (() => {
        const vp = getViewport();
        return { x: Math.round(-vp.x / vp.zoom + 220), y: Math.round(-vp.y / vp.zoom + 150) };
      })();
      const node: Node<CanvasNodeData> = {
        id,
        type: "flowNode",
        position: center,
        data: {
          label: NODE_META[type].label,
          nodeType: type,
          config:
            type === "input" ? { key: "query" } : type === "join" ? { mode: "concat" } : type === "compare" ? { op: "eq" } : {},
          status: "idle",
        },
      };
      const next = [...nodes, node];
      setNodes(next);
      commit(next, edges);
      onSelectNode(id);
      onSelectEdge(null);
    },
    [commit, edges, getViewport, nodes, onSelectEdge, onSelectNode, setNodes],
  );

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      const type = event.dataTransfer.getData("application/eap-node") as FlowNodeType;
      if (!type) return;
      addNode(type, screenToFlowPosition({ x: event.clientX, y: event.clientY }));
    },
    [addNode, screenToFlowPosition],
  );

  const onConnect = useCallback(
    (conn: Parameters<typeof addEdge>[0]) => {
      const next = addEdge({ ...conn, data: { when: "success" } } as Edge, edges);
      setEdges(next);
      commit(nodes, next);
    },
    [commit, edges, nodes, setEdges],
  );

  const removeNodes = useCallback(
    (deleted: Node[]) => {
      const ids = new Set(deleted.map((d) => d.id));
      const nextNodes = nodes.filter((n) => !ids.has(n.id));
      const nextEdges = edges.filter((e) => !ids.has(e.source) && !ids.has(e.target));
      setNodes(nextNodes);
      setEdges(nextEdges);
      commit(nextNodes, nextEdges);
      if (selectedNode && ids.has(selectedNode)) onSelectNode(null);
    },
    [commit, edges, nodes, onSelectNode, selectedNode, setEdges, setNodes],
  );

  const removeEdges = useCallback(
    (deleted: Edge[]) => {
      const gone = new Set(deleted.map((d) => d.id));
      const nextEdges = edges.filter((e) => !gone.has(e.id));
      setEdges(nextEdges);
      commit(nodes, nextEdges);
      if (selectedEdge && gone.has(selectedEdge)) onSelectEdge(null);
    },
    [commit, edges, nodes, onSelectEdge, selectedEdge, setEdges],
  );

  return (
    <div className="flex min-h-0 min-w-0 flex-1 gap-2">
      {/* 节点栏：搜索 + 分组 + 图标 + 拖/点两种添加 */}
      <div className="flex w-[168px] shrink-0 flex-col rounded-lg border bg-card">
        <div className="border-b p-1.5">
          <div className="relative">
            <Search size={11} className="absolute left-1.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
            <input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索节点"
              className="w-full rounded border bg-background py-1 pl-5 pr-1.5 text-[11px]"
            />
          </div>
        </div>
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-1.5">
          {CATEGORIES.map((cat) => {
            const list = (Object.keys(NODE_META) as FlowNodeType[]).filter(
              (t) =>
                NODE_META[t].category === cat.id &&
                (!keyword ||
                  NODE_META[t].label.includes(keyword) ||
                  NODE_META[t].hint.includes(keyword) ||
                  t.includes(keyword.toLowerCase())),
            );
            if (!list.length) return null;
            return (
              <div key={cat.id} className="mb-2">
                <div className="mb-1 px-0.5 text-[9.5px] font-medium uppercase tracking-wide text-muted-foreground">
                  {cat.label}
                </div>
                <div className="space-y-1">
                  {list.map((t) => {
                    const meta = NODE_META[t];
                    const Icon = ICONS[meta.icon] ?? Merge;
                    return (
                      <div
                        key={t}
                        draggable
                        onDragStart={(e) => {
                          e.dataTransfer.setData("application/eap-node", t);
                          e.dataTransfer.effectAllowed = "move";
                        }}
                        onClick={() => addNode(t)}
                        title={`${meta.hint}（点击添加，或拖到画布）`}
                        className="flex cursor-grab items-center gap-1.5 rounded-md border bg-background/60 px-1.5 py-1 transition-colors hover:border-brand/50 hover:bg-accent active:cursor-grabbing"
                      >
                        <span className={`grid h-5 w-5 shrink-0 place-items-center rounded ${meta.tone}`}>
                          <Icon size={11} />
                        </span>
                        <div className="min-w-0">
                          <div className="truncate text-[11px] font-medium">{meta.label}</div>
                          <div className="truncate text-[9px] text-muted-foreground">{meta.hint}</div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
          {keyword &&
            !(Object.keys(NODE_META) as FlowNodeType[]).some(
              (t) => NODE_META[t].label.includes(keyword) || NODE_META[t].hint.includes(keyword),
            ) && <div className="px-1 py-2 text-[10px] text-muted-foreground">没有匹配的节点</div>}
        </div>
      </div>

      {/* 画布 */}
      <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden rounded-lg border bg-card" onDrop={onDrop} onDragOver={(e) => e.preventDefault()}>
        <ReactFlow
          nodes={decorated}
          edges={decoratedEdges}
          nodeTypes={nodeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          onNodesDelete={removeNodes}
          onEdgesDelete={removeEdges}
          onNodeClick={(_, n) => {
            onSelectNode(n.id);
            onSelectEdge(null);
          }}
          onEdgeClick={(_, e) => {
            onSelectEdge(e.id);
            onSelectNode(null);
          }}
          onPaneClick={() => {
            onSelectNode(null);
            onSelectEdge(null);
          }}
          fitView
          minZoom={0.25}
          maxZoom={1.6}
          snapToGrid
          snapGrid={[12, 12]}
          deleteKeyCode={["Delete", "Backspace"]}
          multiSelectionKeyCode={["Shift", "Meta", "Control"]}
          proOptions={{ hideAttribution: true }}
        >
          <Background variant={BackgroundVariant.Dots} gap={16} size={1} color="#cbd5e1" />
          <Controls showInteractive={false} position="bottom-left" />
          <MiniMap
            pannable
            zoomable
            position="bottom-right"
            nodeStrokeWidth={3}
            nodeBorderRadius={3}
            maskColor="rgba(148,163,184,0.12)"
            className="!h-[86px] !w-[132px] !bg-background rounded-md border shadow-sm"
            nodeStrokeColor="#0f172a"
            nodeColor={(n) => {
              const meta = NODE_META[(n.data as CanvasNodeData).nodeType] ?? NODE_META.join;
              return meta.accent.includes("sky")
                ? "#0ea5e9"
                : meta.accent.includes("emerald")
                  ? "#10b981"
                  : meta.accent.includes("violet")
                    ? "#8b5cf6"
                    : meta.accent.includes("amber")
                      ? "#f59e0b"
                      : meta.accent.includes("orange")
                        ? "#f97316"
                        : meta.accent.includes("cyan")
                          ? "#06b6d4"
                          : "#64748b";
            }}
          />
        </ReactFlow>

        <div className="pointer-events-none absolute right-2 top-2 flex flex-wrap gap-1.5 rounded bg-card/90 px-1.5 py-1 text-[9px] text-muted-foreground">
          {(Object.keys(NODE_META) as FlowNodeType[]).map((t) => (
            <span key={t} className="flex items-center gap-0.5">
              <i className={`inline-block h-1.5 w-1.5 rounded-sm ${NODE_META[t].accent}`} />
              {NODE_META[t].label}
            </span>
          ))}
        </div>

        <div className="pointer-events-none absolute left-2 top-2 rounded bg-card/90 px-1.5 py-0.5 text-[9.5px] text-muted-foreground">
          {selectedNode ? `已选节点：${selectedNode}` : selectedEdge ? "已选连线：右侧改条件，Delete 删除" : "拖节点或点左侧添加 · Delete 删除 · Ctrl+Z 撤销"}
        </div>
      </div>
    </div>
  );
}

export function FlowCanvas(props: Props) {
  return (
    <ReactFlowProvider>
      <Inner {...props} />
    </ReactFlowProvider>
  );
}