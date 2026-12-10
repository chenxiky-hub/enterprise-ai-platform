#!/usr/bin/env python
"""服务守护：把 5 个服务从"我终端里的子进程"变成"自己会活下来的进程"。

为什么需要它（真实事故）：
  平台的服务是 `dev.py` 的子进程，**任何一个退出就整体退出**；
  而 Dify 的 11 个容器随 Docker 自启。结果就是"Dify 好好的、平台打不开"——
  这个倒挂比任何功能缺失都严重。

与 dev.py 的分工：
  dev.py        开发用，前台、彩色输出、一个挂了全停（故意的，方便发现）
  supervisor    运行用，后台、写日志文件、**哪个挂了只重启那个**

三个不变量：
  1. 崩溃重启有退避（1→2→4→8→16→30s 封顶），避免疯狂重启打满 CPU
  2. 进程活着但端口死了也算故障（uvicorn 卡死时进程还在）
  3. 停止时按进程树清理（uvicorn 会派生 reload 子进程，杀父不杀子会留孤儿）

用法：
    python scripts/supervisor.py run        # 前台跑（给任务计划用）
    python scripts/supervisor.py status     # 看状态
    python scripts/supervisor.py stop       # 停全部

启动顺序不靠人记：cmd_run 会先跑 ``alembic upgrade head``，迁移失败就中止启动。
原因见 run_migrations 的注释——顺序反了不会报错，只会让按钮静默消失。
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from dev import SERVICES, dify_configured  # noqa: E402

LOGS = ROOT / "logs"
STATE = LOGS / "supervisor-state.json"
PIDFILE = LOGS / "supervisor.pid"
MAX_LOG_BYTES = 8 * 1024 * 1024

BACKOFF = [1, 2, 4, 8, 16, 30]
STABLE_S = 60  # 跑满这么久才认为"稳了"，退避归零
HEALTH_INTERVAL_S = 15
HEALTH_GRACE_S = 60  # 端口不通持续这么久才判定卡死


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def rotate_if_big(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_suffix(path.suffix + ".1"))
    except OSError:
        pass


class Svc:
    def __init__(self, name: str, port: int, target: str, label: str, lan: bool) -> None:
        self.name = name
        self.port = port
        self.target = target
        self.label = label
        self.lan = lan
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.restarts = 0
        self.fail_streak = 0
        self.next_try_at = 0.0
        self.down_since = 0.0
        self.last_exit = ""
        self._fh = None

    @property
    def host(self) -> str:
        # 只有平台网关对外；其余保持回环（与 dev.py 一致，别在这里放开）
        return "0.0.0.0" if self.lan and self.name == "platform" else "127.0.0.1"  # noqa: S104

    def log_path(self) -> Path:
        return LOGS / f"{self.name}.log"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, env: dict[str, str]) -> None:
        rotate_if_big(self.log_path())
        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            self.target,
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--log-level",
            "warning",
        ]
        # 日志进文件：任务计划跑起来没有控制台，输出丢了等于没有日志
        self.rotate_log()
        self.close_log()
        f = self.log_path().open("a", encoding="utf-8", buffering=1)
        self._fh = f
        f.write(f"\n===== {now_iso()} 启动 {self.label} :{self.port} =====\n")
        f.flush()
        self.proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT)
        self.started_at = time.monotonic()
        self.down_since = 0.0

    # ---- 日志轮转：只 append 会吃满磁盘（生产上最常见的慢性死亡）----
    LOG_MAX_MB = float(os.environ.get("EAP_LOG_MAX_MB", "20"))
    LOG_KEEP_DAYS = int(os.environ.get("EAP_LOG_KEEP_DAYS", "90"))

    def rotate_log(self) -> None:
        """启动前轮转：超过阈值改名归档，并按天数清理旧归档。

        为什么在启动前做：Windows 上进程占着文件句柄，运行中改名会失败；
        服务每次重启（含每分钟自愈）都会走到这里，效果≈"增长到阈值即归档"。
        """
        path = self.log_path()
        try:
            if path.exists() and path.stat().st_size > self.LOG_MAX_MB * 1024 * 1024:
                stamp = now_iso().replace(":", "").replace("-", "")[:15]
                path.rename(path.with_name(f"{path.stem}-{stamp}{path.suffix}.archived"))
        except OSError:
            pass
        try:
            cutoff = time.time() - self.LOG_KEEP_DAYS * 86400
            for f in path.parent.glob(f"{path.stem}-*{path.suffix}.archived"):
                if f.stat().st_mtime < cutoff:
                    f.unlink(missing_ok=True)
        except OSError:
            pass

    def close_log(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def stop(self, timeout_s: float = 5.0) -> None:
        """按进程树停：uvicorn 可能派生子进程，只杀父会留孤儿占端口。"""
        p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(p.pid)],  # noqa: S607
                    capture_output=True,
                    check=False,
                )
            else:
                p.terminate()
                deadline = time.time() + timeout_s
                while p.poll() is None and time.time() < deadline:
                    time.sleep(0.1)
                if p.poll() is None:
                    p.kill()
        except OSError:
            pass

    def snapshot(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "port": self.port,
            "pid": self.proc.pid if self.alive() else 0,
            "restarts": self.restarts,
            "last_exit": self.last_exit,
            "started_at": (
                datetime.fromtimestamp(time.time() - (time.monotonic() - self.started_at), tz=UTC).isoformat(
                    timespec="seconds"
                )
                if self.alive()
                else ""
            ),
        }


def write_state(svcs: list[Svc], started_at: str) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    data = {
        "supervisor_pid": os.getpid(),
        "started_at": started_at,
        "updated_at": now_iso(),
        "services": [s.snapshot() for s in svcs],
    }
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)


def run_migrations(env: dict[str, str]) -> tuple[bool, str]:
    """启动服务之前先跑 alembic upgrade head。

    为什么由守护进程代劳，而不是写在部署手册里让人记住：
        权限码（``admin:org:read`` 等）是新迁移**写进库**的。顺序反了不会报错，
        只会让界面"少东西"——菜单在、按钮消失，日志还干净。靠人记必然出事。

    失败就中止启动：带病运行的平台比不启动更难查。
    """
    p = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return p.returncode == 0, ((p.stdout or "") + (p.stderr or "")).strip()


def cmd_run(lan: bool, with_dify: bool, skip_migrate: bool = False) -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    PIDFILE.write_text(str(os.getpid()), encoding="utf-8")

    enabled = [(n, p, a, d) for n, p, a, d, need_cfg in SERVICES if (not need_cfg or (with_dify and dify_configured()))]
    skipped = [(d, n) for n, _p, _a, d, need_cfg in SERVICES if need_cfg and not (with_dify and dify_configured())]

    # 端口被别的进程占着：报出来就退出，别让用户以为是自己的服务
    busy = [(n, p) for n, p, _a, _d in enabled if port_open(p)]
    if busy:
        msg = "端口已被占用：" + ", ".join(f"{n}:{p}" for n, p in busy)
        print(msg, file=sys.stderr)
        (LOGS / "supervisor.log").open("a", encoding="utf-8").write(f"{now_iso()} {msg}\n")
        return 1

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

    if skip_migrate:
        print("已跳过迁移（--skip-migrate）：仅在确认库版本已是最新时这样跑")
    else:
        ok, out = run_migrations(env)
        if not ok:
            msg = "数据库迁移失败，已中止启动（先修迁移，不要带病运行）：\n" + out[-800:]
            print(msg, file=sys.stderr)
            with (LOGS / "supervisor.log").open("a", encoding="utf-8") as f:
                f.write(f"{now_iso()} 迁移失败，中止启动\n{out[-800:]}\n")
            return 1
        tail = out.splitlines()[-1] if out else "无输出"
        print(f"迁移完成：{tail}")

    svcs = [Svc(n, p, a, d, lan) for n, p, a, d in enabled]

    stopping = False

    def _stop(_sig=None, _frm=None):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    for s in svcs:
        s.start(env)
    for label, name in skipped:
        print(f"跳过 {label}：未配置（--with-dify 且需 EAP_DIFY__API_BASE/KEY）")
        _ = name

    started_at = now_iso()
    write_state(svcs, started_at)
    print(f"守护已启动 pid={os.getpid()}，服务 {len(svcs)} 个，日志在 {LOGS}")

    try:
        last_health = 0.0
        while not stopping:
            now = time.monotonic()
            do_health = (now - last_health) >= HEALTH_INTERVAL_S
            if do_health:
                last_health = now
            for s in svcs:
                # ① 进程退出了 → 退避重启
                if not s.alive():
                    # 只在"刚发现退出"时记一次退出与退避；处理完把 proc 置空，
                    # 否则下一轮会再次进入这里、不断重置 next_try_at → 永远不重启。
                    if s.proc is not None:
                        code = s.proc.returncode
                        s.close_log()
                        s.last_exit = f"code={code} @ {now_iso()}"
                        s.fail_streak = 0 if now - s.started_at > STABLE_S else s.fail_streak + 1
                        s.restarts += 1
                        delay = BACKOFF[min(s.fail_streak, len(BACKOFF) - 1)]
                        s.next_try_at = now + delay
                        s.proc = None
                        print(f"[{now_iso()}] {s.label} 退出({code})，{delay}s 后重启")
                    elif now >= s.next_try_at:
                        s.start(env)
                        if s.alive():
                            print(f"[{now_iso()}] {s.label} 已重启 pid={s.proc.pid}")
                    continue

                # ② 进程在但端口死 → 卡死，重启（端口探测较贵，按巡检周期做）
                if not do_health:
                    continue
                if port_open(s.port):
                    s.down_since = 0.0
                    if s.fail_streak and now - s.started_at > STABLE_S:
                        s.fail_streak = 0
                else:
                    s.down_since = s.down_since or now
                    if now - s.down_since > HEALTH_GRACE_S:
                        print(f"[{now_iso()}] {s.label} 端口 :{s.port} 无响应，重启")
                        s.stop()
                        s.down_since = 0.0
                        s.next_try_at = 0.0
                        s.restarts += 1

            write_state(svcs, started_at)
            # 1 秒一次：崩溃能在 1 秒内被发现，不用等下一个巡检周期
            for _ in range(2):
                if stopping:
                    break
                time.sleep(0.5)
    finally:
        print("正在停止全部服务…")
        for s in svcs:
            s.stop()
        write_state([], started_at)
        PIDFILE.unlink(missing_ok=True)
        print("已停止")
    return 0


def cmd_status() -> int:
    if not STATE.exists():
        print("守护未运行（无状态文件）")
        return 1
    d = json.loads(STATE.read_text(encoding="utf-8"))
    alive = False
    try:
        pid = int(d.get("supervisor_pid") or 0)
        if pid and os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],  # noqa: S607
                capture_output=True,
                text=True,
            ).stdout
            alive = str(pid) in out
        elif pid:
            os.kill(pid, 0)
            alive = True
    except (OSError, ValueError):
        alive = False

    print(f"守护进程: {'运行中' if alive else '已停止'} (pid={d.get('supervisor_pid')})")
    print(f"启动于 {d.get('started_at')}，状态更新 {d.get('updated_at')}")
    for s in d.get("services") or []:
        up = port_open(int(s["port"]))
        print(
            f"  {'✓' if up and s['pid'] else '✗'} {s['label']:<12} :{s['port']:<5} "
            f"pid={s['pid'] or '-':<7} 重启={s['restarts']} {s['last_exit']}"
        )

    # Dify 跑在 Docker 里，不归本守护管理；但它挂了工作流整块不可用，
    # 所以状态里必须看得见（否则只有一个服务显示 ✓，用户以为都好了）。
    print(f"  {'✓' if port_open(10000) else '✗'} {'Dify（Docker）':<12} :10000 Docker Desktop 未自启时会消失")
    if not port_open(10000):
        print("     修复：在当前桌面会话执行  python scripts/ensure_dify.py")
    return 0 if alive else 1


def cmd_stop() -> int:
    try:
        pid = int(PIDFILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        print("没找到守护进程（无 pid 文件）")
        return 1
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    print(f"已发送停止信号 pid={pid}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="平台服务守护")
    ap.add_argument("action", choices=["run", "status", "stop"])
    ap.add_argument("--lan", action="store_true", help="平台网关对局域网开放")
    ap.add_argument("--with-dify", action="store_true", help="配了 Dify 时一并启动适配器")
    ap.add_argument("--skip-migrate", action="store_true", help="跳过启动前的 alembic upgrade head")
    a = ap.parse_args()
    if a.action == "run":
        return cmd_run(a.lan, a.with_dify, a.skip_migrate)
    if a.action == "status":
        return cmd_status()
    return cmd_stop()


if __name__ == "__main__":
    sys.exit(main())
