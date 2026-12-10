"""真机验证：模型自己去调工具。

问一句业务问题，看模型是否：
  1. 决定调用 ifs.order_status
  2. 参数正确（order_no）
  3. 拿到结果后据此作答
"""

from __future__ import annotations

import asyncio
import json

import httpx

BASE = "http://127.0.0.1:9000"


async def main() -> int:
    async with httpx.AsyncClient(timeout=120) as c:
        for _ in range(40):
            try:
                if (await c.get(f"{BASE}/healthz")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)

        tok = (await c.post(f"{BASE}/v1/auth/login", json={"username": "planner", "password": "Planner@123"})).json()[
            "access_token"
        ]

        question = "帮我查一下采购订单 PO202403210003 现在是什么状态？供应商是谁？"
        print(f"提问：{question}\n")

        frames: list[dict] = []
        async with c.stream(
            "POST",
            f"{BASE}/v1/chat",
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            json={"message": question, "model": "deepseek-v4-flash"},
        ) as r:
            print(f"HTTP {r.status_code}")
            async for line in r.aiter_lines():
                if line.startswith("data: "):
                    frames.append(json.loads(line[6:]))

    kinds = [f["type"] for f in frames]
    print(f"事件序列：{kinds}\n")

    for f in frames:
        if f["type"] == "tool_call":
            print(f"  🔧 模型调用工具：{f['tool']}  参数={json.dumps(f['args'], ensure_ascii=False)}")
        elif f["type"] == "tool_result":
            print(f"  📦 工具返回：ok={f['ok']}  耗时={f['elapsed_ms']}ms")
            print(f"     {json.dumps(f['data'], ensure_ascii=False)[:300]}")
        elif f["type"] == "error":
            print(f"  ❌ 错误：{f.get('code')} {f.get('message')}")

    text = "".join(f.get("text", "") for f in frames if f["type"] == "text_delta")
    print(f"\n最终回答：\n{text}")

    ok = any(f["type"] == "tool_call" for f in frames) and any(f["type"] == "tool_result" for f in frames)
    print("\n" + ("✓ 模型自动调工具链路验证通过" if ok else "✗ 模型没有调用工具"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
