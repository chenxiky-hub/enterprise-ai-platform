"""输入/输出内容留存：截断 + 脱敏 + 保留期。

三条设计约束（都是踩过的教训）：
  1. **截断要诚实**：超长只留头尾并标 `truncated=True`，界面上必须显示
     "已截断（原文 N 字）"。只存片段却不说，等于让人以为看到了全文。
  2. **入库前脱敏**：prompt 里经常顺手贴了 key、手机号、身份证、邮箱。
     内容一旦落库，任何能看链路的管理员都能看到别人的原始输入。
  3. **留存期要真的执行**：只写在配置里而不删，等于永久保留。
     这里提供 purge()，由脚本/定时任务调用，按天删除。

为什么和 llm_usage 分开：计量要长期留（成本、配额都要看趋势），
内容有体积和合规上限，两者的生命周期不同。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import LlmContent
from eap.settings import get_settings

log = logging.getLogger(__name__)

# 脱敏规则：从最具体到最宽松，顺序有意义（先干掉 sk- key，再处理长数字）
_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "***"),
    (re.compile(r"\b(app|key|token|secret)[-_]?[A-Za-z0-9]{12,}\b", re.I), "***"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.I), "Bearer ***"),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "***@***"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "***手机号***"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "***身份证***"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "***长数字***"),
]

DEFAULT_MAX_CHARS = 2000
DEFAULT_KEEP_DAYS = 90


def redact(text: str) -> tuple[str, bool]:
    """返回 (脱敏后的文本, 是否发生过替换)。"""
    out = text
    changed = False
    for pat, repl in _REDACTIONS:
        out, n = pat.subn(repl, out)
        if n:
            changed = True
    return out, changed


def clip(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> tuple[str, bool]:
    """超长保留头 2/3 + 尾 1/3，中间标注省略字数。"""
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    head = max_chars * 2 // 3
    tail = max_chars - head
    omitted = len(text) - head - tail
    return f"{text[:head]}\n…省略 {omitted} 字…\n{text[-tail:]}", True


async def record_content(
    sm: async_sessionmaker[AsyncSession],
    *,
    trace_id: str,
    user_id: str,
    entry: str,
    model_id: str,
    role: str,
    text: str,
) -> None:
    """落一条内容。任何异常都不影响主流程（内容缺失比对话 500 轻得多）。"""
    settings = get_settings()
    cfg = getattr(settings, "content", None)
    if cfg is not None and not cfg.enabled:
        return
    if not (text or "").strip():
        return

    max_chars = cfg.max_chars if cfg else DEFAULT_MAX_CHARS
    body, truncated = clip(text, max_chars)
    body, redacted = redact(body)

    try:
        async with sm() as session:
            session.add(
                LlmContent(
                    trace_id=trace_id,
                    user_id=user_id,
                    entry=entry,
                    model_id=model_id,
                    role=role,
                    content=body,
                    chars=len(text),
                    truncated=truncated,
                    redacted=redacted,
                )
            )
            await session.commit()
    except Exception:
        log.warning("内容留存失败 trace=%s role=%s", trace_id[:8], role, exc_info=True)


async def purge(session: AsyncSession, *, keep_days: int = DEFAULT_KEEP_DAYS) -> int:
    """删除超过保留期的内容。返回删除行数。"""
    if keep_days <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=keep_days)
    res = await session.execute(delete(LlmContent).where(LlmContent.created_at < cutoff))
    await session.commit()
    return res.rowcount or 0


async def stats(session: AsyncSession) -> dict[str, Any]:
    """内容留存概况：多少条、多大、最早一条什么时候。用于界面显示"该清理了"。"""
    row = (
        await session.execute(
            select(
                func.count().label("rows"),
                func.coalesce(func.sum(LlmContent.chars), 0).label("chars"),
                func.min(LlmContent.created_at).label("oldest"),
                func.sum(case((LlmContent.truncated.is_(True), 1), else_=0)).label("truncated"),
            )
        )
    ).first()
    return {
        "rows": int(row.rows or 0) if row else 0,
        "chars": int(row.chars or 0) if row else 0,
        "oldest": (row.oldest.isoformat() if row and row.oldest else ""),
        "truncated": int(row.truncated or 0) if row else 0,
    }
