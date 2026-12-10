"""多 Agent 协同：计划 → 分工执行 → 复核 → 汇总。

安全底线（不可妥协）：
  1. 所有子 Agent 都用**调用人的 authorization** 调工具 —— 不放大权限
  2. 每次工具调用都经过 MCP 网关（审计/风险/限流/参数校验一个不少）
  3. Agent 的工具白名单是**硬约束**，按它在运行时过滤，不是提示词里的建议
  4. 全流程有硬预算（步数/时长），防止"无限拆解"

可回放：每次执行落 ``runs`` + ``run_steps``，能回答"这件事是怎么被做出来的"。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.chat.events import ChatEvent, EventType
from eap.chat.provider import Chunk, build_provider_for
from eap.chat.registry import load_registry
from eap.chat.toolbox import ToolBox, build_openai_tools
from eap.db.models import AgentDef, Run, RunStep, Session
from eap.observability.usage import cached_tokens_from_usage, estimate_tokens, record_usage
from eap.orchestrator.plan import MAX_STEPS, MAX_TOTAL_SECONDS, Plan, parse_plan
from eap.orchestrator.reason import first_sentence
from eap.settings import Settings

log = logging.getLogger(__name__)

PLANNER_PROMPT = """你是任务编排者。把用户的任务拆成 1~{max_steps} 个可执行步骤，交给下面这些 Agent。

可用 Agent（**只能从这里面选**）：
{catalog}

规则：
1. 只输出 JSON，不要解释，不要 markdown 代码块以外的文字。
2. 每个步骤的 goal 要自包含（执行者看不到别的步骤）。
3. 能独立查的拆开；同一件事不要拆成两步。
4. **同一个业务实体（同一个单号 / 同一个供应商）最多交给一个 Agent**。
   不要为了"交叉验证"派两个 Agent 查同一件事——重复劳动会让总时长直接翻倍。
4. 如果任务一句话就能答（无需查数据），给 1 步，或者给空数组。

输出格式：
{{"rationale":"为什么这么拆","steps":[{{"agent":"<标识>","goal":"<这一步要拿到什么>"}}]}}"""

REVIEWER_PROMPT = """你是复核者。判断已收集的证据是否足以回答用户任务。

只输出 JSON：
{"sufficient": true/false, "missing": "还缺什么（sufficient=true 时留空）", "note": "一句话评价证据质量"}"""

SYNTH_PROMPT = """你是汇总者。基于下面的证据回答用户任务。

要求：
1. 只使用证据里出现的事实，缺失就说明"未查到"，**不要补全想象的数据**。
2. 用中文，简洁，先给结论。
3. 如果证据之间有冲突，明确指出冲突点。
4. 不要提及"Agent""工具调用"这类实现细节。"""


def _sse(event_type: EventType, seq: int, session_id: str, run_id: str, trace_id: str, **data: Any) -> ChatEvent:
    return ChatEvent(type=event_type, seq=seq, session_id=session_id, run_id=run_id, trace_id=trace_id, data=data)


class Orchestrator:
    def __init__(self, sm: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self._sm = sm
        self._settings = settings

    # ---------------- 对外入口 ----------------
    async def stream(
        self,
        *,
        task: str,
        authorization: str,
        user_id: str,
        session_id: str = "",
        model: str = "",
        trace_id: str = "",
    ) -> AsyncIterator[ChatEvent]:
        run_id = uuid.uuid4().hex
        session_id = session_id or f"s_{run_id[:20]}"
        started = time.monotonic()

        registry = await load_registry(self._sm, self._settings)
        spec, vendor = registry.resolve(model or registry.default_id)
        provider = build_provider_for(self._settings, vendor)
        # 配额闸门：厂商级与个人级任一超限即拒绝（429）
        from eap.quotas.service import check as quota_check

        async with self._sm() as _qs:
            await quota_check(_qs, user_id=user_id, vendor_id=spec.vendor)
        box = ToolBox(self._settings.chat.tool_gateway_url, timeout_s=self._settings.chat.tool_timeout_s)

        agents, agent_versions = await self._load_agents()
        agent_names = [a.name for a in agents]
        by_name = {a.name: a for a in agents}

        # 当前身份可见的工具（网关已按权限过滤）——子 Agent 只能在这里面挑
        specs = await box.specs(authorization)

        seq = 0

        def nxt() -> int:
            nonlocal seq
            seq += 1
            return seq

        await self._save_run(
            run_id, user_id, session_id, task, trace_id, agent="orchestrator", versions=agent_versions
        )
        steps: list[dict[str, Any]] = []

        yield _sse(
            EventType.RUN_START,
            nxt(),
            session_id,
            run_id,
            trace_id,
            task=task,
            agents=agent_names,
            model=spec.id,
        )

        # ---- 1) 计划 ----
        # step_start 必须在拆解之前发：拆解本身要 10~15 秒，
        # 发在后面等于让用户在最关键的开头盯着空屏（真机上就是这样）
        yield _sse(
            EventType.STEP_START,
            nxt(),
            session_id,
            run_id,
            trace_id,
            kind="plan",
            agent="planner",
            title="拆解任务",
        )
        plan, warnings = await self._plan(provider, spec.model, task, by_name)
        plan_summary = "；".join(f"@{s.agent}：{s.goal}" for s in plan.steps) or "无需分解"
        yield _sse(
            EventType.STEP_END,
            nxt(),
            session_id,
            run_id,
            trace_id,
            kind="plan",
            agent="planner",
            status="ok" if plan.steps else "skipped",
            title="拆解任务",
            summary=plan_summary,
            warnings=warnings,
            steps=len(plan.steps),
        )
        steps.append(
            {
                "seq": len(steps) + 1,
                "agent": "planner",
                "kind": "plan",
                "title": "拆解任务",
                "status": "ok",
                "result": {"rationale": plan.rationale, "steps": plan_summary},
            }
        )

        # ---- 2) 分工执行（并行）----
        # 为什么并行：各步骤的 goal 是自包含的（Planner 规则第 2 条），
        # 串行执行只会把 2 个子任务的总时长相加（实测 105s → 并行后接近 max）。
        # 代价：后面的步骤看不到前面刚产出的证据——这本来就不该依赖。
        evidence: list[dict[str, Any]] = []
        runnable: list[tuple[Any, Any]] = []
        for ps in plan.steps:
            if time.monotonic() - started > MAX_TOTAL_SECONDS:
                yield _sse(
                    EventType.STEP_END,
                    nxt(),
                    session_id,
                    run_id,
                    trace_id,
                    kind="delegate",
                    agent=ps.agent,
                    status="skipped",
                    title=ps.goal,
                    summary="超出总时长预算，已跳过",
                )
                break
            agent = by_name[ps.agent]
            yield _sse(
                EventType.STEP_START,
                nxt(),
                session_id,
                run_id,
                trace_id,
                kind="delegate",
                agent=agent.name,
                title=ps.goal,
                display_name=agent.display_name,
            )
            runnable.append((ps, agent))

        async def _run_one(ps: Any, agent: Any) -> tuple[Any, Any, dict[str, Any], int]:
            t0 = time.monotonic()
            try:
                result = await self._run_agent(
                    provider=provider,
                    model=spec.model,
                    box=box,
                    specs=specs,
                    agent=agent,
                    model_id=spec.id,
                    goal=ps.goal,
                    task=task,
                    evidence=evidence,
                    authorization=authorization,
                    run_id=run_id,
                    session_id=session_id,
                    trace_id=trace_id,
                    user_id=user_id,
                    deadline=started + MAX_TOTAL_SECONDS,
                    agent_version=agent_versions.get(agent.name, 0),
                )
            except Exception as exc:  # 单个子 Agent 失败不应拖垮整次任务
                log.exception("子 Agent 执行失败：%s", agent.name)
                result = {"text": "", "tools": [], "tokens": 0, "tool_warning": f"执行异常：{type(exc).__name__}"}
            return ps, agent, result, int((time.monotonic() - t0) * 1000)

        tasks = [asyncio.create_task(_run_one(ps, ag)) for ps, ag in runnable]
        try:
            for fut in asyncio.as_completed(tasks):
                ps, agent, result, elapsed = await fut

                # 每个工具调用单独推一条，前端能看到"谁用什么查到了什么"
                for tr in result["tools"]:
                    yield _sse(
                        EventType.TOOL_CALL,
                        nxt(),
                        session_id,
                        run_id,
                        trace_id,
                        tool=tr["tool"],
                        # 只发规范字段 args；历史别名 arguments 由 events.normalize_payload 兼容
                        args=tr["arguments"],
                        agent=agent.name,
                        round=tr["round"],
                    )
                    yield _sse(
                        EventType.TOOL_RESULT,
                        nxt(),
                        session_id,
                        run_id,
                        trace_id,
                        tool=tr["tool"],
                        ok=tr["ok"],
                        elapsed_ms=tr["elapsed_ms"],
                        agent=agent.name,
                        cached=bool(tr.get("cached")),
                    )

                evidence.append({"agent": agent.name, "goal": ps.goal, "answer": result["text"]})
                yield _sse(
                    EventType.STEP_END,
                    nxt(),
                    session_id,
                    run_id,
                    trace_id,
                    kind="delegate",
                    agent=agent.name,
                    status="ok" if result["text"] else "error",
                    title=ps.goal,
                    summary=result["text"][:400],
                    tools=len(result["tools"]),
                    tokens=result["tokens"],
                    latency_ms=elapsed,
                    stop_reason=result.get("stop_reason", ""),
                    cached_hits=result.get("cached_hits", 0),
                )
                steps.append(
                    {
                        "seq": len(steps) + 1,
                        "agent": agent.name,
                        "kind": "delegate",
                        "title": ps.goal,
                        # 分工理由来自 Planner 的计划说明；没有就留空，不编
                        "rationale": first_sentence(getattr(plan, "rationale", "") or ""),
                        "status": "ok",
                        "result": {
                            "answer": result["text"][:2000],
                            "tools": result["tools"],
                            "stop_reason": result.get("stop_reason", ""),
                            "cached_hits": result.get("cached_hits", 0),
                            "rounds": result.get("rounds", 0),
                        },
                        "tokens": result["tokens"],
                        "latency_ms": elapsed,
                    }
                )
                if result.get("tool_warning"):
                    steps.append(
                        {
                            "seq": len(steps) + 1,
                            "agent": agent.name,
                            "kind": "warn",
                            "title": "工具不可用",
                            "rationale": result["tool_warning"][:300],
                            "status": "error",
                            "result": {"warning": result["tool_warning"]},
                            "tokens": 0,
                            "latency_ms": 0,
                        }
                    )
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

        # ---- 3) 复核 ----
        verdict = await self._review(
            provider,
            spec.model,
            task,
            evidence,
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            user_id=user_id,
        )
        yield _sse(
            EventType.STEP_END,
            nxt(),
            session_id,
            run_id,
            trace_id,
            kind="review",
            agent="reviewer",
            status="ok",
            title="复核证据",
            summary=verdict.get("note", ""),
            sufficient=verdict.get("sufficient"),
            missing=verdict.get("missing", ""),
        )
        steps.append(
            {
                "seq": len(steps) + 1,
                "agent": "reviewer",
                "kind": "review",
                "title": "复核证据",
                "status": "ok",
                "result": verdict,
            }
        )

        # ---- 4) 汇总（流式）----
        answer_parts: list[str] = []
        async for chunk in self._synthesize(provider, spec.model, task, evidence, verdict):
            if chunk.kind == "text" and chunk.text:
                answer_parts.append(chunk.text)
                yield _sse(EventType.TEXT_DELTA, nxt(), session_id, run_id, trace_id, text=chunk.text)

        answer = "".join(answer_parts)
        elapsed_ms = int((time.monotonic() - started) * 1000)

        yield _sse(
            EventType.RUN_END,
            nxt(),
            session_id,
            run_id,
            trace_id,
            steps=len(steps),
            elapsed_ms=elapsed_ms,
            sufficient=verdict.get("sufficient"),
        )

        await self._record_agent_usage(
            agent="synth",
            model_id=model,
            model_name=spec.model,
            prompt_tokens=estimate_tokens(task),
            completion_tokens=estimate_tokens(answer),
            estimated=True,
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            user_id=user_id,
            elapsed_ms=0,
        )
        await self._finish_run(run_id, answer, steps)
        # 注意：不再写"整任务一条"的汇总计量（v0.83.0）——
        # 不写整任务的汇总计量：各 Agent 已分别记账（entry=task + agent），写了会重复计费。

    # ---------------- 内部 ----------------
    async def _load_agents(self) -> tuple[list[AgentDef], dict[str, int]]:
        """加载启用中的 Agent，并**套用已发布快照**。

        为什么不直接用 agent_defs 当前行：
          运行时读实时行，等于"改了提示词，历史任务按新口径被重新解读"——
          历史不可复现，审计也就无从谈起。
        未发布的 Agent（published_version=0）保持实时配置，并在版本表里记为 0。
        """
        from eap.agents import versioning

        async with self._sm() as s:
            rows = list((await s.execute(select(AgentDef).where(AgentDef.enabled.is_(True)))).scalars().all())
            versions: dict[str, int] = {}
            for agent in rows:
                snap, ver = await versioning.published_snapshot(s, agent.name)
                versions[agent.name] = ver
                if snap:
                    # 只覆盖影响行为的字段，不动 enabled/sort_order
                    for field in ("display_name", "role", "description", "system_prompt", "max_rounds"):
                        if field in snap:
                            setattr(agent, field, snap[field])
                    if "allowed_tools" in snap:
                        agent.allowed_tools = json.dumps(snap["allowed_tools"], ensure_ascii=False)
        return rows, versions

    async def _plan(
        self,
        provider: Any,
        model: str,
        task: str,
        by_name: dict[str, AgentDef],
        *,
        trace_id: str = "",
        run_id: str = "",
        session_id: str = "",
        user_id: str = "",
    ) -> tuple[Plan, list[str]]:
        catalog = "\n".join(f"- {a.name}（{a.display_name}）：{a.description}" for a in by_name.values())
        messages = [
            {"role": "system", "content": PLANNER_PROMPT.format(max_steps=MAX_STEPS, catalog=catalog)},
            {"role": "user", "content": task},
        ]
        text = ""
        t0 = time.monotonic()
        async for ch in provider.stream(messages=messages, model=model):
            if ch.kind == "text":
                text += ch.text
        await self._record_agent_usage(
            agent="planner",
            model_id=model,
            model_name=model,
            prompt_tokens=estimate_tokens(messages[0]["content"] + task),
            completion_tokens=estimate_tokens(text),
            estimated=True,
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            user_id=user_id,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
        return parse_plan(text, set(by_name))

    async def _run_agent(
        self,
        *,
        provider: Any,
        model: str,
        box: ToolBox,
        specs: list[dict[str, Any]],
        agent: AgentDef,
        model_id: str = "",
        goal: str,
        task: str,
        evidence: list[dict[str, Any]],
        authorization: str,
        run_id: str,
        session_id: str,
        trace_id: str = "",
        user_id: str = "",
        deadline: float | None = None,
        agent_version: int = 0,
    ) -> dict[str, Any]:
        t_start = time.monotonic()
        # 工具白名单：硬过滤。空数组视为"不限制"（兼容 planner 这类不需要工具的 Agent）
        allowed = set(json.loads(agent.allowed_tools or "[]"))
        usable = [s for s in specs if not allowed or s.get("name") in allowed]
        tools, name_map = build_openai_tools(usable)

        # 白名单非空但一个都匹配不上 → 这个 Agent 实际上没有工具。
        # 不报错的话，它会"凭记忆回答"，看起来正常、实际在编。必须让人看见。
        tool_warning = ""
        if allowed and not usable:
            tool_warning = (
                f"白名单内的工具当前都不可用：{', '.join(sorted(allowed))}（"
                f"现有工具：{', '.join(sorted(s.get('name', '') for s in specs)) or '无'}）"
            )
            log.warning("Agent %s 的工具白名单未匹配任何工具：%s", agent.name, tool_warning)

        ctx = f"\n\n（用户原始任务：{task}）"
        if evidence:
            ctx += "\n\n（前面同事已经查到的）：\n" + "\n".join(
                f"- {e['agent']}：{e['answer'][:500]}" for e in evidence
            )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": (agent.system_prompt or "你是业务助手。") + ctx},
            {"role": "user", "content": goal},
        ]

        tool_records: list[dict[str, Any]] = []
        # 本次运行内的工具结果缓存：同 (tool, args) 只真调一次。
        # 模型重复调同一个查询是最常见的浪费（且会把"没进展"伪装成"还在努力"）
        seen: dict[tuple[str, str], dict[str, Any]] = {}
        cached_hits = 0
        last_fp = ""
        stop_reason = "answered"
        tokens = 0
        prompt_tokens = 0
        completion_tokens = 0
        cached_tokens = 0
        saw_usage = False
        text_out = ""

        for rnd in range(1, max(1, agent.max_rounds) + 1):
            parts: list[str] = []
            calls: list[Chunk] = []
            round_fp_parts: list[str] = []
            # 预算紧张（< 20 秒）时不再调工具：继续调只会把整件事拖到超时，
            # 手里已有的证据足够给一个"目前查到什么"的结论
            low_budget = deadline is not None and (deadline - time.monotonic()) < 20
            if low_budget:
                tool_warning = (tool_warning + "；预算不足，已停止继续调工具").strip("；")
                stop_reason = "budget"
            stream_tools = None if low_budget else (tools or None)
            async for ch in provider.stream(messages=messages, model=model, tools=stream_tools):
                if ch.kind == "text" and ch.text:
                    parts.append(ch.text)
                elif ch.kind == "tool_call":
                    calls.append(ch)
                elif ch.kind == "usage" and ch.usage:
                    saw_usage = True
                    tokens += int(ch.usage.get("total_tokens") or 0)
                    prompt_tokens += int(ch.usage.get("prompt_tokens") or 0)
                    completion_tokens += int(ch.usage.get("completion_tokens") or 0)
                    cached_tokens += cached_tokens_from_usage(ch.usage, int(ch.usage.get("prompt_tokens") or 0))

            text_out = "".join(parts)
            # 模型在调用工具前通常会说明意图（"我先查一下订单状态"），
            # 这句话就是"为什么调这个工具"的原始依据——只记录，不加工
            why = first_sentence(text_out)
            if not calls:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": text_out or None,
                    "tool_calls": [
                        {
                            "id": c.tool_call_id or f"call_{i}",
                            "type": "function",
                            "function": {
                                "name": c.tool_name,
                                "arguments": json.dumps(c.tool_args or {}, ensure_ascii=False),
                            },
                        }
                        for i, c in enumerate(calls)
                    ],
                }
            )

            for i, c in enumerate(calls):
                mcp_name = name_map.get(c.tool_name, c.tool_name)
                args = c.tool_args or {}
                key = (mcp_name, json.dumps(args, sort_keys=True, ensure_ascii=False, default=str))
                cached = key in seen
                if cached:
                    res = seen[key]
                    cached_hits += 1
                else:
                    res = await box.invoke(
                        mcp_name, args, authorization, session_id=session_id, run_id=run_id
                    )
                    seen[key] = res
                payload = json.dumps(res.get("result", res), ensure_ascii=False, default=str)
                round_fp_parts.append(
                    f"{mcp_name}:{hashlib.sha1(payload.encode(), usedforsecurity=False).hexdigest()[:12]}"
                )
                tool_records.append(
                    {
                        "tool": mcp_name,
                        "arguments": args,
                        "ok": bool(res.get("ok")),
                        "elapsed_ms": res.get("elapsed_ms", 0),
                        "round": rnd,
                        "rationale": why,
                        "cached": cached,
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": c.tool_call_id or f"call_{i}",
                        "content": payload[:4000],
                    }
                )

            # 无进展检测：本轮拿回的信息和上一轮完全一样 → 再试也是浪费。
            # 这比"轮次用完"更早、更准，因为轮次用完只是被动止损。
            round_fp = hashlib.sha1("|".join(sorted(round_fp_parts)).encode(), usedforsecurity=False).hexdigest()
            if round_fp_parts and round_fp == last_fp:
                stop_reason = "no_progress"
                log.info("Agent %s 在第 %d 轮无新增信息，提前收尾", agent.name, rnd)
                break
            last_fp = round_fp or last_fp

        if not text_out.strip() and messages:
            # 工具调完了却没有文字结论：最常见的原因是 max_rounds 用尽
            # （round 1 全在调工具，round 2 还没开始就退出）。
            # 这里再补一轮"不许调工具"的纯文本生成——证据已经在 messages 里了。
            parts: list[str] = []
            async for ch in provider.stream(messages=messages, model=model, tools=None):
                if ch.kind == "text" and ch.text:
                    parts.append(ch.text)
                elif ch.kind == "usage" and ch.usage:
                    saw_usage = True
                    tokens += int(ch.usage.get("total_tokens") or 0)
                    prompt_tokens += int(ch.usage.get("prompt_tokens") or 0)
                    completion_tokens += int(ch.usage.get("completion_tokens") or 0)
                    cached_tokens += cached_tokens_from_usage(ch.usage, int(ch.usage.get("prompt_tokens") or 0))
            text_out = "".join(parts)
            if text_out.strip():
                log.info("补齐结论：agent=%s 工具调用 %d 次后原先答案为空", agent.name, len(tool_records))

        if not tokens:
            # 上游没回 usage 时估算，标记在计量层（estimated）
            prompt_tokens = estimate_tokens(" ".join(str(m.get("content") or "") for m in messages))
            completion_tokens = estimate_tokens(text_out)
            tokens = prompt_tokens + completion_tokens
        # 按 Agent 记账：否则只能看到"整个任务花了多少"，
        # 回答不了"哪个 Agent 最贵、哪个一直在重试烧钱"——这正是观测要解决的
        await self._record_agent_usage(
            agent=agent.name,
            agent_version=agent_version,
            model_id=model_id,
            model_name=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            estimated=not saw_usage,
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            user_id=user_id,
            elapsed_ms=int((time.monotonic() - t_start) * 1000),
        )
        if stop_reason == "answered" and len(tool_records) and not text_out.strip():
            stop_reason = "max_rounds"
        return {
            "text": text_out,
            "tools": tool_records,
            "tokens": tokens,
            "tool_warning": tool_warning,
            "stop_reason": stop_reason,
            "cached_hits": cached_hits,
            "rounds": len({t["round"] for t in tool_records}) if tool_records else 0,
        }

    async def _record_agent_usage(
        self,
        *,
        agent: str,
        model_id: str,
        model_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
        estimated: bool,
        trace_id: str,
        run_id: str,
        session_id: str,
        user_id: str,
        elapsed_ms: int,
        agent_version: int = 0,
    ) -> None:
        """按 Agent 落一条计量。记账失败不阻断任务（与"对话不能被记账拖死"一致）。"""
        try:
            await record_usage(
                self._sm,
                trace_id=trace_id,
                user_id=user_id,
                source="platform_chat",
                entry="task",
                agent=agent,
                agent_version=agent_version,
                session_id=session_id,
                run_id=run_id,
                model_id=model_id,
                vendor="",
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
                latency_ms=elapsed_ms,
                estimated=estimated,
            )
        except Exception as exc:
            log.warning("Agent 用量记账失败 agent=%s: %s", agent, exc)

    async def _review(
        self,
        provider: Any,
        model: str,
        task: str,
        evidence: list[dict[str, Any]],
        *,
        trace_id: str = "",
        run_id: str = "",
        session_id: str = "",
        user_id: str = "",
    ) -> dict[str, Any]:
        if not evidence:
            return {"sufficient": False, "missing": "没有任何证据", "note": "未收集到数据"}
        ev = "\n".join(f"- {e['agent']}（{e['goal']}）：{e['answer'][:800]}" for e in evidence)
        messages = [
            {"role": "system", "content": REVIEWER_PROMPT},
            {"role": "user", "content": f"用户任务：{task}\n\n已有证据：\n{ev}"},
        ]
        text = ""
        async for ch in provider.stream(messages=messages, model=model):
            if ch.kind == "text":
                text += ch.text
        from eap.orchestrator.plan import extract_json

        data = extract_json(text) or {}
        await self._record_agent_usage(
            agent="reviewer",
            model_id=model,
            model_name=model,
            prompt_tokens=estimate_tokens(" ".join(str(m.get("content") or "") for m in messages)),
            completion_tokens=estimate_tokens(text),
            estimated=True,
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            user_id=user_id,
            elapsed_ms=0,
        )
        return {
            "sufficient": bool(data.get("sufficient", True)),
            "missing": str(data.get("missing") or "")[:300],
            "note": str(data.get("note") or text[:200]),
        }

    async def _synthesize(
        self, provider: Any, model: str, task: str, evidence: list[dict[str, Any]], verdict: dict[str, Any]
    ) -> AsyncIterator[Chunk]:
        ev = "\n".join(f"- {e['agent']}（{e['goal']}）：{e['answer'][:1500]}" for e in evidence) or "（无）"
        note = ""
        if not verdict.get("sufficient", True):
            note = f"\n\n注意：证据可能不足（{verdict.get('missing') or '原因未知'}），回答时要如实说明缺口。"
        messages = [
            {"role": "system", "content": SYNTH_PROMPT},
            {"role": "user", "content": f"用户任务：{task}\n\n证据：\n{ev}{note}"},
        ]
        async for ch in provider.stream(messages=messages, model=model):
            if ch.kind == "text":
                yield ch

    # ---------------- 持久化 ----------------
    async def _save_run(
        self,
        run_id: str,
        user_id: str,
        session_id: str,
        task: str,
        trace_id: str,
        agent: str,
        versions: dict[str, int] | None = None,
    ) -> None:
        """落执行记录：**先确保会话存在**。

        这里踩过坑：多 Agent 直接写 run.session_id，从不检查会话是否存在，
        于是产生了"指向不存在会话的 run"（孤儿数据，巡检脚本抓到 4 条）。
        会话表没有外键（故意的），所以必须在写入口自己保证。
        """
        async with self._sm() as s:
            sid = (session_id or "").strip()
            if sid:
                existing = await s.get(Session, sid)
            else:
                existing = None
            if existing is None:
                # 没传就新建一个；传了但不存在也补建（而不是丢一个孤儿 run）
                sid = sid or f"s_{uuid.uuid4().hex[:20]}"
                s.add(
                    Session(
                        id=sid,
                        user_id=user_id,
                        title=task.strip().replace("\n", " ")[:30] or "多 Agent 任务",
                        model=agent,
                    )
                )
                await s.flush()
            s.add(
                Run(
                    id=run_id,
                    user_id=user_id,
                    session_id=sid,
                    agent=agent,
                    agent_versions=dict(versions or {}),
                    status="running",
                    trace_id=trace_id,
                    input_text=task[:4000],
                )
            )
            await s.commit()

    async def _finish_run(self, run_id: str, answer: str, steps: list[dict[str, Any]]) -> None:
        async with self._sm() as s:
            run = await s.get(Run, run_id)
            if run is not None:
                run.status = "done"
                run.output_text = answer[:8000]
                run.finished_at = datetime.now(UTC)
            for st in steps:
                s.add(
                    RunStep(
                        id=uuid.uuid4().hex,
                        run_id=run_id,
                        seq=st["seq"],
                        agent=st["agent"],
                        kind=st["kind"],
                        title=st["title"][:255],
                        rationale=(st.get("rationale") or "")[:300],
                        status=st.get("status", "ok"),
                        result_json=json.dumps(st.get("result", {}), ensure_ascii=False)[:20000],
                        tokens=st.get("tokens", 0),
                        latency_ms=st.get("latency_ms", 0),
                    )
                )
            await s.commit()
