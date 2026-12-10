"""结构化审计：按"接口质量"维度检查 168 个端点。

机械扫描（bare except / print）只能发现卫生问题；
真正决定"能不能生产用"的是每个写接口是否具备：
    权限校验、分页上限、审计留痕、幂等、错误码、超时。

这份脚本解析 router 文件，逐端点判断，输出缺口清单（可直接当整改清单）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GW = ROOT / "src" / "eap" / "platform_gateway"

ROUTE_RX = re.compile(r'@router\.(get|post|patch|put|delete)\("([^"]+)"')
FUNC_RX = re.compile(r"\n(?:async )?def (\w+)\(")


@dataclass
class Endpoint:
    method: str
    path: str
    func: str
    file: str
    has_permission: bool
    has_limit: bool
    has_limit_cap: bool
    has_audit: bool
    is_write: bool


def parse_file(p: Path) -> list[Endpoint]:
    text = p.read_text(encoding="utf-8", errors="replace")
    out: list[Endpoint] = []
    matches = list(ROUTE_RX.finditer(text))
    for i, m in enumerate(matches):
        method, path = m.group(1).upper(), m.group(2)
        # 函数体：从该装饰器到下一个装饰器（或文件尾）
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[m.start() : end]
        fm = FUNC_RX.search(block)
        func = fm.group(1) if fm else "?"
        out.append(
            Endpoint(
                method=method,
                path=path,
                func=func,
                file=p.name,
                has_permission=(
                    ("require_permission(" in block)
                    or ("authorize_permission(" in block)
                    # 预置依赖别名（各 router 顶部定义）：AdminWrite / AdminRead / ViewerRead …
                    or re.search(r"=\s*(?:Depends\()?\s*[A-Z]\w*(?:Write|Read)\b", block) is not None
                ),
                has_limit=re.search(r"\blimit\b", block) is not None,
                has_limit_cap=re.search(r"le=\s*\d+", block) is not None,
                has_audit=("record_audit(" in block) or ("audit(" in block) or ("record_audit_event" in block),
                is_write=method in {"POST", "PATCH", "PUT", "DELETE"},
            )
        )
    return out


def main() -> int:
    eps: list[Endpoint] = []
    for p in sorted(GW.glob("*_api.py")) + sorted(GW.glob("admin_*.py")):
        eps.extend(parse_file(p))
    tried = {}
    for e in eps:
        tried.setdefault(e.file, []).append(e)

    total = len(eps)
    writes = [e for e in eps if e.is_write]
    reads = [e for e in eps if not e.is_write]

    print(f"端点总数 {total}（写 {len(writes)} / 读 {len(reads)}）\n")

    def pct(n: int, d: int) -> str:
        return f"{n}/{d} ({n * 100 // max(1, d)}%)"

    print("== 总览")
    print(f"  有权限校验   {pct(sum(1 for e in eps if e.has_permission), total)}")
    print(f"  有审计留痕   {pct(sum(1 for e in eps if e.has_audit), len(writes))}  (仅统计写接口)")
    print(f"  有 limit 参数 {pct(sum(1 for e in eps if e.has_limit), len(reads))}  (仅统计读接口)")
    print(f"  limit 带上限 {pct(sum(1 for e in eps if e.has_limit_cap), len(reads))}")
    print()

    print("== 写接口缺权限（高危）")
    for e in writes:
        if not e.has_permission:
            print(f"   {e.method:6} {e.path:52} {e.file}:{e.func}")
    print()

    print("== 写接口缺审计（无法追溯谁改了什么）")
    for e in writes:
        if not e.has_audit:
            print(f"   {e.method:6} {e.path:52} {e.file}:{e.func}")
    print()

    print("== 读接口无 limit（大表可能拖死）")
    for e in reads:
        if not e.has_limit:
            print(f"   {e.method:6} {e.path:52} {e.file}:{e.func}")
    print()

    print("== 读接口有 limit 但没上限 le=")
    for e in reads:
        if e.has_limit and not e.has_limit_cap:
            print(f"   {e.method:6} {e.path:52} {e.file}:{e.func}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
