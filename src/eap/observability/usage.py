"""模型调用计量：一次调用一行，带来源归因。

为什么独立事务：计量写失败不能让用户的对话失败（宁可少一行统计，不可 500），
但必须 ERROR 日志，便于发现"在漏账"。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import LlmUsage

log = logging.getLogger(__name__)


def _fit(value: str, limit: int, field: str) -> str:
    """维度字段超列宽时截断并留痕。

    为什么不在 DB 层硬扛：一个标签长了 8 个字符，不该让整条账单写不进去
    （strict=True 时还会连带把业务调用判成失败）。宁可标签失真，不可丢账。
    """
    if len(value) <= limit:
        return value
    log.warning("用量维度超长已截断：%s len=%d limit=%d value=%r", field, len(value), limit, value[: limit + 16])
    return value[:limit]


# 客户端识别：优先显式头，其次从 User-Agent 里认常见工具
_UA_HINTS = (
    ("cursor", "cursor"),
    ("cline", "cline"),
    ("continue", "continue"),
    ("claude-cli", "claude_code"),
    ("claude-code", "claude_code"),
    ("cherry", "cherry"),
    ("vscode", "vscode"),
    ("python-httpx", "python"),
    ("openai-python", "python"),
    ("openai/python", "openai_sdk"),  # openai sdk 的 UA 是 OpenAI/Python x.y.z
    ("dify", "dify"),
    ("curl", "curl"),
)


# 客户端代码 → 展示名。原始代码留着做归因，界面上给人看的用 label。
# 新增识别项时两边一起加，否则界面会出现 "unknown" 这种谁也看不懂的分类。
CLIENT_LABELS = {
    "claude_code": "Claude Code",
    "cursor": "Cursor",
    "cline": "Cline",
    "continue": "Continue",
    "cherry": "Cherry Studio",
    "vscode": "VSCode 插件",
    "openai_sdk": "OpenAI SDK（Dify 等）",
    "dify": "Dify",
    "python": "Python 脚本",
    "curl": "curl / 命令行",
    "web_chat": "网页对话",
    "": "网页对话",
    "unknown": "未识别客户端",
}


def client_label(code: str) -> str:
    return CLIENT_LABELS.get((code or "").strip(), code or "未识别客户端")


def client_from_key(key_name: str) -> str:
    """UA 认不出时，用 Key 名兜底判断接入方。

    为什么需要：Dify 的 LLM 插件用 OpenAI SDK 调用，UA 是 OpenAI/Python，
    和"某个自己写脚本的同事"无法区分；但 Key 的名字是我们自己起的，
    dify-internal 这个名字本身就是最可靠的信号。
    """
    name = (key_name or "").lower()
    if "dify" in name:
        return "dify"
    if "claude" in name:
        return "claude_code"
    if "cursor" in name:
        return "cursor"
    if "cline" in name:
        return "cline"
    return ""


def detect_client(user_agent: str, explicit: str = "") -> str:
    if explicit:
        return explicit.strip().lower()[:32]
    ua = (user_agent or "").lower()
    for token, name in _UA_HINTS:
        if token in ua:
            return name
    return "unknown"


def estimate_tokens(text: str) -> int:
    """粗略估算：中文约 1 字 1 token，英文约 4 字符 1 token。

    只在上游不返回 usage 时使用，并明确标记 estimated=True ——
    估算值不能和真实计量混在一起做成本结算。
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return int(cjk + other / 4)


def cached_tokens_from_usage(usage: dict[str, Any] | None, prompt_tokens: int = 0) -> int:
    """从上游 usage 里提取"输入命中前缀缓存"的 token 数。

    各厂商字段名不一致，这里统一收口：
      * DeepSeek:  prompt_cache_hit_tokens
      * OpenAI 系: prompt_tokens_details.cached_tokens
      * Anthropic: cache_read_input_tokens（cache_creation 是写缓存的加价档，不算命中）
    其他结构一律按 0 处理——宁缺毋假，不能把没命中算成命中。
    """
    if not usage:
        return 0
    cached = 0
    if usage.get("prompt_cache_hit_tokens") is not None:
        cached = int(usage.get("prompt_cache_hit_tokens") or 0)
    elif isinstance(usage.get("prompt_tokens_details"), dict):
        cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    elif usage.get("cache_read_input_tokens") is not None:
        cached = int(usage.get("cache_read_input_tokens") or 0)
    if cached < 0:
        cached = 0
    if prompt_tokens > 0 and cached > prompt_tokens:
        # 命中数是输入的子集，超了说明上游口径异常，压回输入数（账单不能算负数输入）
        cached = prompt_tokens
    return cached


async def record_usage(
    sm: async_sessionmaker[AsyncSession],
    *,
    user_id: str,
    source: str,
    entry: str,
    model_id: str,
    vendor: str,
    model_name: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_tokens: int = 0,
    estimated: bool = False,
    latency_ms: int = 0,
    trace_id: str = "",
    key_id: str = "",
    key_prefix: str = "",
    app_id: str = "",
    client: str = "",
    session_id: str = "",
    run_id: str = "",
    agent: str = "",
    agent_version: int = 0,
    error_class: str = "",
    status: str = "ok",
    error_code: str = "",
    extra: dict[str, Any] | None = None,
    strict: bool = False,
) -> bool:
    """记一条用量。

    strict=True：写不进去就抛异常。用于**编排**这类"花了钱必须留账"的场景——
        静默失败会导致账单少算，而表面一切正常（真机上发生过一次）。
    strict=False：对话链路保持"计量失败不影响回答"的取舍，但会打 error 日志。
    返回 True 表示已落库。
    """
    try:
        written = False
        # 命中缓存是输入的子集：先钳到 prompt_tokens 以内再参与计价，
        # 否则上游口径异常时会出现"缓存输入 + 非缓存输入 > 总输入"的负数账
        if cached_tokens > prompt_tokens:
            cached_tokens = max(prompt_tokens, 0)
        async with sm() as session:
            # 金额在写入时结算（按当时单价），之后改价不影响历史账单
            from eap.observability.pricing import settle

            money = await settle(
                session,
                model_id=model_id,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
            )
            # 首因分类在唯一写入点推导一次：调用方传了就尊重（测试/特例），
            # 否则按 status+error_code 自动聚类——没有它，异常只能人肉翻日志
            if not error_class:
                from eap.observability.error_class import classify_error

                error_class = classify_error(status, error_code)
            session.add(
                LlmUsage(
                    trace_id=trace_id,
                    user_id=user_id,
                    # 维度字段由各调用方自由拼装，统一按列宽收口（超长截断 + warning）
                    source=_fit(source, 32, "source"),
                    entry=_fit(entry, 32, "entry"),
                    key_id=key_id,
                    key_prefix=_fit(key_prefix, 32, "key_prefix"),
                    app_id=app_id,
                    client=_fit(client, 32, "client"),
                    session_id=session_id,
                    run_id=run_id,
                    agent=_fit(agent, 64, "agent"),
                    agent_version=agent_version,
                    model_id=_fit(model_id, 96, "model_id"),
                    vendor=_fit(vendor, 64, "vendor"),
                    model_name=model_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    cached_tokens=cached_tokens,
                    cost=float(money.get("cost", 0.0)),
                    price_id=str(money.get("price_id", "")),
                    estimated=estimated,
                    latency_ms=latency_ms,
                    status=status,
                    error_code=_fit(error_code, 48, "error_code"),
                    error_class=_fit(error_class, 32, "error_class"),
                )
            )
            await session.commit()
            written = True
        # 计量落库后评估配额告警（best-effort：告警失败不能影响对话）
        try:
            from eap.quotas.service import evaluate_alerts

            await evaluate_alerts(sm, user_id=user_id, vendor_id=vendor, app_id=app_id)
        except Exception as exc:
            log.warning("配额告警评估失败：%s", exc)
        return written
    except Exception as exc:
        log.exception(
            "计量写入失败%s source=%s model=%s user=%s",
            "（编排要求必须记账）" if strict else "（不影响对话）",
            source,
            model_id,
            user_id,
        )
        if strict:
            raise RuntimeError(f"用量记账失败：{exc.__class__.__name__}: {exc}") from exc
        return False
