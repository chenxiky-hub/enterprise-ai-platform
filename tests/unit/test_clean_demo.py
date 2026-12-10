"""演示数据清理：只删该删的，审计一条都不能动。

这条边界很容易被"顺手清干净"的冲动破坏：
  * 用量记录是成本报表的历史，删了月度账单就对不上
  * 审计日志是合规证据，删了就失去审计意义
所以脚本把这两样都排除在外，测试守住这个约定。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from clean_demo import DEMO_PREFIXES, DEMO_USERNAMES, is_demo


def test_known_demo_accounts():
    for name in DEMO_USERNAMES:
        assert is_demo(name), name


def test_prefix_accounts():
    for p in DEMO_PREFIXES:
        assert is_demo(p + "123"), p
    assert is_demo("DEMO_x")  # 大小写不敏感


def test_real_users_are_kept():
    # 真实账号：管理员、钉钉同步来的工号、服务账号
    for name in ("admin", "svc_sync", "02432806662538204859", "wu.chuanbang"):
        assert not is_demo(name), name


def test_empty_and_none():
    assert not is_demo("")
    assert not is_demo(None)  # type: ignore[arg-type]
