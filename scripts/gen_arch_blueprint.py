# ruff: noqa: E501
"""生成 docs/architecture-blueprint.html —— 现状 + 规划同图的架构蓝图。

为什么用脚本生成而不是手写 SVG：
    坐标手算必然错位，改一个框要挪十个；脚本里改数据即可。
    同时也说明这张图是"从代码与台账来的"，不是画着好看。

用法：
    python scripts/gen_arch_blueprint.py
"""

from __future__ import annotations

import html
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "architecture-blueprint.html"
VERSION = "v0.63.0"

W, H = 1680, 1264
P: list[str] = []
BOXES: list[tuple[str, int, int, int, int]] = []   # (title, x, y, w, h) 供自检

COLORS = {
    "frontend": ("rgba(8,51,68,0.40)", "#22d3ee"),
    "backend": ("rgba(6,78,59,0.40)", "#34d399"),
    "db": ("rgba(76,29,149,0.40)", "#a78bfa"),
    "external": ("rgba(30,41,59,0.55)", "#94a3b8"),
    "security": ("rgba(136,19,55,0.40)", "#fb7185"),
    "future": ("rgba(120,53,15,0.22)", "#fbbf24"),
    "gateway": ("rgba(15,118,110,0.35)", "#2dd4bf"),
}


def esc(t: str) -> str:
    return html.escape(t, quote=True)


def box(x, y, w, h, title, sub="", kind="backend", dashed=False, tag=""):
    fill, stroke = COLORS[kind]
    dash = ' stroke-dasharray="6,4"' if dashed else ""
    BOXES.append((title, int(x), int(y), int(w), int(h)))
    P.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#0f172a"/>')
    P.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" '
        f'stroke="{stroke}" stroke-width="1.5"{dash}/>'
    )
    cy = y + (20 if sub else h / 2 + 4)
    P.append(
        f'<text x="{x + 12}" y="{cy}" fill="#e2e8f0" font-size="12" '
        f'font-family="JetBrains Mono, monospace">{esc(title)}</text>'
    )
    if sub:
        P.append(
            f'<text x="{x + 12}" y="{y + h - 12}" fill="#94a3b8" font-size="9" '
            f'font-family="JetBrains Mono, monospace">{esc(sub)}</text>'
        )
    if tag:
        tw = 6.4 * len(tag) + 10
        P.append(
            f'<rect x="{x + w - tw - 8}" y="{y + 7}" width="{tw}" height="14" rx="3" '
            f'fill="none" stroke="{stroke}" stroke-width="1" stroke-dasharray="3,3"/>'
        )
        P.append(
            f'<text x="{x + w - tw - 3}" y="{y + 17}" fill="{stroke}" font-size="8" '
            f'font-family="JetBrains Mono, monospace">{esc(tag)}</text>'
        )


def region(x, y, w, h, label, color="#475569", dash="8,4"):
    P.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="none" '
        f'stroke="{color}" stroke-width="1" stroke-dasharray="{dash}" opacity="0.5"/>'
    )
    P.append(
        f'<text x="{x + 14}" y="{y - 8}" fill="{color}" font-size="9" letter-spacing="1.2" '
        f'font-family="JetBrains Mono, monospace">{esc(label)}</text>'
    )


def arrow(x1, y1, x2, y2, color="#475569", dashed=False, marker="arrow"):
    dash = ' stroke-dasharray="5,4"' if dashed else ""
    P.append(
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="1.4"{dash} '
        f'marker-end="url(#{marker})"/>'
    )


def build_svg() -> str:
    P.append(
        f'''<svg viewBox="0 0 {W} {H}" width="100%" xmlns="http://www.w3.org/2000/svg">
<defs>
  <pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse">
    <path d="M 40 0 L 0 0 0 40" fill="none" stroke="#1e293b" stroke-width="0.5"/>
  </pattern>
  <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
    <path d="M 0 0 L 10 5 L 0 10 z" fill="#475569"/>
  </marker>
  <marker id="arrowf" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
    <path d="M 0 0 L 10 5 L 0 10 z" fill="#fbbf24"/>
  </marker>
</defs>
<rect width="{W}" height="{H}" fill="#020617"/>
<rect width="{W}" height="{H}" fill="url(#grid)"/>'''
    )

    # ① 入口
    region(40, 62, 1180, 108, "① 入口 · ENTRY")
    entry = [
        ("浏览器 SPA :9000", "14 视图 · 懒加载 · ErrorBoundary"),
        ("OpenAI 兼容 /chat/completions", "Cursor / Cline 自拼路径"),
        ("Anthropic /v1/messages", "Claude Code 接入"),
        ("MCP 客户端", "tools/list · tools/call"),
        ("OTLP 外部 span", "Dify traceparent 注入"),
    ]
    bw, gap, x = 218, 12, 56
    for t, s in entry:
        box(x, 92, bw, 58, t, s, "frontend")
        x += bw + gap

    # ② 网关
    region(40, 210, 1180, 92, "② 网关 · GATEWAY")
    box(
        56,
        236,
        1148,
        50,
        "platform_gateway :9000 · 117 端点 / 5,823 行",
        "20 个 include_router · SSE 流式 · 静态分层缓存 · RBAC 依赖注入",
        "gateway",
    )

    # ③ 服务
    region(40, 338, 1180, 104, "③ 服务 · SERVICES")
    for i, (t, s) in enumerate(
        [
            ("auth_service :9001", "密码 / 钉钉扫码 / 令牌"),
            ("mcp_gateway :9002", "注册表 · 风险 · 写审批"),
            ("ifs_adapter :9004", "IFS MCP → 只读工具"),
            ("dify_adapter :9005", "Dify 工作流"),
            ("kb_mcp :9006", "知识库检索"),
        ]
    ):
        box(56 + i * (bw + gap), 364, bw, 62, t, s, "backend")

    # ④ 能力
    region(40, 478, 1180, 166, "④ 能力 · CAPABILITIES")
    caps = [
        ("chat", "会话 · 上下文 · 工具回填", "backend", ""),
        ("orchestrator", "Planner → 角色 Agent → 复核", "backend", ""),
        ("kb", "三模式检索 · ACL · 旁路日志", "backend", ""),
        ("mcp registry + guard", "并发发现 · 失败冷却 · fail-closed", "backend", ""),
        ("approvals", "申请 → 审批 → 生效 → 留痕", "security", "v0.51+"),
        ("observability", "链路四层 · 用量 · 成本 · 审计", "backend", ""),
        ("security / rbac", "角色 ∪ 用户直授（含到期）", "security", ""),
        ("dingtalk", "组织同步 · 扫码登录", "backend", ""),
    ]
    bw3 = 276
    for i, (t, s, k, tag) in enumerate(caps):
        row, col = divmod(i, 4)
        box(56 + col * (bw3 + gap), 502 + row * 78, bw3, 62, t, s, k, False, tag)

    # ⑤ 数据
    region(40, 678, 1180, 116, "⑤ 数据 · DATA")
    box(
        56,
        706,
        1148,
        72,
        "MySQL :3306 · cx_eap_* 37 张业务表",
        "身份权限 12 · 执行会话 7 · 模型集成 5 · 观测事实 5 · 知识 3 · 治理 5　｜　单库多服务：边界靠约定，不靠库",
        "db",
    )

    # ⑥ 外部
    region(1260, 62, 380, 732, "⑥ 外部系统 · EXTERNAL", "#94a3b8", "8,4")
    for i, (t, s) in enumerate(
        [
            ("IFS :8082", "MCP 控制层 3 工具（只读）"),
            ("Dify :10000", "11 容器 · 工作流 2"),
            ("钉钉开放平台", "扫码 · 通讯录（IP 白名单）"),
            ("模型厂商", "DeepSeek / GLM / 阿里百炼"),
            ("模型网关", "统一模型路由"),
        ]
    ):
        box(1276, 92 + i * 138, 348, 62, t, s, "external")

    # ⑦ 蓝图
    region(40, 828, 1600, 300, "⑦ 蓝图 · 规划中（对齐 docs/TECH-DEBT.md）", "#fbbf24", "10,5")
    plan = [
        ("apps 维度治理", "cx_eap_apps + Key 带 app_id + 配额归因", "待决定 TD-072"),
        ("能力目录 /v1/catalog", "模型/工具/知识/工作流契约 + 版本", "待决定 TD-073"),
        ("反馈闭环 ⑥", "点赞/踩 + 重问检测 → 哪类答不好", "待决定 TD-020"),
        ("data_scope 推广", "知识库 / 会话 / 用量按部门可见", "待决定 TD-003"),
        ("配额告警推钉钉", "超阈自动推送，不靠人盯", "已排期 TD-024"),
        ("useResource 统一", "列表页统一 stale / 序号 / 重试", "已排期 TD-059"),
        ("写操作真机验证", "接第一个写工具时必须重验", "已排期 TD-021"),
        ("多副本 / 异地备份", "≥10 人日常使用才做", "触发式 TD-011"),
    ]
    bw4 = 380
    for i, (t, s, tag) in enumerate(plan):
        row, col = divmod(i, 4)
        box(60 + col * (bw4 + 16), 862 + row * 116, bw4, 66, t, s, "future", True, tag)

    # 连线
    for i in range(5):
        cx = 56 + i * (bw + gap) + bw / 2
        arrow(cx, 150, cx, 236)
    arrow(630, 286, 630, 364)
    for i in range(5):
        cx = 56 + i * (bw + gap) + bw / 2
        arrow(cx, 426, cx, 502)
    arrow(630, 644, 630, 706)
    arrow(200, 564, 1276, 123)
    arrow(476, 642, 1276, 193)
    arrow(630, 794, 630, 828, "#fbbf24", True, "arrowf")

    # 图例（在所有区域之外）
    ly = 1176
    P.append(f'<line x1="60" y1="{ly - 16}" x2="{W - 60}" y2="{ly - 16}" stroke="#1e293b" stroke-width="1"/>')
    x = 60
    for color, label, dash in [
        ("#34d399", "已上线", False),
        ("#fbbf24", "规划中（虚线）", True),
        ("#94a3b8", "外部系统", False),
        ("#fb7185", "安全 / 治理", False),
        ("#a78bfa", "数据", False),
    ]:
        dash_attr = ' stroke-dasharray="6,4"' if dash else ""
        P.append(
            f'<rect x="{x}" y="{ly}" width="16" height="10" rx="2" fill="rgba(15,23,42,0.9)" '
            f'stroke="{color}" stroke-width="1.2"{dash_attr}/>'
        )
        P.append(
            f'<text x="{x + 24}" y="{ly + 9}" fill="#94a3b8" font-size="9" '
            f'font-family="JetBrains Mono, monospace">{label}</text>'
        )
        x += 150
    P.append(
        f'<text x="{W - 60}" y="{ly + 9}" text-anchor="end" fill="#475569" font-size="8" '
        f'font-family="JetBrains Mono, monospace">{VERSION} · 坐标由脚本计算 · 数据来自代码与 TECH-DEBT</text>'
    )
    P.append("</svg>")
    return "\n".join(P)


def build_html(svg: str) -> str:
    return f'''<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>企业 AI 平台 · 架构蓝图 {VERSION}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<style>
  :root {{ --bg:#020617; --line:#1e293b; --fg:#e2e8f0; --muted:#94a3b8; --green:#34d399; --amber:#fbbf24; --rose:#fb7185; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--fg); font-family:"JetBrains Mono",ui-monospace,monospace; padding:26px 22px 36px; }}
  .wrap {{ max-width:1720px; margin:0 auto; }}
  header {{ display:flex; align-items:center; gap:12px; }}
  .dot {{ width:9px; height:9px; border-radius:50%; background:var(--green); animation:pulse 2.4s infinite; }}
  @keyframes pulse {{ 0%{{box-shadow:0 0 0 0 rgba(52,211,153,.5)}} 70%{{box-shadow:0 0 0 10px rgba(52,211,153,0)}} 100%{{box-shadow:0 0 0 0 rgba(52,211,153,0)}} }}
  h1 {{ font-size:17px; font-weight:600; margin:0; }}
  .sub {{ color:var(--muted); font-size:11px; margin:6px 0 16px 21px; }}
  .card-svg {{ border:1px solid var(--line); border-radius:12px; overflow:hidden; }}
  .grid3 {{ display:grid; grid-template-columns:repeat(3,1fr); gap:14px; margin-top:18px; }}
  .card {{ border:1px solid var(--line); border-radius:10px; padding:14px 16px; background:rgba(15,23,42,.55); }}
  .card h3 {{ margin:0 0 8px; font-size:12px; font-weight:600; display:flex; align-items:center; gap:8px; }}
  .cd {{ width:7px; height:7px; border-radius:50%; }}
  .c1 {{ background:var(--green); }} .c2 {{ background:var(--amber); }} .c3 {{ background:var(--rose); }}
  ul {{ margin:0; padding-left:14px; }} li {{ font-size:10.5px; line-height:1.9; color:var(--muted); }}
  li b {{ color:var(--fg); font-weight:500; }}
  footer {{ color:#475569; font-size:9.5px; margin-top:16px; display:flex; justify-content:space-between; }}
</style></head>
<body><div class="wrap">
  <header><span class="dot"></span><h1>企业 AI 平台 · 架构蓝图</h1></header>
  <p class="sub">模型 · 知识 · 工具 · 智能体统一治理　｜　实线=已上线，虚线=规划中　｜　对齐 docs/TECH-DEBT.md</p>
  <div class="card-svg">{svg}</div>

  <div class="grid3">
    <div class="card">
      <h3><span class="cd c1"></span>现状（已上线）</h3>
      <ul>
        <li>6 服务 + Dify（11 容器）· 117 端点 · 37 张表</li>
        <li>四层链路 · 成本按当时单价结算 · 审计双写</li>
        <li>审批闭环：申请 → 审批 → 用户级授权 → 到期失效</li>
        <li>写操作审批：绑入参指纹、一次性消费</li>
        <li>366 测试 · ruff clean · 技术债 40 条有校验</li>
      </ul>
    </div>
    <div class="card">
      <h3><span class="cd c2"></span>规划（已排期 / 待决定）</h3>
      <ul>
        <li><b>apps 维度</b>：没有它，说不出"谁在用、用多少"</li>
        <li><b>/v1/catalog</b>：能力目录 + 契约版本，别人才敢接</li>
        <li><b>反馈闭环 ⑥</b>：证据链最后一段，也是优化依据</li>
        <li><b>data_scope 推广</b>：目前只有审批列表真的生效</li>
        <li><b>配额告警推钉钉</b> · useResource 统一 · 写操作真机</li>
      </ul>
    </div>
    <div class="card">
      <h3><span class="cd c3"></span>边界与取舍（避免误读）</h3>
      <ul>
        <li><b>单库多服务</b>：边界靠约定，不靠数据库隔离</li>
        <li><b>读时聚合</b>：不建 trace 表，事实表不加级联外键</li>
        <li><b>不叫中台</b>：复用未被验证，门槛见 TD-071~073</li>
        <li><b>不做</b>：微服务拆分 / 多副本 / 异地（触发式）</li>
        <li><b>网关只判定不写业务</b>：写审批是例外，已记账</li>
      </ul>
    </div>
  </div>

  <footer><span>企业 AI 平台 · 架构蓝图</span><span>{VERSION} · 2026-10-31 · 坐标由脚本计算，非手绘示意</span></footer>
</div></body></html>
'''


def self_check() -> list[str]:
    """几何自检：方框不重叠、不越界。比肉眼/OCR 可靠。"""
    problems: list[str] = []
    for i, (t1, x1, y1, w1, h1) in enumerate(BOXES):
        if x1 < 0 or y1 < 0 or x1 + w1 > W or y1 + h1 > H:
            problems.append(f"越界：{t1} ({x1},{y1},{w1},{h1})")
        for t2, x2, y2, w2, h2 in BOXES[i + 1 :]:
            if x1 < x2 + w2 and x2 < x1 + w1 and y1 < y2 + h2 and y2 < y1 + h1:
                problems.append(f"重叠：{t1} ↔ {t2}")
    return problems


def main() -> int:
    svg = build_svg()
    problems = self_check()
    if problems:
        for msg in problems:
            print("布局问题:", msg)
        return 1
    print(f"布局自检通过：{len(BOXES)} 个方框，无重叠、无越界")
    OUT.write_text(build_html(svg), encoding="utf-8")
    print(f"已生成 {OUT}（{OUT.stat().st_size} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
