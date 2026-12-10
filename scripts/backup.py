#!/usr/bin/env python
"""备份：数据库 dump + 密钥文件 + 校验 + 保留期清理。

为什么备份脚本必须做"校验"：
  半夜三点自动跑、失败没人看的备份，是最危险的备份——
  它让人以为有备份。所以每次 dump 完都会做三件事：
    ① 文件非空且 gzip 可解
    ② dump 里能找到建表语句（说明不是空库或部分写）
    ③ 记录行数与耗时到 manifest.json

为什么连 `.env` 一起备：
  数据库里的厂商 API Key / MCP 凭据是用 EAP_SECURITY__SECRET_KEY 加密的。
  只备库不备密钥，恢复出来就是"一堆解不开的密文"——等于没备份。
  所以 `.env` 会一起拷进备份目录，并在 manifest 里标注"含密钥，注意保管"。

用法：
    python scripts/backup.py                  # 按默认保留 14 天
    python scripts/backup.py --keep 30        # 保留 30 天
    python scripts/backup.py --out D:/bak     # 指定目录
    python scripts/backup.py --dry-run        # 只看会做什么
    python scripts/backup.py --install-task   # 注册每日 03:00 的计划任务
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

# Windows 控制台/重定向默认 GBK，打印 ✅ 这类字符会抛 UnicodeEncodeError，
# 导致"备份成功了但进程非零退出"——任务看起来是失败的。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_OUT = ROOT / "backups"
DEFAULT_KEEP = 14


def find_mysqldump() -> str:
    """先查 PATH，再查 Windows 常见安装位置。"""
    hit = shutil.which("mysqldump")
    if hit:
        return hit
    for base in (Path("C:/Program Files/MySQL"), Path("C:/Program Files (x86)/MySQL")):
        if base.is_dir():
            for exe in sorted(base.glob("*/bin/mysqldump.exe"), reverse=True):
                return str(exe)
    raise SystemExit("未找到 mysqldump（MySQL 客户端工具）")


def stamp() -> str:
    return datetime.now(UTC).astimezone().strftime("%Y%m%d-%H%M%S")


def dump_database(out_dir: Path, *, dry_run: bool) -> dict:
    from eap.settings import get_settings

    s = get_settings()
    if s.db.dialect != "mysql":
        raise SystemExit(f"备份脚本目前只支持 MySQL（当前 dialect={s.db.dialect}）")

    target = out_dir / f"eap-{stamp()}.sql.gz"
    cmd = [
        find_mysqldump(),
        "--single-transaction",  # 不锁表（InnoDB 一致性快照）
        "--quick",
        "--routines",
        "--triggers",
        "--default-character-set=utf8mb4",
        "-h",
        s.db.host,
        "-P",
        str(s.db.port),
        "-u",
        s.db.user,
        s.db.name,
    ]
    env = {**os.environ, "MYSQL_PWD": s.db.password.get_secret_value()}  # 不把口令写进命令行（进程列表可见）

    if dry_run:
        return {"file": str(target), "dry_run": True, "cmd": " ".join(cmd[:-1]) + " " + s.db.name}

    started = datetime.now(UTC)
    with open(target, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6) as gz:
        proc = subprocess.run(cmd, capture_output=True, env=env)
        if proc.returncode != 0:
            target.unlink(missing_ok=True)
            raise SystemExit(f"mysqldump 失败：{proc.stderr.decode('utf-8', 'replace')[:500]}")
        gz.write(proc.stdout)

    elapsed = (datetime.now(UTC) - started).total_seconds()
    return {"file": str(target), "bytes": target.stat().st_size, "seconds": round(elapsed, 1)}


def verify(path: Path) -> dict:
    """三重校验：能解压、有建表语句、能数出表数量。"""
    if not path.exists() or path.stat().st_size == 0:
        raise SystemExit(f"备份文件为空：{path}")
    tables: list[str] = []
    head = b""
    with gzip.open(path, "rb") as f:
        while True:
            line = f.readline()
            if not line:
                break
            if not head:
                head = line
            if b"CREATE TABLE" in line:
                name = line.split(b"`")[1].decode() if line.count(b"`") >= 2 else "?"
                tables.append(name)
    if not tables:
        raise SystemExit("备份里没有 CREATE TABLE —— 可能是空库或写了一半")
    return {"tables": len(tables), "first_line_ok": bool(head)}


def copy_secrets(out_dir: Path, *, dry_run: bool) -> list[dict]:
    """后端凭据文件：.env 与 data/ 下的 key 文件。

    没有它们，恢复出来的库是一堆解不开的密文。
    """
    items: list[dict] = []
    pairs = [(ROOT / ".env", out_dir / ".env.backup")]
    for src, dst in pairs:
        if src.exists():
            items.append({"from": str(src), "to": str(dst), "sensitive": True})
            if not dry_run:
                shutil.copy2(src, dst)
                try:  # 仅 POSIX 生效；Windows 上靠目录 ACL
                    os.chmod(dst, 0o600)
                except OSError:
                    pass
    data_dir = ROOT / "data"
    if data_dir.is_dir():
        dst_dir = out_dir / "data"
        items.append({"from": str(data_dir), "to": str(dst_dir), "sensitive": True})
        if not dry_run:
            shutil.copytree(data_dir, dst_dir, dirs_exist_ok=True)
    return items


def prune(out_dir: Path, keep: int, *, dry_run: bool) -> list[str]:
    """按天数删除旧备份（只删本脚本生成的文件，绝不删别人的东西）。"""
    cutoff = datetime.now(UTC).astimezone() - timedelta(days=keep)
    removed: list[str] = []
    for f in sorted(out_dir.glob("eap-*.sql.gz")):
        mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=datetime.now(UTC).astimezone().tzinfo)
        if mtime < cutoff:
            removed.append(f.name)
            if not dry_run:
                f.unlink(missing_ok=True)
    return removed


def install_task(script: Path) -> int:
    """注册 Windows 计划任务（每日 03:00）。

    必须用 .cmd 包装，不能直接把 python 塞进 /TR：
      计划任务的工作目录是 system32，进程不在项目根目录 →
      pydantic-settings 读不到 .env → 数据库配置为空 → 备份静默失败
      （任务显示"成功"，但没有产出文件——这种失败最难发现）
    包装脚本负责 cd 到项目根 + 把输出写进 logs/backup.log，失败可查。
    """
    py = ROOT / ".venv" / "Scripts" / "python.exe"
    (ROOT / "logs").mkdir(exist_ok=True)
    wrapper = ROOT / "scripts" / "backup.cmd"
    wrapper.write_text(
        "@echo off\r\n"
        f'cd /d "{ROOT}"\r\n'
        f'"{py}" "{script}" --keep {DEFAULT_KEEP} >> "{ROOT / "logs" / "backup.log"}" 2>&1\r\n',
        encoding="utf-8",
        newline="",
    )
    cmd = [
        "schtasks",
        "/Create",
        "/TN",
        "EAP-Backup",
        "/TR",
        f'"{wrapper}"',
        "/SC",
        "DAILY",
        "/ST",
        "03:00",
        "/F",
    ]
    p = subprocess.run(cmd, capture_output=True)
    out = (p.stdout or p.stderr).decode("gbk", errors="replace").strip()
    print(out or "ok")
    print(f"已注册 EAP-Backup：每天 03:00 备份，保留 {DEFAULT_KEEP} 天" if p.returncode == 0 else "注册失败")
    return p.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="备份数据库与密钥文件")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="备份目录")
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="保留天数")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--install-task", action="store_true", help="注册每日 03:00 计划任务")
    a = ap.parse_args()

    if a.install_task:
        return install_task(Path(__file__).resolve())

    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    dump = dump_database(out_dir, dry_run=a.dry_run)
    if a.dry_run:
        print("将执行：", dump["cmd"])
        print("将拷贝密钥文件：.env / data/")
        print(f"将清理 {a.keep} 天前的备份")
        return 0

    info = verify(Path(dump["file"]))
    # 顺带记一份完整性快照：备份时刻"数据是否自洽"，比事后猜有用得多
    integrity: dict = {}
    try:
        import asyncio

        sys.path.insert(0, str(ROOT / "scripts"))
        from check_integrity import check as integrity_check

        from eap.db import build_engine
        from eap.settings import get_settings

        ok_i, rows = asyncio.run(integrity_check(build_engine(get_settings())))
        integrity = {
            "ok": ok_i,
            "broken": [f"{r['child']}.{r['column']}" for r in rows if r["orphans"] and r["mode"] == "block"],
            "warned": [
                f"{r['child']}.{r['column']}={r['orphans']}" for r in rows if r["orphans"] and r["mode"] == "warn"
            ],
        }
    except Exception as exc:  # 巡检失败不能让备份失败
        integrity = {"ok": None, "error": str(exc)[:150]}
    secrets = copy_secrets(out_dir, dry_run=False)
    removed = prune(out_dir, a.keep, dry_run=False)

    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "db": {"name": dump["file"], "bytes": dump["bytes"], "seconds": dump["seconds"], **info},
        "secrets": secrets,
        "integrity": integrity,
        "pruned": removed,
        "keep_days": a.keep,
        "warning": "备份目录含 .env（内含 SECRET_KEY 与数据库口令），请限制访问权限并异地保存",
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[OK] 备份完成：{dump['file']}")
    print(f"   大小 {dump['bytes'] / 1024 / 1024:.1f} MB · 耗时 {dump['seconds']}s · 表 {info['tables']} 张")
    print(f"   密钥文件：{len([s for s in secrets if s['sensitive']])} 项（含 .env，注意保管）")
    if removed:
        print(f"   清理旧备份 {len(removed)} 个：{', '.join(removed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
