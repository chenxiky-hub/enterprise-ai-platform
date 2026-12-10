"""钉钉自定义机器人推送（告警通道）。

为什么用自定义机器人而不是工作通知：
    工作通知要按 userid 逐个发、要 agent_id；告警是"给值班的人看"，
    一个群机器人 + @手机号就是最小可靠方案，配置只有一个 webhook。

安全：
    加签模式（secret）按官方协议：timestamp + "\\n" + secret 做 HMAC-SHA256，
    base64 后 urlencode 拼进 URL。webhook/secret 都来自配置，绝不入库、不入日志。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
import urllib.parse

import httpx

from eap.settings import get_settings

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0


def sign_url(webhook: str, secret: str, timestamp: int | None = None) -> str:
    """给 webhook 加签。secret 为空则原样返回（机器人未开加签时）。"""
    if not secret:
        return webhook
    ts = timestamp if timestamp is not None else int(time.time() * 1000)
    string_to_sign = f"{ts}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in webhook else "?"
    return f"{webhook}{sep}timestamp={ts}&sign={sign}"


async def send_markdown(
    title: str,
    text: str,
    *,
    webhook: str = "",
    secret: str = "",
) -> bool:
    """推一条 markdown 消息。返回 True 表示钉钉确认收到（errcode==0）。

    webhook/secret 不传则读配置；都没配时**跳过并打日志**，
    绝不让"没配钉钉"把告警评估链路搞挂——事件照样落库，只是少了推送。
    """
    if not webhook:
        try:
            dt = get_settings().dingtalk
            webhook = dt.alert_webhook
            secret = secret or dt.alert_secret.get_secret_value()
        except Exception:
            webhook = ""
    if not webhook:
        log.info("告警未推送：未配置钉钉机器人（EAP_DINGTALK__ALERT_WEBHOOK）。标题=%s", title)
        return False

    payload = {
        "msgtype": "markdown",
        "markdown": {"title": title, "text": text},
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            resp = await client.post(sign_url(webhook, secret), json=payload)
            data = resp.json()
            if data.get("errcode") != 0:
                log.warning("钉钉推送被拒绝：errcode=%s errmsg=%s", data.get("errcode"), data.get("errmsg"))
                return False
            return True
    except Exception as exc:
        # 推送失败不影响告警事件本身：事件已落库，可补看
        log.warning("钉钉推送失败：%s", type(exc).__name__)
        return False
