"""Agent 版本：编号、去重、发布、回滚、对比、不可变。

这组测试守的是证据链第 2 段——**"当时用的是哪一版提示词"必须能查**。
所以重点不在"能存"，而在：
  * 同内容不产生垃圾版本
  * 同一时刻只有一个 published
  * 版本生成后不可变（改配置不影响历史）
  * 回滚是"新版本"而不是"指针回退"，时间轴保持线性
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.agents import versioning
from eap.db.models import AgentDef, AgentVersion, Base


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        yield s
    await engine.dispose()


async def _make_agent(session, name="purchase_analyst", prompt="你是采购分析师。"):
    agent = AgentDef(
        name=name,
        display_name="采购分析师",
        role="executor",
        description="分析采购数据",
        system_prompt=prompt,
        allowed_tools=json.dumps(["ifs.order_status"]),
        max_rounds=2,
    )
    session.add(agent)
    await session.commit()
    return agent


@pytest.mark.asyncio
async def test_version_numbering_and_dedupe(session):
    agent = await _make_agent(session)

    v1, created = await versioning.create_version(session, agent, note="初始")
    assert created and v1.version == 1

    same, created2 = await versioning.create_version(session, agent, note="没改东西")
    assert created2 is False and same.version == 1, "内容相同不应产生新版本"

    agent.system_prompt = "你是资深采购分析师，必须给出结论。"
    await session.commit()
    v2, created3 = await versioning.create_version(session, agent, note="加强语气")
    assert created3 and v2.version == 2


@pytest.mark.asyncio
async def test_only_one_published(session):
    agent = await _make_agent(session)
    v1, _ = await versioning.create_version(session, agent)
    agent.system_prompt = "第二版提示词"
    await session.commit()
    v2, _ = await versioning.create_version(session, agent)

    await versioning.publish(session, agent, v1.version)
    await versioning.publish(session, agent, v2.version)

    rows = (await session.execute(select(AgentVersion))).scalars().all()
    published = [r.version for r in rows if r.status == "published"]
    assert published == [v2.version], "同一时刻只能有一个 published"
    assert agent.published_version == v2.version


@pytest.mark.asyncio
async def test_version_is_immutable(session):
    agent = await _make_agent(session, prompt="原始提示词")
    v1, _ = await versioning.create_version(session, agent)

    agent.system_prompt = "改过之后的提示词"
    await session.commit()

    stored = (
        await session.execute(select(AgentVersion).where(AgentVersion.id == v1.id))
    ).scalar_one()
    assert stored.snapshot["system_prompt"] == "原始提示词", "历史版本不得被后续修改影响"


@pytest.mark.asyncio
async def test_rollback_creates_new_version(session):
    agent = await _make_agent(session, prompt="v1 提示词")
    v1, _ = await versioning.create_version(session, agent)
    agent.system_prompt = "v2 提示词"
    await session.commit()
    v2, _ = await versioning.create_version(session, agent)
    await versioning.publish(session, agent, v2.version)

    rolled = await versioning.rollback(session, agent, v1.version, created_by="admin")

    assert rolled.version == 3, "回滚要生成新版本，而不是把指针拨回去"
    assert rolled.status == "published"
    assert rolled.snapshot["system_prompt"] == "v1 提示词"
    assert "回滚自 v1" in rolled.note
    assert agent.published_version == 3

    # 历史仍然查得到：v2 还在，只是 archived
    rows = {r.version: r for r in (await session.execute(select(AgentVersion))).scalars().all()}
    assert rows[2].snapshot["system_prompt"] == "v2 提示词"
    assert rows[2].status == "archived"


@pytest.mark.asyncio
async def test_published_snapshot_is_what_runtime_reads(session):
    agent = await _make_agent(session, prompt="线上版提示词")
    v1, _ = await versioning.create_version(session, agent)
    await versioning.publish(session, agent, v1.version)

    # 之后有人直接改了配置（但没发布）
    agent.system_prompt = "草稿提示词，还没发布"
    await session.commit()

    snap, ver = await versioning.published_snapshot(session, agent.name)
    assert ver == v1.version
    assert snap is not None
    assert snap["system_prompt"] == "线上版提示词", "运行时必须读已发布快照，而不是实时行"


@pytest.mark.asyncio
async def test_unpublished_agent_returns_none(session):
    agent = await _make_agent(session)
    await versioning.create_version(session, agent)  # 只生成草稿
    snap, ver = await versioning.published_snapshot(session, agent.name)
    assert snap is None and ver == 0


def test_diff_reports_only_changed_fields():
    before = {"display_name": "A", "system_prompt": "旧", "allowed_tools": ["t1"], "max_rounds": 2}
    after = {"display_name": "A", "system_prompt": "新", "allowed_tools": ["t1"], "max_rounds": 2}
    changes = versioning.diff(before, after)
    assert len(changes) == 1
    assert changes[0]["field"] == "system_prompt"
    assert changes[0]["before"] == "旧" and changes[0]["after"] == "新"


def test_snapshot_excludes_ops_fields():
    agent = AgentDef(
        name="x",
        display_name="X",
        role="executor",
        description="",
        system_prompt="p",
        allowed_tools="[]",
        max_rounds=1,
        enabled=False,
        sort_order=9,
    )
    snap = versioning.snapshot_of(agent)
    assert "enabled" not in snap, "启停/排序属于运营开关，不该进行为快照"
    assert "sort_order" not in snap
    assert snap["allowed_tools"] == []
