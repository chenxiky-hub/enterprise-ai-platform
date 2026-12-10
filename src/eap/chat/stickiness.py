"""会话粘性：降级过的会话在 TTL 内直接用降级模型。

解决什么：主厂商"抖动"型故障（熔断 30 秒冷却反复开合）下，
如果每一轮都从主模型试起，每个会话每轮都要重付"重试 + 退避"的延迟。
粘性让降级过的会话在 TTL 内直接走降级模型，过期后自然回切主模型——
回切探测由熔断器半开机制兜底，不需要额外的探活。

边界（诚实声明）：
  * 进程内存实现，多实例部署时各实例独立粘性——多实例前迁 Redis（与熔断状态同批）。
  * 用户显式换了模型（requested != session.model）时粘性不生效：显式选择优先。
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

# {session_id: (model_id, expires_at_monotonic)}
_sticky: dict[str, tuple[str, float]] = {}


def get(session_id: str) -> str:
    entry = _sticky.get(session_id)
    if entry is None:
        return ""
    model_id, expires_at = entry
    if expires_at <= time.monotonic():
        _sticky.pop(session_id, None)
        return ""
    return model_id


def mark(session_id: str, model_id: str, ttl_s: float) -> None:
    if not session_id or not model_id or ttl_s <= 0:
        return
    _sticky[session_id] = (model_id, time.monotonic() + ttl_s)
    log.info("会话 %s 粘性降级到 %s（%.0f 分钟内生效）", session_id, model_id, ttl_s / 60)


def clear(session_id: str) -> None:
    if _sticky.pop(session_id, None) is not None:
        log.info("会话 %s 粘性已清除（回切主模型）", session_id)


def sweep() -> int:
    """清掉过期项，防止长期运行下字典无界增长。返回清理条数。"""
    now = time.monotonic()
    expired = [k for k, (_, exp) in _sticky.items() if exp <= now]
    for k in expired:
        _sticky.pop(k, None)
    return len(expired)


def reset() -> None:
    """测试用。"""
    _sticky.clear()


__all__ = ["clear", "get", "mark", "reset", "sweep"]
