#!/usr/bin/env python
"""把守护注册成 Windows 任务计划：开机自启 + 崩溃重拉。

为什么用任务计划而不是 Windows 服务：
  * 服务（nssm/sc）需要额外二进制或管理员权限装服务，本机没有 nssm，
    而且到境外源只有 ~94B/s，装东西不现实
  * 任务计划内建、无需下载
  * S4U（Service For User）可以"无人登录也运行"，且不需要存密码

为什么用 pythonw：
  任务计划跑控制台程序会弹黑窗；pythonw 无窗口常驻。

用法（普通权限即可）：
    python scripts/service.py install     # 注册 + 立即启动
    python scripts/service.py status
    python scripts/service.py start / stop
    python scripts/service.py uninstall
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASK = "EAP-Platform"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
SUPERVISOR = ROOT / "scripts" / "supervisor.py"
LOGS = ROOT / "logs"

XML_TMPL = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>企业 AI 平台服务守护（auth/mcp/ifs/dify/platform）</Description>
    <URI>\\EAP-Platform</URI>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>PT30S</Delay>
    </BootTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <Delay>PT20S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>__USER__</UserId>
      <LogonType>__LOGON_TYPE__</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>__EXE__</Command>
      <Arguments>"__SUPERVISOR__" run --lan --with-dify</Arguments>
      <WorkingDirectory>__ROOT__</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def run(cmd: list[str]) -> tuple[int, str]:
    """schtasks 的输出是本地代码页（中文 Windows 为 GBK），用 utf-8 读会乱码甚至为空。"""
    p = subprocess.run(cmd, capture_output=True)
    raw = p.stdout or p.stderr or b""
    for enc in ("gbk", "utf-8"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            text = raw.decode(enc, errors="replace")
    return p.returncode, text.strip()


def current_user() -> str:
    """DOMAIN\\user —— S4U 注册需要显式 UserId。"""
    domain = os.environ.get("USERDOMAIN") or ""
    user = os.environ.get("USERNAME") or ""
    return f"{domain}\\{user}" if domain else user


def xml(logon_type: str) -> str:
    exe = PYW if PYW.exists() else PY
    return (
        XML_TMPL.replace("__USER__", current_user())
        .replace("__LOGON_TYPE__", logon_type)
        .replace("__EXE__", str(exe))
        .replace("__SUPERVISOR__", str(SUPERVISOR))
        .replace("__ROOT__", str(ROOT))
    )


def register(logon_type: str) -> tuple[int, str]:
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-16") as f:
        f.write(xml(logon_type))
        path = f.name
    code, out = run(["schtasks", "/Create", "/TN", TASK, "/XML", path, "/F"])
    Path(path).unlink(missing_ok=True)
    return code, out


def install() -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    # S4U：开机即起、不需要有人登录也不需要存密码
    code, out = register("S4U")
    mode = "开机自启（S4U，无需登录）"
    if code != 0:
        code, out = register("InteractiveToken")
        mode = "登录自启（InteractiveToken）"
    if code != 0:
        print(f"注册失败：{out}")
        return 1
    print(f"已注册任务计划 {TASK} — {mode}；守护崩了每分钟重试")

    code, out = run(["schtasks", "/Run", "/TN", TASK])
    print("已触发启动" if code == 0 else f"启动失败：{out}")
    return code


def uninstall() -> int:
    code, out = run(["schtasks", "/Delete", "/TN", TASK, "/F"])
    print("已删除" if code == 0 else f"删除失败：{out}")
    return code


def call(flag: str, label: str) -> int:
    code, out = run(["schtasks", flag, "/TN", TASK])
    print(f"{label}：{out or 'ok'}")
    return code


PORTS = (9000, 9001, 9002, 9004, 9005)


def busy_ports() -> list[int]:
    out = run(["netstat", "-ano"])[1]
    busy = []
    for line in out.splitlines():
        if "LISTENING" not in line:
            continue
        for p in PORTS:
            if f":{p} " in line:
                busy.append(p)
    return sorted(set(busy))


def stop_all() -> int:
    """停守护：必须按进程树杀。

    坑：`schtasks /End` 只结束任务自己的进程，**守护派生出的 uvicorn 是孙子进程，
    不会被带走** → 端口一直占着 → 下次启动直接失败，看起来像"服务起不来"。
    所以这里两步走：先 TCP 树杀守护（/T 带走子进程），再结束任务计划。
    """
    _code, out = run([str(PY), str(SUPERVISOR), "stop"])
    print(f"停止守护：{out or 'ok'}")
    time.sleep(4)
    # 任务带 PT1M 重复触发：光结束进程不够，一分钟后会自动拉起 → 必须禁用
    run(["schtasks", "/Change", "/TN", TASK, "/DISABLE"])
    _code, out = run(["schtasks", "/End", "/TN", TASK])
    print(f"结束任务计划：{out or 'ok'}")
    time.sleep(2)

    busy = busy_ports()
    if busy:
        print(f"⚠️ 仍有端口被占用：{busy}")
        for port in busy:
            pid = run(["netstat", "-ano"])[1]
            owner = ""
            for line in pid.splitlines():
                if "LISTENING" in line and f":{port} " in line:
                    owner = line.split()[-1]
                    break
            if owner:
                run(["taskkill", "/F", "/T", "/PID", owner])
                print(f"   已强杀 :{port} 的占用进程 pid={owner}")
        time.sleep(1)
        busy = busy_ports()
    print("端口已全部释放" if not busy else f"仍被占用：{busy}")
    return 0 if not busy else 1


def status() -> int:
    code, out = run(["schtasks", "/Query", "/TN", TASK, "/V", "/FO", "LIST"])
    if code != 0:
        print("任务未注册")
        return 1
    keep = (
        "TaskName",
        "Status",
        "Last Run Time",
        "Last Result",
        "Next Run Time",
        "任务名",
        "状态",
        "上次运行时间",
        "上次结果",
        "下次运行时间",
    )
    seen: set[str] = set()
    for line in out.splitlines():
        key = line.split(":")[0].strip()
        if any(k in line for k in keep) and key not in seen:
            seen.add(key)  # schtasks /V 会把同一任务列两遍，去重
            print("  " + line.strip())
    print()
    return run([str(PY), str(SUPERVISOR), "status"])[0]


def preflight() -> bool:
    """启动前静态检查：拦下"改到一半"的代码。

    为什么需要：
      曾经出现过一次真实事故——某个函数被引用但没导入（NameError），
      静态检查能抓到，但我在修文件的中途就启动了服务，
      结果运行起来的是"改了一半"的版本，用户端表现为"钉钉授权失败"。
      服务一旦起来，Python 不会热加载，错误会一直存在到下次重启。

    这里只跑最便宜、最能抓这类错误的规则：
      F821 未定义的名字（NameError 的前身）
      F401/F811 重复或无用导入（重构残留）
      E9   语法错误
    """
    py = sys.executable
    print("[预检] 静态检查 F821/F401/F811/E9 ...")
    r = subprocess.run(
        [py, "-m", "ruff", "check", "src", "--select", "F821,F401,F811,E9", "--quiet"],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode == 0:
        print("[预检] 通过")
        return True
    print("[预检] 未通过，拒绝启动（修完再启，避免跑着半成品代码）：")
    print((r.stdout or r.stderr).strip()[:1200])
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="注册平台守护为计划任务")
    ap.add_argument("action", choices=["install", "uninstall", "start", "stop", "status"])
    a = ap.parse_args()
    if a.action == "install":
        return install()
    if a.action == "uninstall":
        return uninstall()
    if a.action == "start":
        # 预检不过就不启动：宁可让人看到报错，也不要跑起来再让用户撞见
        if not preflight():
            return 2
        # stop 会把任务禁用（防止每分钟自愈把服务拉回来），这里要重新启用
        run(["schtasks", "/Change", "/TN", TASK, "/ENABLE"])
        return call("/Run", "已启动")
    if a.action == "stop":
        return stop_all()
    return status()


if __name__ == "__main__":
    sys.exit(main())
