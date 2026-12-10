"""Dify 适配器：真 HTTP 打假 Dify（协议、错误映射、fail-closed）。

为什么用假 Dify 而不是 mock 掉 client：
  要验证的正是"请求长什么样、401/500/status!=succeeded 怎么映射"，
  把 HTTP 层 mock 掉等于只测了自己写的 if。

⚠️ 这组测试证明的是**我们这侧**对 Dify API 契约的实现正确，
   不能替代"接真 Dify 跑通"。真机验证步骤见 docs/DIFY.md 第七节。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from eap.contracts import RunContext
from eap.servers.dify.client import WorkflowApiDifyClient, build_dify_client
from eap.settings import get_settings

ROOT = Path(__file__).resolve().parents[2]
APP_KEY = "app-mock-key"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def mock_dify():
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "uvicorn",
            "scripts.mock_dify:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            if httpx.get(f"{base}/healthz", timeout=2).status_code == 200:
                break
        except Exception:
            time.sleep(0.25)
    else:
        proc.kill()
        pytest.skip("假 Dify 未能启动")
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _ctx() -> RunContext:
    return RunContext(user_id="u_test", session_id="s1", run_id="r1", trace_id="t1", data_scope="", roles=())


async def test_run_workflow_success(mock_dify):
    client = WorkflowApiDifyClient(api_base=f"{mock_dify}/v1", api_key=APP_KEY, timeout_s=10)
    out = await client.run_workflow("采购摘要", {"po": "PO202403210003"}, _ctx())
    assert out["ok"] is True
    assert out["data"]["outputs"]["summary"] == "已处理 1 个输入"
    assert out["data"]["outputs"]["echo"] == {"po": "PO202403210003"}
    assert out["data"]["total_tokens"] == 123
    # 用户身份必须透传到 Dify（多租户场景下 Dify 侧要能区分）
    assert out["data"]["outputs"]["user"] == "eap:u_test"


async def test_bad_app_key_maps_to_upstream_error(mock_dify):
    from eap.errors import UpstreamError

    client = WorkflowApiDifyClient(api_base=f"{mock_dify}/v1", api_key="app-wrong", timeout_s=10)
    with pytest.raises(UpstreamError) as exc:
        await client.run_workflow("采购摘要", {}, _ctx())
    assert "App Key" in str(exc.value)


async def test_failed_workflow_returns_ok_false(mock_dify):
    client = WorkflowApiDifyClient(api_base=f"{mock_dify}/v1", api_key=APP_KEY, timeout_s=10)
    out = await client.run_workflow("采购摘要", {"__fail": True}, _ctx())
    assert out["ok"] is False
    assert "failed" in out["error"]


async def test_unreachable_raises_unavailable():
    from eap.errors import UpstreamUnavailable

    client = WorkflowApiDifyClient(api_base="http://127.0.0.1:9/v1", api_key=APP_KEY, timeout_s=2)
    with pytest.raises(UpstreamUnavailable):
        await client.run_workflow("x", {}, _ctx())


def test_fail_closed_when_model_not_via_gateway():
    """硬约束：没声明"Dify 的模型走我们网关"就拒绝构造客户端。

    理由：Dify 直连厂商时，那部分用量平台看不见、配额管不住、审计留不下。
    """
    s = get_settings()
    s.dify.api_base = "http://127.0.0.1:9300/v1"
    s.dify.api_key = type(s.dify.api_key)("app-mock-key")
    s.dify.mcp_url = ""
    s.dify.model_via_gateway = False
    with pytest.raises(RuntimeError, match=r"model_via_gateway|llm-gateway"):
        build_dify_client(s)

    s.dify.model_via_gateway = True
    client = build_dify_client(s)
    assert client.mode == "workflow_api"


def test_unconfigured_does_not_crash():
    s = get_settings()
    s.dify.api_base = ""
    s.dify.api_key = type(s.dify.api_key)("")
    s.dify.mcp_url = ""
    s.dify.model_via_gateway = False
    assert build_dify_client(s).mode == "unconfigured"
