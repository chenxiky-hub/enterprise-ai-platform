#!/usr/bin/env python
"""探测 embedding 端点是否可用（配好厂商后先跑这个，别等入库时才发现）。

为什么单独做一个探测：
  向量检索是"配了才生效"的功能，失败的典型表现是静默降级——
  用户以为在语义检索，其实只有全文检索。这个脚本把"到底有没有生效"变成一句话。

用法：
    python scripts/check_embedding.py
    python scripts/check_embedding.py --text "退货时限是7日" --model embedding-3
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


async def main() -> int:
    ap = argparse.ArgumentParser(description="探测 embedding 端点")
    ap.add_argument("--text", default="退货时限是 7 日")
    ap.add_argument("--model", default="", help="覆盖配置里的模型名")
    a = ap.parse_args()

    from eap.db import build_engine, build_sessionmaker
    from eap.kb.embedding import resolve_provider
    from eap.settings import get_settings

    settings = get_settings()
    cfg = settings.embedding
    print(
        f"配置：enabled={cfg.enabled} model={cfg.model or a.model} "
        f"vendor={cfg.vendor_id} base={cfg.base_url}"
    )

    if not cfg.enabled:
        print("\n结论：向量检索未启用（知识库仍可正常使用，走 MySQL 全文检索）")
        print("启用方法：在 .env 里配 EAP_EMBEDDING__ENABLED=true，并给 base_url+model+api_key 或 vendor_id")
        return 0

    if a.model:
        cfg.model = a.model

    engine = build_engine(settings)
    sm = build_sessionmaker(engine)
    try:
        async with sm() as session:
            provider = await resolve_provider(session, settings)
            if provider is None:
                print("\n结论：配置不完整，解析不到可用端点（会静默降级为全文检索）")
                return 1
            print(f"解析到端点：{provider.base_url} · {provider.model}")
            vectors = await provider.embed([a.text])
    finally:
        await engine.dispose()

    dim = len(vectors[0]) if vectors else 0
    print("\n[OK] embedding 调用成功")
    print(f"     维度 {dim} · 前 3 维 {[round(x, 3) for x in vectors[0][:3]]}")
    print(f"     建议：EAP_EMBEDDING__DIM={dim}")
    print("\n下一步：对已有知识库跑一次「重建切片」，让旧文档补上向量")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
