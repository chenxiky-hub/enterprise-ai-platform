from __future__ import annotations

import os

# 必须在导入 eap.settings 之前：让测试与开发者本地 .env 隔离，
# 否则本机 .env 里的 EAP_AUTH__MODE 会污染"默认值"类断言。
os.environ["EAP_ENV_FILE"] = os.path.join(os.path.dirname(__file__), "_no_env_file.env")

import pytest
from httpx import ASGITransport, AsyncClient

from eap.settings import Settings


def make_settings(**overrides) -> Settings:
    base: dict = {
        "environment": "test",
        "auth": {"mode": "disabled"},
        "otel": {"console": False},
        "db": {"url": "sqlite+aiosqlite:///:memory:"},
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"})


@pytest.fixture()
async def client_factory():
    """按需为任意 ASGI app 造 client，跨服务测试时复用同一个 transport。"""

    async def _make(app, raise_exceptions: bool = True) -> AsyncClient:
        return AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=raise_exceptions), base_url="http://testserver"
        )

    return _make
