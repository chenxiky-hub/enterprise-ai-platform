"""从 slides-*.html 生成打印版 handout，并导出 PDF。

为什么要这一步：
    slides-*.html 是给屏幕用的（一屏一页，`.slide{display:none}` 靠 JS 切换）；
    直接打印时，靠 `@media print` 覆盖出来的分页在 Edge 里会丢页
    （实测 14 页只出 11 页内容 + 3 页空白）。

做法：不去改原 CSS（字符串替换太脆弱——v2 只是换行不同就整体失效、PDF 只出 1 页），
      而是往 </head> 前注入一段"覆盖样式"（带 !important），把屏幕态改成纸质流。

用法：
    python scripts/gen_slides_handout.py                       # slides.html
    python scripts/gen_slides_handout.py slides-v2.html 企业级AI平台-顶层设计.pdf
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARE = ROOT / "docs" / "sharing"

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

OVERRIDE = """<style id="handout-mode">
  /* 纸质流：所有页展开、逐页分页、去掉屏幕导航 */
  @page{size:A4 landscape;margin:6mm}
  html,body{height:auto !important;overflow:visible !important}
  body::before{display:none !important}
  .deck{display:block !important;height:auto !important}
  .stage{display:block !important;padding:10mm 12mm !important;max-width:none !important}
  .slide,.slide.active{
    display:flex !important;flex-direction:column !important;
    max-width:none !important;max-height:none !important;
    page-break-after:always;break-after:page;padding-bottom:8mm;
  }
  .slide:last-of-type{page-break-after:auto !important;break-after:auto !important}
  /* 打印时必须关掉入场动画：动画期间 Edge 会只输出一页（实测 21 页变 1 页） */
  .slide,.slide.active{animation:none !important}
  .bar{display:none !important}
</style>"""


def build_handout(src: Path, out_html: Path) -> str:
    s = src.read_text(encoding="utf-8")
    assert "</head>" in s, f"{src} 缺少 </head>"
    s = s.replace("</head>", OVERRIDE + "\n</head>", 1)
    out_html.write_text(s, encoding="utf-8")
    return s


def export_pdf(html: Path, pdf: Path) -> str:
    edge = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), None)
    if not edge:
        return "未找到 Edge，跳过 PDF"
    started = time.time()
    # 统一用正斜杠路径：带中文的 Windows 反斜杠路径在 Edge 命令行里可能写不出去
    # 必须显式给 user-data-dir：否则 Edge 报 "Missing headless user data directory" 直接退出
    profile = Path(os.environ.get("TEMP", ".")) / "eap-edge-print"
    profile.mkdir(parents=True, exist_ok=True)
    cmd = [
        edge,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        f"--user-data-dir={profile.as_posix()}",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf.as_posix()}",
        f"file:///{html.as_posix()}?cb={int(started * 1000)}",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    if not pdf.exists() or pdf.stat().st_mtime < started - 1:
        return f"PDF 生成失败（exit={r.returncode}）{(r.stdout or r.stderr or '')[-200:]}"
    return f"PDF {round(pdf.stat().st_size / 1024)} KB"


def verify_pdf(pdf: Path, expect: int) -> str:
    """校验页数与空白页——防止"看起来生成了、其实只有封面"。"""
    if not pdf.exists():
        return "PDF 不存在，跳过校验"
    try:
        import pymupdf  # type: ignore
    except ImportError:
        return "（未安装 pymupdf，跳过校验）"
    d = pymupdf.open(str(pdf))
    blank = [i + 1 for i in range(d.page_count) if not d[i].get_text().strip()]
    ok = d.page_count == expect and not blank
    return f"{'✓' if ok else '✗'} {d.page_count} 页（期望 {expect}），空白页 {blank or '无'}"


def count_slides(html: Path) -> int:
    return html.read_text(encoding="utf-8").count('<section class="slide')


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "slides.html"
    pdf_name = sys.argv[2] if len(sys.argv) > 2 else "企业级AI平台搭建-分享.pdf"
    src = SHARE / name
    out_html = SHARE / (name.replace(".html", "-handout.html") if name != "slides.html" else "handout.html")
    out_pdf = SHARE / pdf_name

    s = build_handout(src, out_html)
    print(f"{out_html.name} 已生成（{len(s)} 字节）")
    result = export_pdf(out_html, out_pdf)
    print(result)
    # 只有真的写成功了才校验；否则会拿上一次的旧 PDF 报"通过"，等于骗自己
    if result.startswith("PDF "):
        print("校验：", verify_pdf(out_pdf, count_slides(src)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
