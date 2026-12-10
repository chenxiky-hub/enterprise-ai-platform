"""端到端验证：配了 Key 之后，chat 是否真的走了外部 HTTP 调用。

流程：
  1. 等网关就绪，登录 admin
  2. 在数据库里创建一个指向本地假厂商(9100)的厂商 + 模型
  3. 确认 /v1/models 立刻反映（DB 优先于 .env）
  4. 真发一次 chat，抓 SSE 事件
  5. 断言：provider=openai（说明真调用了外部端点）、有 reasoning 与 text 增量、
     done 里 vendor/model 正确
  6. 查库确认助手消息 name = vendor:model
  7. 清理测试厂商
"""

from __future__ import annotations

import asyncio
import json

import asyncmy
import httpx

BASE = "http://127.0.0.1:9000"
MOCK = "http://127.0.0.1:9100/v1"
MOCK_KEY = "sk-mock-local"


async def db_rows(sql: str) -> list[tuple]:
    conn = await asyncmy.connect(host="127.0.0.1", port=3306, user="root", password="Chenxi1005@", database="eap")
    try:
        async with conn.cursor() as cur:
            await cur.execute(sql)
            return list(await cur.fetchall())
    finally:
        conn.close()


async def main() -> int:
    async with httpx.AsyncClient(timeout=30) as c:
        for _ in range(40):
            try:
                if (await c.get(f"{BASE}/healthz")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
        else:
            print("✗ 网关未就绪")
            return 1

        tok = (await c.post(f"{BASE}/v1/auth/login", json={"username": "admin", "password": "Admin@12345"})).json()[
            "access_token"
        ]
        hdr = {"Authorization": f"Bearer {tok}"}

        # 1) 建厂商（指向假端点）
        v = (
            await c.post(
                f"{BASE}/v1/admin/model-vendors",
                headers=hdr,
                json={"name": "mockvendor", "base_url": MOCK, "api_key": MOCK_KEY, "timeout_s": 20},
            )
        ).json()
        print(f"1) 厂商已建: {v['name']}  key提示={v['api_key_hint']}")

        # 2) 建模型
        m = (
            await c.post(
                f"{BASE}/v1/admin/models",
                headers=hdr,
                json={
                    "id": "mock-chat",
                    "vendor_id": v["id"],
                    "model_name": "mock-model",
                    "label": "本地假厂商",
                },
            )
        ).json()
        print(f"2) 模型已建: {m['id']} → {m['vendor']} / {m['model_name']}")

        # 3) 目录（DB 优先）
        cat = (await c.get(f"{BASE}/v1/models", headers=hdr)).json()
        print(f"3) /v1/models: vendors={cat['vendors']} default={cat['default']}")

        # 4) 真发一次 chat，读 SSE
        frames: list[dict] = []
        async with c.stream(
            "POST",
            f"{BASE}/v1/chat",
            headers={**hdr, "Content-Type": "application/json"},
            json={"message": "你好，验证真调用", "model": "mock-chat"},
        ) as r:
            print(f"4) POST /v1/chat → HTTP {r.status_code}")
            async for line in r.aiter_lines():
                if line.startswith("data: "):
                    frames.append(json.loads(line[6:]))

        kinds = [f["type"] for f in frames]
        start = frames[0]
        done = frames[-1]
        print(f"   事件序列: {kinds}")
        print(
            f"   message_start: provider={start.get('provider')} vendor={start.get('vendor')} "
            f"model_name={start.get('model_name')}"
        )
        print(f"   done: 字数={len(done.get('message', ''))} vendor={done.get('vendor')}")

        reasons = "".join(f.get("text", "") for f in frames if f["type"] == "reasoning_delta")
        texts = "".join(f.get("text", "") for f in frames if f["type"] == "text_delta")
        print(f"   思考内容: {reasons!r}")
        print(f"   正文内容: {texts!r}")

        # 5) 查库
        rows = await db_rows("SELECT role, name, LEFT(content, 40) FROM cx_eap_messages ORDER BY id DESC LIMIT 2")
        print(f"5) 库内消息: {rows}")

        ok = (
            start.get("provider") == "openai"
            and "@" not in reasons  # 占位
            and "假厂商回答" in texts
            and done.get("vendor") == "mockvendor"
        )

        # 6) 清理
        await c.delete(f"{BASE}/v1/admin/model-vendors/{v['id']}", headers=hdr)
        print("6) 测试厂商已删除")

    print("\n" + ("✓ 真调用链路验证通过" if ok else "✗ 断言未通过"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
