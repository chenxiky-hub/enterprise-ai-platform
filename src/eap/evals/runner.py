"""评测执行器：跑一批 golden 用例 → 生成 EvalRun 报告。

调用方式与 flows 的 agent_executor 同构：**只认发布快照**（或门禁指定的
候选快照），单轮对话收 text/usage 分片，逐次 record_usage（source="eval"）——
评测也在花钱，账单里必须看得见。

M2 边界（诚实声明）：评测是**单轮对话**，不带工具循环。工具链路评测
（Agent 真正调 MCP 工具再判分）留给后续迭代；当前门禁覆盖的是
"改了提示词/换了模型后输出有没有变差"这一最高频回归场景。

门禁（run_gate）挂在 agents_api.publish_version 前面：
  * 没有 L1 用例 → 放行并留档 total=0 的运行（冷启动不拦死人）
  * L1 全过 → 放行
  * 有失败 → gate_fail_policy 决定 block（409 拒绝发布）或 warn（放行留档）
"""

from __future__ import annotations

import asyncio
import logging
import time
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..db.models import AgentVersion, EvalCase, EvalRun
from .scoring import JUDGE_PROMPT, ScoreResult, score

log = logging.getLogger("eap.evals")


async def _collect_stream(provider, model_name: str, messages: list[dict[str, str]]) -> tuple[str, dict | None]:
    """收流式响应：只取 text 分片与 usage 分片（与 flows/executors.py 同口径）。"""
    buf: list[str] = []
    usage: dict | None = None
    async for ch in provider.stream(messages=messages, model=model_name):
        kind = getattr(ch, "kind", "text")
        if kind == "usage":
            usage = getattr(ch, "usage", None) or usage
            continue
        if kind != "text":
            continue  # reasoning 是思考过程，混进答案会污染判分（真机上发生过）
        piece = getattr(ch, "text", "") or getattr(ch, "delta", "")
        if piece:
            buf.append(piece)
    return "".join(buf), usage


async def _call_agent(
    sm: async_sessionmaker[AsyncSession],
    settings,
    *,
    provider,
    spec,
    vendor,
    snapshot: dict,
    agent_name: str,
    version: int,
    user_input: str,
    trace_id: str,
    run_id: str,
    user_id: str,
) -> str:
    """单轮调用被测 Agent：发布快照做 system 提示词，用例输入做 user 消息。"""
    from ..observability.usage import cached_tokens_from_usage, estimate_tokens, record_usage

    messages = [
        {"role": "system", "content": snapshot.get("system_prompt") or snapshot.get("prompt") or ""},
        {"role": "user", "content": user_input},
    ]
    t0 = time.monotonic()
    answer, usage = await _collect_stream(provider, spec.model, messages)
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    prompt_tokens = int((usage or {}).get("prompt_tokens") or 0)
    completion_tokens = int((usage or {}).get("completion_tokens") or 0)
    cached_tokens = cached_tokens_from_usage(usage, prompt_tokens)
    estimated = False
    if prompt_tokens == 0 and completion_tokens == 0:
        prompt_tokens = estimate_tokens("".join(str(m.get("content", "")) for m in messages))
        completion_tokens = estimate_tokens(answer)
        cached_tokens = 0
        estimated = True

    # 评测也是真实调用：strict=True，账单写不进去就当用例失败，不做无账消费
    await record_usage(
        sm,
        user_id=user_id,
        source="eval",
        entry="eval",  # 入口维度只到"评测"这一层；是哪次运行由 run_id 列承载（entry 列宽 32，别往里塞 id）
        agent=agent_name,
        agent_version=version,
        model_id=spec.id,
        vendor=getattr(vendor, "name", str(vendor)),
        model_name=spec.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        estimated=estimated,
        latency_ms=elapsed_ms,
        trace_id=trace_id,
        run_id=run_id,
        strict=True,
    )
    return answer


async def _call_judge(
    sm: async_sessionmaker[AsyncSession],
    settings,
    *,
    provider,
    spec,
    vendor,
    case_input: str,
    expected: str,
    output: str,
    trace_id: str,
    run_id: str,
    user_id: str,
) -> str:
    """LLM 判定：把判定标准与输出交给判定模型，回 JSON。"""
    from ..observability.usage import cached_tokens_from_usage, estimate_tokens, record_usage

    messages = [
        {"role": "user", "content": JUDGE_PROMPT.format(input=case_input, expected=expected, output=output[:4000])}
    ]
    t0 = time.monotonic()
    reply, usage = await _collect_stream(provider, spec.model, messages)
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    prompt_tokens = int((usage or {}).get("prompt_tokens") or 0)
    completion_tokens = int((usage or {}).get("completion_tokens") or 0)
    cached_tokens = cached_tokens_from_usage(usage, prompt_tokens)
    estimated = False
    if prompt_tokens == 0 and completion_tokens == 0:
        prompt_tokens = estimate_tokens(messages[0]["content"])
        completion_tokens = estimate_tokens(reply)
        cached_tokens = 0
        estimated = True

    await record_usage(
        sm,
        user_id=user_id,
        source="eval",
        entry="eval_judge",
        model_id=spec.id,
        vendor=getattr(vendor, "name", str(vendor)),
        model_name=spec.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        estimated=estimated,
        latency_ms=elapsed_ms,
        trace_id=trace_id,
        run_id=run_id,
        strict=False,  # 判定调用记账失败不连坐用例结论（被测调用才是主体）
    )
    return reply


def _case_item(case: EvalCase, res: ScoreResult, output: str, trace_id: str, latency_ms: int) -> dict:
    return {
        "case_id": case.id,
        "name": case.name,
        "scorer": case.scorer,
        "level": case.level,
        "passed": res.passed,
        "reason": res.reason,
        "actual": (output or "")[:2000],
        "trace_id": trace_id,
        "latency_ms": latency_ms,
    }


async def run_eval(
    sm: async_sessionmaker[AsyncSession],
    settings,
    *,
    agent_name: str,
    level: str = "L2",
    trigger: str = "manual",
    user_id: str = "",
    snapshot: dict | None = None,
    version: int | None = None,
    session: AsyncSession | None = None,
) -> EvalRun:
    """跑一批用例并落库报告。

    session：门禁场景复用请求会话（与发布动作同事务域）；None = 自开会话。
    snapshot/version：门禁传**候选版本**快照（还没发布）；不传则评测当前发布版。
    """
    from ..agents.versioning import published_snapshot
    from ..chat.provider import build_provider_for
    from ..chat.registry import load_registry

    own_session = session is None
    run_id = f"er_{uuid4().hex}"
    cases: list[EvalCase] = []
    detail_error = ""
    t0 = time.monotonic()

    async def _load():
        nonlocal cases, snapshot, version
        if own_session:
            async with sm() as s:
                if snapshot is None:
                    snapshot, version = await published_snapshot(s, agent_name)
                rows = (
                    await s.execute(
                        select(EvalCase).where(
                            EvalCase.agent_name == agent_name,
                            EvalCase.level == level,
                            EvalCase.enabled.is_(True),
                        )
                    )
                ).scalars()
                cases = list(rows)
        else:
            assert session is not None
            if snapshot is None:
                snapshot, version = await published_snapshot(session, agent_name)
            rows = (
                await session.execute(
                    select(EvalCase).where(
                        EvalCase.agent_name == agent_name,
                        EvalCase.level == level,
                        EvalCase.enabled.is_(True),
                    )
                )
            ).scalars()
            cases = list(rows)

    await _load()

    # 模型选路失败等致命错误：留一条 failed 运行，别静默消失
    provider = spec = vendor = None
    model_id = settings.eval.model_id
    try:
        registry = await load_registry(sm, settings)
        model_id = settings.eval.model_id or registry.default_id
        spec, vendor = registry.resolve(model_id)
        provider = build_provider_for(settings, vendor)
    except Exception as exc:
        detail_error = f"评测环境异常：{exc}"

    items: list[dict] = []
    warnings: list[str] = []
    if snapshot and snapshot.get("allowed_tools"):
        # 口径声明：报告里必须写明"这次评测没覆盖工具链路"，否则很容易把
        # "模型输出了伪工具调用"误读成"模型能力退化"（首跑就遇到了）。
        tools = ", ".join(snapshot["allowed_tools"])
        warnings.append(
            f"该 Agent 声明了工具（{tools}）：M2 评测为单轮无工具调用，只覆盖提示词层表现，结果不代表工具链路质量"
        )
    if not detail_error and cases:
        for case in cases:
            trace_id = uuid4().hex
            t1 = time.monotonic()
            output = ""
            try:
                if snapshot is None:
                    raise ValueError("Agent 没有已发布版本，无法评测（先发布一版）")
                output = await asyncio.wait_for(
                    _call_agent(
                        sm,
                        settings,
                        provider=provider,
                        spec=spec,
                        vendor=vendor,
                        snapshot=snapshot,
                        agent_name=agent_name,
                        version=version or 0,
                        user_input=case.input,
                        trace_id=trace_id,
                        run_id=run_id,
                        user_id=user_id,
                    ),
                    timeout=settings.eval.case_timeout_s,
                )
                judge_reply = ""
                if case.scorer == "llm":
                    judge_reply = await asyncio.wait_for(
                        _call_judge(
                            sm,
                            settings,
                            provider=provider,
                            spec=spec,
                            vendor=vendor,
                            case_input=case.input,
                            expected=case.expected,
                            output=output,
                            trace_id=trace_id,
                            run_id=run_id,
                            user_id=user_id,
                        ),
                        timeout=settings.eval.case_timeout_s,
                    )
                res = score(output, case.expected, case.scorer, case.input, judge_reply)
            except TimeoutError:
                res = ScoreResult(passed=False, reason=f"用例执行超时（>{settings.eval.case_timeout_s:g}s）")
            except Exception as exc:
                res = ScoreResult(passed=False, reason=f"用例执行异常：{str(exc)[:280]}")
            latency_ms = int((time.monotonic() - t1) * 1000)
            items.append(_case_item(case, res, output, trace_id, latency_ms))

    total = len(cases)
    passed = sum(1 for it in items if it["passed"])
    failed = total - passed
    run = EvalRun(
        id=run_id,
        agent_name=agent_name,
        version=version or 0,
        trigger=trigger,
        level=level,
        status="failed" if detail_error else "completed",
        total=total,
        passed=passed,
        failed=failed,
        pass_rate=(passed / total) if total else 0.0,
        duration_ms=int((time.monotonic() - t0) * 1000),
        model_id=model_id or "",
        created_by=user_id,
    )
    detail: dict = {"cases": items}
    if detail_error:
        detail["error"] = detail_error
    if warnings:
        detail["warnings"] = warnings
    run.detail = detail

    if own_session:
        async with sm() as s:
            s.add(run)
            await s.commit()
            await s.refresh(run)
    else:
        assert session is not None
        session.add(run)
        await session.commit()
        await session.refresh(run)

    from ..observability.metrics import EVAL_CASES, EVAL_DURATION, EVAL_RUNS

    EVAL_RUNS.labels(status=run.status).inc()
    EVAL_CASES.labels(outcome="passed").inc(run.passed)
    EVAL_CASES.labels(outcome="failed").inc(run.failed)
    EVAL_DURATION.labels(status=run.status).observe(run.duration_ms / 1000)
    log.info(
        "评测完成 %s %s v%s level=%s trigger=%s：%d/%d 通过（%.0f%%）",
        agent_name,
        run_id,
        version or 0,
        level,
        trigger,
        passed,
        total,
        (passed / total * 100) if total else 0,
    )
    return run


async def run_gate(
    sm: async_sessionmaker[AsyncSession],
    session: AsyncSession,
    settings,
    *,
    agent,
    version_no: int,
    user_id: str = "",
) -> tuple[EvalRun | None, bool]:
    """发布门禁：返回 (评测运行, 是否放行)。

    * 评测模块或门禁关闭 → (None, True)
    * 该 Agent 没有 L1 用例 → 留档 total=0 的运行并放行（冷启动不拦死人）
    * L1 全过 → 放行；有失败 → 按 gate_fail_policy 决定是否拦截
    """
    if not (getattr(settings, "eval", None) and settings.eval.enabled and settings.eval.gate_enabled):
        return None, True

    row = (
        await session.execute(
            select(AgentVersion).where(AgentVersion.agent_name == agent.name, AgentVersion.version == version_no)
        )
    ).scalar_one_or_none()
    if row is None:
        # 版本不存在由 versioning.publish 负责 404，这里不重复判错
        return None, True

    # 门禁评测**候选版本**（还没发布）：直接测它携带的快照
    run = await run_eval(
        sm,
        settings,
        agent_name=agent.name,
        level="L1",
        trigger="gate",
        user_id=user_id,
        snapshot=dict(row.snapshot),
        version=version_no,
        session=session,
    )
    passed = run.failed == 0
    if not passed:
        log.warning(
            "发布门禁未通过：%s v%d L1 %d/%d 通过（policy=%s）",
            agent.name,
            version_no,
            run.passed,
            run.total,
            settings.eval.gate_fail_policy,
        )
    return run, passed
