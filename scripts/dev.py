"""本地开发启动器：一条命令起全部服务，Ctrl+C 一起停。

为什么不用 docker-compose：本地开发要热重载、要看真实日志、要能改代码即时生效。
compose 留给部署，开发用这个。

服务与端口（与生产一致，别改）：
  9000 平台网关（前端 + 全部 API）     ← 浏览器只认这个
  9001 认证服务
  9002 MCP 网关
  9004 IFS 适配器（示例 MCP 服务，IFS 自带 MCP 后可退役）

用法：
  python scripts/dev.py               # 只监听本机
  python scripts/dev.py --lan         # 9000 监听 0.0.0.0（同事可访问）
  python scripts/dev.py --reload      # 代码改动自动重启
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (名, 端口, ASGI app, 说明, 是否需要配置才启动)
SERVICES = [
    ("auth", 9001, "eap.auth_service.app:app", "认证", False),
    ("mcp", 9002, "eap.mcp_gateway.app:app", "MCP 网关", False),
    ("ifs", 9004, "eap.servers.ifs.app:app", "IFS 适配器", False),
    ("dify", 9005, "eap.servers.dify.app:app", "Dify 适配器", True),
    ("kb", 9006, "eap.servers.kb.app:app", "知识库", False),
    ("platform", 9000, "eap.platform_gateway.app:app", "平台网关", False),
]


def dify_configured() -> bool:
    """Dify 适配器只在配了 api_base/api_key（或原生 MCP 地址）时才启动。

    没配就跳过，而不是让 dev.py 因为一个用不到的服务整体退出。
    """
    try:
        from eap.settings import get_settings

        d = get_settings().dify
        return bool((d.api_base and d.api_key.get_secret_value()) or d.mcp_url)
    except Exception:
        return False


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lan", action="store_true", help="平台网关监听 0.0.0.0（同事可访问）")
    ap.add_argument("--reload", action="store_true", help="代码改动自动重启")
    args = ap.parse_args()

    # 端口占用检查：先报出来，而不是让 uvicorn 报一堆 BindError
    enabled = [(n, p, a, d) for n, p, a, d, need_cfg in SERVICES if not need_cfg or dify_configured()]
    skipped = [(n, d) for n, _, _, d, need_cfg in SERVICES if need_cfg and not dify_configured()]

    busy = [(n, p) for n, p, _, _ in enabled if port_open(p)]
    if busy:
        print("\033[33m以下端口已被占用（可能是上次没退干净）：\033[0m")
        for n, p in busy:
            print(f"  {n} :{p}")
        print("先停掉它们，或用 taskkill /F /PID <pid>（Windows）/ kill <pid>（Linux）")
        return 1

    for _n, d in skipped:
        print(f"\033[90m跳过 {d}：未配置（EAP_DIFY__API_BASE / API_KEY）\033[0m")

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    procs: list[tuple[str, subprocess.Popen]] = []

    print("=" * 66)
    print("企业 AI 平台 · 本地开发模式")
    print("=" * 66)

    try:
        for name, port, target, label in enabled:
            # --lan 是显式开关：仅平台网关对外，其余服务保持回环
            host = "0.0.0.0" if (args.lan and name == "platform") else "127.0.0.1"  # noqa: S104
            cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                target,
                "--host",
                host,
                "--port",
                str(port),
                "--log-level",
                "warning",
            ]
            if args.reload:
                cmd.append("--reload")
            p = subprocess.Popen(cmd, cwd=ROOT, env=env)
            procs.append((name, p))
            print(f"  启动 {label:<12} :{port}  pid={p.pid}")

        # 等就绪（最多 20 秒），逐个探活
        print("\n等待服务就绪…", end="", flush=True)
        deadline = time.time() + 20
        ready: dict[int, bool] = {p: False for _, p, _, _ in enabled}
        while time.time() < deadline and not all(ready.values()):
            for _, port, _, _ in enabled:
                if not ready[port] and port_open(port):
                    ready[port] = True
            time.sleep(0.3)
            print(".", end="", flush=True)
        print()

        all_ready = True
        for _name, port, _, label in enabled:
            good = ready[port]
            all_ready = all_ready and good
            mark = "\033[32m✓\033[0m" if good else "\033[31m✗\033[0m"
            print(f"  {mark} {label:<12} http://127.0.0.1:{port}")

        if not all_ready:
            print("\n\033[31m有服务没起来，看上面的报错。\033[0m")
            return 1

        host_hint = "0.0.0.0（局域网可访问）" if args.lan else "127.0.0.1"
        print()
        print(f"  平台入口：http://127.0.0.1:9000/   [{host_hint}]")
        print("  演示账号：admin / Admin@12345")
        print("\n  日志直接打到本终端；Ctrl+C 停止全部服务")
        print("=" * 66)

        # 盯着子进程：任何一个挂了就整体退出，避免"看起来在跑其实半死"
        while True:
            for name, p in procs:
                if p.poll() is not None:
                    print(f"\n\033[31m服务 {name} 退出（code={p.returncode}），整体停止\033[0m")
                    return 1
            time.sleep(0.5)

    except KeyboardInterrupt:
        print("\n\n正在停止服务…")
        return 0
    finally:
        for _name, p in procs:
            if p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        deadline = time.time() + 5
        for _name, p in procs:
            while p.poll() is None and time.time() < deadline:
                time.sleep(0.1)
            if p.poll() is None:
                try:
                    p.kill()
                except OSError:
                    pass
        print("全部已停止")


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    sys.exit(main())
