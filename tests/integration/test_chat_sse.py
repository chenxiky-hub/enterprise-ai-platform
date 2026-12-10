"""SSE 契约测试：锁定事件顺序、字段、持久化与越权。

这些断言就是前后端的共同契约——前端可以放心按此渲染。
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings


def _settings(tmp_path):
    return make_settings(
        chat={"provider": "replay", "replay_delay_ms": 0},
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'chat.db'}"},
    )


@pytest.fixture()
async def env(tmp_path):
    s = _settings(tmp_path)
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    return s


async def _frames(client: AsyncClient, payload: dict, headers: dict) -> list[dict]:
    out: list[dict] = []
    name = ""
    async with client.stream("POST", "/v1/chat", json=payload, headers=headers) as resp:
        assert resp.status_code == 200, await resp.aread()
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["x-accel-buffering"] == "no"
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
                assert data["type"] == name, "event 行与 data.type 必须一致"
                out.append(data)
    return out


def _hdr(uid: str = "u_planner") -> dict:
    return {"x-eap-user-id": uid, "x-eap-data-scope": "warehouse=NB"}


async def test_event_order_and_frame_shape(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        frames = await _frames(c, {"message": "帮我查下 PO202403210003 到哪了"}, _hdr())

    types = [f["type"] for f in frames]
    assert types[0] == "message_start"
    assert types[-1] == "done"
    assert "reasoning_delta" in types
    assert "text_delta" in types
    assert types.index("reasoning_delta") < types.index("text_delta")

    # seq 单调递增
    assert [f["seq"] for f in frames] == sorted(f["seq"] for f in frames)
    # v1.3.0 新增 degraded 事件（主模型不可用时下发）；单 Agent 事件序列不变
    assert frames[0]["v"] == "1.3.0"
    assert frames[0]["provider"] == "replay"  # 不伪装成真实模型
    assert all(f["run_id"] == frames[0]["run_id"] for f in frames)

    # done 里带完整文本
    done = frames[-1]
    assert done["message"].strip()
    assert done["elapsed_ms"] >= 0


async def test_messages_persisted_and_title_from_first_message(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        frames = await _frames(c, {"message": "这是一条用来测试标题截断的很长很长的用户问题"}, _hdr())
        sid = frames[0]["session_id"]

        msgs = (await c.get(f"/v1/sessions/{sid}/messages", headers=_hdr())).json()
        assert msgs["count"] == 2
        assert msgs["items"][0]["role"] == "user"
        assert msgs["items"][1]["role"] == "assistant"
        assert msgs["items"][1]["content"].strip()

        sess = (await c.get(f"/v1/sessions/{sid}", headers=_hdr())).json()
        assert len(sess["title"]) <= 32
        assert sess["message_count"] == 2

        # 时间戳必须来自同一时区来源。
        # 踩过的坑：created_at 由 Python 写 UTC，updated_at 曾用 DB 的 NOW()，
        # 在 MySQL(本地时区 CST) 上同一行相差 8 小时，按 updated_at 排序会错位。
        created = datetime.fromisoformat(sess["created_at"])
        updated = datetime.fromisoformat(sess["updated_at"])
        assert abs((updated - created).total_seconds()) < 60, "created_at 与 updated_at 时区不一致"


async def test_continue_existing_session(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await _frames(c, {"message": "第一句"}, _hdr())
        sid = first[0]["session_id"]
        await _frames(c, {"message": "第二句", "session_id": sid}, _hdr())
        msgs = (await c.get(f"/v1/sessions/{sid}/messages", headers=_hdr())).json()
    assert msgs["count"] == 4


async def test_rename_list_delete(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        frames = await _frames(c, {"message": "会话管理测试"}, _hdr())
        sid = frames[0]["session_id"]

        r = await c.patch(f"/v1/sessions/{sid}", json={"title": "采购问单"}, headers=_hdr())
        assert r.status_code == 200 and r.json()["title"] == "采购问单"

        listed = (await c.get("/v1/sessions", headers=_hdr())).json()
        assert any(i["id"] == sid for i in listed["items"])

        assert (await c.delete(f"/v1/sessions/{sid}", headers=_hdr())).status_code == 200
        listed2 = (await c.get("/v1/sessions", headers=_hdr())).json()
        assert all(i["id"] != sid for i in listed2["items"])


async def test_other_user_cannot_read_session(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        frames = await _frames(c, {"message": "私有会话"}, _hdr("u_planner"))
        sid = frames[0]["session_id"]
        r = await c.get(f"/v1/sessions/{sid}/messages", headers=_hdr("u_other"))
    assert r.status_code == 403


async def test_unknown_model_rejected_before_stream(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/chat", json={"message": "hi", "model": "gpt-9-turbo"}, headers=_hdr())
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_REQUEST"


async def test_missing_token_is_401(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/chat", json={"message": "hi"})
    assert r.status_code == 401


# ============================ 多厂商 ============================

MULTI = {
    "provider": "replay",
    "replay_delay_ms": 0,
    "vendors": {
        "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-ds"},
        "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key": "sk-qw"},
    },
    "models": [
        {
            "id": "deepseek-chat",
            "vendor": "deepseek",
            "model": "deepseek-chat",
            "label": "DeepSeek V3",
            "aliases": ["fast", "default"],
        },
        {"id": "qwen-max", "vendor": "qwen", "model": "qwen-max", "label": "通义千问 Max"},
    ],
    "default_model": "deepseek-chat",
}


@pytest.fixture()
async def multi_env(tmp_path):
    s = make_settings(chat=MULTI, db={"url": f"sqlite+aiosqlite:///{tmp_path / 'multi.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    return s


async def test_models_endpoint_exposes_vendor_catalog(multi_env):
    """前端下拉的数据源：必须带 vendor 分组、label、默认项。"""
    app = create_app(multi_env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/v1/models", headers=_hdr())
    assert r.status_code == 200
    body = r.json()
    assert body["default"] == "deepseek-chat"
    assert body["vendors"] == ["deepseek", "qwen"]
    assert {i["id"] for i in body["items"]} == {"deepseek-chat", "qwen-max"}
    assert [i["id"] for i in body["items"] if i["is_default"]] == ["deepseek-chat"]


async def test_chat_routes_to_selected_vendor(multi_env):
    """选 qwen-max 时，message_start 必须回传 vendor=qwen、model_name=qwen-max。"""
    app = create_app(multi_env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        frames = await _frames(c, {"message": "你好", "model": "qwen-max"}, _hdr())
    start = frames[0]
    assert start["vendor"] == "qwen"
    assert start["model_name"] == "qwen-max"
    assert start["model"] == "qwen-max"
    assert frames[-1]["vendor"] == "qwen"


async def test_alias_still_selectable(multi_env):
    """老前端只传 default/strong 别名也要能跑。"""
    app = create_app(multi_env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        frames = await _frames(c, {"message": "你好", "model": "default"}, _hdr())
    assert frames[0]["model"] == "deepseek-chat"
    assert frames[0]["vendor"] == "deepseek"
