"""示例流程：多源检索汇总（两路检索并行 → Agent 汇总）。

为什么把它做成脚本而不是"文档里贴一段 JSON"：
    能装、能跑、能重复装——新企业部署完执行一次就有一个可运行的样例，
    而不是让人照着文档手抄 JSON 再猜哪里配错了。

幂等：已存在同名 Agent / 流程就跳过，不重复建。
用法：
    python scripts/seed_flow_demo.py           # 建示例（不覆盖已有）
    python scripts/seed_flow_demo.py --force   # 重建流程草稿并重新发布
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from sqlalchemy import select

from eap.agents import versioning
from eap.db.base import build_engine, build_sessionmaker
from eap.db.models import AgentDef, Flow, KbBase
from eap.flows.service import publish
from eap.flows.spec import parse_spec
from eap.settings import get_settings

AGENT_NAME = "kb_synthesizer"
FLOW_NAME = "多源检索汇总"
IFS_AGENT = "order_reconciler"
IFS_FLOW = "订单状态核对"
IFS_PROMPT = (
    "你是订单核对助手。**一致性结论已经由程序判定完成**，你的职责只有一件事：把结论写清楚。\n"
    "规则：\n"
    "1. 第一行必须是「结论：<程序给出的 verdict>」，不得自行改变结论；\n"
    "2. 随后列关键数字：应发数量（= 订单数量 − 取消数量，取消字段缺失按 0）、已收货、差额；\n"
    "   差额 = 应发数量 − 已收货；正数=还差这么多，0=已齐，负数=超收。不要只写订单数量。\n"
    "3. 若结论是不一致，指出是哪个规则（规则 C 超收 / D 欠收 / E 单号不存在 / 行级超收或错发），\n"
    "   行级问题要列出具体货品编码与数量差（数据在 upstream 的 r_lines 里）；\n"
    "4. 行级存在欠收但整体结论一致时，说明「部分接收，尚欠 X 件」，不要写成异常；\n"
    "4. 不输出思考过程，不做额外推断。"
)

SYSTEM_PROMPT = (
    "你是知识库检索汇总助手。规则：\n"
    "1. 先给一句结论，再列依据；\n"
    "2. 每条依据后标注出处标题；\n"
    "3. 材料里没有的内容直接说「资料中未提及」，不要推测；\n"
    "4. 不输出思考过程，只输出最终答案。"
)


def _spec(base_ids: list[str]) -> dict:
    """图：一个问题 → 两路检索（全库 / 指定库）并行 → Agent 汇总 → 输出。"""
    policy_args: dict = {"query": "$q.value", "top_k": 3}
    if base_ids:
        policy_args["base_ids"] = base_ids[:1]
    return {
        "nodes": [
            {"id": "q", "type": "input", "name": "用户问题", "config": {"key": "query"}},
            {
                "id": "kb_all",
                "type": "tool",
                "name": "全库检索",
                "config": {"tool": "kb.search", "args": {"query": "$q.value", "top_k": 3}},
            },
            {
                "id": "kb_focus",
                "type": "tool",
                "name": "指定库检索",
                "config": {"tool": "kb.search", "args": policy_args},
            },
            {
                "id": "sum",
                "type": "agent",
                "name": "汇总回答",
                "config": {
                    "agent": AGENT_NAME,
                    "prompt": "用户问题：{input}\n\n以下是两路检索结果：\n{upstream}\n\n请按规则合并去重后回答。",
                },
            },
            {"id": "out", "type": "join", "name": "输出", "config": {"mode": "first"}},
        ],
        "edges": [
            {"source": "q", "target": "kb_all"},
            {"source": "q", "target": "kb_focus"},
            {"source": "kb_all", "target": "sum"},
            {"source": "kb_focus", "target": "sum"},
            {"source": "sum", "target": "out"},
        ],
        "limits": {"max_nodes": 8, "max_concurrency": 3, "max_seconds": 90},
    }


def _ifs_spec() -> dict:
    """图：一个采购单号 → 状态/提货/收货三路并行 → 代码判定 → Agent 只负责措辞。

    判定为什么放在 compare 节点里：
      同一份数据，模型两次给出过相反的"一致/不一致"。数值是否对得上是事实判断，
      该由代码做；模型只把结论写成话。这样换模型也不会改变结论。
    """
    # 按整单汇总（不是第一行）：一个采购单常有上百行明细
    order_qty = {"agg": {"ref": "$pick.data", "field": "order_qty", "op": "sum"}}
    cancel_qty = {"agg": {"ref": "$pick.data", "field": "cancel_qty", "op": "sum"}}
    received = "$recv.received_total"
    return {
        "nodes": [
            {
                "id": "q",
                "type": "input",
                "name": "采购单号",
                # 从自由文本里抽规范单号：用户常整句输入，不能让整句流进 IFS 参数
                "config": {"key": "po", "extract": r"PO\d{10,20}"},
            },
            {
                "id": "st",
                "type": "tool",
                "name": "订单状态",
                "config": {"tool": "ifs.order_status", "args": {"order_nos": ["$q.value"]}},
            },
            {
                "id": "pick",
                "type": "tool",
                "name": "提货明细",
                "config": {"tool": "ifs.pickup_query", "args": {"po_codes": ["$q.value"]}},
            },
            {
                "id": "recv",
                "type": "tool",
                "name": "收货明细",
                "config": {"tool": "ifs.pickup_receive_query", "args": {"po_codes": ["$q.value"]}},
            },
            # 规则 E：单号必须查得到
            {
                "id": "r_found",
                "type": "compare",
                "name": "规则E-单号存在",
                "config": {
                    "left": "$st.data.0.found",
                    "op": "eq",
                    "right": True,
                    "ok_verdict": "一致",
                    "fail_verdict": "不一致",
                    "detail": "规则E：单号查不到",
                },
            },
            # 规则 C：不能超收
            {
                "id": "r_over",
                "type": "compare",
                "name": "规则C-未超收",
                "config": {
                    "left": received,
                    "op": "lte",
                    "right": {"sub": [order_qty, cancel_qty]},
                    "ok_verdict": "一致",
                    "fail_verdict": "不一致",
                    "detail": "规则C：已收货超过应发数量",
                },
            },
            # 行级核对：按货品对齐，查超收 / 错发 / 欠收（总量法查不出"这行多发那行少发"）
            {
                "id": "r_lines",
                "type": "match",
                "name": "行级-按货品核对",
                "config": {
                    "left": {
                        "ref": "$pick.data",
                        "key": "goods_code",
                        "value": "order_qty",
                        "minus": "cancel_qty",
                        "label": "goods_name",
                    },
                    "right": {
                        "ref": "$recv.data",
                        "key": "goods_code",
                        "value": "received_qty",
                        "minus": "return_qty",
                    },
                    "tolerance": 0,
                    "fail_on_under": False,
                    "fail_on_extra": True,
                    "ok_verdict": "一致",
                    "fail_verdict": "不一致",
                    "detail": "行级：超收或错发",
                },
            },
            # 规则 B/D：已完成就必须收全（未完成时这条不参与判定）
            {
                "id": "only_done",
                "type": "condition",
                "name": "是否已完成",
                "config": {"left": "$st.data.0.status", "op": "contains", "right": "完成"},
            },
            {
                "id": "r_under",
                "type": "compare",
                "name": "规则D-未欠收",
                "config": {
                    "left": received,
                    "op": "gte",
                    "right": {"sub": [order_qty, cancel_qty]},
                    "ok_verdict": "一致",
                    "fail_verdict": "不一致",
                    "detail": "规则D：已完成但欠收",
                },
            },
            {"id": "verdict", "type": "join", "name": "汇总判定", "config": {"mode": "verdict"}},
            {
                "id": "check",
                "type": "agent",
                "name": "核对结论",
                "config": {
                    "agent": IFS_AGENT,
                    "model": "deepseek-v4-flash",
                    "prompt": (
                        "采购单号：{input}\n\n三路原始数据：\n{upstream}\n\n"
                        "注意：结论已经由程序判定好了（见 upstream 里的 verdict 字段），"
                        "你只负责把它写成给业务同事看的说明：第一行必须是「结论：<verdict>」，"
                        "随后列关键数字（订单数量、取消数量、已收货、差额），不要自己重新判断。"
                    ),
                },
            },
            {"id": "out", "type": "join", "name": "输出", "config": {"mode": "first"}},
        ],
        "edges": [
            {"source": "q", "target": "st"},
            {"source": "q", "target": "pick"},
            {"source": "q", "target": "recv"},
            {"source": "st", "target": "r_found"},
            {"source": "pick", "target": "r_over"},
            {"source": "recv", "target": "r_over"},
            {"source": "pick", "target": "r_lines"},
            {"source": "recv", "target": "r_lines"},
            {"source": "st", "target": "only_done"},
            {"source": "only_done", "target": "r_under", "when": "true"},
            {"source": "pick", "target": "r_under"},
            {"source": "recv", "target": "r_under"},
            # 判定汇总用 always：某条规则没跑（例如未完成状态下不做欠收检查）也要汇总其余结论
            {"source": "r_found", "target": "verdict", "when": "always"},
            {"source": "r_over", "target": "verdict", "when": "always"},
            {"source": "r_under", "target": "verdict", "when": "always"},
            {"source": "r_lines", "target": "verdict", "when": "always"},
            {"source": "verdict", "target": "check"},
            {"source": "check", "target": "out"},
        ],
        "limits": {"max_nodes": 16, "max_concurrency": 4, "max_seconds": 90},
    }


async def _ensure_agent(s, name: str, display: str, desc: str, prompt: str) -> None:
    agent = (await s.execute(select(AgentDef).where(AgentDef.name == name))).scalar_one_or_none()
    if agent is None:
        agent = AgentDef(
            name=name,
            display_name=display,
            role="executor",
            description=desc,
            system_prompt=prompt,
            allowed_tools=[],
            max_rounds=1,
            enabled=True,
        )
        s.add(agent)
        await s.commit()
        print(f"[agent] 已创建 {name}")
    elif agent.system_prompt != prompt:
        # 已存在但提示词变了：必须更新后再建版本，否则"改了脚本但库里没变"
        agent.system_prompt = prompt
        await s.commit()
        print(f"[agent] {name} 提示词已更新")
    row, created = await versioning.create_version(s, agent, note="示例初始化")
    if row is None:
        raise RuntimeError("创建 Agent 版本失败")
    await versioning.publish(s, agent, row.version)
    print(f"[agent] {name} 发布 v{row.version}（{'新版本' if created else '已是最新内容'}）")


async def _ensure_flow(s, name: str, desc: str, spec: dict, *, force: bool) -> None:
    flow = (await s.execute(select(Flow).where(Flow.name == name))).scalar_one_or_none()
    if flow is None:
        flow = Flow(
            id=f"flow_demo_{abs(hash(name)) % 10**10}",
            name=name,
            description=desc,
            spec=spec,
            owner_user_id="u_system",
        )
        s.add(flow)
        await s.commit()
        print(f"[flow] 已创建 {name}（{len(spec['nodes'])} 节点）")
    elif force:
        flow.spec = spec
        await s.commit()
        print(f"[flow] {name} 草稿已覆盖")
    else:
        print(f"[flow] 已存在 {name}，跳过（--force 可重建）")

    # 内容没变就不发布：否则每跑一次安装脚本就多一个版本，运行记录会失去"哪一版才是当前"的意义
    if flow.version > 0 and flow.published_spec == spec:
        print(f"[flow] {name} 已是最新 v{flow.version}，不重复发布")
        return
    # 注意：要比对的是"这次传进来的 spec"，所以发布前必须先把草稿同步成它，
    # 否则每次都拿旧草稿发布 → 版本号一路涨而内容没变（这个坑真踩过）
    flow.spec = spec
    await s.commit()
    flow = await publish(s, flow)
    print(f"[flow] {name} 已发布 v{flow.version}")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="重建流程草稿并重新发布")
    args = ap.parse_args()

    settings = get_settings()
    eng = build_engine(settings)
    sm = build_sessionmaker(eng)

    async with sm() as s:
        # ① Agent：不存在就建并发布 v1
        agent = (await s.execute(select(AgentDef).where(AgentDef.name == AGENT_NAME))).scalar_one_or_none()
        if agent is None:
            agent = AgentDef(
                name=AGENT_NAME,
                display_name="检索汇总助手",
                role="executor",
                description="把多路检索结果合并去重后回答，标注出处",
                system_prompt=SYSTEM_PROMPT,
                allowed_tools=[],
                max_rounds=1,
                enabled=True,
            )
            s.add(agent)
            await s.commit()
            print(f"[agent] 已创建 {AGENT_NAME}")
        row, created = await versioning.create_version(s, agent, note="示例初始化")
        if row is None:  # 理论上不会发生：没版本却没新建
            raise RuntimeError("创建 Agent 版本失败")
        await versioning.publish(s, agent, row.version)
        print(f"[agent] {AGENT_NAME} 发布 v{row.version}（{'新版本' if created else '已是最新内容'}）")

        # ② 示例一：多源检索汇总（两路 kb.search 并行 → Agent 汇总）
        bases = (await s.execute(select(KbBase))).scalars().all()
        kb_spec = parse_spec(_spec([b.id for b in bases])).model_dump()
        await _ensure_flow(s, FLOW_NAME, "示例：两路检索并行 → Agent 汇总", kb_spec, force=args.force)

        # ③ 示例二：订单状态核对（IFS 三工具并行 → 核对 Agent）
        await _ensure_agent(
            s,
            IFS_AGENT,
            "订单核对助手",
            "对比订单状态、提货明细、收货明细，给出一致性结论与差异",
            IFS_PROMPT,
        )
        ifs_spec = parse_spec(_ifs_spec()).model_dump()
        await _ensure_flow(s, IFS_FLOW, "示例：IFS 状态/提货/收货三路并行核对", ifs_spec, force=args.force)

        # IFS 工具是否在线：不在线不影响建图，但运行会失败，提前说清楚
        from eap.db.models import McpServer

        servers = (await s.execute(select(McpServer))).scalars().all()
        if not any((sv.name or "").startswith("ifs") and sv.enabled for sv in servers):
            print("\n[warn] 没有启用的 IFS MCP 服务：订单核对流程可以建，但运行会失败")

    await eng.dispose()
    print("\n下一步：在「编排」页选中该流程 → 输入问题 → 运行；或调 POST /v1/flows/{id}/run")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
