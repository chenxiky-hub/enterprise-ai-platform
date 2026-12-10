"""写操作审批闭环：拦下 → 建单 → 批准 → 同参数重试放行 → 一单只能用一次。

为什么测这么细：
    这是**唯一**能让模型动数据的通道。放行条件写错一次，就是一次无审批的写。
    反过来，卡太死（批了还执行不了）就退化成"只能查不能改"的老问题。
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from eap.db import Base, build_engine
from eap.db.models import Approval, Permission, Role, RolePermission, User, UserRole
from eap.mcp_gateway.app import create_app as create_mcp_app
from eap.mcp_gateway.write_approval import args_fingerprint
from tests.conftest import make_settings

UID = "u_writer_t"
WRITE_TOOL = "ifs.refund"


def _hdr(uid: str = UID) -> dict:
    return {"x-eap-user-id": uid, "x-eap-role": "r_w_t"}


def _tools_payload() -> dict:
    """上游声明一个"没有 readOnlyHint"的工具 → 风险被判为 write（fail-closed）。"""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "tools": [
                {"name": WRITE_TOOL, "description": "退款", "inputSchema": {"type": "object", "properties": {}}}
            ]
        },
    }


def _call_payload() -> dict:
    return {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "ok"}]}}


def _upstream(request: httpx.Request) -> httpx.Response:
    """按 JSON-RPC method 分流。

    用 side_effect 列表会错位（判风险、执行都走同一个 URL），
    这里按请求体判断更稳：tools/list → 工具清单，tools/call → 执行结果。
    """
    body = json.loads(request.content or b"{}")
    if body.get("method") == "tools/list":
        return httpx.Response(200, json=_tools_payload())
    return httpx.Response(200, json=_call_payload())


@pytest.fixture()
async def env(tmp_path):
    settings = make_settings(
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'wa.db'}"},
        mcp={"upstreams": {"ifs": "http://up-w"}},
    )
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add_all(
            [
                User(id=UID, username="writer_t", display_name="写操作测试员", status="active", user_type="local"),
                Role(id="r_w_t", code="writer_t", name="写测试角色"),
                Permission(id=f"tool:{WRITE_TOOL}:call", code=f"tool:{WRITE_TOOL}:call", description="工具"),
            ]
        )
        await s.flush()
        s.add_all(
            [
                RolePermission(role_id="r_w_t", permission_code=f"tool:{WRITE_TOOL}:call"),
                UserRole(user_id=UID, role_id="r_w_t"),
            ]
        )
        await s.commit()
    await engine.dispose()

    app = create_mcp_app(settings)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=True), base_url="http://t") as c:
        yield c, settings


@respx.mock
async def test_write_tool_blocked_creates_pending_approval(env):
    """第一次调用：必须被拦下，并生成一张待审批单（而不是只报错）。"""
    client, settings = env
    respx.post("http://up-w/mcp").mock(side_effect=_upstream)

    r = await client.post(f"/v1/tools/{WRITE_TOOL}", headers=_hdr(), json={"arguments": {"po": "PO1", "amount": 320}})
    assert r.status_code == 409, r.text
    aid = r.json()["error"]["details"]["approval_id"]
    assert aid and aid.startswith("ap_")

    engine = build_engine(settings)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        row = (await s.execute(select(Approval).where(Approval.id == aid))).scalar_one()
        assert row.kind == "write_action"
        assert row.status == "pending"
        assert row.target == WRITE_TOOL
        assert row.args_hash == args_fingerprint({"po": "PO1", "amount": 320})
        assert row.consumed_at is None
    await engine.dispose()


@respx.mock
async def test_duplicate_calls_reuse_same_approval(env):
    """模型反复重试不能刷出一堆重复单，否则审批人被噪音淹没。"""
    client, _settings = env
    respx.post("http://up-w/mcp").mock(side_effect=_upstream)

    ids = set()
    for _ in range(3):
        r = await client.post(f"/v1/tools/{WRITE_TOOL}", headers=_hdr(), json={"arguments": {"po": "PO1"}})
        assert r.status_code == 409
        ids.add(r.json()["error"]["details"]["approval_id"])
    assert len(ids) == 1


@respx.mock
async def test_approved_then_retry_executes_once(env):
    """批准后用相同参数重试 → 放行；再试一次 → 又被拦（一单一次）。"""
    client, settings = env
    route = respx.post("http://up-w/mcp").mock(side_effect=_upstream)

    r1 = await client.post(f"/v1/tools/{WRITE_TOOL}", headers=_hdr(), json={"arguments": {"po": "PO1"}})
    assert r1.status_code == 409
    aid = r1.json()["error"]["details"]["approval_id"]

    # 模拟审批人通过
    engine = build_engine(settings)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        row = (await s.execute(select(Approval).where(Approval.id == aid))).scalar_one()
        row.status = "approved"
        row.decided_by = "u_admin_t"
        await s.commit()
    await engine.dispose()

    r2 = await client.post(f"/v1/tools/{WRITE_TOOL}", headers=_hdr(), json={"arguments": {"po": "PO1"}})
    assert r2.status_code == 200, r2.text
    assert route.call_count >= 2

    # 消费标记已落库
    engine = build_engine(settings)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        row = (await s.execute(select(Approval).where(Approval.id == aid))).scalar_one()
        assert row.consumed_at is not None
        assert row.consumed_trace
    await engine.dispose()

    # 第三次：同一张单已被消费 → 重新拦截，并生成新单
    r3 = await client.post(f"/v1/tools/{WRITE_TOOL}", headers=_hdr(), json={"arguments": {"po": "PO1"}})
    assert r3.status_code == 409
    assert r3.json()["error"]["details"]["approval_id"] != aid


@respx.mock
async def test_different_args_need_a_new_approval(env):
    """批的是"这一笔"，换金额必须重新批——这是整套设计的关键。"""
    client, _settings = env
    respx.post("http://up-w/mcp").mock(side_effect=_upstream)

    url = f"/v1/tools/{WRITE_TOOL}"
    r1 = await client.post(url, headers=_hdr(), json={"arguments": {"po": "PO1", "amount": 320}})
    r2 = await client.post(url, headers=_hdr(), json={"arguments": {"po": "PO1", "amount": 32000}})
    a1 = r1.json()["error"]["details"]["approval_id"]
    a2 = r2.json()["error"]["details"]["approval_id"]
    assert a1 != a2
