"""对话服务：会话生命周期 + 事件流编排。

事务策略：流式响应不能挂在一个长事务上（会把连接池占死）。
每个落库动作各自开短事务，流本身不持锁。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.chat import stickiness
from eap.chat.argnormalize import normalize_args
from eap.chat.events import ChatEvent, EventType
from eap.chat.fallback import build_candidates
from eap.chat.models import ModelRegistry, Spec
from eap.chat.provider import Chunk, build_provider_for
from eap.chat.stream_guard import guarded_stream
from eap.chat.toolbox import ToolBox, build_openai_tools
from eap.contracts import AuditEvent
from eap.db import session_scope
from eap.db.models import Message, Session
from eap.errors import Forbidden, NotFound
from eap.observability import emit_audit
from eap.observability.usage import cached_tokens_from_usage, estimate_tokens, record_usage
from eap.settings import Settings

log = logging.getLogger(__name__)

# 静态兜底的记账用 Spec：它不是真实模型，但用量/审计里必须能和真流量区分开——
# 把这类流量算到主厂商头上，会让"厂商成本对账"直接失真。
STATIC_SPEC = Spec(id="static", vendor="static", model="static", label="静态兜底")

TOOL_DISCIPLINE = (
    "\n\n工具使用纪律：\n"
    "1. 只调用能直接回答用户当前问题的工具，用最少的工具完成任务；\n"
    "2. 与问题无关的工具不要调用——多调一次就多一次延迟和噪声；\n"
    "3. 工作流类工具（例如生成摘要、风险报告）只在用户明确要求时才使用；\n"
    "4. 工具返回失败或空结果时，如实说明，不要用其他工具的结论替代。"
)

SYSTEM_PROMPT = """你是企业内部的业务助理。
规则：
1. 涉及业务事实（订单、库存、金额、物流）必须先调用工具查证，禁止凭记忆回答。
2. **调用工具前必须从用户输入中提取规范标识**：单号形如 PO+10~20 位数字（例如 PO202609210019）。
   绝不能把整句（"采购单 PO202609210019 到哪了"）当参数传进去——那会让工具返回"查不到"，
   而真实原因是参数不合法。提取不到规范标识时，先向用户确认单号，不要猜。
3. 工具返回 found=false 或 ok=false 时如实说明；若参数可能不合法，要指出是参数问题，不要断言"订单不存在"。
4. 写操作会进入人工审批，你只说明将要做什么，不要声称已完成。
"""

# 身份模板：模型本身不知道"自己是哪个型号"，必须由平台告知，
# 否则用户问"你用的什么模型"时它会回答"无法确认"——那是诚实的，但对排查毫无帮助。
IDENTITY_TMPL = """
运行身份（由平台注入，可如实告知用户）：
- 底层模型：{model}（厂商标识 {vendor}）
- 接入端点：{base_url}
- 平台：企业 AI 平台
被问到"你是什么模型"时，直接说明模型名与厂商，不必猜测或回避。"""


def build_system_prompt(*, model: str, vendor: str, base_url: str, trace_id: str = "") -> str:
    host = base_url.split("//")[-1].split("/")[0] if base_url else ""
    base = SYSTEM_PROMPT + TOOL_DISCIPLINE + IDENTITY_TMPL.format(model=model, vendor=vendor, base_url=host)
    if trace_id:
        # 链路 ID 是平台事实，不是模型该推断的东西。
        # 注入之后：用户问"这次调用的链路"能直接答；不注入 → 模型只能编或拒答。
        base += (
            f"\n\n本次调用的链路 ID（trace_id）为：{trace_id}。"
            f"如果用户询问本次会话/这次回答的链路 ID、trace、日志定位标识，"
            f"直接原样给出这个值，不要猜测、不要编造其他格式的 ID。"
        )
    return base


class ChatService:
    def __init__(self, sm: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self._sm = sm
        self._settings = settings

    # ---------------- 会话 ----------------
    async def ensure_session(self, user_id: str, session_id: str | None, first_message: str, model: str) -> Session:
        if not session_id:
            title = first_message.strip().replace("\n", " ")[: self._settings.chat.title_max_len] or "未命名会话"
            sid = f"s_{uuid.uuid4().hex[:20]}"
            async with session_scope(self._sm) as s:
                row = Session(id=sid, user_id=user_id, title=title, model=model)
                s.add(row)
            return row

        async with session_scope(self._sm) as s:
            row = await s.get(Session, session_id)
            if row is None:
                raise NotFound(f"会话不存在: {session_id}")
            if row.user_id != user_id:
                raise Forbidden("无权访问该会话")
            return row

    async def list_sessions(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        async with session_scope(self._sm) as s:
            rows = (
                (
                    await s.execute(
                        select(Session)
                        .where(Session.user_id == user_id, Session.archived.is_(False))
                        .order_by(Session.updated_at.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [self._session_dict(r) for r in rows]

    async def get_session(self, user_id: str, session_id: str) -> dict[str, Any]:
        async with session_scope(self._sm) as s:
            row = await s.get(Session, session_id)
            if row is None:
                raise NotFound(f"会话不存在: {session_id}")
            if row.user_id != user_id:
                raise Forbidden("无权访问该会话")
            return self._session_dict(row)

    async def rename_session(self, user_id: str, session_id: str, title: str) -> dict[str, Any]:
        title = title.strip()
        if not title:
            raise ValueError("会话名称不能为空")
        async with session_scope(self._sm) as s:
            row = await s.get(Session, session_id)
            if row is None:
                raise NotFound(f"会话不存在: {session_id}")
            if row.user_id != user_id:
                raise Forbidden("无权访问该会话")
            row.title = title[:128]
            return self._session_dict(row)

    async def delete_session(self, user_id: str, session_id: str) -> None:
        async with session_scope(self._sm) as s:
            row = await s.get(Session, session_id)
            if row is None:
                raise NotFound(f"会话不存在: {session_id}")
            if row.user_id != user_id:
                raise Forbidden("无权访问该会话")
            row.archived = True

    async def list_messages(self, user_id: str, session_id: str) -> list[dict[str, Any]]:
        await self.get_session(user_id, session_id)  # 顺带做归属校验
        async with session_scope(self._sm) as s:
            rows = (
                (await s.execute(select(Message).where(Message.session_id == session_id).order_by(Message.id.asc())))
                .scalars()
                .all()
            )
            return [
                {
                    "id": r.id,
                    "role": r.role,
                    "content": r.content,
                    "name": r.name,
                    # 界面要能直接复制链路 ID，而不是去日志里翻
                    "trace_id": r.trace_id or "",
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ]

    @staticmethod
    def _session_dict(row: Session) -> dict[str, Any]:
        return {
            "id": row.id,
            "title": row.title,
            "model": row.model,
            "message_count": row.message_count,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    async def _record_usage(
        self,
        *,
        user_id: str,
        spec: Any,
        model_key: str,
        usage_info: dict[str, Any] | None,
        msgs: list[dict[str, Any]],
        answer: str,
        elapsed_ms: float,
        trace_id: str,
        session_id: str,
        run_id: str,
        status: str = "ok",
        error_code: str = "",
        error_class: str = "",
    ) -> None:
        """记一笔用量。优先用上游真实 usage，没有就估算并打标。

        失败轮同样记账（error_code 随行）：上游可能已计费，而且
        没有 error_class 数据，异常聚类就是空谈（HLD 不变量 1 的前提）。
        """
        estimated = usage_info is None
        if usage_info:
            prompt_tokens = int(usage_info.get("prompt_tokens") or 0)
            completion_tokens = int(usage_info.get("completion_tokens") or 0)
            cached_tokens = cached_tokens_from_usage(usage_info, prompt_tokens)
        else:
            prompt_tokens = sum(estimate_tokens(str(m.get("content") or "")) for m in msgs)
            completion_tokens = estimate_tokens(answer)
            cached_tokens = 0
        # 输入/输出内容留存（截断+脱敏，按保留期滚动删除）
        from eap.observability.content import record_content

        # 系统提示词和用户输入分开记：混在一起看链路时分不清"哪句是用户说的"
        sys_parts = [str(m.get("content") or "") for m in msgs if m.get("role") == "system"]
        user_parts = [str(m.get("content") or "") for m in msgs if m.get("role") == "user"]
        if sys_parts:
            await record_content(
                self._sm,
                trace_id=trace_id,
                user_id=user_id,
                entry="web_chat",
                model_id=model_key,
                role="system",
                text="\n".join(sys_parts),
            )
        await record_content(
            self._sm,
            trace_id=trace_id,
            user_id=user_id,
            entry="web_chat",
            model_id=model_key,
            role="user",
            text="\n".join(user_parts),
        )
        await record_content(
            self._sm,
            trace_id=trace_id,
            user_id=user_id,
            entry="web_chat",
            model_id=model_key,
            role="assistant",
            text=answer,
        )

        await record_usage(
            self._sm,
            user_id=user_id,
            source="platform_chat",
            entry="web_chat",
            model_id=model_key,
            vendor=spec.vendor,
            model_name=spec.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            estimated=estimated,
            latency_ms=int(elapsed_ms),
            trace_id=trace_id,
            session_id=session_id,
            run_id=run_id,
            agent="platform-gateway",
            status=status,
            error_code=error_code,
            error_class=error_class,
        )

    # ---------------- 事件流 ----------------
    async def stream(
        self,
        *,
        user_id: str,
        session_id: str | None,
        content: str,
        model: str | None,
        registry: ModelRegistry,
        trace_id: str = "",
        authorization: str = "",
    ) -> AsyncIterator[ChatEvent]:
        # 解析**用户请求的**模型：支持目录 id 或别名；未知模型抛 InvalidRequest(400)
        requested_id = model or registry.default_id
        requested_spec, requested_vendor = registry.resolve(requested_id)
        model_key = requested_spec.id
        # 配额闸门：厂商级与个人级任一超限即拒绝（429）。
        # 按"用户请求的厂商"判定——降级不能成为绕过个人配额的通道。
        from eap.quotas.service import check as quota_check

        async with self._sm() as _qs:
            # 平台内对话不属于任何业务应用：app_id 留空，
            # 账单里显示为"平台内对话"，不要为了填满字段硬编一个假应用。
            await quota_check(_qs, user_id=user_id, vendor_id=requested_spec.vendor, app_id="")

        session = await self.ensure_session(user_id, session_id, content, model_key)

        # 会话粘性：上一轮降级过的会话在 TTL 内直接用降级模型，
        # 省掉每轮重复支付"主模型重试+退避"的延迟。
        # 用户显式换了模型（与建会话时不同）时不生效——显式选择优先。
        spec, vendor = requested_spec, requested_vendor
        sticky_id = stickiness.get(session.id)
        if sticky_id and sticky_id != model_key and requested_id == (session.model or model_key):
            try:
                spec, vendor = registry.resolve(sticky_id)
                log.info("会话 %s 命中粘性降级：请求 %s，本轮实际用 %s", session.id, model_key, spec.id)
            except Exception as exc:
                log.warning("粘性模型 %s 已不可用（%s），清除粘性", sticky_id, exc)
                stickiness.clear(session.id)
        provider = build_provider_for(self._settings, vendor)
        run_id = uuid.uuid4().hex
        seq = 0
        started = time.perf_counter()

        async def ev(etype: EventType, **data: Any) -> ChatEvent:
            nonlocal seq
            seq += 1
            return ChatEvent(type=etype, seq=seq, session_id=session.id, run_id=run_id, trace_id=trace_id, data=data)

        # 1) 落用户消息
        async with session_scope(self._sm) as s:
            s.add(Message(run_id=None, session_id=session.id, role="user", content=content))
            row = await s.get(Session, session.id)
            if row is not None:
                row.message_count = (row.message_count or 0) + 1
                row.updated_at = datetime.now(UTC)

        yield await ev(
            EventType.MESSAGE_START,
            session_id=session.id,
            model=model_key,  # 目录 id（前端回传给后端时的值）
            model_name=spec.model,  # 厂商真实模型名
            vendor=spec.vendor,
            reasoning=spec.reasoning,
            provider=provider.name,
            title=session.title,
        )

        # 2) 组装上下文（最近 20 条）
        async with session_scope(self._sm) as s:
            history = (
                (
                    await s.execute(
                        select(Message).where(Message.session_id == session.id).order_by(Message.id.desc()).limit(20)
                    )
                )
                .scalars()
                .all()
            )
        system_prompt = build_system_prompt(
            model=spec.model, vendor=spec.vendor, base_url=vendor.base_url, trace_id=trace_id
        )
        msgs = [{"role": "system", "content": system_prompt}]
        msgs += [{"role": m.role, "content": m.content} for m in reversed(history)]

        # 3) 编排循环：模型可能要调工具，调完再让模型接着说
        #    边界很清楚 —— 平台只负责"跑循环、透传事件、执行工具"，
        #    能不能执行由 MCP 网关判定（风险/权限/参数/限流都在那边）。
        collected: list[str] = []
        reasoning_count = 0
        usage_info: dict[str, Any] | None = None
        toolbox = ToolBox(self._settings.chat.tool_gateway_url, timeout_s=self._settings.chat.tool_timeout_s)
        openai_tools: list[dict[str, Any]] = []
        name_map: dict[str, str] = {}

        if self._settings.chat.tools_enabled and authorization:
            try:
                specs = await toolbox.specs(authorization)
                # 工具可见性策略：默认不把工作流类工具（dify.*）塞进普通对话，
                # 否则"查一个单号"会顺手调用"生成摘要/风险报告"，产出噪声（真机发生过）
                from eap.chat.tool_policy import filter_specs, load_policy

                policy = await load_policy(self._sm)
                specs, dropped = filter_specs(specs, policy)
                openai_tools, name_map = build_openai_tools(specs)
                log.info("本轮可用工具 %d 个：%s", len(openai_tools), list(name_map))
                if dropped:
                    log.info("按工具策略过滤掉 %d 个：%s", len(dropped), dropped)
            except Exception as exc:
                # 工具发现失败不阻断聊天：照常对话，只是没有工具
                log.warning("工具发现失败，本轮不带工具: %s", type(exc).__name__)

        # 降级链：按"本次请求是否带工具"选链（场景差异化），并做能力矩阵过滤。
        # 候选在整轮内**只构建一次**：第 1 轮降级后，后续工具轮必须沿用降级模型，
        # 否则第 2 轮回退主模型会撞上还开着的熔断器，整轮对话直接断（真机踩过）。
        from eap.resilience import get_guard

        cfg = await get_guard().store.refresh()
        need_tools = bool(openai_tools)
        chain = build_candidates(
            registry=registry,
            settings=self._settings,
            cfg=cfg,
            primary_spec=spec,
            primary_id=spec.id,
            need_tools=need_tools,
        )
        # L4 只给对话类请求：带工具的请求宁可失败，也不给一个可能被误读为"已执行"的兜底答案
        allow_static = not need_tools

        eff_spec = spec
        eff_provider = provider
        turn_degraded = False
        turn_static = False

        try:
            for _round in range(max(1, self._settings.chat.max_tool_rounds)):
                pending: list[Chunk] = []
                round_outcome: dict[str, Any] = {}
                stream = guarded_stream(
                    provider=eff_provider,
                    vendor=eff_spec.vendor,
                    messages=msgs,
                    model=eff_spec.model,
                    tools=openai_tools or None,
                    chain=[c for c in chain if c.key != eff_spec.id],
                    deadline_s=cfg.fallback_deadline_s,
                    allow_static_fallback=allow_static,
                    outcome=round_outcome,
                )
                async for chunk in stream:
                    if chunk.kind == "reasoning":
                        reasoning_count += 1
                        yield await ev(EventType.REASONING_DELTA, text=chunk.text, index=reasoning_count)
                    elif chunk.kind == "text":
                        collected.append(chunk.text)
                        yield await ev(EventType.TEXT_DELTA, text=chunk.text)
                    elif chunk.kind == "usage":
                        usage_info = chunk.usage
                    elif chunk.kind == "tool_call":
                        pending.append(chunk)
                    elif chunk.kind == "degraded":
                        turn_degraded = True
                        turn_static = bool(round_outcome.get("static"))
                        yield await ev(
                            EventType.DEGRADED,
                            message=chunk.text,
                            static=turn_static,
                            from_vendor=spec.vendor,
                            from_model=spec.model,
                            to_vendor=round_outcome.get("vendor") or "",
                            to_model=round_outcome.get("model") or "",
                        )

                if round_outcome.get("degraded"):
                    turn_degraded = True
                if round_outcome.get("static"):
                    turn_static = True

                # 降级选择必须跨工具轮保持：本轮切到备用后，下一轮直接从备用继续
                if round_outcome.get("switched") and round_outcome.get("key"):
                    try:
                        eff_spec, eff_vendor = registry.resolve(str(round_outcome["key"]))
                        eff_provider = build_provider_for(self._settings, eff_vendor)
                        log.info("本轮降级到 %s，后续工具轮沿用", eff_spec.id)
                    except Exception as exc:  # 目录被热更过：保持原状，不阻断
                        log.warning("降级模型 %s 解析失败，保持原 provider：%s", round_outcome.get("key"), exc)

                if not pending:
                    break

                # 把这一轮模型的工具意图记进对话，再逐个执行并回填结果
                msgs.append(
                    {
                        "role": "assistant",
                        "content": "".join(collected) or "",
                        "tool_calls": [
                            {
                                "id": c.tool_call_id,
                                "type": "function",
                                "function": {
                                    "name": c.tool_name,
                                    "arguments": json.dumps(c.tool_args or {}, ensure_ascii=False),
                                },
                            }
                            for c in pending
                        ],
                    }
                )

                for call in pending:
                    mcp_name = name_map.get(call.tool_name, call.tool_name)
                    # 参数规范化：把"采购单 PO202609210019 到哪了"里的单号抠出来。
                    # 这一步必须由平台做——模型偶尔会把整句当参数，而 IFS 对不存在的单号
                    # 返回 200 + 空数据，最后得到"看起来正常"的错误答案。
                    try:
                        tool_args, notes = normalize_args(mcp_name, call.tool_args or {})
                    except ValueError as exc:
                        yield await ev(EventType.TOOL_CALL, tool=mcp_name, args=call.tool_args or {}, status="invalid")
                        result = {
                            "ok": False,
                            "error": {"code": "INVALID_ARGUMENT", "message": str(exc)},
                            "elapsed_ms": 0,
                        }
                    else:
                        if notes:
                            log.info("工具参数已规范化 %s: %s", mcp_name, "; ".join(notes))
                        yield await ev(EventType.TOOL_CALL, tool=mcp_name, args=tool_args, status="running")
                        result = await toolbox.invoke(
                            mcp_name,
                            tool_args,
                            authorization,
                            session_id=session.id,
                            run_id=run_id,
                        )
                    yield await ev(
                        EventType.TOOL_RESULT,
                        tool=mcp_name,
                        ok=bool(result.get("ok")),
                        data=result.get("result") or result.get("error"),
                        elapsed_ms=result.get("elapsed_ms", 0),
                    )
                    msgs.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.tool_call_id,
                            "content": json.dumps(result, ensure_ascii=False, default=str)[:8000],
                        }
                    )
        except asyncio.CancelledError:
            # 客户端中途断开（关页面/断网）：上游已经开始计费，必须留账
            await asyncio.shield(
                self._record_usage(
                    user_id=user_id,
                    spec=eff_spec,
                    model_key=eff_spec.id,
                    usage_info=usage_info,
                    msgs=msgs,
                    answer="".join(collected),
                    elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
                    trace_id=trace_id,
                    session_id=session.id,
                    run_id=run_id,
                    status="cancelled",
                )
            )
            raise
        except Exception as exc:
            log.exception("对话流失败")
            code = str(getattr(exc, "code", "UPSTREAM_ERROR"))
            # 失败轮也记账：上游可能已计费，且错误聚类需要这行数据
            await asyncio.shield(
                self._record_usage(
                    user_id=user_id,
                    spec=eff_spec,
                    model_key=eff_spec.id,
                    usage_info=usage_info,
                    msgs=msgs,
                    answer="".join(collected),
                    elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
                    trace_id=trace_id,
                    session_id=session.id,
                    run_id=run_id,
                    status="error",
                    error_code=code,
                )
            )
            yield await ev(EventType.ERROR, code=code, message=str(exc)[:200])
            return

        answer = "".join(collected)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

        # 静态兜底：内容不是任何模型产出的，记账与消息标注必须如实反映这一点
        if turn_static:
            eff_spec = STATIC_SPEC

        # 会话粘性维护：降级成功 → 该会话在 TTL 内直接走降级模型（省掉每轮重试延迟）；
        # 本轮由原模型正常服务 → 清掉粘性（等价于回切成功）。
        # 静态兜底不产生粘性：它不是"可用的模型"，下一轮仍要试真模型。
        if turn_degraded and not turn_static and eff_spec.id != requested_spec.id:
            stickiness.mark(session.id, eff_spec.id, cfg.sticky_ttl_s)
        elif not turn_degraded and stickiness.get(session.id):
            stickiness.clear(session.id)

        await self._record_usage(
            user_id=user_id,
            spec=eff_spec,
            model_key=eff_spec.id,
            usage_info=usage_info,
            msgs=msgs,
            answer=answer,
            elapsed_ms=elapsed_ms,
            trace_id=trace_id,
            session_id=session.id,
            run_id=run_id,
            # 降级轮标注首因：聚合页按 error_class 过滤时能单独看到降级流量
            error_class="degraded" if turn_degraded else "",
        )

        # 4) 落助手消息（标注**实际服务**的厂商/模型，降级时便于回溯）
        async with session_scope(self._sm) as s:
            s.add(
                Message(
                    run_id=None,
                    session_id=session.id,
                    role="assistant",
                    content=answer,
                    name=f"{eff_spec.vendor}:{eff_spec.model}",
                    trace_id=trace_id,
                )
            )
            row = await s.get(Session, session.id)
            if row is not None:
                row.message_count = (row.message_count or 0) + 1
                row.updated_at = datetime.now(UTC)

        emit_audit(
            AuditEvent(
                kind="chat.turn",
                actor=user_id,
                subject=session.id,
                outcome="ok",
                trace_id=trace_id,
                run_id=run_id,
                agent="platform-gateway",
                detail={
                    "model": requested_spec.id,  # 用户请求的模型
                    "vendor": requested_spec.vendor,
                    "model_name": requested_spec.model,
                    "served_model": eff_spec.id,  # 实际服务的模型（降级时两者不同）
                    "degraded": turn_degraded,
                    "static": turn_static,
                    "provider": eff_provider.name,
                    "elapsed_ms": elapsed_ms,
                    "chars": len(answer),
                },
            )
        )

        yield await ev(
            EventType.DONE,
            message=answer,
            elapsed_ms=elapsed_ms,
            usage={"prompt_tokens": 0, "completion_tokens": 0},
            provider=eff_provider.name,
            model=eff_spec.id,
            model_name=eff_spec.model,
            vendor=eff_spec.vendor,
            degraded=turn_degraded,
            served_vendor=eff_spec.vendor,
            served_model=eff_spec.model,
        )
