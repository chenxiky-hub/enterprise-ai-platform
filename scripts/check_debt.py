"""检查技术债台账的格式与完整性。

为什么要有这个脚本：清单一旦可以随便写，就会退化成"想起来才更新"的文档。
三条硬规则，任何一条不满足就让 CI/本地检查失败：

    ① ID 唯一且形如 TD-000
    ② 状态只能是四种之一
    ③ 「已接受」必须写触发条件 —— 没有触发条件的"暂不做"等于"永远不做"

用法：
    python scripts/check_debt.py            # 人读输出
    python scripts/check_debt.py --json     # 给 CI / 看板
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "TECH-DEBT.md"

STATUSES = {"待决定", "已排期", "已接受", "已修"}
ID_RE = re.compile(r"^TD-\d{3}$")
# 已接受的行必须出现的字段名（表头里含"触发条件"列即可，允许带括号说明）
TRIGGER_HINT = "触发条件"


def parse_rows(text: str) -> list[dict[str, str]]:
    """把 markdown 表格行解析成 dict；跳过表头与分隔行。"""
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(set(c) <= set("-: ") and c for c in cells):
            continue  # 分隔行 |---|---|
        if header is None:
            header = cells
            continue
        if "ID" not in header:
            continue  # 文档里还有别的表格（说明/图例），不参与校验
        if len(cells) != len(header):
            rows.append({"__malformed__": " | ".join(cells)})
            continue
        rows.append(dict(zip(header, cells, strict=False)))
    return rows


def main() -> int:
    if not DOC.exists():
        print(f"找不到 {DOC}")
        return 2
    text = DOC.read_text(encoding="utf-8")

    problems: list[str] = []
    seen: dict[str, int] = {}
    counts: dict[str, int] = {}
    due: list[tuple[str, str]] = []   # (ID, 复查日期) 已到期
    today = dt.date.today()

    for row in parse_rows(text):
        if "__malformed__" in row:
            problems.append(f"表格列数不匹配：{row['__malformed__'][:80]}")
            continue
        tid = row.get("ID", "")
        if not ID_RE.match(tid):
            problems.append(f"ID 非法：{tid!r}")
            continue
        if tid in seen:
            problems.append(f"ID 重复：{tid}")
        seen[tid] = seen.get(tid, 0) + 1

        status = row.get("状态", "")
        if status not in STATUSES:
            problems.append(f"{tid} 状态非法：{status!r}（应为 {'/'.join(sorted(STATUSES))}）")
            continue
        counts[status] = counts.get(status, 0) + 1

        if status == "已接受":
            trigger = next((v for k, v in row.items() if TRIGGER_HINT in k), "")
            if not trigger or trigger in {"-", "—"}:
                problems.append(f"{tid} 标记为已接受但没有触发条件")

        if status == "已修" and not row.get("修复版本"):
            problems.append(f"{tid} 标记为已修但没有修复版本")

        # 待决定 = 还没拍板，但**必须有一个"哪天回来看"的日期**，
        # 否则"以后考虑"就等价于"永远不考虑"。
        if status == "待决定":
            has_due = any("复查日期" in k for k in row)
            raw = next((v for k, v in row.items() if "复查日期" in k), "")
            if not has_due or not raw or raw in {"-", "—"}:
                problems.append(f"{tid} 状态为待决定，但没有复查日期")

        # 复查日期：到了就该回来看一眼，而不是永远躺在"待决定"里
        raw_due = next((v for k, v in row.items() if "复查日期" in k), "")
        if raw_due and raw_due not in {"-", "—"}:
            try:
                when = dt.date.fromisoformat(raw_due)
            except ValueError:
                problems.append(f"{tid} 复查日期格式非 YYYY-MM-DD：{raw_due!r}")
            else:
                if when <= today:
                    due.append((tid, raw_due))

    if problems:
        print("技术债台账检查未通过：")
        for p in problems:
            print(f"  - {p}")
        return 1

    if "--due" in sys.argv:
        # 静默设计：没有到期项就什么都不打印，便于挂定时任务（空输出 = 不打扰）
        if due:
            print(f"技术债复查提醒（{today.isoformat()}）：")
            for tid, when in due:
                print(f"  {tid} 复查日期 {when} 已到")
        return 0

    if "--json" in sys.argv:
        print(json.dumps({"total": len(seen), "by_status": counts, "due": due}, ensure_ascii=False))
    else:
        print(f"技术债台账 OK：{len(seen)} 条")
        for k in ("待决定", "已排期", "已接受", "已修"):
            if counts.get(k):
                print(f"  {k}: {counts[k]}")
        if due:
            print("待复查（到了该回来看一眼）：")
            for tid, when in due:
                print(f"  {tid} 复查日期 {when} 已到")

    if due and "--strict-due" in sys.argv:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
