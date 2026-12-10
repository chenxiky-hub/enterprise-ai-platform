from __future__ import annotations

import pytest
from sqlalchemy import select

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import AuditLog, Run


@pytest.fixture()
async def sm(tmp_path):
    from eap.settings import Settings

    settings = Settings(
        environment="test", auth={"mode": "disabled"}, db={"url": f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"}
    )
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield build_sessionmaker(engine)
    await engine.dispose()


async def test_insert_and_query_run(sm):
    async with session_scope(sm) as s:
        s.add(Run(id="r1", user_id="u1", session_id="s1", trace_id="t1", input_text="查 SO-1001"))
    async with session_scope(sm) as s:
        row = (await s.execute(select(Run).where(Run.id == "r1"))).scalar_one()
    assert row.user_id == "u1"
    assert row.status == "running"


async def test_audit_detail_json_column(sm):
    async with session_scope(sm) as s:
        s.add(
            AuditLog(
                kind="tool.call",
                actor="u1",
                subject="ifs.order_status",
                outcome="ok",
                trace_id="t1",
                detail={"order_no": "PO1"},
            )
        )
    async with session_scope(sm) as s:
        row = (await s.execute(select(AuditLog))).scalar_one()
    assert row.detail["order_no"] == "PO1"
