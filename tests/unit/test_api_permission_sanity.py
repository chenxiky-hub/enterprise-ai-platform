"""接口权限的自洽性：读接口不能用写权限。

这条不变量来自一个真实故障：
  `GET /v1/admin/agents` 要求 `admin:agent:write`，
  而「计划员」有 `menu:agents`（能看到菜单）却没有写权限
  → 点进去接口 403 → 前端又没提示 → **整整一个页面是空白**，
  看起来像"功能坏了"，实际是权限口径写错了。

规则：
  * GET 路由不得要求 `*:write` / `*:delete`
  * 读接口应当用 `menu:*` 或 `*:read`

这是静态检查，不依赖数据库和网络。
"""

from __future__ import annotations

import re
from pathlib import Path

ROUTERS = Path(__file__).resolve().parents[2] / "src" / "eap" / "platform_gateway"

# 形如： @router.get("/xxx")  ...（最多 12 行内）... require_permission("yyy:write")
BLOCK = re.compile(r'@router\.(get|post|patch|put|delete)\(\s*"([^"]+)"(.*?)(?=@router\.|\Z)', re.S)
PERM = re.compile(r'require_permission\(\s*"([^"]+)"')


# 历史豁免名单，已于 2026-11-17 清空：组织架构、用户 Key、配额、模型订阅四组读接口
# 全部改成了 *:read（详见 alembic 7c41d0e5a2b9 / b8e2f6d31c47）。
# 不要再往这里加东西——读接口就该用读权限，加条目等于把隐患藏起来。
ALLOWLIST: set[str] = set()


def test_get_routes_do_not_require_write() -> None:
    bad: list[str] = []
    for f in ROUTERS.glob("*.py"):
        text = f.read_text(encoding="utf-8", errors="ignore")
        for method, path, block in BLOCK.findall(text):
            if method != "get":
                continue
            for perm in PERM.findall(block):
                if perm.endswith(":write") or perm.endswith(":delete"):
                    key = f"{f.name}: GET {path}"
                    if key in ALLOWLIST:
                        continue
                    bad.append(f"{key} 要求 {perm}")

    assert not bad, (
        "读接口不能用写权限（会变成\"有菜单但页面空白\"）：\n" + "\n".join(bad)
    )


def test_allowlist_is_not_stale() -> None:
    """白名单里的条目必须仍然存在，否则说明它已被修好，应该从名单里删掉。"""
    present: set[str] = set()
    for f in ROUTERS.glob("*.py"):
        text = f.read_text(encoding="utf-8", errors="ignore")
        for method, path, block in BLOCK.findall(text):
            if method != "get":
                continue
            if any(p.endswith((":write", ":delete")) for p in PERM.findall(block)):
                present.add(f"{f.name}: GET {path}")

    stale = ALLOWLIST - present
    assert not stale, "这些已不再需要豁免，请从 ALLOWLIST 删除：\n" + "\n".join(sorted(stale))


def test_agents_roster_is_readable_with_menu_permission() -> None:
    """Agent 名册（之前错写成 write 的那个接口）必须用菜单权限。"""
    text = (ROUTERS / "agents_api.py").read_text(encoding="utf-8")
    block = re.search(r'@router\.get\("/admin/agents"\)(.*?)(?=@router\.)', text, re.S)
    assert block, "找不到 GET /admin/agents"
    assert 'require_permission("menu:agents")' in block.group(1), "读名册应该用 menu:agents"
