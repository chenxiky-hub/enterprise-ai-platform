#!/usr/bin/env python
"""恢复：把备份灌回数据库。

为什么恢复脚本要"先拦住人"：
  恢复是少数几个"一执行就覆盖生产"的操作。所以默认只做演练（dry-run），
  真要落库必须显式 --yes；目标库非空还要再加 --force。
  这不是啰嗦——半夜手抖把备份灌到生产库上，比没有备份更糟。

用法：
    python scripts/restore.py --file backups/eap-20261029-031500.sql.gz          # 演练：只检查文件与目标
    python scripts/restore.py --file ... --yes                                   # 真恢复（空库才允许）
    python scripts/restore.py --file ... --yes --force                           # 覆盖非空库（危险）
    python scripts/restore.py --file ... --yes --database eap_restore_test       # 恢复到另一个库做演练
"""

from __future__ import annotations

import argparse
import gzip
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def find_mysql() -> str:
    import shutil

    hit = shutil.which("mysql")
    if hit:
        return hit
    for base in (Path("C:/Program Files/MySQL"), Path("C:/Program Files (x86)/MySQL")):
        if base.is_dir():
            for exe in sorted(base.glob("*/bin/mysql.exe"), reverse=True):
                return str(exe)
    raise SystemExit("未找到 mysql 客户端")


def count_tables_in_dump(path: Path) -> int:
    n = 0
    with gzip.open(path, "rb") as f:
        for line in f:
            if b"CREATE TABLE" in line:
                n += 1
    return n


def table_count_in_db(mysql: str, host: str, port: int, user: str, password: str, db: str) -> int:
    import os

    p = subprocess.run(
        [
            mysql,
            "-h",
            host,
            "-P",
            str(port),
            "-u",
            user,
            "-N",
            "-B",
            "-e",
            f"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='{db}'",
        ],
        capture_output=True,
        env={**os.environ, "MYSQL_PWD": password},
    )
    if p.returncode != 0:
        return -1
    try:
        return int(p.stdout.decode().strip().splitlines()[0])
    except (ValueError, IndexError):
        return -1


def main() -> int:
    ap = argparse.ArgumentParser(description="从备份恢复数据库")
    ap.add_argument("--file", required=True, help="备份文件（.sql.gz）")
    ap.add_argument("--database", default="", help="目标库（默认用 .env 里的库名）")
    ap.add_argument("--yes", action="store_true", help="真的执行（默认只演练）")
    ap.add_argument("--force", action="store_true", help="目标库非空也覆盖")
    a = ap.parse_args()

    from eap.settings import get_settings

    s = get_settings()
    src = Path(a.file)
    if not src.exists():
        raise SystemExit(f"备份文件不存在：{src}")

    target_db = a.database or s.db.name
    dump_tables = count_tables_in_dump(src)
    mysql = find_mysql()
    host, port, user = s.db.host, s.db.port, s.db.user
    pwd = s.db.password.get_secret_value()
    existing = table_count_in_db(mysql, host, port, user, pwd, target_db)

    print(f"备份文件：{src}  （{src.stat().st_size / 1024 / 1024:.1f} MB，{dump_tables} 张表）")
    print(f"目标库  ：{target_db} @ {host}:{port}  现有表 {existing if existing >= 0 else '库不存在'} 张")

    if dump_tables == 0:
        raise SystemExit("备份里没有建表语句，拒绝恢复（文件可能是坏的）")

    if not a.yes:
        print("\n这是演练。确认无误后加 --yes 执行；覆盖非空库还要加 --force。")
        print(f"建议先演练到临时库：--yes --database {target_db}_restore_test")
        return 0

    if existing > 0 and not a.force:
        raise SystemExit(
            f"目标库 {target_db} 已有 {existing} 张表，拒绝覆盖。\n"
            f"确认要覆盖请加 --force；想先演练请加 --database {target_db}_restore_test"
        )

    import os

    env = {**os.environ, "MYSQL_PWD": pwd}
    create = subprocess.run(
        [
            mysql,
            "-h",
            host,
            "-P",
            str(port),
            "-u",
            user,
            "-e",
            f"CREATE DATABASE IF NOT EXISTS `{target_db}` DEFAULT CHARACTER SET utf8mb4",
        ],
        capture_output=True,
        env=env,
    )
    if create.returncode != 0:
        raise SystemExit(f"建库失败：{create.stderr.decode('utf-8', 'replace')[:300]}")

    # 必须边解压边灌：直接把 .gz 交给 mysql 会被当成二进制
    # （报 "ASCII '\0' appeared in the statement" —— 压缩流里的 NUL 字节）
    proc = subprocess.Popen(
        [mysql, "-h", host, "-P", str(port), "-u", user, target_db],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None
    try:
        with gzip.open(src, "rb") as f:
            while chunk := f.read(1 << 20):
                proc.stdin.write(chunk)
        proc.stdin.close()
    except BrokenPipeError:
        pass  # mysql 提前退出，错误信息在 stderr 里
    _, err = proc.communicate()
    if proc.returncode != 0:
        raise SystemExit(f"恢复失败：{err.decode('utf-8', 'replace')[:500]}")

    after = table_count_in_db(mysql, host, port, user, pwd, target_db)
    print(f"[OK] 恢复完成：{target_db} 现有 {after} 张表（备份里 {dump_tables} 张）")
    if after < dump_tables:
        print("[WARN] 恢复后的表数少于备份，请检查 stderr 或用 --force 重跑")
    print("\n别忘了：加密数据的解密依赖 .env 里的 EAP_SECURITY__SECRET_KEY，")
    print("       换机器恢复时必须把备份目录里的 .env.backup 一起带走。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
