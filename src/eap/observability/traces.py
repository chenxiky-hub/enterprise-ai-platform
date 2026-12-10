"""链路追踪：按 trace_id 把一次请求的全程串起来。

**为什么不建 trace 表**：trace_id 已经贯穿 `llm_usage` / `audit_logs` / `runs` /
`run_steps`，再存一份等于双写，且必然与事实表不一致（事实表有独立事务）。
这里做的是**读时聚合**：事实表是唯一真相，链路视图只是它的一个投影。

一次请求会落成这几层：
    应用层  audit_logs(kind=chat.turn / tool.call)      ← 谁、做了什么
    模型层  llm_usage                                   ← 调了哪个模型、多少 token、多久
    执行层  runs + run_steps                            ← 多 Agent 的计划与分工（如有）
    会话层  sessions + messages                         ← 这段对话的上下文
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, and_, func, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import (
    AuditLog,
    ExternalSpan,
    LlmContent,
    LlmUsage,
    Message,
    Run,
    RunStep,
    Session,
)

# 事件类型的展示名与层级。没登记的类型归到 "其他"，不丢信息。
_KIND_META: dict[str, tuple[str, str]] = {
    "chat.turn": ("会话", "用户发起一轮对话"),
    "tool.call": ("工具", "模型调用工具"),
    "tool.denied": ("工具", "工具调用被拒绝"),
    "auth.login": ("认证", "登录成功"),
    "auth.fail": ("认证", "登录失败"),
    "dingtalk.sync": ("同步", "钉钉通讯录同步"),
}


def _iso(dt: datetime | None) -> str:
    if not dt:
        return ""
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


def _kind_meta(kind: str) -> tuple[str, str]:
    return _KIND_META.get(kind, ("其他", kind))


def _status_of(kind: str, outcome: str) -> str:
    if outcome in ("error", "denied", "fail"):
        return "error"
    return "ok"


async def list_traces(
    session: AsyncSession,
    *,
    days: int = 7,
    limit: int = 50,
    only_error: bool = False,
) -> list[dict[str, Any]]:
    """最近的链路列表：一条 = 一个 trace_id 的全部活动。"""
    items = await collect_traces(session, days=days, only_error=only_error)
    return items[:limit]


def _in(tids: list[str] | None, col: Any) -> list[Any]:
    """tids 为空表示"不限制"（全量路径）；非空时生成 IN 条件。"""
    return [col.in_(tids)] if tids else []


def _ns_to_datetime(session: AsyncSession, col: Any) -> Any:
    """把"纳秒时间戳"转成 datetime 的方言函数。

    外部 span 存的是 start_ns（纳秒），内部三张表存的是 datetime；
    游标排序要求两者可比，所以这里按方言转换：
      MySQL  → FROM_UNIXTIME(秒)
      SQLite → datetime(秒, 'unixepoch')
    """
    seconds = col / 1000000000
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        return func.datetime(seconds, "unixepoch")
    return func.from_unixtime(seconds)


def _trace_id_sources(session: AsyncSession, since: datetime) -> list[Any]:
    """参与"链路列表"的四个来源：模型用量、审计、Run、外部 span。

    每条都要带 (tid, ts)：ts 用来做"最近活动"排序与游标分页，
    少了它就没法在 SQL 侧排序（只能全量拉回 Python，正是要修的问题）。
    """
    ns = int(since.timestamp() * 1e9)
    ext_ts = _ns_to_datetime(session, ExternalSpan.start_ns)
    return [
        select(LlmUsage.trace_id.label("tid"), LlmUsage.created_at.label("ts")).where(
            LlmUsage.created_at >= since, LlmUsage.trace_id != ""
        ),
        select(AuditLog.trace_id.label("tid"), AuditLog.ts.label("ts")).where(
            AuditLog.ts >= since, AuditLog.trace_id != ""
        ),
        select(Run.trace_id.label("tid"), Run.started_at.label("ts")).where(
            Run.started_at >= since, Run.trace_id != ""
        ),
        select(ExternalSpan.trace_id.label("tid"), ext_ts.label("ts")).where(
            ExternalSpan.start_ns >= ns, ExternalSpan.source != "dify-nodes"
        ),
    ]


async def count_traces(session: AsyncSession, *, days: int = 7) -> int:
    """窗口内的链路总数（SQL 侧 UNION 去重计数，不拉明细）。"""
    since = datetime.now(UTC) - timedelta(days=days)
    unioned = union_all(*_trace_id_sources(session, since)).subquery()
    distinct_ids = select(unioned.c.tid).distinct().subquery()
    total = await session.execute(select(func.count()).select_from(distinct_ids))
    return int(total.scalar() or 0)


async def page_trace_ids(
    session: AsyncSession,
    *,
    days: int = 7,
    limit: int = 50,
    before: datetime | None = None,
    before_id: str = "",
) -> list[tuple[str, datetime]]:
    """取一页 trace_id（按"最近活动时间"倒序）。

    用**游标（before）**而不是 offset：翻页期间新链路进来时，
    offset 会让同一条在第二页再出现一次（前端看到的就是重复行）。
    游标以"上一页最后一条的时间"为界，天然不会重复。
    """
    since = datetime.now(UTC) - timedelta(days=days)
    unioned = union_all(*_trace_id_sources(session, since)).subquery()
    last_ts = func.max(unioned.c.ts).label("last_ts")
    q = select(unioned.c.tid, last_ts).group_by(unioned.c.tid)
    if before is not None:
        # 复合游标：同一时刻可能有多条链路，只按时间会把"边界上的其他条"永久跳过
        if before_id:
            q = q.having(or_(last_ts < before, and_(last_ts == before, unioned.c.tid < before_id)))
        else:
            q = q.having(last_ts < before)
    q = q.order_by(last_ts.desc(), unioned.c.tid.desc()).limit(limit)
    rows = (await session.execute(q)).all()
    return [(r.tid, r.last_ts) for r in rows]


async def paged_traces_cursor(
    session: AsyncSession,
    *,
    days: int = 7,
    limit: int = 50,
    before: datetime | None = None,
    before_id: str = "",
) -> tuple[list[dict[str, Any]], int, datetime | None, str]:
    """游标分页：先 SQL 选 id，再只聚合这一页的明细。"""
    page = await page_trace_ids(session, days=days, limit=limit, before=before, before_id=before_id)
    if not page:
        return [], await count_traces(session, days=days), None, ""
    ids = [tid for tid, _ts in page]
    items = await collect_traces(session, days=days, tids=ids)
    order = {tid: i for i, tid in enumerate(ids)}
    items.sort(key=lambda x: order.get(x["trace_id"], 10**6))
    next_before = page[-1][1] if len(page) == limit else None
    next_id = page[-1][0] if len(page) == limit else ""
    return items, await count_traces(session, days=days), next_before, next_id


async def paged_traces(
    session: AsyncSession,
    *,
    days: int = 7,
    limit: int = 50,
    offset: int = 0,
    only_error: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """分页取链路，并返回窗口内的**真实总数**。

    为什么不能只返回本页条数：界面标题写"链路 50 条"，看起来像"一共只有 50 条"，
    实际是"每页 50 条"。总数和当前页必须分开告诉用户，否则会误判"数据丢了"。
    """
    items = await collect_traces(session, days=days, only_error=only_error)
    total = len(items)
    return items[offset : offset + limit], total


async def collect_traces(
    session: AsyncSession,
    *,
    days: int = 7,
    only_error: bool = False,
    tids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """窗口内链路（按开始时间倒序）。

    tids 不为空时只聚合这些 trace——分页路径用它在 SQL 侧先选出本页的 id，
    明细查询就能带上 `trace_id IN (...)`，不必把整个窗口的明细都拉进内存。
    """
    since = datetime.now(UTC) - timedelta(days=days)

    usage_rows = (
        await session.execute(
            select(
                LlmUsage.trace_id,
                func.count().label("calls"),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0).label("tokens"),
                func.min(LlmUsage.created_at).label("t0"),
                func.max(LlmUsage.created_at).label("t1"),
                func.max(LlmUsage.session_id).label("session_id"),
                func.max(LlmUsage.user_id).label("user_id"),
                func.max(LlmUsage.entry).label("entry"),
                func.max(LlmUsage.model_id).label("model"),
                func.max(LlmUsage.status).label("status"),
            )
            .where(LlmUsage.created_at >= since, LlmUsage.trace_id != "", *_in(tids, LlmUsage.trace_id))
            .group_by(LlmUsage.trace_id)
        )
    ).all()

    audit_rows = (
        await session.execute(
            select(
                AuditLog.trace_id,
                func.count().label("events"),
                func.min(AuditLog.ts).label("t0"),
                func.max(AuditLog.ts).label("t1"),
                func.max(AuditLog.actor).label("actor"),
                func.max(AuditLog.kind).label("kind"),
            )
            .where(AuditLog.ts >= since, AuditLog.trace_id != "", *_in(tids, AuditLog.trace_id))
            .group_by(AuditLog.trace_id)
        )
    ).all()

    err_rows = (
        await session.execute(
            select(AuditLog.trace_id, func.count().label("bad"))
            .where(
                AuditLog.ts >= since,
                AuditLog.trace_id != "",
                AuditLog.outcome.in_(("error", "denied", "fail")),
                *_in(tids, AuditLog.trace_id),
            )
            .group_by(AuditLog.trace_id)
        )
    ).all()

    run_rows = (
        await session.execute(
            select(Run.trace_id, func.count().label("runs"), func.max(Run.status).label("rstatus"))
            .where(Run.started_at >= since, Run.trace_id != "", *_in(tids, Run.trace_id))
            .group_by(Run.trace_id)
        )
    ).all()

    merged: dict[str, dict[str, Any]] = {}

    def bucket(tid: str) -> dict[str, Any]:
        return merged.setdefault(
            tid,
            {
                "trace_id": tid,
                "calls": 0,
                "tokens": 0,
                "events": 0,
                "runs": 0,
                "status": "ok",
                "session_id": "",
                "user_id": "",
                "entry": "",
                "model": "",
                "t0": None,
                "t1": None,
                "kinds": "",
            },
        )

    for r in usage_rows:
        b = bucket(r.trace_id)
        b["calls"] = int(r.calls)
        b["tokens"] = int(r.tokens)
        b["session_id"] = r.session_id or b["session_id"]
        b["user_id"] = r.user_id or b["user_id"]
        b["entry"] = r.entry or b["entry"]
        b["model"] = r.model or b["model"]
        b["t0"], b["t1"] = r.t0, r.t1
        if (r.status or "") not in ("ok", ""):
            b["status"] = "error"

    for r in audit_rows:
        b = bucket(r.trace_id)
        b["events"] = int(r.events)
        b["kinds"] = r.kind or b["kinds"]
        b["user_id"] = b["user_id"] or (r.actor or "")
        b["t0"] = min([x for x in (b["t0"], r.t0) if x], default=None)
        b["t1"] = max([x for x in (b["t1"], r.t1) if x], default=None)

    for r in err_rows:
        bucket(r.trace_id)["status"] = "error"

    for r in run_rows:
        b = bucket(r.trace_id)
        b["runs"] = int(r.runs)
        if (r.rstatus or "") not in ("succeeded", "ok", ""):
            b["status"] = "error"

    items = []
    for b in merged.values():
        dur = 0
        if b["t0"] and b["t1"]:
            dur = int((b["t1"] - b["t0"]).total_seconds() * 1000)
        items.append(
            {
                "trace_id": b["trace_id"],
                "started_at": _iso(b["t0"]),
                "ended_at": _iso(b["t1"]),
                "duration_ms": dur,
                "status": b["status"],
                "user_id": b["user_id"],
                "session_id": b["session_id"],
                "entry": b["entry"],
                "model": b["model"],
                "model_calls": b["calls"],
                "tokens": b["tokens"],
                "events": b["events"],
                "runs": b["runs"],
                "main_kind": b["kinds"],
            }
        )

    # 外部系统（Dify 等）推来的链路：与我们自己的 trace 是两套 id，
    # 但它们也是"一次执行"，摆在同一个列表里才有意义。
    ext_rows = (
        await session.execute(
            select(
                ExternalSpan.trace_id,
                ExternalSpan.source,
                ExternalSpan.service,
                func.min(ExternalSpan.start_ns).label("t0"),
                func.max(ExternalSpan.end_ns).label("t1"),
                func.count().label("spans"),
                func.sum(func.cast(ExternalSpan.status == "error", Integer)).label("bad"),
            )
            .where(
                ExternalSpan.start_ns >= int(since.timestamp() * 1e9),
                # 回填的节点属于某条已有链路，不能在列表里再算一条
                ExternalSpan.source != "dify-nodes",
                *_in(tids, ExternalSpan.trace_id),
            )
            .group_by(ExternalSpan.trace_id, ExternalSpan.source, ExternalSpan.service)
        )
    ).all()
    for r in ext_rows:
        t0 = datetime.fromtimestamp((r.t0 or 0) / 1e9, UTC) if r.t0 else None
        t1 = datetime.fromtimestamp((r.t1 or 0) / 1e9, UTC) if r.t1 else None
        items.append(
            {
                "trace_id": r.trace_id,
                "started_at": _iso(t0),
                "ended_at": _iso(t1),
                "duration_ms": int(((r.t1 or 0) - (r.t0 or 0)) / 1e6),
                "status": "error" if (r.bad or 0) else "ok",
                "user_id": "",
                "session_id": "",
                "entry": f"{r.source}-otel",
                "model": "",
                "model_calls": 0,
                "tokens": 0,
                "events": int(r.spans or 0),
                "runs": 0,
                "main_kind": r.service or "",
                "external": True,
            }
        )

    if only_error:
        items = [i for i in items if i["status"] == "error"]
    items.sort(key=lambda i: i["started_at"], reverse=True)
    return items


async def resolve_trace_id(session: AsyncSession, trace_id: str) -> str:
    """把可能被截断的 trace_id 还原成完整值。

    为什么需要：界面上长 id 会省略显示，人工复制常拿到前 16 位；
    按完整 id 精确查询会返回"空链路"，看起来像"日志丢了"（用户就是这么踩到的）。
    """
    key = (trace_id or "").strip()
    if len(key) >= 32:
        return key
    for col in (AuditLog.trace_id, LlmUsage.trace_id):
        found = (
            await session.execute(select(col).where(col.like(f"{key}%")).order_by(col.desc()).limit(1))
        ).scalar_one_or_none()
        if found:
            return str(found)
    return key


async def trace_detail(session: AsyncSession, trace_id: str, *, with_content: bool = False) -> dict[str, Any]:
    """单个链路的完整时间线：应用层 → 模型层 → 执行层 → 会话层。"""
    spans: list[dict[str, Any]] = []
    trace_id = await resolve_trace_id(session, trace_id)

    # ① 模型调用
    usages = (
        (await session.execute(select(LlmUsage).where(LlmUsage.trace_id == trace_id).order_by(LlmUsage.created_at)))
        .scalars()
        .all()
    )

    session_ids: set[str] = set()
    user_id = ""
    for u in usages:
        session_ids.add(u.session_id or "")
        user_id = user_id or u.user_id
        spans.append(
            {
                "layer": "模型",
                "at": _iso(u.created_at),
                "title": f"{u.model_id}（{u.entry}）",
                "status": "ok" if (u.status or "ok") == "ok" else "error",
                "duration_ms": int(u.latency_ms or 0),
                "tokens": int(u.total_tokens or 0),
                "detail": {
                    "模型": u.model_id,
                    "厂商": u.vendor,
                    "入口": u.entry,
                    "来源": u.source,
                    "客户端": u.client,
                    "prompt": u.prompt_tokens,
                    "completion": u.completion_tokens,
                    "是否估算": bool(u.estimated),
                    "错误": u.error_code or "",
                },
            }
        )

    # ② 审计事件（应用层：一轮对话、工具调用、授权拒绝）
    audits = (
        (await session.execute(select(AuditLog).where(AuditLog.trace_id == trace_id).order_by(AuditLog.ts)))
        .scalars()
        .all()
    )
    for a in audits:
        layer, desc = _kind_meta(a.kind)
        detail = a.detail if isinstance(a.detail, dict) else {}
        spans.append(
            {
                "layer": layer,
                "at": _iso(a.ts),
                "title": f"{a.kind} → {a.subject}",
                "status": _status_of(a.kind, a.outcome),
                "duration_ms": int(detail.get("elapsed_ms") or 0),
                "tokens": 0,
                "detail": {"说明": desc, "结果": a.outcome, **(detail or {})},
            }
        )
        user_id = user_id or (a.actor or "")

    # ③ 多 Agent 执行（runs + run_steps）
    runs = (await session.execute(select(Run).where(Run.trace_id == trace_id).order_by(Run.started_at))).scalars().all()
    for run in runs:
        session_ids.add(run.session_id or "")
        user_id = user_id or run.user_id
        dur = 0
        if run.started_at and run.finished_at:
            dur = int((run.finished_at - run.started_at).total_seconds() * 1000)
        spans.append(
            {
                "layer": "执行",
                "at": _iso(run.started_at),
                "title": f"多 Agent 任务 · {run.agent}",
                "status": "ok" if run.status in ("succeeded", "ok") else "error",
                "duration_ms": dur,
                "tokens": 0,
                "detail": {
                    "run_id": run.id,
                    "状态": run.status,
                    "输入": (run.input_text or "")[:120],
                    "错误": run.error_code or "",
                },
            }
        )
        steps = (
            (await session.execute(select(RunStep).where(RunStep.run_id == run.id).order_by(RunStep.seq)))
            .scalars()
            .all()
        )
        for s in steps:
            spans.append(
                {
                    "layer": "步骤",
                    "at": _iso(s.created_at),
                    "title": f"{s.seq}. {s.title or s.kind}",
                    "status": "ok" if s.status in ("ok", "succeeded") else "error",
                    "duration_ms": int(s.latency_ms or 0),
                    "tokens": int(s.tokens or 0),
                    "detail": {
                        "agent": s.agent,
                        # 证据链第 ⑤ 段：这一步"为什么这么做"（模型自述，未自述则为空）
                        "理由": s.rationale or "（模型未自述理由）",
                        "工具": s.tool_name or "",
                        "参数": _short(s.args_json),
                        "结果": _short(s.result_json),
                        "错误": s.error or "",
                    },
                }
            )

    # ④ 会话层：这段对话属于哪个会话、上下文里有几条消息
    session_block: dict[str, Any] = {}
    messages: list[dict[str, Any]] = []
    real_sids = sorted({s for s in session_ids if s})
    if real_sids:
        sess_rows = (await session.execute(select(Session).where(Session.id.in_(real_sids)))).scalars().all()
        if sess_rows:
            s0 = sess_rows[0]
            session_block = {
                "session_id": s0.id,
                "title": s0.title,
                "owner": s0.user_id,
                "model": s0.model,
                "message_count": s0.message_count,
                "created_at": _iso(s0.created_at),
                "updated_at": _iso(s0.updated_at),
            }
        msg_rows = (
            (
                await session.execute(
                    select(Message).where(Message.session_id.in_(real_sids)).order_by(Message.created_at).limit(40)
                )
            )
            .scalars()
            .all()
        )
        messages = [
            {
                "at": _iso(m.created_at),
                "role": m.role,
                "content": (m.content or "")[:400],
                "run_id": m.run_id or "",
            }
            for m in msg_rows
        ]

    # ⑤ 外部 OTLP span（Dify 工作流的节点级链路）
    ext = (
        (
            await session.execute(
                select(ExternalSpan).where(ExternalSpan.trace_id == trace_id).order_by(ExternalSpan.start_ns)
            )
        )
        .scalars()
        .all()
    )
    ext_spans: list[dict[str, Any]] = []
    if ext:
        by_parent: dict[str, list[ExternalSpan]] = defaultdict(list)
        ids = {e.span_id for e in ext}
        for e in ext:
            parent = e.parent_span_id if e.parent_span_id in ids else ""
            by_parent[parent].append(e)

        def walk(parent: str, depth: int) -> None:
            for e in sorted(by_parent.get(parent, []), key=lambda x: x.start_ns):
                ext_spans.append(
                    {
                        "span_id": e.span_id,
                        "parent_span_id": e.parent_span_id,
                        "depth": depth,
                        "name": e.name,
                        "status": e.status,
                        "duration_ms": int((e.end_ns - e.start_ns) / 1e6) if e.end_ns else 0,
                        "started_at": _iso(datetime.fromtimestamp(e.start_ns / 1e9, UTC)) if e.start_ns else "",
                        "attributes": e.attributes or {},
                    }
                )
                walk(e.span_id, depth + 1)

        walk("", 0)
        spans.append(
            {
                "layer": "外部",
                "at": ext_spans[0]["started_at"] if ext_spans else "",
                "title": f"{ext[0].source} 工作流（{len(ext)} 个节点）",
                "status": "error" if any(e.status == "error" for e in ext) else "ok",
                "duration_ms": max((x["duration_ms"] for x in ext_spans), default=0),
                "tokens": 0,
                "detail": {"来源": ext[0].source, "service": ext[0].service, "节点数": len(ext)},
            }
        )

    # ⑥ Dify 节点明细：按 workflow_run_id 归到发起它的那次工具调用
    run_ids = {
        str((a.detail or {}).get("workflow_run_id"))
        for a in audits
        if isinstance(a.detail, dict) and (a.detail or {}).get("workflow_run_id")
    }
    dify_nodes: list[dict[str, Any]] = []
    if run_ids:
        node_rows = (
            (
                await session.execute(
                    select(ExternalSpan).where(
                        ExternalSpan.source == "dify-nodes",
                        ExternalSpan.trace_id.in_([f"dify:{r}" for r in run_ids]),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_run: dict[str, list[ExternalSpan]] = defaultdict(list)
        for n in node_rows:
            by_run[str((n.attributes or {}).get("workflow_run_id") or n.trace_id[5:])].append(n)

        for run_id, rows in by_run.items():
            ids = {r.span_id for r in rows}
            children: dict[str, list[ExternalSpan]] = defaultdict(list)
            for r in rows:
                children[r.parent_span_id if r.parent_span_id in ids else ""].append(r)

            def walk(
                parent: str,
                depth: int,
                acc: list[dict[str, Any]],
                _children: dict[str, list[ExternalSpan]] = children,
                _run_id: str = run_id,
            ) -> None:
                for r in sorted(_children.get(parent, []), key=lambda x: x.start_ns):
                    attrs = r.attributes or {}
                    acc.append(
                        {
                            "run_id": _run_id,
                            "span_id": r.span_id,
                            "parent_span_id": r.parent_span_id,
                            "depth": depth,
                            "name": r.name,
                            "node_type": r.kind,
                            "status": r.status,
                            "duration_ms": int((r.end_ns - r.start_ns) / 1e6) if r.end_ns else 0,
                            "tokens": int(attrs.get("tokens") or 0),
                            "error": attrs.get("error") or "",
                            "inputs": attrs.get("inputs") or "",
                            "outputs": attrs.get("outputs") or "",
                        }
                    )
                    walk(r.span_id, depth + 1, acc)

            acc: list[dict[str, Any]] = []
            walk("", 0, acc)
            dify_nodes.extend(acc)

    # ⑦ 输入/输出内容（敏感：需 admin:trace:content，由接口层决定是否传 with_content）
    contents: list[dict[str, Any]] = []
    if with_content:
        rows_c = (
            (await session.execute(select(LlmContent).where(LlmContent.trace_id == trace_id).order_by(LlmContent.id)))
            .scalars()
            .all()
        )
        contents = [
            {
                "role": c.role,
                "entry": c.entry,
                "model": c.model_id,
                "content": c.content,
                "chars": c.chars,
                "truncated": bool(c.truncated),
                "redacted": bool(c.redacted),
                "at": _iso(c.created_at),
            }
            for c in rows_c
        ]

    spans.sort(key=lambda s: s["at"])
    errors = sum(1 for s in spans if s["status"] == "error")
    total_in = sum(u.prompt_tokens or 0 for u in usages)
    total_out = sum(u.completion_tokens or 0 for u in usages)

    return {
        "trace_id": trace_id,
        "user_id": user_id,
        "session": session_block,
        "summary": {
            "spans": len(spans),
            "errors": errors,
            "model_calls": len(usages),
            "tool_calls": sum(1 for a in audits if a.kind == "tool.call"),
            "prompt_tokens": total_in,
            "completion_tokens": total_out,
            "total_tokens": total_in + total_out,
            "started_at": spans[0]["at"] if spans else "",
            "ended_at": spans[-1]["at"] if spans else "",
        },
        "spans": spans,
        "external_spans": ext_spans,
        "dify_nodes": dify_nodes,
        "contents": contents,
        "workflow_run_ids": sorted(run_ids) if run_ids else [],
        "messages": messages,
    }


def _short(v: Any, limit: int = 160) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v[:limit]
    try:
        return json.dumps(v, ensure_ascii=False)[:limit]
    except Exception:
        return str(v)[:limit]


async def layer_stats(session: AsyncSession, *, days: int = 1) -> dict[str, Any]:
    """链路健康度：按层的调用量/错误率，用于发现"哪一层在拖后腿"。"""
    since = datetime.now(UTC) - timedelta(days=days)
    by_layer: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "errors": 0, "tokens": 0})

    usage_rows = (
        await session.execute(
            select(
                LlmUsage.entry,
                func.count(),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
            )
            .where(LlmUsage.created_at >= since)
            .group_by(LlmUsage.entry)
        )
    ).all()
    for entry, calls, tokens in usage_rows:
        slot = by_layer[f"模型·{entry or '未知'}"]
        slot["calls"] += int(calls)
        slot["tokens"] += int(tokens)

    err_rows = (
        await session.execute(
            select(LlmUsage.entry, func.count())
            .where(LlmUsage.created_at >= since, LlmUsage.status != "ok")
            .group_by(LlmUsage.entry)
        )
    ).all()
    for entry, bad in err_rows:
        by_layer[f"模型·{entry or '未知'}"]["errors"] += int(bad)

    audit_rows = (
        await session.execute(
            select(AuditLog.kind, AuditLog.outcome, func.count())
            .where(AuditLog.ts >= since)
            .group_by(AuditLog.kind, AuditLog.outcome)
        )
    ).all()
    for kind, outcome, cnt in audit_rows:
        layer, _ = _kind_meta(kind)
        slot = by_layer[layer]
        slot["calls"] += int(cnt)
        if outcome in ("error", "denied", "fail"):
            slot["errors"] += int(cnt)

    return {
        "days": days,
        "layers": [
            {"layer": k, **v, "error_rate": round(v["errors"] / v["calls"] * 100, 1) if v["calls"] else 0.0}
            for k, v in sorted(by_layer.items(), key=lambda kv: kv[1]["calls"], reverse=True)
        ],
    }
