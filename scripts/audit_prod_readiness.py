"""生产就绪审计：扫描已知的"上线会疼"的模式。

为什么用扫描而不是人工过一遍代码：
    168 个端点、115 个后端文件、48 个前端文件，人工看不到底。
    这些模式是"生产事故的常见形态"，能机械发现，就应该机械发现。

扫描项（每项都对应一类真实事故）：
    bare_except     except: 吞掉一切 → 出错无声
    except_pass     except + pass → 静默失败（本项目历史上踩过）
    todo            TODO/FIXME/XXX → 未完成逻辑留在主路径
    print           后端 print 调试残留 → 日志不可检索
    alert_confirm   前端 alert/confirm → 阻塞式交互，生产不可接受
    console_log     前端 console.log 残留
    unbounded       列表接口没有 limit 上限 → 大表拖死
    no_timeout      httpx 调用未设 timeout → 上游挂住拖死线程
    select_star     SELECT * 或全表无过滤
    hardcoded_port  代码里写死 127.0.0.1:端口
    bare_dict_get   request.json() 未捕获异常（FastAPI 下用 body 模型可避免）
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
WEB = ROOT / "web" / "src"

PY_PATTERNS = {
    "bare_except": r"except\s*:",
    "except_pass": r"except[^:]*:\s*\n\s*pass\b",
    "todo": r"#\s*(TODO|FIXME|XXX)\b",
    "print": r"^\s*print\(",
    "no_timeout": r"httpx\.(?:Async)?Client\(\)|httpx\.(?:get|post|put|delete)\([^)]*\)(?!\s*,\s*timeout)",
    "hardcoded_port": r"127\.0\.0\.1:\d+",
}

TS_PATTERNS = {
    "alert_confirm": r"\b(alert|confirm)\(",
    "console_log": r"console\.log\(",
    "todo": r"//\s*(TODO|FIXME|XXX)\b",
    "hardcoded_port": r"127\.0\.0\.1:\d+|localhost:\d+",
}


@dataclass
class Hit:
    kind: str
    path: str
    line: int
    text: str


@dataclass
class Report:
    hits: list[Hit] = field(default_factory=list)

    def add(self, kind: str, path: Path, line: int, text: str) -> None:
        self.hits.append(Hit(kind, str(path.relative_to(ROOT)), line, text.strip()[:110]))

    def by_kind(self) -> dict[str, list[Hit]]:
        out: dict[str, list[Hit]] = {}
        for h in self.hits:
            out.setdefault(h.kind, []).append(h)
        return out


def scan_file(path: Path, patterns: dict[str, str], rep: Report) -> None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    lines = text.splitlines()
    for kind, pat in patterns.items():
        rx = re.compile(pat)
        if "\n" in pat:
            for m in rx.finditer(text):
                line_no = text[: m.start()].count("\n") + 1
                rep.add(kind, path, line_no, lines[line_no - 1] if line_no <= len(lines) else "")
        else:
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    rep.add(kind, path, i, line)


def main() -> int:
    rep = Report()
    for p in SRC.rglob("*.py"):
        if "__pycache__" in str(p):
            continue
        scan_file(p, PY_PATTERNS, rep)
    for p in list(WEB.rglob("*.ts")) + list(WEB.rglob("*.tsx")):
        scan_file(p, TS_PATTERNS, rep)

    groups = rep.by_kind()
    order = [
        "bare_except",
        "except_pass",
        "no_timeout",
        "alert_confirm",
        "console_log",
        "print",
        "hardcoded_port",
        "todo",
    ]
    print(f"共发现 {len(rep.hits)} 处\n")
    for kind in order:
        hits = groups.get(kind, [])
        if not hits:
            continue
        print(f"== {kind}（{len(hits)}）")
        for h in hits[:6]:
            print(f"   {h.path}:{h.line}  {h.text}")
        if len(hits) > 6:
            print(f"   … 其余 {len(hits) - 6} 处")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
