"""编排图规格：定义、校验、分层。

三条硬规则（写在这里，是因为它们决定了这套东西能不能信）：

1. **必须是有向无环图**。有环意味着"等上游永远等不到"，运行时会死锁；
   在保存时就拒绝，而不是等运行时超时。
2. **节点 id 全局唯一、边只能指向存在的节点**。图是人手写的，
   打错一个字就少一条边，运行时才发现就太晚了。
3. **限额是规格的一部分**：节点数、并发、总时长都写在图里，
   而不是靠运行环境兜底——同一张图在哪跑都一样。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

NodeType = Literal["agent", "tool", "join", "condition", "compare", "match", "input", "approval"]
EdgeWhen = Literal["always", "success", "failure", "true", "false"]

# 硬上限：编排图很容易画成 50 个节点的大网，跑起来才知道收不住
MAX_NODES = 16
MAX_CONCURRENCY = 6
MAX_SECONDS = 120.0


class NodeSpec(BaseModel):
    id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")
    type: NodeType
    name: str = Field("", max_length=64)
    # agent: {"agent": "<agent def name>", "prompt": "可选模板"}
    # tool:  {"tool": "ifs.pickup_query", "args": {...}}
    # join:    {"mode": "concat|first|summary|verdict"}
    # condition: {"left": "$node", "op": "contains", "right": "..."}
    # compare: {"left": <num-expr>, "op": "gt|gte|lt|lte|eq|ne", "right": <num-expr>,
    #           "ok_verdict": "一致", "fail_verdict": "不一致"}
    # match:   逐行核对：{"left": {"ref","key","value","minus","label"},
    #                     "right": {"ref","key","value","minus"},
    #                     "tolerance": 0, "fail_on_under": false, "fail_on_extra": true}
    config: dict[str, Any] = Field(default_factory=dict)
    # 画布坐标：前端拖拽后需要持久化，否则每次打开都重排
    ui: dict[str, float] = Field(default_factory=dict)


class EdgeSpec(BaseModel):
    source: str = Field(min_length=1, max_length=32)
    target: str = Field(min_length=1, max_length=32)
    when: EdgeWhen = "success"


class Limits(BaseModel):
    max_nodes: int = Field(MAX_NODES, ge=1, le=MAX_NODES)
    max_concurrency: int = Field(2, ge=1, le=MAX_CONCURRENCY)
    max_seconds: float = Field(60.0, ge=1.0, le=MAX_SECONDS)


class FlowSpec(BaseModel):
    nodes: list[NodeSpec] = Field(min_length=1)
    edges: list[EdgeSpec] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)
    # 有多个出口时指定哪个是最终结果；留空则取所有无出边的节点
    output: str = ""

    @field_validator("nodes")
    @classmethod
    def _unique_ids(cls, nodes: list[NodeSpec]) -> list[NodeSpec]:
        seen: set[str] = set()
        for n in nodes:
            if n.id in seen:
                raise ValueError(f"节点 id 重复：{n.id}")
            seen.add(n.id)
        return nodes

    @model_validator(mode="after")
    def _check_graph(self) -> FlowSpec:
        ids = {n.id for n in self.nodes}
        if len(ids) > self.limits.max_nodes:
            raise ValueError(f"节点数 {len(ids)} 超过上限 {self.limits.max_nodes}")

        for e in self.edges:
            if e.source not in ids:
                raise ValueError(f"边的起点不存在：{e.source}")
            if e.target not in ids:
                raise ValueError(f"边的终点不存在：{e.target}")
            if e.source == e.target:
                raise ValueError(f"不能自环：{e.source}")

        if self.output and self.output not in ids:
            raise ValueError(f"output 指向不存在的节点：{self.output}")

        # 环检测：Kahn 拓扑排序，排不完就是有环
        indeg = {i: 0 for i in ids}
        adj: dict[str, list[str]] = {i: [] for i in ids}
        for e in self.edges:
            indeg[e.target] += 1
            adj[e.source].append(e.target)
        queue = [i for i, d in indeg.items() if d == 0]
        seen = 0
        while queue:
            cur = queue.pop()
            seen += 1
            for nxt in adj[cur]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    queue.append(nxt)
        if seen != len(ids):
            raise ValueError("检测到环：编排图必须是有向无环图（DAG）")

        return self


def layers(spec: FlowSpec | dict[str, Any]) -> list[list[str]]:
    """按拓扑层分组：同一层内可以并行执行。

    为什么按层而不是逐节点调度：层是"并发边界"，实现简单、结果确定，
    也能直接告诉使用者"这一步等的是哪几步"。
    """
    if not isinstance(spec, dict):
        spec = spec.model_dump()
    nodes = [n["id"] for n in spec["nodes"]]
    indeg = {n: 0 for n in nodes}
    adj: dict[str, list[str]] = {n: [] for n in nodes}
    for e in spec.get("edges", []):
        indeg[e["target"]] += 1
        adj[e["source"]].append(e["target"])

    out: list[list[str]] = []
    current = sorted([n for n, d in indeg.items() if d == 0])
    while current:
        out.append(current)
        nxt: list[str] = []
        for n in current:
            for m in adj[n]:
                indeg[m] -= 1
                if indeg[m] == 0:
                    nxt.append(m)
        current = sorted(nxt)
    return out


def parse_spec(raw: dict[str, Any], *, strict: bool = True) -> FlowSpec:
    """外部 JSON → 校验后的规格。

    strict=True（发布）：要求图可运行——无孤立节点、compare/match 配置齐全。
    strict=False（存草稿）：只查结构（id 唯一、边指向存在的节点、无环、限额），
        因为建图过程中必然存在"刚拖进来还没连线"的孤立节点。
        如果草稿也按发布标准校验，用户连保存都做不到（真机上撞到了）。
    """
    try:
        spec = FlowSpec.model_validate(raw)
        if not strict:
            return spec
        _check_runnable(spec)
        return spec
    except Exception as exc:
        # pydantic 的默认消息是 "1 validation error for FlowSpec" + 一堆上下文，
        # 直接把 errors()[0].msg 抬出来，界面上才看得懂"到底哪条错了"
        msg = str(exc).splitlines()[0]
        try:
            errors = exc.errors()  # type: ignore[attr-defined]
            if errors:
                msg = str(errors[0].get("msg") or msg).replace("Value error, ", "")
        except Exception:  # noqa: S110 - 取不到结构化错误就用原始消息，不影响拦截
            pass
        raise ValueError(msg) from exc


def summarize(spec: dict[str, Any]) -> dict[str, Any]:
    """给列表页用的轻量摘要：不返回整张图。"""
    ls = layers(spec)
    counts: dict[str, int] = {}
    for n in spec.get("nodes", []):
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    return {
        "nodes": len(spec.get("nodes", [])),
        "edges": len(spec.get("edges", [])),
        "layers": len(ls),
        "max_parallel": max((len(x) for x in ls), default=0),
        "by_type": counts,
    }


def _check_runnable(spec: FlowSpec) -> None:
    """发布前检查：图必须是一张"能跑"的图，而不是半成品。"""
    ids = {n.id for n in spec.nodes}

    for n in spec.nodes:
        cfg = n.config or {}
        if n.type == "compare":
            op = str(cfg.get("op", ""))
            if op not in {"gt", "gte", "lt", "lte", "eq", "ne"}:
                raise ValueError(f"compare 节点 {n.id} 的 op 非法：{op!r}（只允许 gt/gte/lt/lte/eq/ne）")
            if "left" not in cfg or "right" not in cfg:
                raise ValueError(f"compare 节点 {n.id} 必须同时提供 left 与 right")
        if n.type == "match":
            for side in ("left", "right"):
                side_cfg = cfg.get(side)
                if not isinstance(side_cfg, dict) or not side_cfg.get("ref") or not side_cfg.get("key"):
                    raise ValueError(f"match 节点 {n.id} 的 {side} 必须提供 ref 与 key")
                if not side_cfg.get("value"):
                    raise ValueError(f"match 节点 {n.id} 的 {side} 必须提供 value（要比对的数值字段）")
        if n.type == "tool" and not cfg.get("tool"):
            raise ValueError(f"工具节点 {n.id} 还没选工具")
        if n.type == "agent" and not cfg.get("agent"):
            raise ValueError(f"Agent 节点 {n.id} 还没选 Agent")

    has_edge = {e.source for e in spec.edges} | {e.target for e in spec.edges}
    lonely = ids - has_edge
    if lonely and len(ids) > 1:
        raise ValueError(f"存在孤立节点（没有任何连线）：{', '.join(sorted(lonely))}")
