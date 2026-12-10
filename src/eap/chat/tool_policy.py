"""工具可见性策略：决定"这一轮对话里，模型能看到哪些工具"。

为什么需要它（真机问题）：
    用户问「采购单 PO202609210019 到哪了」，模型调用了 5 个工具：
    3 个 IFS 查询（该调）+ 2 个 Dify 工作流（采购摘要 / 订单风险提示）。
    后两个返回"缺少采购明细、无法总结"，纯粹是噪声：多两次调用、多两段错信息、
    还让用户以为系统出了问题。

根因：工具清单是"全量投喂"——网关按权限过滤后把所有工具都给模型，谁相关谁不相关
全靠模型自己判断。模型没有"这个工具不该用于这个问题"的依据。

三层设计：
    ① 前缀策略（本文件）：按工具名前缀允许/拒绝，配置存 cx_eap_runtime_config（改完即生效）
    ② 系统提示纪律：告诉模型"最小工具集、工作流类工具需用户明确要求"
    ③ 网关权限：无权工具根本不返回（这一层早就有）

默认拒绝 dify.* 是刻意的：工作流是"生成报告"这类显式任务，
不该在"查一个单号"时被顺手调用。要打开就在库里改一行配置。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

CONFIG_KEY = "tool_policy"

# 没有配置行时的默认策略：工作流类工具不进普通对话
DEFAULT_POLICY: dict[str, Any] = {
    "deny_prefixes": ["dify."],
    "allow_prefixes": [],
    "note": "工作流类工具（dify.*）只在用户明确要求生成报告/摘要时才应使用；需要放开就改这一行",
}


async def load_policy(sm: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """读取策略：有配置行用配置行，没有就用默认（默认拒绝 dify.*）。"""
    try:
        async with sm() as s:
            row = (
                await s.execute(select(_RuntimeConfig).where(_RuntimeConfig.key == CONFIG_KEY))
            ).scalars().first()
            if row is None or not (row.value or "").strip():
                return DEFAULT_POLICY
            data = json.loads(row.value)
            if not isinstance(data, dict):
                return DEFAULT_POLICY
            return {
                "deny_prefixes": list(data.get("deny_prefixes") or []),
                "allow_prefixes": list(data.get("allow_prefixes") or []),
                "note": str(data.get("note") or ""),
            }
    except Exception:  # 读配置失败不能阻断对话：退回默认策略
        return DEFAULT_POLICY


def filter_specs(
    specs: list[dict[str, Any]], policy: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """按策略过滤工具清单，返回 (保留的工具, 被过滤掉的名字)。

    规则优先级：allow_prefixes 命中 → 保留；deny_prefixes 命中 → 丢弃；否则保留。
    allow 优先是刻意的：允许清单是"人工确认过要用的"，比粗粒度前缀拒绝更可信。
    """
    allow = tuple(policy.get("allow_prefixes") or [])
    deny = tuple(policy.get("deny_prefixes") or [])
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    for spec in specs:
        name = str(spec.get("name") or "")
        if allow and name.startswith(allow):
            kept.append(spec)
            continue
        if deny and name.startswith(deny):
            dropped.append(name)
            continue
        kept.append(spec)
    return kept, dropped


def _load_runtime_model():  # 延迟导入，避免循环依赖
    from eap.db.models import RuntimeConfig

    return RuntimeConfig


_RuntimeConfig = _load_runtime_model()
