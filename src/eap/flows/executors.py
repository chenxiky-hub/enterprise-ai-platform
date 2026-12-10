"""节点执行器：把「Agent / 工具 / 汇聚 / 判断」接到真实运行时。

取舍：
  * **agent 节点用发布快照**，不用草稿——编排跑起来必须能复现，
    否则"昨天对今天错"时查不到当时用的提示词。
  * **tool 节点只走 MCP 网关**，不直连上游——权限、风险判定、写操作审批都在网关那层，
    绕过去等于把闸门拆了。
  * **判断节点不做表达式求值**（不用 eval）：只支持 contains/equals/gt/lt/not_empty 五种比较。
    图是人配的，但**配置的人不一定可信到可以执行任意代码**。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from ..observability.usage import cached_tokens_from_usage, estimate_tokens, record_usage
from ..settings import Settings
from .runner import NodeExecutor, RunContext


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _resolve_ref(path: str, upstream: dict[str, Any], run_input: dict[str, Any]) -> Any:
    """解析 "$node.field" / "$input.field" 这类引用。"""
    if not isinstance(path, str) or not path.startswith("$"):
        return path
    parts = path[1:].split(".")
    root = parts[0]
    cur: Any = run_input if root == "input" else upstream.get(root, {})
    for key in parts[1:]:
        if isinstance(cur, dict):
            cur = cur.get(key, "")
        elif isinstance(cur, list) and key.isdigit():
            idx = int(key)
            cur = cur[idx] if idx < len(cur) else ""
        else:
            return ""
    return cur


def _num(expr: Any, upstream: dict[str, Any], run_input: dict[str, Any]) -> float:
    """把 compare 的操作数解析成数字。

    刻意不用 eval：图是人配的，但"能配图的人"不等于"可以执行任意代码的人"。
    支持：数字 / "$node.field" / {"add|sub|max|min": [expr, ...]}
    """
    if isinstance(expr, bool):
        return 1.0 if expr else 0.0
    if isinstance(expr, (int, float)):
        return float(expr)
    if isinstance(expr, str):
        raw = _resolve_ref(expr, upstream, run_input) if expr.startswith("$") else expr
        if isinstance(raw, bool):
            return 1.0 if raw else 0.0
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0
    if isinstance(expr, dict) and "agg" in expr:
        # 跨行聚合：{"agg": {"ref": "$pick.data", "field": "order_qty", "op": "sum"}}
        # 必要性：一个采购单有 106 行明细，只取第 1 行去比"整单实收"必然算错
        cfg = expr["agg"] if isinstance(expr["agg"], dict) else {}
        rows = _resolve_ref(str(cfg.get("ref", "")), upstream, run_input)
        field = cfg.get("field")
        agg = str(cfg.get("op", "sum"))
        vals: list[float] = []
        if isinstance(rows, list):
            for item in rows:
                raw = item.get(field) if (field and isinstance(item, dict)) else item
                try:
                    vals.append(float(raw or 0))
                except (TypeError, ValueError):
                    vals.append(0.0)
        if agg == "max":
            return max(vals) if vals else 0.0
        if agg == "min":
            return min(vals) if vals else 0.0
        if agg == "count":
            return float(len(vals))
        return sum(vals)

    if isinstance(expr, dict):
        for op_name, args in expr.items():
            vals = [_num(a, upstream, run_input) for a in (args if isinstance(args, list) else [args])]
            if op_name == "add":
                return sum(vals)
            if op_name == "sub" and len(vals) >= 2:
                return vals[0] - sum(vals[1:])
            if op_name == "max":
                return max(vals) if vals else 0.0
            if op_name == "min":
                return min(vals) if vals else 0.0
    return 0.0


def _scalar(expr: Any, upstream: dict[str, Any], run_input: dict[str, Any]) -> Any:
    """compare 的 eq/ne 要按"原值"比较，但表达式必须求值。

    - "$ref"   → 取原值（布尔/字符串/数字都保留，found 不该被转成 1）
    - 表达式字典 → 求值成数字（否则 dict != 0 会永远 False，这是真机上踩到的）
    - 数字字符串 → 转数字（"1740" 与 1740 视为相等）
    """
    if isinstance(expr, str) and expr.startswith("$"):
        return _resolve_ref(expr, upstream, run_input)
    if isinstance(expr, dict):
        return _num(expr, upstream, run_input)
    if isinstance(expr, str):
        text = expr.strip()
        if text and (text.lstrip("-").isdigit() or (text.lstrip("-").replace(".", "", 1).isdigit())):
            return float(text)
        return expr
    return expr


_COMPARE = {
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
}


async def match_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
    """逐行核对：按对齐键把两边的数量比出来。

    为什么总量核对不够（真机需求）：
      一个采购单 106 行，总量对得上但"某行多发、另一行少发"会互相抵消，
      总量法查不出错发。逐行核对才能指出"哪个货品多了/少了/根本没发"。

    成败口径（刻意区分，业务含义不同）：
      over    超收：实收 > 应发        → 默认判不一致（几乎总是错）
      extra   错发：应发里没有这个货品  → 默认判不一致
      under   欠收：实收 < 应发        → 默认不判不一致（部分接收是常态，由状态节点配合）
      missing 完全未收（同 under 的一种）
    """
    cfg = node.get("config", {})
    tol = float(cfg.get("tolerance", 0) or 0)
    fail_on_under = bool(cfg.get("fail_on_under", False))
    fail_on_extra = bool(cfg.get("fail_on_extra", True))
    max_items = int(cfg.get("max_items", 8) or 8)

    def _side(spec_side: dict[str, Any]) -> dict[str, dict[str, Any]]:
        rows = _resolve_ref(str(spec_side.get("ref", "")), upstream, run_input)
        key_field = str(spec_side.get("key", ""))
        val_field = str(spec_side.get("value", ""))
        minus_field = spec_side.get("minus")
        label_field = spec_side.get("label")
        agg: dict[str, dict[str, Any]] = {}
        if not isinstance(rows, list):
            return agg
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get(key_field) or "")
            if not key:
                continue
            try:
                qty = float(row.get(val_field) or 0)
                if minus_field:
                    qty -= float(row.get(minus_field) or 0)
            except (TypeError, ValueError):
                qty = 0.0
            slot = agg.setdefault(key, {"qty": 0.0, "label": ""})
            slot["qty"] += qty
            if label_field and not slot["label"]:
                slot["label"] = str(row.get(label_field) or "")
        return agg

    left = _side(cfg.get("left") or {})
    right = _side(cfg.get("right") or {})

    over: list[dict[str, Any]] = []
    under: list[dict[str, Any]] = []
    extra: list[dict[str, Any]] = []
    ok_lines = 0

    for key, lv in left.items():
        need = lv["qty"]
        got = (right.get(key) or {}).get("qty", 0.0)
        delta = got - need
        item = {"key": key, "label": lv["label"] or key, "need": need, "got": got, "delta": round(delta, 4)}
        if delta > tol:
            over.append(item)
        elif delta < -tol:
            under.append(item)
            if abs(got) < 1e-9:
                item["missing"] = True
        else:
            ok_lines += 1

    for key, rv in right.items():
        if key not in left and rv["qty"] > tol:
            extra.append({"key": key, "label": rv["label"] or key, "got": rv["qty"]})

    failed = bool(over) or (fail_on_extra and bool(extra)) or (fail_on_under and bool(under))
    verdict = str(cfg.get("fail_verdict", "不一致")) if failed else str(cfg.get("ok_verdict", "一致"))
    return {
        "ok": not failed,
        "verdict": verdict,
        "rule": node.get("name") or node["id"],
        "summary": {
            "lines": len(left) + len(extra),
            "ok_lines": ok_lines,
            "over": len(over),
            "under": len(under),
            "extra": len(extra),
            "need_total": round(sum(v["qty"] for v in left.values()), 4),
            "got_total": round(sum(v["qty"] for v in right.values()), 4),
        },
        "over": over[:max_items],
        "under": under[:max_items],
        "extra": extra[:max_items],
        "detail": cfg.get("detail", ""),
        "branch": "false" if failed else "true",
    }


async def compare_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
    """确定性的判定节点：**结论由代码算，不由模型猜**。

    为什么需要它（真机教训）：同一份数据，模型两次给出相反的"一致/不一致"结论。
    数值对不对是事实判断，应该由代码做；模型只该负责把结论写成话。
    """
    cfg = node.get("config", {})
    op = str(cfg.get("op", "eq"))
    fn = _COMPARE.get(op)
    if fn is None:
        raise ValueError(f"compare 的 op 非法：{op}")

    if op in ("eq", "ne"):
        left, right = _scalar(cfg.get("left"), upstream, run_input), _scalar(cfg.get("right"), upstream, run_input)
    else:
        left, right = _num(cfg.get("left"), upstream, run_input), _num(cfg.get("right"), upstream, run_input)

    try:
        ok = bool(fn(left, right))
    except TypeError:
        ok = False
    verdict = str(cfg.get("ok_verdict", "一致")) if ok else str(cfg.get("fail_verdict", "不一致"))
    return {
        "ok": ok,
        "verdict": verdict,
        "rule": node.get("name") or node["id"],
        "left": left,
        "right": right,
        "op": op,
        "delta": (left - right) if isinstance(left, (int, float)) and isinstance(right, (int, float)) else None,
        "detail": cfg.get("detail", ""),
        "branch": "true" if ok else "false",
    }


def _subst(value: Any, upstream: dict[str, Any], run_input: dict[str, Any]) -> Any:
    """递归替换参数里的 $ 引用。

    只处理一层是不够的：`{"order_nos": ["$q.value"]}` 是最常见的写法，
    数组里的引用不替换，工具就会收到字面量 "$q.value" 并返回空结果。
    """
    if isinstance(value, str):
        return _resolve_ref(value, upstream, run_input)
    if isinstance(value, list):
        return [_subst(v, upstream, run_input) for v in value]
    if isinstance(value, dict):
        return {k: _subst(v, upstream, run_input) for k, v in value.items()}
    return value


async def input_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
    """输入节点：可选用正则从自由文本里抽规范标识。

    为什么需要 extract（真机事故）：
      用户输入「采购单 PO202609210019 到哪了」，节点把整句当单号透传给 IFS，
      工具返回 found=false，结论变成"单号不存在"——参数非法被伪装成业务结论。
      宁可在这里失败并说清原因，也不要让错误参数污染下游判定。
    """
    cfg = node.get("config", {})
    key = cfg.get("key", "query")
    raw = run_input.get(key, "")
    pattern = cfg.get("extract")
    if pattern:
        m = re.search(str(pattern), str(raw))
        if not m:
            raise ValueError(f"输入里没有找到符合 {pattern} 的内容（收到：{str(raw)[:60]!r}）")
        return {"value": m.group(0), "input": run_input, "extracted_from": str(raw)[:120]}
    return {"value": raw, "input": run_input}


async def join_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
    cfg = node.get("config", {})
    mode = cfg.get("mode", "concat")
    items = [(k, v) for k, v in upstream.items() if v]
    if not items:
        return {"text": "", "parts": {}}
    if mode == "first":
        k, v = items[0]
        return {"text": _as_text(v.get("text") or v.get("answer") or v), "source": k, "parts": dict(items)}
    if mode == "verdict":
        broken = [
            (k, v.get("__status__"))
            for k, v in upstream.items()
            if isinstance(v, dict) and v.get("__status__") in ("failed", "skipped")
        ]
        if broken:  # 只统计 failed/skipped；gated 是"按设计不做这项检查"
            # 有检查压根没跑：结论只能是"无法判定"，不能默认"一致"
            return {
                "verdict": "无法判定",
                "ok": False,
                "reason": "以下节点未成功：" + "、".join(f"{k}({st})" for k, st in broken),
                "failed": [],
                "checks": [],
            }
        checks = [v for _, v in items if isinstance(v, dict) and "ok" in v]
        if not checks:
            return {"verdict": "无判定", "ok": False, "failed": [], "checks": []}
        failed = [c for c in checks if not c.get("ok")]
        return {
            "verdict": "不一致" if failed else "一致",
            "ok": not failed,
            "failed": [
                {"rule": c.get("rule"), "left": c.get("left"), "right": c.get("right"), "op": c.get("op")}
                for c in failed
            ],
            "checks": checks,
        }
    if mode == "summary":
        text = "\n\n".join(f"【{k}】{_as_text(v.get('text') or v.get('answer') or v)}" for k, v in items)
        return {"text": text, "parts": dict(items)}
    text = "\n\n".join(_as_text(v.get("text") or v.get("answer") or v) for _, v in items)
    return {"text": text, "parts": dict(items)}


async def condition_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
    cfg = node.get("config", {})
    left = _resolve_ref(cfg.get("left", ""), upstream, run_input)
    right = cfg.get("right", "")
    op = cfg.get("op", "not_empty")
    result = False
    if op == "not_empty":
        result = bool(_as_text(left).strip())
    elif op == "contains":
        result = str(right) in _as_text(left)
    elif op == "equals":
        result = _as_text(left).strip() == str(right).strip()
    elif op in ("gt", "lt"):
        try:
            result = float(left) > float(right) if op == "gt" else float(left) < float(right)
        except (TypeError, ValueError):
            result = False
    return {"branch": "true" if result else "false", "left": _as_text(left)[:200], "op": op, "right": right}


async def approval_executor(
    node: dict[str, Any],
    upstream: dict[str, Any],
    run_input: dict[str, Any],
    ctx: Any,
) -> dict[str, Any]:
    """人工卡点：在这里暂停整张图，等审批通过后再继续。

    为什么不是"记录一条待审、然后照常往下跑"：
        那样审批只是留痕，闸门没有真正关住——用户要的是"没批过就不许跑"。

    实现要点：
        · interrupt() 会把图状态写进 checkpointer 并抛出 GraphInterrupt；
          服务层的 exception handler 必须放行（我们已在 graph_runner 里显式 re-raise）
        · 恢复时 interrupt() 的返回值 = 审批决定（Command(resume=...) 传进来的那个）
        · 节点输出里保留 by/note/at：后面写操作要能回答"谁批的"
    """
    from langgraph.types import interrupt

    cfg = node.get("config") or {}
    decision = interrupt(
        {
            "node_id": node.get("id"),
            "title": cfg.get("title") or "需要人工确认",
            "reason": cfg.get("reason") or "",
            "run_id": ctx.run_id,
            "trace_id": ctx.trace_id,
        }
    )
    if not isinstance(decision, dict):
        decision = {"approved": bool(decision)}
    approved = bool(decision.get("approved"))
    out = {
        "approved": approved,
        "by": decision.get("by") or "",
        "note": decision.get("note") or "",
    }
    if not approved:
        # 驳回：让下游按"失败"处理（skipped），而不是带着未授权继续跑
        raise RuntimeError(f"人工审批未通过：{decision.get('note') or '未填写原因'}")
    return out


def build_executors(settings: Settings, sm) -> dict[str, NodeExecutor]:
    """生产执行器集合。测试可以传入自己的 stub，不走这里。"""

    async def tool_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
        from ..chat.toolbox import ToolBox

        cfg = node.get("config", {})
        tool = cfg.get("tool", "")
        if not tool:
            raise ValueError(f"节点 {node['id']} 缺少 config.tool")
        # 参数支持引用上游输出：{"batch_no": "$b1.result.batch_no"}
        args = _subst(cfg.get("args") or {}, upstream, run_input)
        box = ToolBox(settings.chat.tool_gateway_url, timeout_s=settings.chat.tool_timeout_s)
        data = await box.invoke(tool, args, ctx.authorization, session_id="", run_id=ctx.run_id)
        if isinstance(data, dict) and data.get("ok") is False:
            err = data.get("error") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            code = err.get("code") if isinstance(err, dict) else ""
            raise RuntimeError(f"工具执行失败（{code}）：{msg or '未返回原因'}")

        # 扁平化：网关返回 {tool, ok, result:{ok, count, data, ...}}，
        # 直接透传会让图里写 $st.result.result.data.0.found 这种反直觉路径。
        # 这里把内层字段提到顶层，图里就是 $st.data.0.found / $recv.received_total。
        inner = (data or {}).get("result")
        flat = dict(inner) if isinstance(inner, dict) else {}
        flat["tool"] = tool
        flat["ok"] = True
        return flat

    async def agent_executor(node, upstream, run_input, ctx: RunContext) -> dict[str, Any]:
        from ..agents.versioning import published_snapshot
        from ..chat.provider import build_provider_for
        from ..chat.registry import load_registry

        cfg = node.get("config", {})
        agent_name = cfg.get("agent", "")
        if not agent_name:
            raise ValueError(f"节点 {node['id']} 缺少 config.agent")

        # 用**发布快照**而不是当前草稿：运行要可复现
        async with sm() as _s:
            snapshot, version = await published_snapshot(_s, agent_name)
        if snapshot is None:
            raise ValueError(f"Agent「{agent_name}」没有已发布版本，无法参与编排")

        template = cfg.get("prompt") or "{input}"
        user_text = template
        for key in ("input",):
            user_text = user_text.replace("{" + key + "}", _as_text(run_input.get("query", "")))
        for k, v in upstream.items():
            user_text = user_text.replace("{" + k + "}", _as_text(v.get("text") or v.get("answer") or v))
        if "{upstream}" in user_text:
            user_text = user_text.replace(
                "{upstream}", "\n\n".join(_as_text(v.get("text") or v.get("answer") or v) for v in upstream.values())
            )

        registry = await load_registry(sm, settings)
        # 节点可指定模型：不指定就用注册表默认（可能是 reasoner，慢且会输出思考过程）
        model_id = cfg.get("model") or snapshot.get("model") or registry.default_id
        spec, vendor = registry.resolve(model_id)
        provider = build_provider_for(settings, vendor)
        messages = [
            {"role": "system", "content": snapshot.get("prompt") or snapshot.get("system_prompt") or ""},
            {"role": "user", "content": user_text},
        ]
        buf: list[str] = []
        usage: dict[str, Any] | None = None
        t0 = time.monotonic()
        async for ch in provider.stream(messages=messages, model=spec.model):
            kind = getattr(ch, "kind", "text")
            # 用量分片必须单独接住：编排里的模型调用同样花钱，
            # 漏了它就会出现"跑了模型但账单里没有这笔"（真机上确认过）
            if kind == "usage":
                usage = getattr(ch, "usage", None) or usage
                continue
            # 只收 kind=="text"：reasoning 分片是模型的思考过程，
            # 混进答案会让"输出"看起来像内心独白（真机上确实发生过）
            if kind != "text":
                continue
            piece = getattr(ch, "text", "") or getattr(ch, "delta", "")
            if piece:
                buf.append(piece)
        answer = "".join(buf)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        prompt_tokens = int((usage or {}).get("prompt_tokens") or 0)
        completion_tokens = int((usage or {}).get("completion_tokens") or 0)
        estimated = False
        if prompt_tokens == 0 and completion_tokens == 0:
            # 上游没回 usage（部分兼容层会省略）→ 估算，并标记 estimated 以便对账时区分
            prompt_tokens = estimate_tokens("".join(str(m.get("content", "")) for m in messages))
            completion_tokens = estimate_tokens(answer)
            estimated = True

        await record_usage(
            sm,
            user_id=ctx.user_id,
            source="flow",
            entry=f"node:{node['id']}",
            agent=agent_name,
            agent_version=version,
            model_id=model_id,
            vendor=getattr(vendor, "name", str(vendor)),
            model_name=spec.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens_from_usage(usage, prompt_tokens),
            estimated=estimated,
            latency_ms=elapsed_ms,
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
            # 编排必须记账：写不进去就让节点失败，而不是"跑成功了但账单里没有"
            strict=True,
        )
        return {
            "answer": answer,
            "text": answer,
            "agent": agent_name,
            "version": version,
            "model": spec.model,
            "tokens": prompt_tokens + completion_tokens,
            "estimated": estimated,
        }

    return {
        "input": input_executor,
        "join": join_executor,
        "condition": condition_executor,
        "compare": compare_executor,
        "match": match_executor,
        "tool": tool_executor,
        "agent": agent_executor,
        "approval": approval_executor,
    }
