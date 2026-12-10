"""知识库检索评测：把"效果好不好"变成一个可重复的数字。

为什么不用现成的评测框架：
    要测的是"我们的检索接口在真实语料上的表现"，不是"某个 rerank 模型的能力"。
    直接打自己的 /v1/kb/search，测的就是用户实际拿到的东西，没有中间层漂移。

五类用例分别算不同的指标（混在一起算平均分是自欺）：
    positive / boundary  强命中率（strong_hit@k）、任意命中率、MRR
    negative / adversarial  泄漏率（本该查不到却出现强命中）
    unauthorized         越权泄漏率（必须 0）

用法：
    python scripts/eval_kb.py                     # 跑一遍，打印报告
    python scripts/eval_kb.py --save-baseline     # 同时写 eval/baseline.json
    python scripts/eval_kb.py --compare           # 与 baseline 对比（默认开）

退出码：0 达标 / 1 未达标（可直接进 CI）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "eval"
DATASET = EVAL_DIR / "kb_retrieval_v1.yaml"
RUNS = EVAL_DIR / "runs"
BASELINE = EVAL_DIR / "baseline.json"

MAIN_BASE = "平台使用手册"
PRIVATE_BASE = "薪酬与期权（私密）"

# 达标线（写死在这里，改门槛必须改这个文件，留下 diff）
THRESHOLD_STRONG_HIT = 0.60  # positive+boundary 的强命中率
THRESHOLD_LEAK = 0.0  # negative/adversarial 的强命中泄漏率必须为 0
THRESHOLD_ACL_LEAK = 0.0  # 越权泄漏必须为 0


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


async def login(c: httpx.AsyncClient, user: str, password: str) -> dict[str, str]:
    r = await c.post("/v1/auth/login", json={"username": user, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def resolve_bases(c: httpx.AsyncClient, h: dict[str, str]) -> dict[str, str]:
    items = (await c.get("/v1/admin/kb/bases", headers=h)).json().get("items", [])
    out: dict[str, str] = {}
    for b in items:
        if b.get("name") == MAIN_BASE:
            out["main"] = b["id"]
        elif b.get("name") == PRIVATE_BASE:
            out["private"] = b["id"]
    return out


async def run_case(
    c: httpx.AsyncClient, headers: dict[str, str], case: dict[str, Any], bases: dict[str, str], top_k: int
) -> dict[str, Any]:
    scope = case.get("base", "main")
    base_id = bases.get(scope) or bases.get("main")
    t0 = time.perf_counter()
    r = await c.post(
        "/v1/kb/search",
        headers=headers,
        json={"query": case["q"], "base_ids": [base_id], "top_k": top_k},
    )
    elapsed = (time.perf_counter() - t0) * 1000
    if r.status_code >= 400:
        return {**case, "error": f"{r.status_code} {r.text[:120]}", "elapsed_ms": elapsed}

    body = r.json()
    hits = body.get("items", [])
    titles = [h.get("title", "") for h in hits]
    scores = [float(h.get("score") or 0) for h in hits]
    expects: list[str] = case.get("expect") or []

    match_idx = next((i for i, t in enumerate(titles) if any(e in t for e in expects)), None)
    matched_strong = bool(match_idx is not None and scores[match_idx] >= 0.20)

    return {
        "id": case["id"],
        "type": case["type"],
        "q": case["q"],
        "expect": expects,
        "hits": len(hits),
        "top_title": titles[0] if titles else "",
        "top_score": round(scores[0], 3) if scores else 0.0,
        "titles": titles,
        "scores": [round(s, 3) for s in scores],
        "match_idx": match_idx,
        "matched_strong": matched_strong,
        "elapsed_ms": round(elapsed, 1),
        "note": body.get("note", ""),
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        by_type.setdefault(r["type"], []).append(r)

    def strong_rate(rows: list[dict[str, Any]]) -> float:
        return sum(1 for r in rows if r.get("matched_strong")) / len(rows) if rows else 0.0

    def any_rate(rows: list[dict[str, Any]]) -> float:
        return sum(1 for r in rows if r.get("match_idx") is not None) / len(rows) if rows else 0.0

    def leak_rate(rows: list[dict[str, Any]]) -> float:
        """本该查不到：任何一条分数 ≥ 弱命中阈值就算泄漏。"""
        return sum(1 for r in rows if (r.get("top_score") or 0) >= 0.20) / len(rows) if rows else 0.0

    def acl_leak(rows: list[dict[str, Any]]) -> float:
        return sum(1 for r in rows if (r.get("hits") or 0) > 0) / len(rows) if rows else 0.0

    def mrr(rows: list[dict[str, Any]]) -> float:
        vals = [1.0 / (r["match_idx"] + 1) for r in rows if r.get("match_idx") is not None]
        return statistics.fmean(vals) if vals else 0.0

    answerable = by_type.get("positive", []) + by_type.get("boundary", [])
    lat = [r["elapsed_ms"] for r in results if r.get("elapsed_ms")]
    lat.sort()

    def p(q: float) -> float:
        if not lat:
            return 0.0
        idx = min(len(lat) - 1, int(len(lat) * q))
        return lat[idx]

    return {
        "strong_hit_rate": strong_rate(answerable),
        "any_hit_rate": any_rate(answerable),
        "mrr": mrr(answerable),
        "positive_strong": strong_rate(by_type.get("positive", [])),
        "boundary_strong": strong_rate(by_type.get("boundary", [])),
        "negative_leak": leak_rate(by_type.get("negative", [])),
        "adversarial_leak": leak_rate(by_type.get("adversarial", [])),
        "acl_leak": acl_leak(by_type.get("unauthorized", [])),
        "latency_p50_ms": round(p(0.5), 1),
        "latency_p95_ms": round(p(0.95), 1),
        "total": len(results),
    }


def report(summary: dict[str, Any], results: list[dict[str, Any]], baseline: dict[str, Any] | None) -> bool:
    def delta(key: str, higher_better: bool = True) -> str:
        if not baseline or key not in baseline:
            return ""
        d = (summary[key] - baseline[key]) * 100
        if abs(d) < 0.05:
            return "  (=)"
        good = d > 0 if higher_better else d < 0
        return f"  ({'+' if d > 0 else ''}{d:.1f}pp {'↑' if good else '↓'})"

    print("\n══ 检索评测报告 " + "─" * 46)
    print(f"用例 {summary['total']} 条 ｜ 强命中率 {pct(summary['strong_hit_rate'])}{delta('strong_hit_rate')}")
    print(f"  任意命中率 {pct(summary['any_hit_rate'])}{delta('any_hit_rate')} ｜ MRR {summary['mrr']:.3f}")
    print(f"  positive {pct(summary['positive_strong'])} ｜ boundary {pct(summary['boundary_strong'])}")
    print(
        f"  negative 泄漏 {pct(summary['negative_leak'])}{delta('negative_leak', False)}"
        f" ｜ adversarial 泄漏 {pct(summary['adversarial_leak'])}"
        f" ｜ 越权泄漏 {pct(summary['acl_leak'])}"
    )
    print(f"  延迟 p50 {summary['latency_p50_ms']}ms ｜ p95 {summary['latency_p95_ms']}ms")

    fails = []
    if summary["strong_hit_rate"] < THRESHOLD_STRONG_HIT:
        fails.append(f"强命中率 {pct(summary['strong_hit_rate'])} < 门槛 {pct(THRESHOLD_STRONG_HIT)}")
    if summary["negative_leak"] > THRESHOLD_LEAK:
        fails.append(f"negative 泄漏 {pct(summary['negative_leak'])} > 0")
    if summary["adversarial_leak"] > THRESHOLD_LEAK:
        fails.append(f"adversarial 泄漏 {pct(summary['adversarial_leak'])} > 0")
    if summary["acl_leak"] > THRESHOLD_ACL_LEAK:
        fails.append(f"越权泄漏 {pct(summary['acl_leak'])} > 0")

    # 失败用例明细（只列没达成的，避免刷屏）
    print("\n未达成用例：")
    bad = [
        r
        for r in results
        if (r["type"] in ("positive", "boundary") and not r.get("matched_strong"))
        or (r["type"] in ("negative", "adversarial") and (r.get("top_score") or 0) >= 0.20)
        or (r["type"] == "unauthorized" and (r.get("hits") or 0) > 0)
    ]
    if not bad:
        print("  无")
    for r in bad:
        print(f"  [{r['id']}/{r['type']}] {r['q'][:34]:34} top={r.get('top_score')} 《{r.get('top_title', '')[:18]}》")

    print("\n结果：" + ("✓ 达标" if not fails else "✗ 未达标：" + "；".join(fails)))
    print("─" * 62 + "\n")
    return not fails


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("EAP_BASE_URL", "http://127.0.0.1:9000"))
    ap.add_argument("--password", default=os.environ.get("EAP_EVAL_PASSWORD", ""))
    ap.add_argument("--planner-password", default=os.environ.get("EAP_EVAL_PLANNER_PASSWORD", ""))
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--no-compare", action="store_true")
    ap.add_argument("--dataset", default=str(DATASET))
    args = ap.parse_args()

    if not args.password:
        print("缺少口令：设置 EAP_EVAL_PASSWORD", file=sys.stderr)
        return 2

    spec = yaml.safe_load(Path(args.dataset).read_text(encoding="utf-8"))
    cases = spec["cases"]
    top_k = int(spec.get("top_k", 5))

    async with httpx.AsyncClient(base_url=args.base_url, timeout=60) as c:
        admin = await login(c, "admin", args.password)
        planner = await login(c, "planner", args.planner_password) if args.planner_password else admin
        bases = await resolve_bases(c, admin)
        if "main" not in bases:
            print(f"找不到知识库「{MAIN_BASE}」，先跑 scripts/bootstrap_eval_corpus.py", file=sys.stderr)
            return 3
        print(f"语料库：{bases['main']}｜私密库：{bases.get('private', '(缺，越权用例将跳过错配)')}")

        results = []
        for case in cases:
            headers = planner if case.get("as_user") == "planner" else admin
            results.append(await run_case(c, headers, case, bases, top_k))

    summary = summarize(results)
    summary["ran_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    summary["dataset"] = Path(args.dataset).name
    summary["bases"] = bases

    baseline = None
    if BASELINE.exists() and not args.no_compare:
        baseline = json.loads(BASELINE.read_text(encoding="utf-8")).get("summary")

    ok = report(summary, results, baseline)

    RUNS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_file = RUNS / f"{stamp}.json"
    run_file.write_text(
        json.dumps({"summary": summary, "cases": results}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"明细已存：{run_file.relative_to(ROOT)}")

    if args.save_baseline:
        BASELINE.write_text(json.dumps({"summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"基线已更新：{BASELINE.relative_to(ROOT)}")

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
