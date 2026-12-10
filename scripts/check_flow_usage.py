"""巡检：编排里跑过 Agent、但没有对应用量记录的运行。

为什么需要它：
    计量写入曾经因为一个字段超长被静默吞掉，账单少算而界面一切正常。
    strict=True 之后新运行不会再出这种问题，但仍需要一条**可定时跑的检查**：
    万一将来又有人加了绕过 record_usage 的模型调用路径，这个脚本会立刻暴露。

用法：
    python scripts/check_flow_usage.py          # 只报最近 7 天
    python scripts/check_flow_usage.py --days 30
    python scripts/check_flow_usage.py --all
退出码：0 = 无缺口；1 = 发现缺口（可用于 CI / 定时任务告警）
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select  # noqa: E402

from eap.db.base import build_engine, build_sessionmaker  # noqa: E402
from eap.db.models import FlowRun, FlowStep, LlmUsage  # noqa: E402
from eap.settings import get_settings  # noqa: E402


async def main(days: int | None) -> int:
    settings = get_settings()
    engine = build_engine(settings)
    sm = build_sessionmaker(engine)
    gaps: list[tuple[str, str, str]] = []

    async with sm() as s:
        query = select(FlowRun).order_by(FlowRun.started_at.desc())
        if days is not None:
            query = query.where(FlowRun.started_at >= datetime.now(UTC) - timedelta(days=days))
        runs = (await s.execute(query)).scalars().all()

        for run in runs:
            steps = (
                (await s.execute(select(FlowStep).where(FlowStep.run_id == run.id))).scalars().all()
            )
            agent_steps = [x for x in steps if x.node_type == "agent" and x.status == "ok"]
            if not agent_steps:
                continue
            used = (
                (await s.execute(select(LlmUsage.id).where(LlmUsage.run_id == run.id))).scalars().all()
            )
            if not used:
                gaps.append((run.id, run.trace_id, f"{len(agent_steps)} 个 agent 节点"))

    await engine.dispose()

    scope = "全部" if days is None else f"最近 {days} 天"
    if not gaps:
        print(f"✓ {scope}：所有跑过 Agent 的编排运行都有用量记录")
        return 0

    print(f"✗ {scope}：发现 {len(gaps)} 条运行缺用量记录")
    for run_id, trace_id, note in gaps:
        print(f"   run={run_id} trace={trace_id} {note}")
    print("\n处理建议：这些运行的钱没有进账。查 record_usage 调用路径是否被绕过。")
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(None if args.all else args.days)))
