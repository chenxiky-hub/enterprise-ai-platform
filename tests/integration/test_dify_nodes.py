"""Dify 节点级回填：把 node_executions 变成可展示的节点，并挂到发起它的链路下面。

三个容易错的点，正是这组测试要守的：
  1. **耗时不能用 created_at - finished_at**：Dify 这两个字段只到秒，
     同一秒内的节点差值恒为 0；真实耗时在 `elapsed_time`（浮点秒）。
  2. **回填必须幂等**：同一次运行重复回填不能堆出重复节点。
  3. **节点必须能归到某条链路**：靠 attributes.eap_trace_id + workflow_run_id 关联，
     否则只是往库里丢了一堆没人看的 span。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import AuditLog, ExternalSpan
from eap.observability.dify_nodes import backfill_nodes
from eap.observability.traces import trace_detail
from tests.conftest import make_settings

TRACE = "t-trace-1"
RUN = "c1e13ae6-d571-4d22-9341-fd681081e297"


class FakeConsole:
    """Dify 控制台的替身：数据形状照抄真实返回。"""

    def __init__(self) -> None:
        self.calls = 0

    async def node_executions(self, run_id: str):
        self.calls += 1
        return [
            {
                "index": 1,
                "node_id": "start",
                "predecessor_node_id": None,
                "title": "开始",
                "node_type": "start",
                "status": "succeeded",
                "elapsed_time": 0.02137,
                "created_at": 1793000662,
                "finished_at": 1793000662,
                "execution_metadata": {},
            },
            {
                "index": 1,
                "node_id": "llm",
                "predecessor_node_id": None,
                "title": "LLM",
                "node_type": "llm",
                "status": "succeeded",
                "elapsed_time": 1.846954,
                "created_at": 1793000662,
                "finished_at": 1793000663,
                "execution_metadata": {"total_tokens": 604, "prompt_tokens": 400, "completion_tokens": 204},
                "inputs": {"po": "PO1"},
                "outputs": {"text": "摘要"},
            },
            {
                "index": 1,
                "node_id": "end",
                "predecessor_node_id": None,
                "title": "结束",
                "node_type": "end",
                "status": "succeeded",
                "elapsed_time": 0.023427,
                "created_at": 1793000663,
                "finished_at": 1793000663,
                "execution_metadata": {},
            },
        ]


@pytest.fixture()
async def sm(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'nodes.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = build_sessionmaker(engine)
    async with session_scope(maker) as sess:
        sess.add(
            AuditLog(
                kind="tool.call",
                actor="u_admin",
                subject="dify.workflow_run",
                outcome="ok",
                trace_id=TRACE,
                detail={"workflow_run_id": RUN, "risk": "read"},
                ts=datetime.now(UTC),
            )
        )
    yield maker
    await engine.dispose()


async def test_backfill_uses_elapsed_time(sm):
    fake = FakeConsole()
    async with sm() as sess:
        n = await backfill_nodes(sess, fake, run_id=RUN, eap_trace_id=TRACE)
    assert n == 3

    async with sm() as sess:
        rows = (await sess.execute(ExternalSpan.__table__.select().where(ExternalSpan.source == "dify-nodes"))).all()

    by_name = {r.name: r for r in rows}
    assert by_name["LLM"].attributes["tokens"] == 604
    # 关键：不是 0（created_at 同秒会算出 0）
    dur_ms = (by_name["LLM"].end_ns - by_name["LLM"].start_ns) / 1e6
    assert 1800 <= dur_ms <= 1900
    assert by_name["开始"].attributes["eap_trace_id"] == TRACE


async def test_backfill_is_idempotent(sm):
    fake = FakeConsole()
    async with sm() as sess:
        await backfill_nodes(sess, fake, run_id=RUN, eap_trace_id=TRACE)
    async with sm() as sess:
        await backfill_nodes(sess, fake, run_id=RUN, eap_trace_id=TRACE)
    async with sm() as sess:
        rows = (await sess.execute(ExternalSpan.__table__.select().where(ExternalSpan.source == "dify-nodes"))).all()
    assert len(rows) == 3  # 重复回填不堆积


async def test_nodes_attach_to_trace(sm):
    fake = FakeConsole()
    async with sm() as sess:
        await backfill_nodes(sess, fake, run_id=RUN, eap_trace_id=TRACE)
    async with sm() as sess:
        d = await trace_detail(sess, TRACE)

    assert d["workflow_run_ids"] == [RUN]
    nodes = d["dify_nodes"]
    assert len(nodes) == 3
    assert {n["name"] for n in nodes} == {"开始", "LLM", "结束"}
    llm = next(n for n in nodes if n["name"] == "LLM")
    assert llm["tokens"] == 604
    assert llm["run_id"] == RUN
    # 工具 span 上带 workflow_run_id，前端据此把节点挂到它下面
    tool = next(s for s in d["spans"] if s["layer"] == "工具")
    assert tool["detail"]["workflow_run_id"] == RUN
