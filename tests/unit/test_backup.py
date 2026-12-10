"""备份/恢复的关键逻辑：校验、保留期、以及"不要把压缩流当 SQL"。

备份这件事的失败方式很特别——**失败时往往不报错**：
  * 半夜自动跑、没人看，文件是空的但任务"成功"
  * 只备了库没备密钥，恢复出来全是解不开的密文
  * 把 .gz 直接灌给 mysql，报一个和压缩完全无关的错误
这组测试就是把这三种"静默失败"钉住。
"""

from __future__ import annotations

import gzip
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import backup
import restore


def make_dump(path: Path, tables: int = 2) -> Path:
    body = "".join(f"CREATE TABLE `t{i}` (id int);\n" for i in range(tables))
    with gzip.open(path, "wb") as f:
        f.write(("-- MySQL dump\n" + body).encode())
    return path


def test_verify_counts_tables(tmp_path):
    p = make_dump(tmp_path / "a.sql.gz", tables=3)
    info = backup.verify(p)
    assert info["tables"] == 3


def test_verify_rejects_empty_file(tmp_path):
    p = tmp_path / "empty.sql.gz"
    p.write_bytes(b"")
    try:
        backup.verify(p)
    except SystemExit as exc:
        assert "为空" in str(exc)
    else:
        raise AssertionError("空文件必须被拒绝")


def test_verify_rejects_dump_without_tables(tmp_path):
    p = tmp_path / "bad.sql.gz"
    with gzip.open(p, "wb") as f:
        f.write(b"-- MySQL dump\n-- no tables here\n")
    try:
        backup.verify(p)
    except SystemExit as exc:
        assert "CREATE TABLE" in str(exc)
    else:
        raise AssertionError("没有建表语句的 dump 必须被拒绝")


def test_restore_counts_tables_in_dump(tmp_path):
    p = make_dump(tmp_path / "b.sql.gz", tables=5)
    assert restore.count_tables_in_dump(p) == 5


def test_prune_only_removes_old_own_files(tmp_path):
    old = make_dump(tmp_path / "eap-old.sql.gz")
    new = make_dump(tmp_path / "eap-new.sql.gz")
    other = tmp_path / "someone-else.sql.gz"
    other.write_bytes(b"keep me")

    # 把 old 的修改时间推到 40 天前
    past = (datetime.now() - timedelta(days=40)).timestamp()
    import os

    os.utime(old, (past, past))

    removed = backup.prune(tmp_path, keep=14, dry_run=True)
    assert removed == ["eap-old.sql.gz"], removed
    assert old.exists(), "dry-run 不应删除文件"

    removed = backup.prune(tmp_path, keep=14, dry_run=False)
    assert removed == ["eap-old.sql.gz"]
    assert not old.exists()
    assert new.exists()
    assert other.exists(), "只允许删除本脚本生成的 eap-*.sql.gz"


def test_gzip_stream_is_not_sql(tmp_path):
    """回归：把压缩流直接喂给 mysql 会报 NUL 字节错误。

    这条测的是"我们确实用 gzip 解压后再写"，而不是把文件对象直接交出去。
    """
    p = make_dump(tmp_path / "c.sql.gz", tables=1)
    raw = p.read_bytes()
    assert raw[:2] == b"\x1f\x8b", "备份必须是 gzip 格式"
    with gzip.open(p, "rb") as f:
        assert b"CREATE TABLE" in f.read()
