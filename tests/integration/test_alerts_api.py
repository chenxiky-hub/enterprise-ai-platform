"""告警 API 集成：规则 CRUD、事件状态机（open → ack → closed）、权限。

验收链路的服务端部分：制造错误 → 引擎建事件 → 管理员认领/关闭。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from eap.alerts.engine import evaluate_once
from eap.db import Base, build_engine, build_sessionmaker
from eap.db.models import LlmUsage, User
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}
BASE_TIME = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'alerts.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with sm() as sess:
        sess.add(
            User(
                id="u_admin",
                username="admin",
                display_name="管理员",
                user_type="dingtalk_employee",
                dingtalk_user_id="dt_admin",
                is_superuser=True,
            )
        )
        await sess.commit()
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c, sm
    await engine.dispose()


async def _seed_errors(sm, *, errors: int, ok: int) -> None:
    at = BASE_TIME + timedelta(seconds=60)
    async with sm() as session:
        for i in range(ok):
            session.add(LlmUsage(trace_id=f"tr_ok_{i}", status="ok", latency_ms=100, created_at=at))
        for i in range(errors):
            session.add(
                LlmUsage(
                    trace_id=f"tr_e_{i}",
                    status="error",
                    latency_ms=80,
                    error_code="upstream_5xx",
                    model_name="deepseek-chat",
                    vendor="deepseek",
                    created_at=at,
                )
            )
        await session.commit()


async def test_rule_crud_and_event_lifecycle(env):
    c, sm = env

    # ① 建规则：错误率 ≥ 20%，窗口 5 分钟
    r = (
        await c.post(
            "/v1/admin/alerts/rules",
            json={"name": "错误率过高", "metric": "error_rate", "threshold": 0.2, "window_s": 300, "min_calls": 5},
            headers=HDR,
        )
    ).json()
    assert r["metric"] == "error_rate" and r["enabled"] is True
    rule_id = r["id"]

    # ② 非法指标被 422/400 拒绝
    bad = await c.post(
        "/v1/admin/alerts/rules",
        json={"name": "x", "metric": "bogus", "threshold": 1, "window_s": 300},
        headers=HDR,
    )
    assert bad.status_code in (400, 422)

    # ③ 制造错误 → 评估 → 事件 open，且带失败 trace_id
    await _seed_errors(sm, errors=3, ok=10)
    created = await evaluate_once(sm, now=BASE_TIME + timedelta(minutes=5), notify=False)
    assert len(created) == 1

    events = (await c.get("/v1/admin/alerts/events?state=open", headers=HDR)).json()
    assert events["counts"]["open"] == 1
    ev = events["events"][0]
    assert ev["rule_name"] == "错误率过高"
    assert ev["trace_id"].startswith("tr_e_")
    assert ev["metric_label"] == "错误率"
    event_id = ev["id"]

    # ④ 认领 → ack，责任人记录在案
    acked = (await c.post(f"/v1/admin/alerts/events/{event_id}/ack", headers=HDR)).json()
    assert acked["state"] == "ack" and acked["owner"] == "u_admin"
    assert acked["ack_by"] == "u_admin"

    # ⑤ 再次认领被拒绝（已是 ack）
    again = await c.post(f"/v1/admin/alerts/events/{event_id}/ack", headers=HDR)
    assert again.status_code in (400, 422)

    # ⑥ 关闭 → closed，规则恢复评估资格
    closed = (await c.post(f"/v1/admin/alerts/events/{event_id}/close", headers=HDR)).json()
    assert closed["state"] == "closed" and closed["closed_by"] == "u_admin"

    counts = (await c.get("/v1/admin/alerts/events", headers=HDR)).json()["counts"]
    assert counts == {"open": 0, "ack": 0, "closed": 1}

    # ⑦ 规则可改、可禁用、可删；删规则后事件保留（rule_name 快照）
    patched = (await c.patch(f"/v1/admin/alerts/rules/{rule_id}", json={"threshold": 0.5}, headers=HDR)).json()
    assert patched["threshold"] == 0.5
    assert (await c.delete(f"/v1/admin/alerts/rules/{rule_id}", headers=HDR)).json()["ok"] == "true"
    left = (await c.get("/v1/admin/alerts/events", headers=HDR)).json()
    assert left["counts"]["closed"] == 1  # 事件还在
    assert left["events"][0]["rule_name"] == "错误率过高"


async def test_metrics_summary_endpoint(env):
    c, sm = env
    await _seed_errors(sm, errors=2, ok=8)
    # 测试库数据的 created_at 是固定值，会被真实 now 排除在窗口外；
    # 这一条用例用真实时间再灌一批，模拟"刚刚发生的调用"。
    real_now = datetime.now(UTC)
    async with sm() as session:
        for i in range(10):
            session.add(
                LlmUsage(
                    trace_id=f"tr_now_{i}",
                    status="error" if i < 3 else "ok",
                    latency_ms=100 + i,
                    model_id="deepseek-chat",
                    vendor="deepseek",
                    agent="采购助手",
                    created_at=real_now,
                )
            )
        await session.commit()

    resp = await c.get("/v1/admin/metrics/summary?window=86400&group_by=model,agent", headers=HDR)
    body = resp.json()
    assert resp.status_code == 200
    assert body["dims"] == ["model", "agent"]
    assert body["totals"]["calls"] >= 10
    # 找到刚刚灌进去的那一组（固定时间的历史数据可能也在大窗口里）
    top = next(g for g in body["groups"] if g["agent"] == "采购助手")
    assert top["model"] == "deepseek-chat"
    assert top["calls"] == 10
    assert top["error_rate"] == 0.3
    assert top["p95_ms"] > 0
    assert "cost_per_call" in top

    # 非法窗口被拒绝
    bad = await c.get("/v1/admin/metrics/summary?window=37", headers=HDR)
    assert bad.status_code in (400, 422)


async def test_acceptance_alert_within_30s(env):
    """验收标准：人为制造错误 → 评估循环 30 秒内产出 open 事件（带链路 ID）。"""
    import asyncio
    from datetime import datetime as dt

    from eap.alerts.engine import start_loop

    c, sm = env

    r = (
        await c.post(
            "/v1/admin/alerts/rules",
            json={"name": "错误率过高", "metric": "error_rate", "threshold": 0.2, "window_s": 60, "min_calls": 5},
            headers=HDR,
        )
    ).json()
    assert r["id"]

    # 启动真实评估循环（1 秒一轮，远快于生产的 30 秒——同一套代码路径）
    task = start_loop(sm, interval_s=1.0)
    try:
        # "人为制造一次上游 5xx"：10 次调用里 6 次失败（错率 0.6 > 0.2）
        real_now = dt.now(UTC)
        async with sm() as session:
            for i in range(10):
                session.add(
                    LlmUsage(
                        trace_id=f"tr_5xx_{i}",
                        status="error" if i < 6 else "ok",
                        latency_ms=120,
                        error_code="upstream_5xx" if i < 6 else "",
                        model_name="deepseek-chat",
                        vendor="deepseek",
                        created_at=real_now,
                    )
                )
            await session.commit()

        # 30 秒内必须出现 open 事件（验收线）
        deadline = asyncio.get_event_loop().time() + 30
        event = None
        while asyncio.get_event_loop().time() < deadline:
            body = (await c.get("/v1/admin/alerts/events?state=open", headers=HDR)).json()
            if body["events"]:
                event = body["events"][0]
                break
            await asyncio.sleep(0.5)
        assert event is not None, "30 秒内未收到告警事件"
        assert event["metric"] == "error_rate"
        assert event["value"] >= 0.2
        assert event["trace_id"].startswith("tr_5xx_")  # 能点进链路定位

        # 认领 → 关闭（处置闭环）
        acked = (await c.post(f"/v1/admin/alerts/events/{event['id']}/ack", headers=HDR)).json()
        assert acked["state"] == "ack"
        closed = (await c.post(f"/v1/admin/alerts/events/{event['id']}/close", headers=HDR)).json()
        assert closed["state"] == "closed"
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
