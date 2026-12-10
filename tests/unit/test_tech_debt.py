"""技术债台账必须有约束，否则它会退化成"想起来才更新"的文档。

两个断言：
    ① 仓库里的 docs/TECH-DEBT.md 现在就是合规的
    ② 不合规的台账（缺触发条件、状态非法、ID 重复）会被判失败
       —— 这条比 ① 重要：它保证规则本身有效，而不是恰好现在没问题
"""

from __future__ import annotations

from pathlib import Path

import scripts.check_debt as debt


def test_repo_ledger_is_clean(capsys):
    code = debt.main()
    out = capsys.readouterr().out
    assert code == 0, out
    assert "技术债台账 OK" in out


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "TECH-DEBT.md"
    p.write_text(body, encoding="utf-8")
    return p


def test_missing_trigger_is_rejected(tmp_path, monkeypatch, capsys):
    doc = _write(
        tmp_path,
        "| ID | 主题 | 现状 | 触发条件（到了必须回来做） | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| TD-900 | 没触发条件 | x | - | 已接受 |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    assert debt.main() == 1
    assert "没有触发条件" in capsys.readouterr().out


def test_bad_status_is_rejected(tmp_path, monkeypatch, capsys):
    doc = _write(
        tmp_path,
        "| ID | 主题 | 现状 | 触发条件（到了必须回来做） | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| TD-901 | 状态写错 | x | y | 以后再说 |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    assert debt.main() == 1
    assert "状态非法" in capsys.readouterr().out


def test_duplicate_id_is_rejected(tmp_path, monkeypatch, capsys):
    doc = _write(
        tmp_path,
        "| ID | 主题 | 现状 | 触发条件（到了必须回来做） | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| TD-902 | a | x | - | 待决定 |\n"
        "| TD-902 | b | y | - | 待决定 |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    assert debt.main() == 1
    assert "ID 重复" in capsys.readouterr().out


def test_fixed_without_version_is_rejected(tmp_path, monkeypatch, capsys):
    doc = _write(
        tmp_path,
        "| ID | 主题 | 修复版本 | 状态 |\n|---|---|---|---|\n| TD-903 | 修完没写版本 |  | 已修 |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    assert debt.main() == 1
    assert "没有修复版本" in capsys.readouterr().out


def test_pending_without_review_date_is_rejected(tmp_path, monkeypatch, capsys):
    """ "以后考虑"必须落成具体日期，否则等于永远不考虑。"""
    doc = _write(
        tmp_path,
        "| ID | 主题 | 现状 | 影响 | 建议 | 状态 | 复查日期 |\n"
        "|---|---|---|---|---|---|---|\n"
        "| TD-904 | 想以后再说的 | x | y | z | 待决定 | - |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    assert debt.main() == 1
    assert "没有复查日期" in capsys.readouterr().out


def test_due_items_are_reported(tmp_path, monkeypatch, capsys):
    doc = _write(
        tmp_path,
        "| ID | 主题 | 现状 | 影响 | 建议 | 状态 | 复查日期 |\n"
        "|---|---|---|---|---|---|---|\n"
        "| TD-905 | 早就该看了 | x | y | z | 待决定 | 2020-01-01 |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    assert debt.main() == 0
    assert "待复查" in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", ["check_debt.py", "--due"])
    assert debt.main() == 0
    assert "TD-905" in capsys.readouterr().out


def test_due_is_silent_when_nothing_due(tmp_path, monkeypatch, capsys):
    """挂定时任务用：没有到期项时一个字都不输出（空输出 = 不打扰）。"""
    doc = _write(
        tmp_path,
        "| ID | 主题 | 现状 | 影响 | 建议 | 状态 | 复查日期 |\n"
        "|---|---|---|---|---|---|---|\n"
        "| TD-906 | 还早 | x | y | z | 待决定 | 2999-01-01 |\n",
    )
    monkeypatch.setattr(debt, "DOC", doc)
    monkeypatch.setattr("sys.argv", ["check_debt.py", "--due"])
    assert debt.main() == 0
    assert capsys.readouterr().out.strip() == ""
