"""钉钉扫码回调地址：必须"谁进来回谁"。

踩过的坑：回调写死成内网 IP `http://172.21.17.180:9000/...`，
从隧道域名（公网）进来的人扫码后，浏览器被送回那个内网地址 →
打不开 / 空白页；就算能打开，登录态也落在另一个 origin 上。
"""

from __future__ import annotations

import pytest

from eap.auth_service.app import _public_base


class _Req:
    def __init__(self, headers: dict[str, str], scheme: str = "http", netloc: str = "127.0.0.1:9001"):
        self.headers = headers
        self.url = type("U", (), {"scheme": scheme, "netloc": netloc})()
        self.base_url = f"{scheme}://{netloc}/"


def test_uses_forwarded_host_when_behind_proxy():
    req = _Req({"host": "127.0.0.1:9001", "x-forwarded-host": "enterprisr-agent.free.idcfengye.com"})
    assert _public_base(req) == "http://enterprisr-agent.free.idcfengye.com"


def test_uses_forwarded_proto_for_https_tunnel():
    req = _Req(
        {
            "host": "127.0.0.1:9001",
            "x-forwarded-host": "app.example.com",
            "x-forwarded-proto": "https",
        }
    )
    assert _public_base(req) == "https://app.example.com"


def test_falls_back_to_host_header():
    req = _Req({"host": "172.21.17.180:9000"})
    assert _public_base(req) == "http://172.21.17.180:9000"


@pytest.mark.parametrize(
    "host,expected",
    [
        ("172.21.17.180:9000", "http://172.21.17.180:9000/v1/auth/dingtalk/callback"),
        ("enterprisr-agent.free.idcfengye.com", "http://enterprisr-agent.free.idcfengye.com/v1/auth/dingtalk/callback"),
    ],
)
def test_redirect_follows_incoming_host(host, expected):
    """同一个服务、两个入口，各自拿到自己的回调地址。"""
    req = _Req({"host": host})
    got = f"{_public_base(req)}/v1/auth/dingtalk/callback"
    assert got == expected
