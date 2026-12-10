"""降级编排的集成测试：真实走一遍 ChatService（事件 → 落库 → 粘性）。

单元测试覆盖了 guarded_stream 的机制，这里覆盖**接线**：
  * 主模型失败 → SSE 出现 degraded 事件 → 用户看到备用模型的回答
  * DONE / 数据库消息都标注"实际服务"的厂商与模型
  * 同一会话下一轮直接走备用（粘性），不再重试主模型
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from eap.chat.provider import Chunk, UpstreamUnavailable
from eap.db import Base, build_engine
from eap.db.models import Message
from eap.platform_gateway.app import create_app
from eap.resilience import ResilienceConfig, init_resilience
from tests.conftest import make_settings


class FailProvider:
    name = "fail"

    def __init__(self, counter: list[int]) -> None:
        self._counter = counter

    async def stream(self, *, messages, model, tools=None) -> AsyncIterator[Chunk]:
        self._counter.append(1)
        raise UpstreamUnavailable("模拟主厂商 503")
        yield Chunk(kind="text", text="")  # pragma: no cover


class BackupProvider:
    name = "backup"

    async def stream(self, *, messages, model, tools=None) -> AsyncIterator[Chunk]:
        yield Chunk(kind="text", text="备用")
        yield Chunk(kind="text", text="回答")


@pytest.fixture()
async def env(tmp_path, monkeypatch):
    s = make_settings(
        chat={
            "provider": "replay",
            "replay_delay_ms": 0,
            "vendors": {
                "v1": {"base_url": "http://x/v1", "api_key": "k1"},
                "v2": {"base_url": "http://y/v1", "api_key": "k2"},
            },
            "models": [
                {"id": "primary", "vendor": "v1", "model": "p", "label": "P"},
                {"id": "backup", "vendor": "v2", "model": "b", "label": "B"},
            ],
            "default_model": "primary",
        },
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'degrade.db'}"},
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    app = create_app(s)
    # 覆盖弹性参数：不重试、不熔断，让"第一轮必然降级"可复现
    init_resilience(
        ResilienceConfig(
            retry_max=0,
            breaker_fail_threshold=99,
            fallback_chain=("backup",),
            fallback_chain_tools=("backup",),
            fallback_deadline_s=10,
            sticky_ttl_s=600,
        ),
        app.state.sessionmaker,
    )

    primary_calls: list[int] = []
    monkeypatch.setattr(
        "eap.chat.service.build_provider_for",
        lambda _settings, vendor: (FailProvider(primary_calls) if vendor.name == "v1" else BackupProvider()),
    )
    monkeypatch.setattr(
        "eap.chat.fallback.build_provider_for",
        lambda _settings, vendor: (FailProvider(primary_calls) if vendor.name == "v1" else BackupProvider()),
    )
    from eap.chat import stickiness

    stickiness.reset()
    return app, primary_calls


async def _post(app, payload: dict) -> list[dict]:
    out: list[dict] = []
    name = ""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        async with c.stream(
            "POST",
            "/v1/chat",
            json=payload,
            headers={"x-eap-user-id": "u_planner", "x-eap-data-scope": "warehouse=NB"},
        ) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                    assert data["type"] == name
                    out.append(data)
    return out


@pytest.mark.asyncio
async def test_degrade_emits_event_and_marks_serving_model(env):
    app, primary_calls = env
    frames = await _post(app, {"message": "你好"})

    types = [f["type"] for f in frames]
    assert types[0] == "message_start"
    assert "degraded" in types, "降级必须有可见事件，不能只打日志"
    assert types[-1] == "done"

    done = frames[-1]
    assert done["degraded"] is True
    assert done["vendor"] == "v2" and done["model_name"] == "b", "DONE 必须标注实际服务的厂商与模型"
    assert done["message"] == "备用回答"
    assert primary_calls, "主模型应被尝试过一次"

    # 落库的助手消息标注实际服务的厂商（降级时便于回溯）
    sid = frames[0]["session_id"]
    async with app.state.sessionmaker() as s:
        rows = (await s.execute(select(Message).where(Message.session_id == sid))).scalars().all()
    assistant = [r for r in rows if r.role == "assistant"]
    assert assistant and assistant[-1].name == "v2:b"
    assert assistant[-1].content == "备用回答"


@pytest.mark.asyncio
async def test_second_turn_sticks_to_backup_without_retrying_primary(env):
    app, primary_calls = env
    first = await _post(app, {"message": "第一轮"})
    sid = first[0]["session_id"]
    calls_after_first = len(primary_calls)

    second = await _post(app, {"message": "第二轮", "session_id": sid})
    types = [f["type"] for f in second]
    # 粘性生效：本轮直接从备用开始，主模型不再被尝试，因此不会再有 degraded 事件
    assert len(primary_calls) == calls_after_first, "粘性期内不应再打主模型"
    assert "degraded" not in types
    assert second[-1]["vendor"] == "v2"
