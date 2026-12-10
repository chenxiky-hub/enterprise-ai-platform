"""基线压测：测平台网关在并发下的延迟与错误分布。

用法：
    python scripts/loadtest.py                          # 20 并发 × 20 秒，读接口
    python scripts/loadtest.py -c 50 -d 30              # 50 并发 30 秒
    python scripts/loadtest.py --chat                   # 带上 /v1/chat 流式（需要模型或回放可用）
    python scripts/loadtest.py --base http://127.0.0.1:9000

认证：设置 EAP_LOADTEST_TOKEN（平台登录 JWT），或设置 EAP_LOADTEST_USERNAME
和 EAP_LOADTEST_PASSWORD。交互运行时也可提示输入用户名和口令。

输出各接口延迟、总吞吐和错误分布。出现失败时退出码为 1。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import time
from collections import Counter
from dataclasses import dataclass, field

import httpx

READ_ENDPOINTS = (
    ("GET /healthz", "/healthz"),
    ("GET /readyz", "/readyz"),
    ("GET /v1/approvals/summary", "/v1/approvals/summary"),
    ("GET /v1/kb/bases", "/v1/kb/bases"),
)
CHAT_NAME = "POST /v1/chat (SSE)"


@dataclass
class Stat:
    name: str
    lat: list[float] = field(default_factory=list)
    errors: Counter[str] = field(default_factory=Counter)

    def add(self, ms: float, err: str = "") -> None:
        self.lat.append(ms)
        if err:
            self.errors[err] += 1

    def pct(self, p: float) -> float:
        if not self.lat:
            return 0.0
        s = sorted(self.lat)
        idx = min(len(s) - 1, max(0, round(p / 100 * (len(s) - 1))))
        return s[idx]

    def report(self) -> str:
        n = len(self.lat)
        if not n:
            return f"{self.name}: 无样本"
        ok = n - sum(self.errors.values())
        return (
            f"{self.name:<26} n={n:<5} ok={ok:<5} "
            f"p50={self.pct(50):7.1f}ms p95={self.pct(95):7.1f}ms p99={self.pct(99):7.1f}ms max={max(self.lat):7.1f}ms"
            + (f"  err={dict(self.errors)}" if self.errors else "")
        )


async def login(client: httpx.AsyncClient, base: str) -> str:
    token = os.environ.get("EAP_LOADTEST_TOKEN")
    if token:
        return token
    username = os.environ.get("EAP_LOADTEST_USERNAME", "")
    password = os.environ.get("EAP_LOADTEST_PASSWORD", "")
    if sys.stdin.isatty():
        if not username:
            username = (await asyncio.to_thread(input, "压测账号：")).strip()
        if not password:
            password = await asyncio.to_thread(getpass.getpass, "压测口令：")
    if not username or not password:
        raise SystemExit("请设置 EAP_LOADTEST_TOKEN，或填写压测账号和口令")
    r = await client.post(f"{base}/v1/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    body = r.json()
    token = body.get("access_token") or (body.get("data") or {}).get("access_token")
    if not token:
        raise SystemExit("登录响应缺少 access_token")
    return token


async def chat_result(client: httpx.AsyncClient, base: str, headers: dict[str, str]) -> str:
    async with (
        asyncio.timeout(60),
        client.stream(
            "POST",
            f"{base}/v1/chat",
            headers=headers,
            json={"message": "压测：请用一句话说明你能做什么"},
        ) as response,
    ):
        if not response.is_success:
            return f"HTTP {response.status_code}"
        if "text/event-stream" not in response.headers.get("content-type", ""):
            return "非 SSE 响应"
        terminal = ""
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event = line.partition(":")[2].strip()
                if event == "error":
                    return "SSE error"
                if event == "done":
                    terminal = event
        return "" if terminal == "done" else "SSE 提前结束"


async def worker(
    client: httpx.AsyncClient,
    base: str,
    token: str,
    stats: dict[str, Stat],
    stop_at: float,
    chat: bool,
) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    while time.monotonic() < stop_at:
        for name, path in READ_ENDPOINTS:
            if time.monotonic() >= stop_at:
                return
            t0 = time.perf_counter()
            err = ""
            try:
                r = await client.get(f"{base}{path}", headers=headers if path != "/healthz" else None)
                if not r.is_success:
                    err = f"HTTP {r.status_code}"
            except httpx.TimeoutException:
                err = "timeout"
            except httpx.HTTPError as e:
                err = type(e).__name__
            stats[name].add((time.perf_counter() - t0) * 1000, err)
        if chat and time.monotonic() < stop_at:
            t0 = time.perf_counter()
            err = ""
            try:
                err = await chat_result(client, base, headers)
            except (httpx.TimeoutException, TimeoutError):
                err = "timeout"
            except httpx.HTTPError as e:
                err = type(e).__name__
            stats[CHAT_NAME].add((time.perf_counter() - t0) * 1000, err)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--concurrency", type=int, default=20)
    ap.add_argument("-d", "--duration", type=int, default=20)
    ap.add_argument("--base", default="http://127.0.0.1:9000")
    ap.add_argument("--chat", action="store_true", help="同时压 SSE 对话接口")
    args = ap.parse_args()
    if args.concurrency < 1 or args.duration < 1:
        ap.error("并发数和持续时间必须为正数")
    args.base = args.base.rstrip("/")
    try:
        target = httpx.URL(args.base)
    except httpx.InvalidURL:
        ap.error("--base 格式无效")
    if target.scheme not in {"http", "https"} or not target.host or target.userinfo or target.query or target.fragment:
        ap.error("--base 必须是无凭据、查询串或片段的 HTTP(S) 入口")

    limits = httpx.Limits(max_connections=args.concurrency * 4, max_keepalive_connections=args.concurrency * 2)
    async with httpx.AsyncClient(timeout=15.0, limits=limits, trust_env=False) as client:
        try:
            (await client.get(f"{args.base}/readyz")).raise_for_status()
        except httpx.HTTPError as exc:
            raise SystemExit(f"目标网关未就绪：{type(exc).__name__}") from exc
        token = await login(client, args.base)
        stats = {name: Stat(name) for name, _ in READ_ENDPOINTS}
        if args.chat:
            stats[CHAT_NAME] = Stat(CHAT_NAME)
        stop_at = time.monotonic() + args.duration
        t0 = time.monotonic()
        await asyncio.gather(
            *(worker(client, args.base, token, stats, stop_at, args.chat) for _ in range(args.concurrency))
        )
        elapsed = time.monotonic() - t0

    print(f"\n并发={args.concurrency} 时长={elapsed:.1f}s 目标={args.base}\n")
    total = 0
    for name in stats:
        s = stats[name]
        if s.lat:
            total += len(s.lat)
            print(s.report())
    print(f"\n合计请求 {total}，吞吐 {total / elapsed:.0f} req/s")
    errs = sum(sum(s.errors.values()) for s in stats.values())
    print(f"失败 {errs}（{errs / total * 100:.2f}%）" if total else "")
    return int(bool(errs))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
