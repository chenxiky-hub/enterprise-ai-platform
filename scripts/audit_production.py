"""生产可用性审计：把"打磨"变成可量化的清单。

为什么要有这个脚本：
    "生产可用"如果不定义成可检查的条目，打磨就会变成"看哪不顺眼改哪"，
    最后谁也说不出还差什么。这里把六类硬指标固化成检查项，
    每次跑一遍就知道"还差多少、差在哪一行"。

检查项（都是能用代码判定的，不靠感觉）：
    1. 端点鉴权      每个 @router 都挂了 require_permission
    2. 静默失败      except Exception: pass / 裸 except
    3. 未完成标记    TODO / FIXME / XXX / HACK
    4. 无界查询      API 层 .all() 没有 limit
    5. 日志规范      print( 残留（应为结构化 log）
    6. 时间口径      前端绕过 lib/time.ts 直接 toLocaleString
    7. 索引          高频过滤列（trace_id/agent/created_at）缺 index
    8. 超时          外部调用（httpx 请求）未设 timeout
    9. 测试覆盖      每个 *_api.py 是否有同名测试
   10. 就绪探针      只有 /healthz 没有 /readyz（依赖未就绪时 LB 仍会打进来）

用法：
    python scripts/audit_production.py                # 文本报告
    python scripts/audit_production.py --json         # 机器可读
    python scripts/audit_production.py --write        # 同时写 docs/PRODUCTION-AUDIT.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "eap"
WEB = ROOT / "web" / "src"
TESTS = ROOT / "tests"

SKIP_DIRS = {"__pycache__", "node_modules", "dist", ".venv", "site-packages"}


@dataclass
class Finding:
    check: str
    severity: str  # P0 / P1 / P2
    file: str
    line: int
    detail: str


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    def add(self, *args, **kwargs) -> None:
        self.findings.append(Finding(*args, **kwargs))


def _py_files(base: Path):
    for p in base.rglob("*.py"):
        if not any(part in SKIP_DIRS for part in p.parts):
            yield p


# 有意公开的端点：登录/刷新/登出/钉钉扫码回调、健康检查、能力目录、指标、文档
PUBLIC_PATTERNS = [
    r"^/v1/auth/login$",
    r"^/v1/auth/refresh$",
    r"^/v1/auth/logout$",
    r"^/v1/auth/dingtalk/(config|qrcode|callback)",
    r"^/healthz",
    r"^/readyz",
    r"^/v1/catalog",
    r"^/metrics",
    r"^/(docs|openapi.json|redoc)",
]


def _is_public(path: str) -> bool:
    return any(re.search(p, path) for p in PUBLIC_PATTERNS)


def check_endpoint_auth(rep: Report) -> None:
    """① 端点鉴权：分三档 —— 有权限点 / 只校验身份 / 完全公开（白名单外均为 P0）。

    注意本项目大量使用**依赖别名**：
        AdminWrite = Depends(require_permission("admin:kb:write"))
        async def create(..., identity: Identity = AdminWrite)
    只 grep "require_permission(" 会把它们全判成"没鉴权"（第一版审计就错报了 86 条）。
    所以先收集别名，再看函数签名里有没有引用别名。
    """
    total = strict = identity_only = 0
    for f in _py_files(SRC):
        text = f.read_text(encoding="utf-8", errors="replace")
        if "@router." not in text and "@app." not in text:
            continue
        # 别名 → 是否要求权限点
        perm_alias = set(re.findall(r"^(\w+)\s*=\s*Depends\(\s*require_permission\(", text, re.M))
        id_alias = set(
            re.findall(r"^(\w+)\s*=\s*Depends\(\s*(?:get_identity|current_identity|optional_identity)", text, re.M)
        )
        router_guard = bool(re.search(r"APIRouter\([^)]*dependencies\s*=", text, re.S))
        lines = text.splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"\s*@(?:router|app)\.(get|post|patch|put|delete)\(\s*[\"']([^\"']+)", line)
            if not m:
                continue
            path = m.group(2)
            total += 1
            if _is_public(path):
                continue
            window = "\n".join(lines[i : i + 14])
            has_perm = (
                "require_permission(" in window
                or router_guard
                or any(re.search(rf"=\s*{a}\b", window) for a in perm_alias)
                or any(re.search(rf"\b{a}\b", window) for a in perm_alias)
            )
            if has_perm:
                strict += 1
                continue
            if "Depends(" in window or any(a in window for a in id_alias):
                identity_only += 1
                rep.add(
                    "端点鉴权",
                    "P1",
                    str(f.relative_to(ROOT)).replace("\\", "/"),
                    i + 1,
                    f"只校验登录、未校验权限点：{path}",
                )
            else:
                rep.add(
                    "端点鉴权",
                    "P0",
                    str(f.relative_to(ROOT)).replace("\\", "/"),
                    i + 1,
                    f"未发现任何鉴权：{path}",
                )
    rep.stats["endpoints"] = total
    rep.stats["endpoints_guarded"] = strict
    rep.stats["endpoints_identity_only"] = identity_only


def check_silent_failures(rep: Report) -> None:
    """② 静默失败：except ...: pass / 裸 except:（吞异常比报错更危险，本项目已踩过）。"""
    for f in _py_files(SRC):
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        for i, line in enumerate(lines):
            if re.match(r"\s*except\s*:\s*$", line):
                rep.add("静默失败", "P0", str(f.relative_to(ROOT)).replace("\\", "/"), i + 1, "裸 except")
                continue
            if re.match(r"\s*except\b.*:\s*pass\s*$", line):
                rep.add("静默失败", "P0", str(f.relative_to(ROOT)).replace("\\", "/"), i + 1, line.strip()[:60])
                continue
            if re.match(r"\s*except\b.*:\s*$", line) and i + 1 < len(lines) and lines[i + 1].strip() == "pass":
                rep.add(
                    "静默失败",
                    "P1",
                    str(f.relative_to(ROOT)).replace("\\", "/"),
                    i + 1,
                    f"{line.strip()[:40]} → pass",
                )


def check_markers(rep: Report) -> None:
    """③ 未完成标记。"""
    for f in _py_files(SRC):
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            if re.search(r"\b(TODO|FIXME|XXX|HACK)\b", line):
                rep.add("未完成标记", "P2", str(f.relative_to(ROOT)).replace("\\", "/"), i + 1, line.strip()[:80])


def check_unbounded_queries(rep: Report) -> None:
    """④ 无界查询：API 层 select(...).scalars().all() 没有 limit（列表接口打爆内存的起点）。"""
    for f in _py_files(SRC / "platform_gateway"):
        text = f.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if ".all()" not in line:
                continue
            window = "\n".join(lines[max(0, i - 8) : i + 1])
            if "limit(" in window or "get(" in window or "one_or_none" in window:
                continue
            rep.add(
                "无界查询",
                "P1",
                str(f.relative_to(ROOT)).replace("\\", "/"),
                i + 1,
                "查询未加 limit（列表接口需分页）",
            )


def check_print(rep: Report) -> None:
    """⑤ 日志规范：print( 在生产代码里等于丢日志。"""
    for f in _py_files(SRC):
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            if re.match(r"\s*print\(", line):
                rep.add("日志规范", "P2", str(f.relative_to(ROOT)).replace("\\", "/"), i + 1, line.strip()[:60])


def check_time_format(rep: Report) -> None:
    """⑥ 时间口径：前端必须走 lib/time.ts（裸 toLocaleString 会出现 8 小时偏差）。"""
    for f in WEB.rglob("*.ts*"):
        if any(part in SKIP_DIRS for part in f.parts):
            continue
        if f.name == "time.ts":
            continue
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            if "toLocaleString(" in line or "toLocaleDateString(" in line:
                rep.add(
                    "时间口径",
                    "P1",
                    str(f.relative_to(ROOT)).replace("\\", "/"),
                    i + 1,
                    "直接格式化时间，应使用 lib/time.ts",
                )


def check_indexes(rep: Report) -> None:
    """⑦ 索引：高频过滤列必须有 index。"""
    models = SRC / "db" / "models.py"
    text = models.read_text(encoding="utf-8", errors="replace")
    hot = ["trace_id", "agent", "created_at", "user_id", "app_id", "run_id"]
    for i, line in enumerate(text.splitlines()):
        m = re.match(r"\s{4}(\w+):\s*Mapped\[.*?mapped_column\((.*)", line)
        if not m:
            continue
        name, rest = m.group(1), m.group(2)
        if name in hot and "index=True" not in rest and "primary_key" not in rest:
            rep.add("索引", "P2", str(models.relative_to(ROOT)).replace("\\", "/"), i + 1, f"{name} 未建索引")


def check_http_timeout(rep: Report) -> None:
    """⑧ 外部调用超时：httpx 请求没有 timeout（默认无限等，一个上游挂住整条链路）。"""
    for f in _py_files(SRC):
        text = f.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines()):
            if "httpx." in line and ("get(" in line or "post(" in line or "AsyncClient(" in line):
                window = "\n".join(text.splitlines()[i : i + 4])
                if "timeout" not in window:
                    rep.add(
                        "外部超时",
                        "P1",
                        str(f.relative_to(ROOT)).replace("\\", "/"),
                        i + 1,
                        "httpx 调用未显式设 timeout",
                    )


def check_test_coverage_map(rep: Report) -> None:
    """⑨ 测试覆盖映射：每个 *_api.py 至少要有一个测试文件提到它的关键路径名。"""
    api_files = [p for p in (SRC / "platform_gateway").glob("*_api.py")]
    test_text = ""
    for p in TESTS.rglob("*.py"):
        test_text += p.read_text(encoding="utf-8", errors="replace")
    missing = []
    for api in api_files:
        stem = api.stem.replace("_api", "")
        if f"/v1/{stem}" not in test_text and f"admin/{stem}" not in test_text and stem not in test_text:
            missing.append(api.name)
    rep.stats["api_files"] = len(api_files)
    rep.stats["api_files_with_tests"] = len(api_files) - len(missing)
    for name in missing:
        rep.add("测试覆盖", "P2", f"src/eap/platform_gateway/{name}", 0, "测试中未出现该模块的路径或名字")


def check_readiness_probe(rep: Report) -> None:
    """⑩ 就绪探针：/healthz 只证明进程活着；依赖挂了也应该能摘流量。"""
    text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in _py_files(SRC))
    rep.stats["healthz"] = int('"/healthz"' in text)
    rep.stats["readyz"] = int('"/readyz"' in text)
    if not rep.stats["readyz"]:
        rep.add("就绪探针", "P1", "src/eap/app_factory.py", 0, "缺少 /readyz（依赖不可用时应摘流量）")


CHECKS = [
    check_endpoint_auth,
    check_silent_failures,
    check_markers,
    check_unbounded_queries,
    check_print,
    check_time_format,
    check_indexes,
    check_http_timeout,
    check_test_coverage_map,
    check_readiness_probe,
]


def to_markdown(rep: Report) -> str:
    by_check: dict[str, list[Finding]] = {}
    for f in rep.findings:
        by_check.setdefault(f.check, []).append(f)

    lines = [
        "# 生产可用性审计报告",
        "",
        "> 由 `scripts/audit_production.py` 生成。检查项都是可判定的，不靠主观判断。",
        "",
        "## 概览",
        "",
        f"- 端点总数 **{rep.stats.get('endpoints', 0)}**，"
        f"其中显式挂了权限校验 **{rep.stats.get('endpoints_guarded', 0)}**",
        f"- API 模块 **{rep.stats.get('api_files', 0)}** 个，"
        f"测试中出现过的 **{rep.stats.get('api_files_with_tests', 0)}** 个",
        f"- `/healthz`：{'有' if rep.stats.get('healthz') else '无'}"
        f" · `/readyz`：{'有' if rep.stats.get('readyz') else '**无**'}",
        "",
        "## 按严重级别",
        "",
        "| 级别 | 数量 | 含义 |",
        "|---|---|---|",
    ]
    for level, meaning in [
        ("P0", "上线前必须修（安全问题/静默失败）"),
        ("P1", "影响稳定性或排查效率"),
        ("P2", "规范类，可排期"),
    ]:
        lines.append(f"| {level} | {sum(1 for f in rep.findings if f.severity == level)} | {meaning} |")

    lines += ["", "## 按检查项", ""]
    for check, items in sorted(by_check.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"### {check}（{len(items)}）")
        lines.append("")
        lines.append("| 级别 | 位置 | 说明 |")
        lines.append("|---|---|---|")
        for it in items[:40]:
            loc = f"`{it.file}:{it.line}`" if it.line else f"`{it.file}`"
            lines.append(f"| {it.severity} | {loc} | {it.detail.replace('|', '/')} |")
        if len(items) > 40:
            lines.append(f"| … | … | 其余 {len(items) - 40} 条略 |")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", action="store_true", help="写 docs/PRODUCTION-AUDIT.md")
    a = ap.parse_args()

    rep = Report()
    for check in CHECKS:
        check(rep)

    if a.json:
        print(
            json.dumps(
                {"stats": rep.stats, "findings": [asdict(f) for f in rep.findings]}, ensure_ascii=False, indent=2
            )
        )
        return 0

    md = to_markdown(rep)
    if a.write:
        out = ROOT / "docs" / "PRODUCTION-AUDIT.md"
        out.write_text(md, encoding="utf-8")
        print(f"已写入 {out.relative_to(ROOT)}")

    print(md.split("## 按检查项")[0])
    by_check: dict[str, int] = {}
    for f in rep.findings:
        by_check[f.check] = by_check.get(f.check, 0) + 1
    print("按检查项：")
    for k, v in sorted(by_check.items(), key=lambda kv: -kv[1]):
        print(f"  {k:10} {v}")
    p0 = sum(1 for f in rep.findings if f.severity == "P0")
    print(f"\nP0 = {p0}（上线前必须清零）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
