"""孤儿巡检的"口径正确性"：关系清单必须指向真实存在的表与列。

这条测试的价值在于：巡检脚本最危险的失败不是"漏报"，而是**永远报 0**。
  如果 RELATIONS 里写错了表名/列名（比如表改名了没人更新），
  巡检会因为它自己抛的异常被吞掉，然后看起来"数据一切正常"。
所以这里直接用 SQLAlchemy 元数据校验每一对关系。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import check_integrity  # noqa: E402

from eap.db.models import Base  # noqa: E402


def test_every_relation_points_to_real_tables():
    tables = Base.metadata.tables
    for rel in check_integrity.RELATIONS:
        assert rel.child in tables, f"子表不存在：{rel.child}"
        assert rel.parent in tables, f"父表不存在：{rel.parent}"
        assert rel.column in tables[rel.child].columns, f"列不存在：{rel.child}.{rel.column}"
        assert rel.parent_key in tables[rel.parent].columns, f"父键不存在：{rel.parent}.{rel.parent_key}"


def test_block_relations_are_the_internal_ones():
    """block 只给"内部引用不该断"的关系；审计/用量必须留在 warn 里。"""
    blocks = {f"{r.child}.{r.column}" for r in check_integrity.RELATIONS if r.mode == "block"}
    assert "cx_eap_llm_usage.user_id" not in blocks, "用量表必须是 warn：用户清理后账单要保留"
    assert "cx_eap_audit_logs.run_id" not in blocks, "审计表必须是 warn：审计比执行活得久"
    assert "cx_eap_runs.session_id" in blocks


def test_sql_shape_is_a_left_join_orphan_query():
    rel = check_integrity.Relation("cx_eap_runs", "session_id", "cx_eap_sessions")
    sql = check_integrity.build_sql(rel)
    assert "LEFT JOIN `cx_eap_sessions`" in sql
    assert "IS NULL" in sql
    # 空字符串不算孤儿：很多历史行 session_id 是 ''
    assert "<> ''" in sql


def test_every_relation_explains_itself():
    for rel in check_integrity.RELATIONS:
        assert rel.why, f"{rel.child}.{rel.column} 缺少 why 说明（将来没人知道为什么这么定）"
        assert rel.mode in {"block", "warn"}
