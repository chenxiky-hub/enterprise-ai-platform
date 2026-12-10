"""评测 API 集成：用例 CRUD、手动评测、发布门禁（block 放行拦截）。

LLM 调用全部打桩（monkeypatch eap.evals.runner._call_agent）：
门禁与判分逻辑才是被测对象，不依赖真实模型。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker
from eap.db.models import User
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'evals.db'}"})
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
        yield c, sm, s
    await engine.dispose()


async def _create_agent(c: AsyncClient, name: str = "demo_agent") -> None:
    r = await c.post(
        "/v1/admin/agents",
        headers=HDR,
        json={"name": name, "display_name": "演示 Agent", "role": "executor", "system_prompt": "你是演示助手"},
    )
    assert r.status_code == 200, r.text


async def _create_version(c: AsyncClient, name: str, note: str = "") -> int:
    r = (await c.post(f"/v1/admin/agents/{name}/versions", headers=HDR, json={"note": note})).json()
    return r["version"]


# ---- 用例 CRUD 与校验 ----


async def test_case_crud_and_validation(env):
    c, _sm, _s = env
    await _create_agent(c)

    # 未知判分器被拒
    r = await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={"agent_name": "demo_agent", "name": "坏用例", "scorer": "regex", "input": "q", "expected": "e"},
    )
    assert r.status_code == 400

    # contains 没有关键词被拒
    r = await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={"agent_name": "demo_agent", "name": "空期望", "scorer": "contains", "input": "q", "expected": "  "},
    )
    assert r.status_code == 400

    # 未知 Agent 被拒
    r = await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={"agent_name": "ghost", "name": "x", "scorer": "contains", "input": "q", "expected": "e"},
    )
    assert r.status_code == 404

    # 正常创建 + 列表 + 删除
    r = await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "demo_agent",
            "name": "查询在途",
            "level": "L1",
            "scorer": "contains",
            "input": "PO123 到哪了",
            "expected": "PO123\n在途",
        },
    )
    assert r.status_code == 200
    case_id = r.json()["case"]["id"]
    assert r.json()["case"]["level"] == "L1"

    items = (await c.get("/v1/admin/evals/cases?agent_name=demo_agent", headers=HDR)).json()["items"]
    assert len(items) == 1

    r = await c.delete(f"/v1/admin/evals/cases/{case_id}", headers=HDR)
    assert r.status_code == 200
    assert (await c.get("/v1/admin/evals/cases?agent_name=demo_agent", headers=HDR)).json()["items"] == []


def _stub_model_stack(monkeypatch) -> None:
    """把模型目录/provider 打桩：评测 runner 不依赖真实目录配置。"""

    class _Spec:
        id = "test-model"
        model = "test-model"
        label = "Test"

    class _Vendor:
        name = "test"

    class _Registry:
        default_id = "test-model"

        def resolve(self, _name):
            return _Spec(), _Vendor()

    async def _fake_load_registry(_sm, _settings):
        return _Registry()

    monkeypatch.setattr("eap.chat.registry.load_registry", _fake_load_registry)
    monkeypatch.setattr("eap.chat.provider.build_provider_for", lambda _s, _v: object())


# ---- 手动评测 ----


async def test_manual_run_and_report(env, monkeypatch):
    c, _sm, _s = env
    await _create_agent(c)
    _stub_model_stack(monkeypatch)

    async def _fake_call_agent(sm, settings, **kw):
        # 输出命中关键词 → contains 判分通过
        return "PO123 已在途，预计明天到达"

    monkeypatch.setattr("eap.evals.runner._call_agent", _fake_call_agent)

    # 手动评测测的是**发布快照**：先发布一版（此时尚无 L1 用例，门禁空跑放行）
    v = await _create_version(c, "demo_agent")
    r = await c.post(f"/v1/admin/agents/demo_agent/versions/{v}/publish", headers=HDR)
    assert r.status_code == 200

    await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "demo_agent",
            "name": "查询在途",
            "level": "L2",
            "scorer": "contains",
            "input": "PO123 到哪了",
            "expected": "PO123\n在途",
        },
    )
    from eap.observability.metrics import EVAL_CASES, EVAL_DURATION, EVAL_RUNS

    runs_before = EVAL_RUNS.labels(status="completed")._value.get()
    passed_before = EVAL_CASES.labels(outcome="passed")._value.get()
    durations_before = EVAL_DURATION.labels(status="completed")._sum.get()
    r = await c.post("/v1/admin/evals/runs", headers=HDR, json={"agent_name": "demo_agent", "level": "L2"})
    assert r.status_code == 200, r.text
    run = r.json()["run"]
    assert run["total"] == 1 and run["passed"] == 1 and run["failed"] == 0
    assert run["trigger"] == "manual" and run["version"] == 1  # 测的是已发布版本 v1
    assert run["detail"]["cases"][0]["passed"] is True
    assert EVAL_RUNS.labels(status="completed")._value.get() == runs_before + 1
    assert EVAL_CASES.labels(outcome="passed")._value.get() == passed_before + 1
    assert EVAL_DURATION.labels(status="completed")._sum.get() == pytest.approx(
        durations_before + run["duration_ms"] / 1000
    )

    # 失败场景：输出不含关键词
    async def _bad_call(sm, settings, **kw):
        return "这个问题我答不上来"

    monkeypatch.setattr("eap.evals.runner._call_agent", _bad_call)
    r = await c.post("/v1/admin/evals/runs", headers=HDR, json={"agent_name": "demo_agent", "level": "L2"})
    run = r.json()["run"]
    assert run["failed"] == 1
    item = run["detail"]["cases"][0]
    assert item["passed"] is False and "缺少关键词" in item["reason"]
    assert item["trace_id"]  # 失败明细带链路 ID，可跳转定位

    # 报告列表与明细（发布时的 gate 空跑也会留档，共 3 条；只看 manual 的）
    runs = (await c.get("/v1/admin/evals/runs?agent_name=demo_agent", headers=HDR)).json()["items"]
    assert len([r for r in runs if r["trigger"] == "manual"]) == 2
    detail = (await c.get(f"/v1/admin/evals/runs/{run['id']}", headers=HDR)).json()["run"]
    assert detail["detail"]["cases"][0]["actual"] == "这个问题我答不上来"


async def test_manual_run_without_published_version_fails_cases(env, monkeypatch):
    """未发布版本时手动评测：用例全部失败并说明原因（不是静默成功）。"""
    c, _sm, _s = env
    await _create_agent(c)
    _stub_model_stack(monkeypatch)
    await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "demo_agent",
            "name": "x",
            "level": "L2",
            "scorer": "contains",
            "input": "q",
            "expected": "kw",
        },
    )
    r = await c.post("/v1/admin/evals/runs", headers=HDR, json={"agent_name": "demo_agent", "level": "L2"})
    run = r.json()["run"]
    assert run["failed"] == 1 and "没有已发布版本" in run["detail"]["cases"][0]["reason"]


# ---- 发布门禁 ----


async def test_gate_blocks_publish_on_l1_failure(env, monkeypatch):
    c, _sm, _s = env
    await _create_agent(c)
    _stub_model_stack(monkeypatch)
    await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "demo_agent",
            "name": "门禁冒烟",
            "level": "L1",
            "scorer": "contains",
            "input": "q",
            "expected": "必须出现",
        },
    )

    async def _bad_call(sm, settings, **kw):
        return "答非所问"

    monkeypatch.setattr("eap.evals.runner._call_agent", _bad_call)
    v = await _create_version(c, "demo_agent")
    r = await c.post(f"/v1/admin/agents/demo_agent/versions/{v}/publish", headers=HDR)
    assert r.status_code == 409, r.text
    assert "评测门禁" in r.json()["error"]["message"]

    # 门禁产物已留档（trigger=gate）
    runs = (await c.get("/v1/admin/evals/runs?agent_name=demo_agent", headers=HDR)).json()["items"]
    assert runs and runs[0]["trigger"] == "gate" and runs[0]["failed"] == 1

    # Agent 仍未发布
    agents = (await c.get("/v1/admin/agents", headers=HDR)).json()["items"]
    assert agents[0]["published_version"] == 0


async def test_gate_allows_publish_on_l1_pass(env, monkeypatch):
    c, _sm, _s = env
    await _create_agent(c)
    _stub_model_stack(monkeypatch)
    await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "demo_agent",
            "name": "门禁冒烟",
            "level": "L1",
            "scorer": "contains",
            "input": "q",
            "expected": "必须出现",
        },
    )

    async def _good_call(sm, settings, **kw):
        return "输出里必须出现这个关键词才算过"

    monkeypatch.setattr("eap.evals.runner._call_agent", _good_call)
    v = await _create_version(c, "demo_agent")
    r = await c.post(f"/v1/admin/agents/demo_agent/versions/{v}/publish", headers=HDR)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["published_version"] == v
    assert body["eval_gate"]["failed"] == 0 and body["eval_gate"]["total"] == 1


async def test_gate_allows_when_no_l1_cases(env):
    """冷启动：没有 L1 用例时留档 total=0 的运行并放行，不拦死人。"""
    c, _sm, _s = env
    await _create_agent(c)
    v = await _create_version(c, "demo_agent")
    r = await c.post(f"/v1/admin/agents/demo_agent/versions/{v}/publish", headers=HDR)
    assert r.status_code == 200, r.text
    assert r.json()["eval_gate"]["total"] == 0
    runs = (await c.get("/v1/admin/evals/runs?agent_name=demo_agent", headers=HDR)).json()["items"]
    assert runs and runs[0]["trigger"] == "gate" and runs[0]["total"] == 0


async def test_report_warns_when_agent_has_tools(env, monkeypatch):
    """带工具的 Agent：报告必须声明"单轮评测不覆盖工具链路"。

    首跑真机踩过：purchase_analyst 的提示词要求必须调工具，单轮评测下模型
    吐出伪 tool_call 文本被判失败——不写清口径就会被误读成"模型退化"。
    """
    c, _sm, _s = env
    r = await c.post(
        "/v1/admin/agents",
        headers=HDR,
        json={
            "name": "tool_agent",
            "display_name": "带工具 Agent",
            "role": "executor",
            "system_prompt": "你必须调用工具查询",
            "allowed_tools": ["ifs.order_status"],
        },
    )
    assert r.status_code == 200, r.text
    _stub_model_stack(monkeypatch)
    await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "tool_agent",
            "name": "L2 用例",
            "level": "L2",
            "scorer": "contains",
            "input": "q",
            "expected": "关键词",
        },
    )

    async def _call(sm, settings, **kw):
        return "关键词"

    monkeypatch.setattr("eap.evals.runner._call_agent", _call)
    v = await _create_version(c, "tool_agent")
    await c.post(f"/v1/admin/agents/tool_agent/versions/{v}/publish", headers=HDR)

    r = await c.post("/v1/admin/evals/runs", headers=HDR, json={"agent_name": "tool_agent", "level": "L2"})
    run = r.json()["run"]
    warnings = run["detail"].get("warnings") or []
    assert warnings and "ifs.order_status" in warnings[0]
    assert "单轮" in warnings[0]


async def test_report_has_no_warning_for_tool_less_agent(env, monkeypatch):
    c, _sm, _s = env
    await _create_agent(c)
    _stub_model_stack(monkeypatch)
    await c.post(
        "/v1/admin/evals/cases",
        headers=HDR,
        json={
            "agent_name": "demo_agent",
            "name": "L2 用例",
            "level": "L2",
            "scorer": "contains",
            "input": "q",
            "expected": "关键词",
        },
    )

    async def _call(sm, settings, **kw):
        return "关键词"

    monkeypatch.setattr("eap.evals.runner._call_agent", _call)
    v = await _create_version(c, "demo_agent")
    await c.post(f"/v1/admin/agents/demo_agent/versions/{v}/publish", headers=HDR)
    r = await c.post("/v1/admin/evals/runs", headers=HDR, json={"agent_name": "demo_agent", "level": "L2"})
    run = r.json()["run"]
    assert "warnings" not in run["detail"]
