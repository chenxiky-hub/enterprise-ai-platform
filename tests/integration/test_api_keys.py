"""虚拟 API Key + OpenAI 兼容入口。"""

from __future__ import annotations

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import ApiKey, LlmUsage, User
from eap.platform_gateway.app import create_app
from eap.security.api_keys import hash_key, looks_like_api_key, new_key
from tests.conftest import make_settings

SSE = (
    'data: {"choices":[{"delta":{"content":"你好"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"，世界"}}]}\n\n'
    'data: {"choices":[{"delta":{}}],"usage":{"prompt_tokens":11,"completion_tokens":7,"total_tokens":18}}\n\n'
    "data: [DONE]\n\n"
)


# ---------------- 密钥本身 ----------------
def test_key_is_hashed_and_prefixed():
    plain, prefix, digest = new_key()
    assert plain.startswith("sk-eap-")
    assert prefix == plain[: len(prefix)]
    assert len(digest) == 64
    assert digest != plain  # 库里存哈希，不是明文
    assert digest == hash_key(plain)
    assert looks_like_api_key(f"Bearer {plain}")
    assert not looks_like_api_key("Bearer eyJhbGciOi...")


# ---------------- 夹具 ----------------
@pytest.fixture()
async def env(tmp_path):
    s = make_settings(
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'k.db'}"},
        chat={"provider": "openai", "base_url": "http://up1/v1", "api_key": "sk-real-vendor"},
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    plain, prefix, digest = new_key()
    async with session_scope(sm) as sess:
        sess.add(
            User(id="u_emp", username="emp", user_type="dingtalk_employee", password_hash="x", dingtalk_user_id="d1")
        )
        await sess.flush()
        sess.add(
            ApiKey(id="k1", user_id="u_emp", name="笔记本", prefix=prefix, key_hash=digest, allowed_models=["default"])
        )
    await engine.dispose()
    return s, plain


def _hdr(key: str) -> dict:
    return {"Authorization": f"Bearer {key}", "User-Agent": "Cursor/0.42.3"}


# ---------------- OpenAI 兼容 ----------------
@respx.mock
async def test_models_endpoint_returns_openai_shape(env):
    s, key = env
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/v1/models", headers=_hdr(key))
    body = r.json()
    assert r.status_code == 200
    assert body["object"] == "list"
    assert [m["id"] for m in body["data"]] == ["default"]  # 只放出 key 白名单内的
    assert body["data"][0]["object"] == "model"


@respx.mock
async def test_chat_completions_streams_and_meters(env):
    s, key = env
    respx.post("http://up1/v1/chat/completions").mock(
        return_value=httpx.Response(200, text=SSE, headers={"content-type": "text/event-stream"})
    )
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/v1/chat/completions",
            headers=_hdr(key),
            json={"model": "default", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        )
    body = r.json()
    assert r.status_code == 200, body
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "你好，世界"

    # 计量必须归因到这把 key 与客户端
    sm = build_sessionmaker(build_engine(s))
    async with session_scope(sm) as sess:
        row = (await sess.execute(select(LlmUsage).where(LlmUsage.source == "external_api"))).scalar_one()
    assert row.key_id == "k1"
    assert row.entry == "openai_compat"
    assert row.client == "cursor"  # 从 User-Agent 识别
    assert row.total_tokens == 18
    assert row.estimated is False


@respx.mock
async def test_model_outside_whitelist_is_forbidden(env):
    s, key = env
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/v1/chat/completions",
            headers=_hdr(key),
            json={"model": "strong", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert r.status_code == 403
    assert "无权使用" in r.json()["error"]["message"]


async def test_revoked_key_is_rejected(env):
    s, key = env
    sm = build_sessionmaker(build_engine(s))
    async with session_scope(sm) as sess:
        row = await sess.get(ApiKey, "k1")
        row.status = "revoked"
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/v1/models", headers=_hdr(key))
    assert r.status_code == 401
    assert "吊销" in r.json()["error"]["message"]


async def test_unknown_key_is_rejected(env):
    s, _ = env
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/v1/models", headers=_hdr("sk-eap-doesnotexist000000000000000000"))
    assert r.status_code == 401
