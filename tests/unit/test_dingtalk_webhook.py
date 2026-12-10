"""钉钉机器人加签协议与"未配置时不炸"的行为。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import urllib.parse

from eap.dingtalk.webhook import send_markdown, sign_url

SECRET = "SEC1234567890abcdef"


def test_sign_url_matches_official_algorithm() -> None:
    """官方加签算法：HMAC-SHA256(key=secret, msg='timestamp\\nsecret') → base64 → urlencode。"""
    ts = 1730000000000
    url = sign_url("https://oapi.dingtalk.com/robot/send?access_token=x", SECRET, timestamp=ts)
    expected = base64.b64encode(
        hmac.new(SECRET.encode(), f"{ts}\n{SECRET}".encode(), hashlib.sha256).digest()
    ).decode()
    expected = urllib.parse.quote_plus(expected)
    assert f"timestamp={ts}&sign={expected}" in url


def test_sign_url_without_secret_unchanged() -> None:
    url = "https://oapi.dingtalk.com/robot/send?access_token=x"
    assert sign_url(url, "") == url


async def test_send_markdown_without_webhook_is_noop() -> None:
    """没配钉钉只记日志不报错：事件已落库，推送失败不能拖垮评估循环。"""
    ok = await send_markdown("标题", "正文", webhook="", secret="")
    assert ok is False
