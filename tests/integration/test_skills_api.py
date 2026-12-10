"""技能接口：列表、分类、详情、停用隐藏。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import Skill
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings


def _hdr() -> dict:
    return {"x-eap-user-id": "u_tester"}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'sk.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_scope(build_sessionmaker(engine)) as sess:
        sess.add_all(
            [
                Skill(
                    id="a",
                    name="查订单",
                    description="查状态",
                    category="采购",
                    prompt="查 {{单号}}",
                    tools=["ifs.order_status"],
                    sort_order=1,
                ),
                Skill(
                    id="b", name="库存", description="看库存", category="仓储", prompt="看库存", tools=[], sort_order=0
                ),
                Skill(id="c", name="停用的", description="不该出现", category="采购", prompt="x", enabled=False),
            ]
        )
    await engine.dispose()
    return s


async def test_list_groups_by_category_and_hides_disabled(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/skills", headers=_hdr())).json()
    assert body["count"] == 2
    assert body["categories"] == ["仓储", "采购"]
    assert [i["id"] for i in body["items"]] == ["b", "a"]  # 按分类、sort_order 排
    assert body["items"][1]["tools"] == ["ifs.order_status"]


async def test_detail_and_prompt_template(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/skills/a", headers=_hdr())).json()
        missing = await c.get("/v1/skills/nope", headers=_hdr())
        disabled = await c.get("/v1/skills/c", headers=_hdr())
    assert body["prompt"] == "查 {{单号}}"
    assert missing.status_code == 404
    assert disabled.status_code == 404
