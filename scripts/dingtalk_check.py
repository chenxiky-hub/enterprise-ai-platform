#!/usr/bin/env python
"""钉钉接入自检：把"该在钉钉后台填什么"直接打印出来。

为什么要有这个脚本：
  钉钉的两套白名单管的是两件不同的事，报错信息又都很抽象——
    * 回调域名白名单   → 只管扫码登录，报 "redirect_uri 参数错误"
    * 出口 IP 白名单   → 只管拉通讯录，报 errcode 60020
  排查时最容易的错是"改了域名以为能拉部门"。

用法：
    python scripts/dingtalk_check.py                                 # 用 .env 里的域名
    python scripts/dingtalk_check.py --host app.example.com          # 指定某个入口
    python scripts/dingtalk_check.py --host app.example.com --https  # https 隧道
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="", help="用户实际访问的域名/IP:端口；留空则用 REDIRECT_URI")
    ap.add_argument("--https", action="store_true", help="该入口是 https")
    args = ap.parse_args()

    from eap.settings import get_settings

    dt = get_settings().dingtalk
    print("=" * 68)
    print("钉钉接入自检")
    print("=" * 68)
    print(f"启用            : {dt.enabled}")
    print(f"AppKey 末四位   : {(dt.app_key or '')[-4:] or '(未配置)'}")
    print(f"固定回调(REDIRECT_URI): {dt.redirect_uri or '(空)'}")
    print(f"是否强制固定    : {dt.force_redirect_uri}  ← false 表示按访问地址动态生成")
    print()

    if args.host:
        proto = "https" if args.https else "http"
        redirect = f"{proto}://{args.host}/v1/auth/dingtalk/callback"
    elif dt.redirect_uri:
        redirect = dt.redirect_uri
    else:
        print("请用 --host 指定用户实际访问的域名，例如：")
        print("  python scripts/dingtalk_check.py --host enterprisr-agent.free.idcfengye.com")
        return 1

    from urllib.parse import urlparse

    u = urlparse(redirect)
    host = u.hostname or ""
    port = u.port

    print("① 扫码登录 —— 钉钉后台「登录与分享 → 回调域名」要填：")
    print(f"     {host}")
    print("   （只填域名，不带 http:// 和路径）")
    if port and port not in (80, 443):
        print(f"   ⚠ 注意端口：{port}。钉钉通常只允许 80/443，非标准端口大概率被拒。")
    print()
    print("   如果后台这一栏要求填「完整 redirect_uri」，则填：")
    print(f"     {redirect}")
    print()
    if u.scheme == "http":
        print("   ⚠ 当前是 http。钉钉新版登录在部分企业强制 https；")
        print("     若保存后仍报 redirect_uri 错误，请换 https 入口再试。")
    print()

    # ② 出口 IP：能探测就探测，探不到就给上次日志里的
    ip = ""
    try:
        import httpx

        r = httpx.get("https://myip.ipip.net", timeout=4)
        if r.status_code == 200:
            ip = r.text.strip().split(" ")[2] if " " in r.text else ""
    except Exception:
        ip = ""
    print("② 拉取通讯录 —— 钉钉后台「安全设置 → 服务器出口 IP」要填：")
    print(f"     {ip or '(探测失败：内网可能无法访问公网探测服务，请用报错里的 request ip)'}")
    print("   获取准确值：平台「组织」页点「立即同步」，失败横幅里会写出 request ip")
    print()

    print("③ 两套白名单不是一回事")
    print("     回调域名  → 只影响扫码登录（报 redirect_uri 参数错误）")
    print("     出口 IP   → 只影响拉通讯录（报 60020 访问ip不在白名单）")
    print()
    print("④ 域名可达性自检")
    print(f"     nslookup {host}")
    print(f"     curl -s -o /dev/null -w '%{{http_code}}' {u.scheme}://{host}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
