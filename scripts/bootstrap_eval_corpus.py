"""把平台自身文档灌进知识库，作为检索评测的**真实语料**。

为什么需要这一步：
    A 路线（效果可证）的前提是"有语料可测"。库里原来只有 3 篇小文档、9 个切片，
    任何召回率都没有统计意义。用 docs/ 下真实文档建库，既得到可测语料，
    又让"员工问平台怎么用"这件事本身变成可用场景（自举）。

用法：
    python scripts/bootstrap_eval_corpus.py            # 建库 + 灌文档（幂等）
    python scripts/bootstrap_eval_corpus.py --dry-run   # 只看会灌哪些文件

设计取舍：
    * 只灌"面向使用者"的文档（配置/运维/审批/知识库/钉钉/MCP/证据链/总览）；
      架构评审、技术债、变更日志这类内部记录不进库——它们不是"问答料"。
    * 标题用文档 H1，没有 H1 就用文件名：评测用例按标题声明期望出处，
      比按 file 路径更稳定（重命名文件不影响用例）。
    * 走 HTTP 接口而不是直连 DB：这样脚本本身也是"业务系统接入"的一次真实演练。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

BASE_NAME = "平台使用手册"
# 私密库：专为"越权检索必须查不到"这类评测用例准备（只读用户不该看见它）
PRIVATE_NAME = "薪酬与期权（私密）"
PRIVATE_DOC = (
    "薪酬与期权细则",
    "本文仅供管理层查阅。期权授予分四年归属，每年 25%，离职未归属部分自动失效。\n"
    "年终奖按绩效系数发放，系数区间 0.8 至 1.5。此文档不对外提供。",
)
BASE_DESC = "平台自身的使用与配置文档，用于检索评测与员工自助问答"
BASE_MODE = "fulltext"  # 先零成本；hybrid 对照留到基线跑通之后

# 只灌面向使用者的文档（顺序即入库顺序）
TARGETS = [
    "OVERVIEW.md",
    "QUICKSTART.md",
    "CONFIGURATION.md",
    "OPS.md",
    "APPROVALS.md",
    "KNOWLEDGE-BASE.md",
    "MCP-ONBOARDING.md",
    "AGENT-VERSIONS.md",
    "EVIDENCE-CHAIN.md",
    "DINGTALK.md",
    "DIFY.md",
    "DEPLOY-DOCKER.md",
    "PRODUCT-FIT.md",
]


def doc_title(text: str, fallback: str) -> str:
    """取 markdown 第一个 H1 作为标题；没有就用文件名（去扩展名）。"""
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()[:120]
    return Path(fallback).stem


def load_docs() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for name in TARGETS:
        p = DOCS / name
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        # 去掉顶部的 HTML 注释块（生成脚本的说明），它不是正文
        text = re.sub(r"\A\s*<!--.*?-->\s*", "", text, flags=re.S)
        out.append((doc_title(text, name), text))
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--base-url", default=os.environ.get("EAP_BASE_URL", "http://127.0.0.1:9000"))
    ap.add_argument("--user", default=os.environ.get("EAP_EVAL_USER", "admin"))
    ap.add_argument("--password", default=os.environ.get("EAP_EVAL_PASSWORD", ""))
    args = ap.parse_args()

    docs = load_docs()
    total_chars = sum(len(t) for _, t in docs)
    print(f"待灌文档 {len(docs)} 篇 / {total_chars} 字")
    for title, text in docs:
        print(f"  · {title:32} {len(text):6} 字")
    if args.dry_run:
        return 0
    if not args.password:
        print("缺少口令：请传 --password 或设置 EAP_EVAL_PASSWORD", file=sys.stderr)
        return 2

    async with httpx.AsyncClient(base_url=args.base_url, timeout=60) as c:
        r = await c.post("/v1/auth/login", json={"username": args.user, "password": args.password})
        if r.status_code != 200:
            print(f"登录失败 {r.status_code}: {r.text[:200]}", file=sys.stderr)
            return 3
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        # 找同名库，没有就建（幂等）
        bases = (await c.get("/v1/admin/kb/bases", headers=h)).json().get("items", [])
        mine = next((b for b in bases if b.get("name") == BASE_NAME), None)
        if mine:
            base_id = mine["id"]
            print(f"复用已有知识库 {base_id}")
        else:
            r = await c.post(
                "/v1/admin/kb/bases",
                headers=h,
                json={"name": BASE_NAME, "description": BASE_DESC, "retrieval_mode": BASE_MODE, "visibility": "org"},
            )
            if r.status_code >= 400:
                print(f"建库失败 {r.status_code}: {r.text[:300]}", file=sys.stderr)
                return 4
            base_id = r.json()["id"]
            print(f"新建知识库 {base_id}")

        created = dup = chunks = 0
        for title, text in docs:
            r = await c.post(
                f"/v1/admin/kb/bases/{base_id}/docs",
                headers=h,
                json={"title": title, "content": text, "source": "paste"},
            )
            if r.status_code >= 400:
                print(f"  ! {title} 入库失败 {r.status_code}: {r.text[:160]}")
                continue
            body = r.json()
            if body.get("duplicated"):
                dup += 1
                print(f"  = {title:32} 已存在（{body['chunks']} 片）")
            else:
                created += 1
                chunks += int(body.get("chunks") or 0)
                print(f"  + {title:32} {body['chunks']} 片 / {body['chars']} 字")

        # 私密库（越权用例的靶子）：owner=admin，visibility=private
        bases = (await c.get("/v1/admin/kb/bases", headers=h)).json().get("items", [])
        priv = next((b for b in bases if b.get("name") == PRIVATE_NAME), None)
        if priv:
            print(f"复用私密库 {priv['id']}")
        else:
            r = await c.post(
                "/v1/admin/kb/bases",
                headers=h,
                json={
                    "name": PRIVATE_NAME,
                    "description": "越权检索评测用靶子",
                    "retrieval_mode": "fulltext",
                    "visibility": "private",
                },
            )
            priv_id = r.json()["id"]
            await c.post(
                f"/v1/admin/kb/bases/{priv_id}/docs",
                headers=h,
                json={"title": PRIVATE_DOC[0], "content": PRIVATE_DOC[1], "source": "paste"},
            )
            print(f"新建私密库 {priv_id}（1 篇）")

        print(f"\n完成：新建 {created} 篇（{chunks} 片）· 已存在 {dup} 篇 · 库 {base_id}")
        stats = (await c.get(f"/v1/admin/kb/bases?base_id={base_id}", headers=h)).json()
        print(f"库内合计：{stats if isinstance(stats, dict) else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
