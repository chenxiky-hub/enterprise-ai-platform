"""前端权限判断必须走 `hasPerm`，不许手写字符串比较。

背景故障：角色里给的是 `menu:*`（域级通配），而后端 `rbac.matches` 支持它。
前端若写成 `perms.includes("menu:org")`，通配命中不了 → **后端放行、前端没入口**，
用户以为"功能没做"，排查方向直接跑到错的地方。

这是静态检查（不跑 node、不依赖构建产物），目的是让新代码过不了 CI 而不是上线后才发现。
"""

from __future__ import annotations

import re
from pathlib import Path

WEB_SRC = Path(__file__).resolve().parents[2] / "web" / "src"
PERMS_LIB = "lib/perms.ts"

# 权限集合的常见命名：perms / permissions / userPerms / grantedPerms…
PERM_VAR = r"\b\w*(?:perms|permissions|grants)\w*\b"
BAD_INCLUDES = re.compile(PERM_VAR + r"\s*\.\s*includes\(", re.I)

# 例外：lib/perms.ts 自身就是实现，当然要 includes
ALLOW_FILES = {PERMS_LIB}


def _sources() -> list[Path]:
    return sorted(p for p in WEB_SRC.rglob("*") if p.suffix in {".ts", ".tsx"})


def test_no_hand_written_permission_checks() -> None:
    offenders: list[str] = []
    for f in _sources():
        rel = f.relative_to(WEB_SRC).as_posix()
        if rel in ALLOW_FILES:
            continue
        for lineno, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue  # 注释里提到 includes 不算
            if BAD_INCLUDES.search(line):
                offenders.append(f"{rel}:{lineno}: {stripped}")
    assert not offenders, (
        "权限判断请改用 lib/perms.ts 的 hasPerm/isSuper（域级通配 admin:* 只能在那里处理）：\n" + "\n".join(offenders)
    )


def test_perms_lib_keeps_backend_semantics() -> None:
    """hasPerm 的三条规则必须与后端 rbac.matches 一致，少一条就是静默错位。"""
    src = (WEB_SRC / PERMS_LIB).read_text(encoding="utf-8")
    assert 'permissions.includes("*")' in src, "缺全局通配 *"
    assert "permissions.includes(code)" in src, "缺精确匹配"
    assert "`${domain}:*`" in src, "缺域级通配，`admin:*` 将无法命中 `admin:org:write`"


def test_backend_and_frontend_agree_on_wildcards() -> None:
    """后端 rbac.matches 必须同样支持三条规则——否则前端改了也没用。"""
    rbac = (Path(__file__).resolve().parents[2] / "src" / "eap" / "security" / "rbac.py").read_text(encoding="utf-8")
    assert '"*" in granted' in rbac
    assert "required in granted" in rbac
    assert 'f"{domain}:*"' in rbac
