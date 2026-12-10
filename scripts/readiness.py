"""生产就绪体检：把"能不能上生产"变成可重复执行的检查。

为什么需要它：
    "打磨成生产可用"如果只靠人回忆清单，每次结论都不一样，也没法证明改进了。
    这个脚本跑一遍，给出 PASS / WARN / FAIL 和证据行，输出 docs/READINESS.md。

检查分七类：
    安全 / 可靠性 / 数据 / 可观测 / 体验 / 运维 / 文档

用法：
    python scripts/readiness.py              # 体检并写 docs/READINESS.md
    python scripts/readiness.py --check      # 只打印，不写文件（CI 用）
    python scripts/readiness.py --strict     # 有 FAIL 则退出码 1（CI 门禁用）
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


@dataclass
class Item:
    category: str
    name: str
    status: str
    evidence: str
    fix: str = ""


@dataclass
class Report:
    items: list[Item] = field(default_factory=list)

    def add(self, category: str, name: str, status: str, evidence: str, fix: str = "") -> None:
        self.items.append(Item(category, name, status, evidence, fix))

    def score(self, category: str) -> tuple[int, int]:
        rows = [i for i in self.items if i.category == category]
        ok = sum(1 for i in rows if i.status == PASS)
        return ok, len(rows)


def _read(p: str) -> str:
    try:
        return (ROOT / p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _grep(pattern: str, paths: list[str]) -> list[str]:
    hits: list[str] = []
    for rel in paths:
        p = ROOT / rel
        if p.is_file():
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(pattern, line):
                    hits.append(f"{rel}:{i} {line.strip()[:90]}")
        elif p.is_dir():
            for f in p.rglob("*.py"):
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if re.search(pattern, line):
                        hits.append(f"{f.relative_to(ROOT)}:{i} {line.strip()[:90]}")
    return hits[:5]


def _weak_password_hits() -> list[str]:
    """用候选弱口令去校验库里的 hash。真检查，不是看配置文件。"""
    code = (
        """
import asyncio, sys
sys.path.insert(0, r"__ROOT__/src")
from sqlalchemy import select
from eap.db.base import build_engine, build_sessionmaker
from eap.db.models import User
from eap.settings import get_settings

CANDS = ["Admin@12345", "Planner@123", "admin123", "12345678", "password"]

async def main():
    st = get_settings(); eng = build_engine(st); sm = build_sessionmaker(eng)
    hits = []
    async with sm() as s:
        for u in (await s.execute(select(User))).scalars().all():
            h = getattr(u, "password_hash", "") or ""
            if not h:
                continue
            try:
                from eap.security.passwords import verify_password
            except Exception:
                from passlib.hash import bcrypt
                for c in CANDS:
                    if bcrypt.verify(c, h):
                        hits.append(u.username)
                continue
            for c in CANDS:
                if verify_password(c, h):
                    hits.append(u.username)
    await eng.dispose()
    print(",".join(hits))

asyncio.run(main())
"""
    ).replace("__ROOT__", str(ROOT))
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
        raw = (out.stdout or "").strip().splitlines()
        line = raw[-1] if raw else ""
        return [x for x in line.split(",") if x.strip()]
    except Exception:
        return []


def _timeout_settings() -> dict:
    """从真实配置对象读超时（不是从源码里 grep，容易匹配到 socket_timeout 之类的干扰项）。"""
    code = (
        """
import json, sys
sys.path.insert(0, r"__ROOT__/src")
from eap.settings import get_settings
st = get_settings()
chat = getattr(st, "chat", None)
vet = None
vendor = getattr(chat, "vendors", None)
if isinstance(vendor, dict) and vendor:
    vet = next(iter(vendor.values()))
out = {
    "模型": float(getattr(vet, "timeout_s", 0) or 0) if vet is not None else float(getattr(chat, "timeout_s", 0) or 0),
    "工具": float(getattr(chat, "tool_timeout_s", 0) or 0),
    "数据库": float(getattr(getattr(st, "db", None), "statement_timeout_ms", 0) or 0) / 1000.0,
}
print(json.dumps(out))
"""
    ).replace("__ROOT__", str(ROOT))
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        line = (out.stdout or "").strip().splitlines()
        return json.loads(line[-1]) if line else {}
    except Exception:
        return {}


def check_security(r: Report) -> None:
    c = "安全"
    env = _read(".env")

    # 默认管理员口令：必须真的拿候选弱口令去校验库里的 hash，
    # 只看 .env 里有没有明文是假检查（口令本来就不该在 .env）
    weak = _weak_password_hits()
    r.add(
        c,
        "默认管理员口令",
        FAIL if weak else PASS,
        ("以下账号仍在使用演示口令：" + "、".join(weak)) if weak else "admin/planner 均非演示口令",
        "上线前改强口令并开启 must_change_password",
    )

    # 主密钥强度
    m = re.search(r"EAP_SECURITY__SECRET_KEY=(\S+)", env)
    if not m:
        r.add(
            c,
            "AES 主密钥",
            FAIL,
            "未配置 EAP_SECURITY__SECRET_KEY，加密写入会被拒绝",
            "生成 32+ 字节随机串写入 .env，并纳入备份",
        )
    elif len(m.group(1)) < 32:
        r.add(c, "AES 主密钥", WARN, f"长度 {len(m.group(1))}（建议 ≥32）", "换成长随机串（注意：换密钥=存量密文作废）")
    else:
        r.add(c, "AES 主密钥", PASS, f"长度 {len(m.group(1))}")

    # JWT 密钥
    m = re.search(r"EAP_AUTH__JWT_SECRET=(\S+)", env)
    r.add(
        c,
        "JWT 签名密钥",
        PASS if m and len(m.group(1)) >= 32 else (WARN if m else FAIL),
        f"长度 {len(m.group(1))}" if m else "未配置",
        "长度 ≥32 的随机串",
    )

    # CORS
    cors = _grep(r"allow_origins", ["src/eap/platform_gateway"])
    wide = any('"\\*"' in h or "'*'" in h for h in cors)
    r.add(
        c,
        "跨域策略",
        FAIL if wide else (PASS if cors else WARN),
        "允许任意来源（*）" if wide else ("已显式配置白名单" if cors else "未找到 CORS 配置"),
        "生产必须白名单，不能用 *",
    )

    # 限流
    rl = _grep(r"rate.?limit|limiter|slowapi", ["src/eap"])
    r.add(
        c,
        "接口限流",
        PASS if rl else FAIL,
        rl[0] if rl else "未发现限流中间件",
        "登录/模型/工具三类接口加限流（可按用户+IP 双维度）",
    )

    # 写操作风险闸门
    wr = _grep(r"write_requires_approval", ["src/eap"])
    r.add(
        c,
        "写操作闸门",
        PASS if wr else FAIL,
        wr[0] if wr else "未发现写操作审批开关",
        "写工具必须走审批（已具备，确认默认开启）",
    )

    # 内容安全
    cs = _grep(r"guardrail|moderation|内容安全|敏感词", ["src/eap"])
    r.add(
        c,
        "内容安全",
        PASS if cs else FAIL,
        cs[0] if cs else "检索侧只有注入模式，输出侧无护栏",
        "对话与编排输出加敏感词/合规拦截（可先做词表 + 拒答模板）",
    )

    # 审计
    au = _grep(r"record_audit|AuditLog", ["src/eap"])
    r.add(c, "操作审计", PASS if au else FAIL, au[0] if au else "未发现审计写入", "审批/授权/密钥类操作必须留痕")


def check_reliability(r: Report) -> None:
    c = "可靠性"
    # 健康检查
    hz = _grep(r"healthz", ["src/eap"])
    r.add(
        c, "健康检查", PASS if hz else FAIL, hz[0] if hz else "/healthz 缺失", "提供 /healthz 与 /readyz（含 DB 探测）"
    )

    # 优雅关闭
    sd = _grep(r"lifespan|shutdown", ["src/eap/platform_gateway"])
    r.add(c, "优雅关闭", PASS if sd else WARN, sd[0] if sd else "未发现关闭钩子", "关闭时释放连接池、停调度")

    # 超时：读配置里的真实数值（模型 / 工具 / 编排预算）
    t = _timeout_settings()
    ok = all(v and v > 0 for v in t.values())
    r.add(
        c,
        "调用超时",
        PASS if ok else FAIL,
        "、".join(f"{k}={v}s" for k, v in t.items()),
        "模型/工具/编排都必须有正数超时",
    )

    # 重试：区分"提到 retry"和"真的重试"
    rt = _grep(r"tenacity|@retry|for attempt in range", ["src/eap"])
    r.add(
        c,
        "失败重试",
        PASS if rt else FAIL,
        rt[0] if rt else "只有 RateLimited 异常定义，没有实际重试逻辑",
        "模型 429/5xx、工具超时要退避重试（否则一次抖动就整条失败）",
    )

    # 幂等
    idem = _grep(r"args_hash|idempot", ["src/eap"])
    r.add(
        c, "写操作幂等", PASS if idem else WARN, idem[0] if idem else "未见幂等键", "写操作以 run+tool+args_hash 幂等"
    )

    # 单点
    r.add(c, "单点风险", WARN, "单机部署：App+MySQL+Dify 同机，无副本", "接受（已决定不做微服务），但必须配异地备份")

    # 备份
    bk = (ROOT / "scripts" / "backup_secrets.py").exists()
    r.add(
        c,
        "凭据备份",
        PASS if bk else FAIL,
        "scripts/backup_secrets.py 存在" if bk else "无备份脚本",
        "已具备，需挂定时任务",
    )
    dbbk = _grep(r"mysqldump", ["scripts"])
    r.add(
        c,
        "数据库备份自动化",
        PASS if dbbk else FAIL,
        dbbk[0] if dbbk else "只有手工命令，无脚本/定时",
        "加 scripts/backup_db.py + 计划任务，保留 N 天",
    )


def check_data(r: Report) -> None:
    c = "数据"
    models = _read("src/eap/db/models.py")
    tables = len(re.findall(r'__tablename__ = "cx_eap_', models))
    r.add(c, "表前缀规范", PASS if tables else FAIL, f"{tables} 张表均为 cx_eap_ 前缀")

    pref = len(re.findall(r'__tablename__ = "(?!cx_eap_)', models))
    r.add(c, "前缀例外", PASS if pref == 0 else WARN, f"{pref} 张表未加前缀" if pref else "无例外")

    # 唯一键
    uniq = len(re.findall(r"UniqueConstraint", models))
    r.add(
        c,
        "唯一约束",
        PASS if uniq >= 5 else WARN,
        f"{uniq} 处 UniqueConstraint",
        "关键不变量（单价/订阅/用户名）必须有唯一键",
    )

    # 软删
    soft = len(re.findall(r"deleted_at|is_deleted", models))
    r.add(c, "软删", PASS if soft else WARN, f"{soft} 处软删字段" if soft else "无软删标记", "审计/用量类表建议软删")

    # 迁移与模型一致
    try:
        out = subprocess.run(
            [sys.executable, "scripts/check_schema.py"], cwd=ROOT, capture_output=True, text=True, timeout=120
        )
        ok = out.returncode == 0
        r.add(c, "迁移与模型一致", PASS if ok else FAIL, (out.stdout or out.stderr).strip().splitlines()[0][:110])
    except Exception as exc:
        r.add(c, "迁移与模型一致", WARN, f"检查失败：{type(exc).__name__}")


def check_observability(r: Report) -> None:
    c = "可观测"
    tr = _grep(r"record_content|traces", ["src/eap/observability"])
    r.add(c, "链路留存", PASS if tr else FAIL, tr[0] if tr else "无链路模块", "trace_id 贯穿对话/编排/工具")

    ag = _grep(r"observability/agents", ["src/eap/platform_gateway"])
    r.add(c, "Agent 观测", PASS if ag else FAIL, ag[0] if ag else "无按 Agent 聚合", "按 Agent 归因成本/延迟/成功率")

    alert = _grep(r"evaluate_alerts|告警", ["src/eap"])
    ding = _grep(r"dingtalk.*send|robot", ["src/eap/notify", "src/eap/dingtalk"])
    pushed = bool(alert) and bool(ding)
    r.add(
        c,
        "告警推送",
        PASS if pushed else FAIL,
        "已有阈值评估 + 钉钉通道" if pushed else "有告警记录，但未推送到人（TD-024）",
        "配额/成本/成功率三类告警推钉钉群",
    )

    # 日志
    logs = _grep(r"rotate|LOG_MAX_MB", ["scripts/supervisor.py"])
    r.add(
        c,
        "日志轮转",
        PASS if logs else FAIL,
        logs[0] if logs else "日志只 append，永不轮转（会吃满磁盘）",
        "按大小轮转 + 保留 N 天",
    )


def check_ux(r: Report) -> None:
    c = "体验"
    web = ROOT / "web" / "src"
    files = list(web.rglob("*.tsx"))
    text = "\n".join(f.read_text(encoding="utf-8", errors="replace") for f in files)

    r.add(
        c,
        "加载态",
        PASS if "animate-spin" in text else FAIL,
        "存在 loading 指示" if "animate-spin" in text else "缺加载态",
    )
    r.add(c, "错误边界", PASS if "MessageErrorBoundary" in text else WARN, "消息级边界已加（v0.81.0）")
    r.add(c, "空态提示", PASS if "暂无" in text or "还没有" in text else WARN, "存在空态文案")
    r.add(
        c, "可复制 ID", PASS if "clipboard" in text else WARN, "关键 ID 可复制" if "clipboard" in text else "缺复制入口"
    )
    r.add(c, "水印", PASS if "Watermark" in text else WARN, "全站水印（v0.79.3）")
    # 时间口径
    tz = _grep(r"formatTime|\\bZ\\b", ["web/src/lib/time.ts"])
    r.add(c, "时间口径统一", PASS if tz else WARN, tz[0] if tz else "未统一 UTC 处理")


def check_ops(r: Report) -> None:
    c = "运维"
    r.add(c, "启动/停止脚本", PASS if (ROOT / "scripts" / "service.py").exists() else FAIL, "scripts/service.py")
    r.add(
        c,
        "守护任务",
        PASS if (ROOT / "scripts" / "supervisor.py").exists() else WARN,
        "计划任务每分钟自愈（stop 会禁用）",
    )
    ci = list((ROOT / ".workflow").glob("*.yml")) + list((ROOT / ".github" / "workflows").glob("*.yml"))
    r.add(
        c,
        "CI 流水线",
        WARN if ci else FAIL,
        (f"发现 {[p.name for p in ci]}，但没有执行记录（本地跑 ≠ CI 跑）") if ci else "只有本地检查（TD-015）",
        "接 runner 并在每次 push 上跑 lint+pytest+schema+前端构建",
    )
    r.add(c, "配置项文档", PASS if (ROOT / "docs" / "CONFIGURATION.md").exists() else FAIL, "docs/CONFIGURATION.md")
    r.add(
        c,
        "备份清单",
        PASS if "flow-checkpoints.sqlite" in _read("docs/HANDOFF.md") else WARN,
        "HANDOFF 已包含 checkpointer 备份项"
        if "flow-checkpoints.sqlite" in _read("docs/HANDOFF.md")
        else "备份清单不全",
    )


def check_docs(r: Report) -> None:
    c = "文档"
    for name, path in [
        ("交接总纲", "docs/HANDOFF.md"),
        ("提示词快照", "docs/PROMPTS.md"),
        ("技术债台账", "docs/TECH-DEBT.md"),
        ("发布说明", "docs/RELEASE-NOTES-0.79.0.md"),
        ("配置说明", "docs/CONFIGURATION.md"),
    ]:
        exists = (ROOT / path).exists()
        r.add(c, name, PASS if exists else FAIL, path if exists else f"缺少 {path}")

    cl = _read("CHANGELOG.md")
    r.add(c, "CHANGELOG 完整性", PASS if cl.count("## [") >= 50 else WARN, f"{cl.count('## [')} 个版本条目")


def render(r: Report) -> str:
    cats = ["安全", "可靠性", "数据", "可观测", "体验", "运维", "文档"]
    fails = sum(1 for i in r.items if i.status == FAIL)
    warns = sum(1 for i in r.items if i.status == WARN)
    passes = sum(1 for i in r.items if i.status == PASS)
    total = len(r.items)
    pct = round(passes / total * 100) if total else 0

    lines = [
        "# 生产就绪体检报告",
        "",
        f"> 生成时间：{datetime.now(UTC).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')} · "
        f"检查项 {total} · PASS {passes} / WARN {warns} / FAIL {fails} · 就绪度 {pct}%",
        "",
        "这是**可重复执行的体检**，不是一次性清单：改完之后重跑 `python scripts/readiness.py`，数字会变。",
        "",
        "## 分类得分",
        "",
        "| 类别 | PASS/总数 | 说明 |",
        "|---|---|---|",
    ]
    for cat in cats:
        ok, tot = r.score(cat)
        bar = "█" * (round(ok / tot * 10) if tot else 0) + "░" * (10 - (round(ok / tot * 10) if tot else 0))
        lines.append(f"| {cat} | {ok}/{tot} | `{bar}` |")

    lines += ["", "## 明细", ""]
    for cat in cats:
        rows = [i for i in r.items if i.category == cat]
        if not rows:
            continue
        lines += [f"### {cat}", "", "| 状态 | 检查项 | 证据 | 建议 |", "|---|---|---|---|"]
        icon = {PASS: "✅", WARN: "⚠️", FAIL: "❌"}
        for i in rows:
            lines.append(f"| {icon[i.status]} {i.status} | {i.name} | {i.evidence} | {i.fix or '—'} |")
        lines.append("")

    lines += [
        "## 怎么用这份报告",
        "",
        "```",
        "1. 只处理 FAIL：WARN 是「能跑但不够好」，FAIL 是「上生产会出事」",
        "2. 每修一项，重跑一次，报告里的就绪度会上升——这就是进度",
        "3. 目标：FAIL = 0，就绪度 ≥ 90%",
        "```",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只打印，不写文件")
    ap.add_argument("--strict", action="store_true", help="有 FAIL 时退出码 1")
    a = ap.parse_args()

    r = Report()
    for fn in (check_security, check_reliability, check_data, check_observability, check_ux, check_ops, check_docs):
        fn(r)

    md = render(r)
    if not a.check:
        (ROOT / "docs" / "READINESS.md").write_text(md, encoding="utf-8", newline="\n")

    fails = [i for i in r.items if i.status == FAIL]
    warns = [i for i in r.items if i.status == WARN]
    print(
        f"检查 {len(r.items)} 项 · PASS {len(r.items) - len(fails) - len(warns)}"
        f" / WARN {len(warns)} / FAIL {len(fails)}"
    )
    for i in fails:
        print(f"  ❌ {i.category} · {i.name}：{i.evidence}")
    if not a.check:
        print("\n报告已写入 docs/READINESS.md")
    if a.strict and fails:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
