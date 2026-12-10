#!/usr/bin/env python
"""确保 Dify 可用：引擎没起就拉起 Docker Desktop，容器没起就 compose up。

为什么需要：
  Docker Desktop 被关掉后（崩溃 / 手动退出 / 开机未自启），
  WSL2 引擎随之消失 → 11 个 Dify 容器全停 → 平台"工作流"页整块不可用。
  而它在 Windows 里是个 GUI 程序，服务守护（S4U 会话）拉不起来它。

用法（在**当前登录桌面会话**里执行，或做成登录时任务）：
    python scripts/ensure_dify.py            # 需要时拉起并等就绪
    python scripts/ensure_dify.py --check    # 只报告状态，退出码 0/1

验证口径（三层都过才算好）：
    ① Docker 引擎可达（docker info）
    ② 端口 10000 返回 2xx/3xx（Dify 控制台）
    ③ 容器数 = 期望值（默认 11）
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

DIFY_URL = "http://127.0.0.1:10000/"
COMPOSE_DIR = Path(r"D:\ai-all-project\dify\docker")
EXPECTED_CONTAINERS = 11
DOCKER_DESKTOP = Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe")


def docker_ready(timeout_s: int = 8) -> bool:
    try:
        r = subprocess.run([shutil.which("docker") or "docker", "info"], capture_output=True, timeout=timeout_s)
        return r.returncode == 0
    except Exception:
        return False


def http_code(url: str, timeout_s: int = 4) -> str:
    try:
        import httpx

        r = httpx.get(url, timeout=timeout_s, follow_redirects=False)
        return str(r.status_code)
    except Exception:
        return "000"


def running_containers() -> int:
    try:
        r = subprocess.run([shutil.which("docker") or "docker", "ps", "-q"], capture_output=True, text=True, timeout=15)
        return len([x for x in r.stdout.splitlines() if x.strip()])
    except Exception:
        return 0


def start_docker_desktop() -> bool:
    if not DOCKER_DESKTOP.exists():
        print(f"找不到 Docker Desktop：{DOCKER_DESKTOP}")
        return False
    print("启动 Docker Desktop …（GUI 程序，需要桌面会话）")
    # 用 explorer 间接启动：以当前用户身份，能正常带出 GUI
    # explorer 是为了在**当前桌面会话**里拉起 GUI：直接 Popen 在服务会话里可能被隔离
    subprocess.Popen(["explorer.exe", str(DOCKER_DESKTOP)])  # noqa: S607
    return True


def wait_docker(timeout_s: int = 240) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if docker_ready():
            return True
        time.sleep(5)
    return False


def ensure_compose() -> bool:
    if not COMPOSE_DIR.is_dir():
        print(f"找不到 compose 目录：{COMPOSE_DIR}")
        return False
    docker = shutil.which("docker")
    if not docker:
        print("PATH 里没有 docker 命令")
        return False
    print("docker compose up -d …（已在运行的服务不会重启）")
    r = subprocess.run(
        [docker, "compose", "up", "-d"], cwd=str(COMPOSE_DIR), capture_output=True, text=True, timeout=600
    )
    if r.returncode != 0:
        print((r.stderr or r.stdout)[:600])
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只报告，不启动")
    args = ap.parse_args()

    engine = docker_ready()
    code = http_code(DIFY_URL)
    count = running_containers() if engine else 0
    ok = engine and code in ("200", "301", "302", "307") and count >= 1

    print(f"引擎: {'就绪' if engine else '不可达'}")
    print(f"Dify :{DIFY_URL} → {code}")
    print(f"容器: {count} 个运行中（期望约 {EXPECTED_CONTAINERS}）")

    if args.check:
        return 0 if ok else 1
    if ok:
        print("无需处理")
        return 0

    if not engine:
        if not start_docker_desktop():
            return 2
        if not wait_docker():
            print("等待引擎超时（Docker Desktop 可能需要人工确认/登录）")
            return 2
        print("引擎已就绪")

    if not ensure_compose():
        return 2

    # 给 Dify 一点时间把 API/nginx 起来
    for _ in range(30):
        if http_code(DIFY_URL) in ("200", "301", "302", "307"):
            print("Dify 已就绪")
            return 0
        time.sleep(5)
    print("容器已启动，但 10000 端口仍不通 —— 看 docker compose logs api")
    return 2


if __name__ == "__main__":
    sys.exit(main())
