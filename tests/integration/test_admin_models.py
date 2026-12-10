"""模型设置接口：厂商 + Key + 目录的增删改，以及"Key 只进不出"。

核心断言：**任何响应里都不能出现 API Key 明文**。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, session_scope
from eap.db.models import ModelVendor
from eap.platform_gateway.app import create_app
from eap.security.secrets import SecretBox
from tests.conftest import make_settings

SECRET = "unit-master-key-0123456789abcdefgh"
RAW_KEY = "sk-secret-value-should-never-leak-9876"


def _settings(tmp_path, **over):
    base: dict = {
        "db": {"url": f"sqlite+aiosqlite:///{tmp_path / 'admin.db'}"},
        "security": {"secret_key": SECRET},
    }
    base.update(over)
    return make_settings(**base)


@pytest.fixture()
async def env(tmp_path):
    s = _settings(tmp_path)
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    return s


def _hdr() -> dict:
    return {"x-eap-user-id": "u_admin", "x-eap-data-scope": ""}


async def test_create_vendor_never_returns_plaintext_key(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/v1/admin/model-vendors",
            headers=_hdr(),
            json={
                "name": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": RAW_KEY,
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
    assert body["name"] == "deepseek"
    assert body["api_key_hint"] == "sk-..." + RAW_KEY[-4:]
    assert body["has_key"] is True
    assert RAW_KEY not in r.text  # 整个响应体都不允许出现明文


async def test_key_stored_encrypted_in_db(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.post(
            "/v1/admin/model-vendors",
            headers=_hdr(),
            json={
                "name": "qwen",
                "base_url": "https://x/v1",
                "api_key": RAW_KEY,
            },
        )
    async with session_scope(app.state.sessionmaker) as s:
        row = (await s.execute(_select_vendor())).scalar_one()
    assert RAW_KEY not in row.api_key_ct  # 库里不能是明文
    assert SecretBox(SECRET).decrypt(row.api_key_ct) == RAW_KEY


def _select_vendor():
    from sqlalchemy import select

    return select(ModelVendor)


async def test_partial_update_keeps_existing_key(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        created = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "zhipu",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        r = await c.patch(
            f"/v1/admin/model-vendors/{created['id']}", headers=_hdr(), json={"timeout_s": 60}
        )  # 不传 api_key
        assert r.status_code == 200
        assert r.json()["api_key_hint"] == created["api_key_hint"]
        assert r.json()["timeout_s"] == 60


async def test_created_model_appears_in_public_catalog(env):
    """写完目录后 /v1/models 必须立刻可见（缓存失效生效，不需重启）。"""
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        await c.post(
            "/v1/admin/models",
            headers=_hdr(),
            json={
                "id": "deepseek-chat",
                "vendor_id": v["id"],
                "model_name": "deepseek-chat",
                "label": "DeepSeek V3",
                "aliases": ["fast", "default"],
            },
        )
        cat = (await c.get("/v1/models", headers=_hdr())).json()
    assert cat["vendors"] == ["deepseek"]
    assert cat["default"] == "deepseek-chat"
    assert cat["items"][0]["label"] == "DeepSeek V3"


async def test_alias_conflict_rejected(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "deepseek",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        await c.post(
            "/v1/admin/models",
            headers=_hdr(),
            json={
                "id": "m1",
                "vendor_id": v["id"],
                "model_name": "m1",
                "aliases": ["fast"],
            },
        )
        r = await c.post(
            "/v1/admin/models",
            headers=_hdr(),
            json={
                "id": "m2",
                "vendor_id": v["id"],
                "model_name": "m2",
                "aliases": ["fast"],
            },
        )
    assert r.status_code == 409
    assert "别名已被占用" in r.json()["error"]["message"]


async def test_delete_vendor_cascades_models(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "tmp",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        await c.post(
            "/v1/admin/models",
            headers=_hdr(),
            json={
                "id": "tmp-m",
                "vendor_id": v["id"],
                "model_name": "tmp-m",
            },
        )
        assert (await c.delete(f"/v1/admin/model-vendors/{v['id']}", headers=_hdr())).status_code == 200
        left = (await c.get("/v1/admin/models", headers=_hdr())).json()
    assert left["count"] == 0


async def test_write_requires_secret_key(tmp_path):
    """没配 EAP_SECURITY__SECRET_KEY 时，写接口要明确拒绝，而不是明文落库。"""
    s = _settings(tmp_path, security={"secret_key": ""})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/v1/admin/model-vendors",
            headers=_hdr(),
            json={
                "name": "nokey",
                "base_url": "https://x/v1",
                "api_key": RAW_KEY,
            },
        )
    assert r.status_code == 400
    assert "SECRET_KEY" in r.json()["error"]["message"]


async def test_vendor_without_models_does_not_fall_back_to_env(tmp_path):
    """配了厂商但没建模型时，目录必须为空并提示去建模型。

    踩过的坑：这里曾静默回退到 .env 的静态目录，用户配好真 Key 却仍在回放，
    表现成"配了没反应"。现在必须显式暴露中间态。
    """
    s = _settings(
        tmp_path,
        # .env 侧给一套"有模型"的配置，若发生回退就能被这条测试抓到
        chat={"provider": "auto", "allowed_models": ["fast", "default", "strong"]},
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.post(
            "/v1/admin/model-vendors",
            headers=_hdr(),
            json={
                "name": "ds",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": RAW_KEY,
            },
        )
        cat = (await c.get("/v1/models", headers=_hdr())).json()
        # 聊天也必须明确报"目录为空"，而不是偷偷回放
        r = await c.post("/v1/chat", headers=_hdr(), json={"message": "hi"})

    assert cat["items"] == []
    assert cat["needs_setup"] is True
    assert cat["vendors"] == []  # 没有模型就不该列出厂商
    assert r.status_code == 400
    assert "模型目录为空" in r.text


async def test_set_default_is_exclusive_and_visible(env):
    """「设为默认」必须全局唯一，并立刻反映到 /v1/models。"""
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "ds",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        for mid in ("m-a", "m-b"):
            await c.post(
                "/v1/admin/models",
                headers=_hdr(),
                json={
                    "id": mid,
                    "vendor_id": v["id"],
                    "model_name": mid,
                },
            )
        r = await c.post("/v1/admin/models/m-b/default", headers=_hdr())
        assert r.status_code == 200

        items = (await c.get("/v1/admin/models", headers=_hdr())).json()["items"]
        defaults = [i["id"] for i in items if i["is_default"]]
        cat = (await c.get("/v1/models", headers=_hdr())).json()

    assert defaults == ["m-b"]  # 有且仅有一个
    assert cat["default"] == "m-b"


async def test_switch_default_keeps_single(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "ds",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        for mid in ("a1", "a2", "a3"):
            await c.post(
                "/v1/admin/models",
                headers=_hdr(),
                json={
                    "id": mid,
                    "vendor_id": v["id"],
                    "model_name": mid,
                },
            )
        await c.post("/v1/admin/models/a1/default", headers=_hdr())
        await c.post("/v1/admin/models/a3/default", headers=_hdr())
        items = (await c.get("/v1/admin/models", headers=_hdr())).json()["items"]
    assert [i["id"] for i in items if i["is_default"]] == ["a3"]


async def test_disabled_model_cannot_be_default(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "ds",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        await c.post(
            "/v1/admin/models",
            headers=_hdr(),
            json={
                "id": "off",
                "vendor_id": v["id"],
                "model_name": "off",
                "enabled": False,
            },
        )
        r = await c.post("/v1/admin/models/off/default", headers=_hdr())
    assert r.status_code == 400
    assert "停用" in r.json()["error"]["message"]


async def test_deleting_default_hands_over(env):
    """删掉默认模型时，默认项应顺延，而不是指向已删除的记录。"""
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        v = (
            await c.post(
                "/v1/admin/model-vendors",
                headers=_hdr(),
                json={
                    "name": "ds",
                    "base_url": "https://x/v1",
                    "api_key": RAW_KEY,
                },
            )
        ).json()
        for mid in ("x1", "x2"):
            await c.post(
                "/v1/admin/models",
                headers=_hdr(),
                json={
                    "id": mid,
                    "vendor_id": v["id"],
                    "model_name": mid,
                },
            )
        await c.post("/v1/admin/models/x1/default", headers=_hdr())
        await c.delete("/v1/admin/models/x1", headers=_hdr())
        items = (await c.get("/v1/admin/models", headers=_hdr())).json()["items"]
    assert [i["id"] for i in items if i["is_default"]] == ["x2"]
