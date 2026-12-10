"""计量与归因：客户端识别、token 估算、统计口径。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import LlmUsage
from eap.observability.usage import detect_client, estimate_tokens, record_usage
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings


def _hdr() -> dict:
    return {"x-eap-user-id": "u_admin"}


# ---------------- 纯函数 ----------------
@pytest.mark.parametrize(
    ("ua", "explicit", "expected"),
    [
        ("Cursor/0.42.3", "", "cursor"),
        ("python-httpx/0.27", "", "python"),
        ("curl/8.4.0", "", "curl"),
        ("Mozilla/5.0", "", "unknown"),
        ("whatever", "CLINE", "cline"),  # 显式头优先且归一化
    ],
)
def test_client_detection(ua, explicit, expected):
    assert detect_client(ua, explicit) == expected


def test_token_estimate_handles_chinese_and_english():
    assert estimate_tokens("") == 0
    # 中文按 1 字 1 token
    assert estimate_tokens("采购订单状态") == 6
    # 英文按 4 字符 1 token
    assert 1 <= estimate_tokens("hello world") <= 4


# ---------------- 统计接口 ----------------
@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'u.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as sess:
        sess.add(
            LlmUsage(
                user_id="u1",
                source="platform_chat",
                entry="web_chat",
                model_id="m1",
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
            )
        )
        sess.add(
            LlmUsage(
                user_id="u2",
                source="external_api",
                entry="openai_compat",
                key_prefix="sk-eap-ab12",
                client="cursor",
                model_id="m1",
                prompt_tokens=1000,
                completion_tokens=500,
                total_tokens=1500,
            )
        )
        sess.add(
            LlmUsage(
                user_id="u2",
                source="external_api",
                entry="openai_compat",
                key_prefix="sk-eap-ab12",
                client="cline",
                model_id="m2",
                prompt_tokens=200,
                completion_tokens=100,
                total_tokens=300,
                estimated=True,
            )
        )
    await engine.dispose()
    return s


async def test_summary_by_source_separates_platform_and_keys(env):
    """核心诉求：平台内流量与下发 key 的流量必须能分开看。"""
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/admin/usage/summary?group_by=source&days=7", headers=_hdr())).json()

    assert body["total_tokens"] == 1950
    by = {i["group"]: i for i in body["items"]}
    assert by["external_api"]["total_tokens"] == 1800
    assert by["platform_chat"]["total_tokens"] == 150


async def test_summary_by_key_and_client(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        by_key = (await c.get("/v1/admin/usage/summary?group_by=key", headers=_hdr())).json()
        by_client = (await c.get("/v1/admin/usage/summary?group_by=client", headers=_hdr())).json()

    assert by_key["items"][0]["group"] == "sk-eap-ab12"
    assert by_key["items"][0]["total_tokens"] == 1800
    clients = {i["group"]: i["total_tokens"] for i in by_client["items"]}
    assert clients["cursor"] == 1500 and clients["cline"] == 300


async def test_estimated_flag_is_reported(env):
    """估算值必须能单独统计出来，否则会被当成真实用量去做成本结算。"""
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/admin/usage/summary?group_by=source", headers=_hdr())).json()
    ext = next(i for i in body["items"] if i["group"] == "external_api")
    assert ext["estimated_calls"] == 1


async def test_record_usage_computes_total(env):
    sm = build_sessionmaker(build_engine(env))
    await record_usage(
        sm,
        user_id="u9",
        source="system",
        entry="cron",
        model_id="m1",
        vendor="v",
        model_name="m",
        prompt_tokens=7,
        completion_tokens=3,
    )
    async with session_scope(sm) as sess:
        from sqlalchemy import select

        row = (await sess.execute(select(LlmUsage).where(LlmUsage.user_id == "u9"))).scalar_one()
    assert row.total_tokens == 10
    assert row.estimated is False


async def test_record_usage_persists_clamped_cached_tokens(env):
    """cached_tokens 落库且被钳到 prompt_tokens 以内（上游口径异常时不产生负输入账）。"""
    sm = build_sessionmaker(build_engine(env))
    await record_usage(
        sm,
        user_id="u_cache",
        source="system",
        entry="cron",
        model_id="m1",
        vendor="v",
        model_name="m",
        prompt_tokens=100,
        completion_tokens=10,
        cached_tokens=999,  # 超过输入数：必须压回 100
    )
    async with session_scope(sm) as sess:
        from sqlalchemy import select

        row = (await sess.execute(select(LlmUsage).where(LlmUsage.user_id == "u_cache"))).scalar_one()
    assert row.cached_tokens == 100
    assert row.prompt_tokens == 100
