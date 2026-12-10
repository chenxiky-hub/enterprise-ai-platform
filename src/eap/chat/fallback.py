"""降级候选链的构建：能力过滤 + 场景差异化。

为什么独立成模块：service.py 只该做编排，"从配置到候选"的规则要能单测。

三条规则（对应降级设计的生产标准）：

1. **能力矩阵过滤**：带工具的请求绝不切到不支持 function calling 的候选——
   那种模型不会报错，而是编造工具结果，比失败严重得多。
2. **场景差异化**：工具调用型请求走独立的链（fallback_chain_tools），
   默认只降到同模型的其他部署；跨模型降级必须先通过评测再写进这条链。
3. **构建失败不致命**：某个候选配置坏了（厂商没 Key、id 不存在）→
   跳过并告警，绝不阻断主流程——降级链是保险，不能自己变成故障源。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from eap.chat.models import ModelRegistry, Spec
from eap.chat.provider import build_provider_for
from eap.chat.stream_guard import Candidate

if TYPE_CHECKING:
    from eap.settings import Settings

log = logging.getLogger(__name__)


def resolve_chain_ids(
    cfg: Any,
    *,
    need_tools: bool,
) -> list[str]:
    """按场景选链：工具请求优先走独立链；留空则复用主链（后面还会按能力过滤一遍）。

    兼容旧配置：链为空但配了单级 fallback_model 时，把单级包装成链。
    """
    if need_tools and cfg.fallback_chain_tools:
        ids = list(cfg.fallback_chain_tools)
    elif cfg.fallback_chain:
        ids = list(cfg.fallback_chain)
    elif getattr(cfg, "fallback_model", "").strip():
        ids = [cfg.fallback_model.strip()]
    else:
        ids = []
    # 去重、去主模型占位（由调用方传入 primary_id 过滤）
    seen: set[str] = set()
    return [i for i in ids if not (i in seen or seen.add(i))]


def build_candidates(
    *,
    registry: ModelRegistry,
    settings: Settings,
    cfg: Any,
    primary_spec: Spec,
    primary_id: str,
    need_tools: bool,
) -> list[Candidate]:
    """把链上的 id 解析成可执行的候选。任何一级解析/构建失败都跳过，不阻断主流程。"""
    out: list[Candidate] = []
    for entry in resolve_chain_ids(cfg, need_tools=need_tools):
        if entry == primary_id or entry == primary_spec.id:
            continue
        try:
            spec, vendor = registry.resolve(entry)
        except Exception as exc:
            log.warning("降级链候选 %r 不在模型目录中，跳过：%s", entry, exc)
            continue
        if need_tools and not spec.supports_tools:
            # 能力矩阵过滤：这不是优化，是正确性——
            # 不支持 function calling 的模型收到 tools 会编造结果。
            log.info("降级候选 %s 不支持工具调用，本次（含工具）跳过", spec.id)
            continue
        try:
            provider = build_provider_for(settings, vendor)
        except Exception as exc:
            log.warning("降级候选 %s 无法构建 provider（缺 Key/配置错误），跳过：%s", spec.id, exc)
            continue
        out.append(Candidate(provider=provider, vendor=spec.vendor, model=spec.model, key=spec.id))
    return out


__all__ = ["build_candidates", "resolve_chain_ids"]
