"""批量截图：为仓库文档生成功能截图（支持脱敏）。

为什么用"外壳页 + iframe + 点页签"这种方式：
    应用是单页应用，页签状态在内存里，没有 URL 路由；
    直接用 Edge headless 打开根路径只能拿到默认页。
    所以每张图一个外壳页：注入登录态 → 点目标页签 → 等渲染 →（可选）脱敏 → 整页截图。

用法：
    python scripts/shoot_features.py                    # 原始版 → docs/screenshots/
    python scripts/shoot_features.py --mask             # 脱敏版 → docs/screenshots-masked/
    python scripts/shoot_features.py --only chat,flows   # 只重截部分
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "web" / "dist"
OUT_RAW = ROOT / "docs" / "screenshots"
OUT_MASKED = ROOT / "docs" / "screenshots-masked"
BASE = "http://127.0.0.1:9000"

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# 每张图：文件名、页签文字、图注、等待毫秒、可选额外点击
SHOTS: list[dict] = [
    {"file": "00-watermark.png", "tab": "对话", "caption": "全系统水印：晨溪科技 · 登录名", "wait": 3200},
    {"file": "01-chat.png", "tab": "对话", "caption": "对话：工具调用 + 链路 ID + 回答", "wait": 3500},
    {"file": "02-knowledge.png", "tab": "知识库", "caption": "知识库：分库配置 / 检索 / 质量面板", "wait": 3000},
    {"file": "03-agents.png", "tab": "Agent", "caption": "Agent 定义：角色、工具白名单、发布版本", "wait": 3000},
    {"file": "04-flows-canvas.png", "tab": "编排", "caption": "编排画布：拖拽节点 / 类型配置 / 运行追踪", "wait": 4000},
    {
        "file": "04b-flows-node-config.png",
        "tab": "编排",
        "caption": "节点配置：按类型出表单 + 上次运行 + 试运行",
        "wait": 4200,
        "extra": 'const ns=[...d.querySelectorAll(".react-flow__node")]; if(ns[5]) ns[5].click();',
    },
    {"file": "05-traces.png", "tab": "链路", "caption": "链路：模型与工具时间线 + 输入输出", "wait": 3500},
    {"file": "06-usage.png", "tab": "用量", "caption": "用量与成本：按应用/部门分摊", "wait": 3000},
    {"file": "07-approvals.png", "tab": "审批", "caption": "审批中心：四类申请与留痕", "wait": 3000},
    {"file": "08-apps.png", "tab": "应用", "caption": "应用维度：Key 绑定应用 + 配额", "wait": 3000},
    {"file": "09-mcp.png", "tab": "MCP", "caption": "MCP 网关：上游注册与工具清单", "wait": 3000},
    {"file": "10-system.png", "tab": "系统", "caption": "系统：运行状态与技术债台账", "wait": 3000},
]

# 脱敏规则：只打掉"能定位到具体人 / 单 / 钱"的标识，保留数量、状态、结论等业务口径
MASK_RULES = [
    ["PO\\d{6,}", "PO******"],
    ["SUP-\\d+", "SUP-******"],
    ["\\bG\\d{3,6}\\b", "G****"],
    ["\\bu_[0-9a-f]{6,}", "u_********"],
    ["\\bkb_[0-9a-f]{6,}", "kb_********"],
    ["\\bfr_[0-9a-f]{6,}", "fr_********"],
    ["\\bs_[0-9a-f]{10,}", "s_********"],
    ["SO\\d{6,}", "SO******"],
    ["[\\u4e00-\\u9fa5]{2,12}(?:股份有限公司|有限责任公司|有限公司|集团|机械厂|制造厂)", "某供应商"],
    ["1[3-9]\\d{9}", "1**********"],
    ["[\\w.+-]+@[\\w-]+\\.[\\w.]+", "user@example.com"],
    ["¥\\s?[\\d,]+\\.\\d{2}", "¥***"],
    ["\\b\\d{12,}\\b", "************"],
]

HARNESS = """<!doctype html><meta charset="utf-8">
<style>html,body{{margin:0;height:100%;overflow:hidden}}
iframe{{position:fixed;inset:0;width:100%;height:100%;border:0}}</style>
<iframe id="f" src="/"></iframe>
<script>
sessionStorage.setItem("eap.token", {token});
const wait=(ms)=>new Promise(r=>setTimeout(r,ms));
const RULES = {rules};
const MASK = () => {{
  const d = document.getElementById("f").contentDocument;
  if (!d || !d.body) return;
  const walk = (node) => {{
    for (const c of Array.from(node.childNodes)) {{
      if (c.nodeType === 3) {{
        let t = c.nodeValue; const before = t;
        for (const r of RULES) t = t.replace(new RegExp(r[0], "g"), r[1]);
        if (t !== before) c.nodeValue = t;
      }} else if (c.nodeType === 1 && !/^(SCRIPT|STYLE|INPUT|TEXTAREA|OPTION)$/.test(c.tagName)) {{
        walk(c);
      }}
    }}
  }};
  walk(d.body);
  // 水印是背景 SVG，文字节点里没有：脱敏版直接换一张"演示账号"的水印
  const wm = d.querySelector("[data-eap-watermark]");
  if (wm) {{
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="150">'
      + '<text x="20" y="90" fill="rgba(120,120,130,0.16)" font-size="13" '
      + 'font-family="-apple-system, Segoe UI, Microsoft YaHei, sans-serif" '
      + 'transform="rotate(-22 20 90)">晨溪科技 · 演示账号</text></svg>';
    wm.style.backgroundImage = "url('data:image/svg+xml;utf8," + encodeURIComponent(svg) + "')";
  }}
}};
document.getElementById("f").onload = async () => {{
  const f = document.getElementById("f"), d = f.contentDocument;
  await wait(2200);
  const label = {tab};
  const btn = [...d.querySelectorAll("button,a")].find((x) => (x.textContent || "").trim() === label);
  if (btn) btn.click();
  {extra}
  await wait({wait});
  if ({mask}) {{ MASK(); await wait(350); MASK(); }}
}};
</script>"""


def get_token() -> str:
    import httpx

    user = os.environ.get("EAP_SHOT_USER", "admin")
    pwd = os.environ.get("EAP_SHOT_PASSWORD", "Admin@12345")
    resp = httpx.post(f"{BASE}/v1/auth/login", json={"username": user, "password": pwd}, timeout=30)
    resp.raise_for_status()
    return resp.json()["access_token"]


def find_edge() -> str:
    for c in EDGE_CANDIDATES:
        if Path(c).exists():
            return c
    raise SystemExit("未找到 Edge，可改 EDGE_CANDIDATES")


def shoot(spec: dict, tok: str, browser: str, profile: str, out_dir: Path, mask: bool) -> Path:
    html = HARNESS.format(
        token=json.dumps(tok),
        tab=json.dumps(spec["tab"]),
        rules=json.dumps(MASK_RULES),
        wait=spec.get("wait", 3000),
        extra=spec.get("extra", ""),
        mask="true" if mask else "false",
    )
    probe = DIST / "_shot.html"
    probe.write_text(html, encoding="utf-8")
    out = out_dir / spec["file"]
    subprocess.run(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-sandbox",
            f"--user-data-dir={profile}",
            "--window-size=1680,1050",
            f"--virtual-time-budget={spec.get('wait', 3000) + (2000 if mask else 0) + 6000}",
            f"--screenshot={out}",
            f"{BASE}/_shot.html",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    probe.unlink(missing_ok=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="只截这些（逗号分隔，匹配文件名关键字）")
    ap.add_argument("--mask", action="store_true", help="脱敏版：单号/供应商/金额/联系方式替换后截图")
    a = ap.parse_args()

    out_dir = OUT_MASKED if a.mask else OUT_RAW
    out_dir.mkdir(parents=True, exist_ok=True)
    tok = get_token()
    browser = find_edge()
    profile = str(Path(os.environ.get("LOCALAPPDATA", "C:/Temp")) / "Temp" / "eap-shot-profile")

    picks = SHOTS
    if a.only:
        keys = [k.strip() for k in a.only.split(",") if k.strip()]
        picks = [s for s in SHOTS if any(k in s["file"] for k in keys)]

    for spec in picks:
        path = shoot(spec, tok, browser, profile, out_dir, a.mask)
        size = path.stat().st_size if path.exists() else 0
        flag = "ok " if size > 20000 else "小 "
        print(f"{flag}{spec['file']:28} {size / 1024:6.1f} KB  {spec['caption']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
