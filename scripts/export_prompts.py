"""导出全部提示词与工具描述：docs/PROMPTS.md + docs/prompts.json。

为什么需要这个脚本：
    提示词散在三处 —— 代码常量（planner/reviewer/synth）、数据库（Agent 定义与发布快照）、
    编排图 spec（agent 节点的 prompt）。换机器或换人接手时，
    只备份代码会丢掉数据库里的提示词，只备份库会丢掉代码里的常量。

用法：
    python scripts/export_prompts.py            # 写到 docs/
    python scripts/export_prompts.py --check    # 只报告与上次导出是否一致（CI 可用）
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

DOCS = ROOT / "docs"


async def collect() -> dict:
    from sqlalchemy import select

    from eap.db.base import build_engine, build_sessionmaker
    from eap.db.models import AgentDef, AgentVersion, Flow
    from eap.orchestrator.service import PLANNER_PROMPT, REVIEWER_PROMPT, SYNTH_PROMPT
    from eap.settings import get_settings

    settings = get_settings()
    engine = build_engine(settings)
    sm = build_sessionmaker(engine)

    out: dict = {"code_prompts": {}, "agents": [], "flows": [], "tools": []}

    # ① 代码里的常量
    out["code_prompts"] = {
        "planner": PLANNER_PROMPT,
        "reviewer": REVIEWER_PROMPT,
        "synth": SYNTH_PROMPT,
    }

    async with sm() as session:
        # ② Agent 定义 + 已发布快照
        agents = (await session.execute(select(AgentDef).order_by(AgentDef.sort_order, AgentDef.name))).scalars().all()
        for a in agents:
            published = None
            if a.published_version:
                v = (
                    await session.execute(
                        select(AgentVersion).where(
                            AgentVersion.agent_name == a.name, AgentVersion.version == a.published_version
                        )
                    )
                ).scalar_one_or_none()
                if v is not None:
                    published = {"version": v.version, "snapshot": v.snapshot, "note": v.note}
            out["agents"].append(
                {
                    "name": a.name,
                    "display_name": a.display_name,
                    "role": a.role,
                    "description": a.description,
                    "system_prompt": a.system_prompt,
                    "allowed_tools": json.loads(a.allowed_tools or "[]"),
                    "max_rounds": a.max_rounds,
                    "enabled": a.enabled,
                    "published_version": a.published_version,
                    "published": published,
                }
            )

        # ③ 编排图：只取提示词与关键参数（画布坐标不进文档）
        flows = (await session.execute(select(Flow).order_by(Flow.name))).scalars().all()
        for f in flows:
            spec = f.published_spec or f.spec or {}
            nodes = []
            for n in spec.get("nodes", []):
                cfg = dict(n.get("config") or {})
                cfg.pop("ui", None)
                nodes.append({"id": n.get("id"), "type": n.get("type"), "config": cfg})
            out["flows"].append(
                {
                    "name": f.name,
                    "description": f.description,
                    "published_version": f.version,
                    "input_key": next((x["config"].get("key") for x in nodes if x["type"] == "input"), None),
                    "nodes": nodes,
                }
            )

    # ④ 工具描述（网关按权限过滤后的清单；用管理员身份取全量）
    try:
        import httpx

        base = f"http://127.0.0.1:{settings.platform_port if hasattr(settings, 'platform_port') else 9000}"
        tok = (
            await asyncio.to_thread(
                httpx.post,
                f"{base}/v1/auth/login",
                json={"username": "admin", "password": "Admin@12345"},
                timeout=20,
            )
        ).json()["access_token"]
        items = (
            await asyncio.to_thread(
                httpx.get,
                f"{base}/v1/tools",
                headers={"Authorization": f"Bearer {tok}"},
                timeout=20,
            )
        ).json()["items"]
        out["tools"] = [
            {
                "name": i.get("name"),
                "description": i.get("description"),
                "parameters": i.get("parameters"),
            }
            for i in items
        ]
    except Exception as exc:  # 服务没起时也要能导出代码与库里的部分
        out["tools_error"] = f"{type(exc).__name__}: {exc}"

    # ⑤ 对话侧系统提示（chat 服务里的常量，若有）
    try:
        from eap.chat import service as chat_service

        for attr in ("SYSTEM_PROMPT", "BASE_PROMPT", "CHAT_SYSTEM_PROMPT"):
            val = getattr(chat_service, attr, None)
            if isinstance(val, str) and val.strip():
                out["code_prompts"][f"chat.{attr}"] = val
    except Exception as exc:  # 可选内容：取不到不影响主流程，但要留痕
        out.setdefault("warnings", []).append(f"chat 提示词未取到：{type(exc).__name__}")

    await engine.dispose()
    return out


def to_markdown(data: dict) -> str:
    lines: list[str] = []
    lines.append("# 提示词总览（自动导出）\n")
    lines.append(f"> 由 `scripts/export_prompts.py` 生成，指纹 `{fingerprint(data)}`。**不要手改**，改源头再重导。\n")
    lines.append("> 源头三处：代码常量（planner/reviewer/synth）、数据库（Agent 定义与发布快照）、编排图 spec。\n")

    lines.append("\n## 1. 代码里的固定提示词\n")
    for name, text in (data.get("code_prompts") or {}).items():
        lines.append(f"### `{name}`\n\n```text\n{text.strip()}\n```\n")

    lines.append("\n## 2. Agent 定义（数据库 `cx_eap_agent_defs`）\n")
    lines.append("> 运行时用的是**已发布快照**，不是这张表。改完必须发布才生效。\n")
    for a in data.get("agents", []):
        tools = ", ".join(a["allowed_tools"]) or "（空 = 不限制）"
        lines.append(f"### `{a['name']}` · {a['display_name']}\n")
        lines.append(
            f"- 角色 `{a['role']}` · 最大轮数 `{a['max_rounds']}` · 启用 `{a['enabled']}`"
            f" · 已发布版本 `v{a['published_version'] or 0}`\n"
            f"- 工具白名单（硬约束）：`{tools}`\n"
            f"- 说明：{a['description'] or '（无）'}\n"
        )
        lines.append(f"```text\n{(a['system_prompt'] or '').strip()}\n```\n")
        pub = a.get("published")
        if pub and (pub.get("snapshot") or {}).get("system_prompt") not in (None, a["system_prompt"]):
            lines.append(f"> ⚠️ 已发布快照 v{pub['version']} 的提示词与当前草稿不一致（草稿未发布）：\n")
            lines.append(f"```text\n{(pub['snapshot'].get('system_prompt') or '').strip()}\n```\n")

    lines.append("\n## 3. 编排图（节点级配置与提示词）\n")
    for f in data.get("flows", []):
        ver = f["published_version"] or 0
        lines.append(f"### {f['name']} · 已发布 v{ver}\n")
        desc = f["description"] or "（无说明）"
        lines.append(f"- 输入键：`{f['input_key']}`；{desc}\n")
        for n in f["nodes"]:
            cfg = json.dumps(n["config"], ensure_ascii=False, indent=None)
            lines.append(f"- **{n['id']}**（`{n['type']}`）`{cfg[:600]}`\n")
        lines.append("")

    lines.append("\n## 4. 工具描述（模型选工具时看到的就是这些）\n")
    if data.get("tools_error"):
        lines.append(f"> 导出时工具清单不可用：`{data['tools_error']}`\n")
    for t in data.get("tools", []):
        lines.append(f"### `{t['name']}`\n\n{t.get('description') or '（无描述）'}\n")
        if t.get("parameters"):
            lines.append(f"```json\n{json.dumps(t['parameters'], ensure_ascii=False)[:800]}\n```\n")
    return "".join(lines)


def fingerprint(data: dict) -> str:
    blob = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:12]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只比对指纹，不写文件")
    a = ap.parse_args()

    data = await collect()
    md = to_markdown(data)
    fp = fingerprint(data)

    md_path = DOCS / "PROMPTS.md"
    json_path = DOCS / "prompts.json"

    if a.check:
        old = json_path.read_text(encoding="utf-8") if json_path.exists() else ""
        try:
            old_fp = fingerprint(json.loads(old)) if old else "-"
        except ValueError:
            old_fp = "invalid"
        same = old_fp == fp
        print(f"当前指纹 {fp} · 上次 {old_fp} · {'一致' if same else '不一致（提示词有变化，需重新导出）'}")
        return 0 if same else 1

    DOCS.mkdir(parents=True, exist_ok=True)
    md_path.write_text(md, encoding="utf-8", newline="\n")
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(f"已导出 {md_path.relative_to(ROOT)}（{len(md)} 字）与 {json_path.relative_to(ROOT)} · 指纹 {fp}")
    print(f"Agent {len(data['agents'])} 个 · 编排图 {len(data['flows'])} 张 · 工具 {len(data.get('tools', []))} 个")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
