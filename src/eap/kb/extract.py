"""文档解析：PDF / Word → 纯文本。

为什么放在这里而不是接口层：
  解析失败的原因（加密 PDF、扫描件没有文字层、docx 里有大量表格）需要
  和入库逻辑一起被记录（status=failed + error），否则用户只会看到"上传失败"。

依赖是可选导入：
  pymupdf / python-docx 没装时，只有这两种格式不可用，粘贴文本照常能用——
  不能因为一个可选格式让整个知识库起不来。
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

log = logging.getLogger(__name__)

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".log"}


class ExtractError(Exception):
    """解析失败（带人话原因，直接能显示给用户）。"""


def extract(filename: str, data: bytes) -> tuple[str, str]:
    """返回 (纯文本, 提示信息)。提示信息用于告诉用户"表格可能丢失"这类情况。"""
    suffix = Path(filename).suffix.lower()
    if suffix in TEXT_EXT:
        return _decode(data), ""

    if suffix == ".pdf":
        return _pdf(data)

    if suffix in {".docx", ".doc"}:
        if suffix == ".doc":
            raise ExtractError("不支持旧版 .doc，请另存为 .docx 后再上传")
        return _docx(data)

    raise ExtractError(f"不支持的格式：{suffix or '(无扩展名)'}（支持 pdf/docx/txt/md/csv）")


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _pdf(data: bytes) -> tuple[str, str]:
    try:
        import pymupdf  # 新版包名；老版本是 fitz
    except ImportError:  # pragma: no cover
        try:
            import fitz as pymupdf  # type: ignore[no-redef]
        except ImportError as exc:  # pragma: no cover
            raise ExtractError("服务器未安装 PDF 解析库（pymupdf）") from exc

    try:
        doc = pymupdf.open(stream=io.BytesIO(data), filetype="pdf")
    except Exception as exc:
        raise ExtractError(f"PDF 打不开（可能已加密或损坏）：{type(exc).__name__}") from exc

    pages: list[str] = []
    empty = 0
    for page in doc:
        text = page.get_text("text") or ""
        if not text.strip():
            empty += 1
        pages.append(text)
    total = len(pages)
    doc.close()

    body = "\n\n".join(p.strip() for p in pages if p.strip())
    if not body.strip():
        raise ExtractError("PDF 里没有可提取的文字（扫描件需要先 OCR）")

    note = ""
    if empty:
        note = f"共 {total} 页，其中 {empty} 页没有文字层（可能是图片页，未 OCR）"
    return body, note


def _docx(data: bytes) -> tuple[str, str]:
    try:
        import docx
    except ImportError as exc:  # pragma: no cover
        raise ExtractError("服务器未安装 Word 解析库（python-docx）") from exc

    try:
        d = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ExtractError(f"Word 打不开（可能已损坏）：{type(exc).__name__}") from exc

    parts: list[str] = []
    for para in d.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower()
        if style.startswith("heading"):
            # 把 Word 的标题样式还原成 Markdown 标题，切片才能按小节分节
            level = "".join(ch for ch in style if ch.isdigit()) or "1"
            parts.append("#" * min(6, int(level)) + " " + text)
        else:
            parts.append(text)

    table_rows = 0
    for table in d.tables:
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
                table_rows += 1

    body = "\n\n".join(parts)
    if not body.strip():
        raise ExtractError("Word 文档里没有可提取的文字")
    note = f"含 {table_rows} 行表格（按行转成文本，复杂合并单元格可能有偏差）" if table_rows else ""
    return body, note
