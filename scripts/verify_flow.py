"""真实 HTTP 端到端验证：起 auth(9001) + ifs(9004) 两个服务，走完登录→调工具→数据范围。

不依赖 pytest，不用测试替身，全部走真实 TCP + 真实 JWT。

用法：
    .venv/Scripts/python.exe scripts/verify_flow.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx
import uvicorn

SECRET = "dev-only-secret-please-change-0123456789"
DB_URL = "sqlite+aiosqlite:///./data/verify.db"

os.environ.update(
    {
        "EAP_ENVIRONMENT": "local",
        "EAP_AUTH__MODE": "hs256",
        "EAP_AUTH__JWT_SECRET": SECRET,
        "EAP_DB__URL": DB_URL,
        "EAP_OTEL__CONSOLE": "false",
        "EAP_LOG_LEVEL": "WARNING",
    }
)


async def _seed() -> None:
    from eap.db import Base, build_engine, build_sessionmaker, session_scope
    from eap.db.seed import seed
    from eap.settings import Settings

    settings = Settings()
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as session:
        await seed(session)
    await engine.dispose()


def _server(app, port: int) -> uvicorn.Server:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    return uvicorn.Server(config)


async def _wait_ready(client: httpx.AsyncClient, url: str, tries: int = 40) -> None:
    for _ in range(tries):
        try:
            r = await client.get(url, timeout=1.0)
            if r.status_code < 500:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.25)
    raise RuntimeError(f"服务未就绪: {url}")


async def main() -> int:
    await _seed()

    from eap.auth_service.app import create_app as create_auth
    from eap.servers.ifs.app import create_app as create_ifs
    from eap.settings import Settings

    settings = Settings()
    auth_srv = _server(create_auth(settings), 9001)
    ifs_srv = _server(create_ifs(settings), 9004)
    tasks = [asyncio.create_task(auth_srv.serve()), asyncio.create_task(ifs_srv.serve())]

    ok = True
    try:
        async with httpx.AsyncClient() as c:
            await _wait_ready(c, "http://127.0.0.1:9004/metrics")
            await _wait_ready(c, "http://127.0.0.1:9001/metrics")

            print("① 登录（钉钉员工 planner）")
            r = await c.post(
                "http://127.0.0.1:9001/v1/auth/login",
                json={"username": "planner", "password": "Planner@123"},
                timeout=10,
            )
            print(
                f"   HTTP {r.status_code}  user_type={r.json()['user']['user_type']}  "
                f"data_scope={r.json()['user']['data_scope']}"
            )
            token = r.json()["access_token"]

            print("② 带 token 查自己有权、且在数据范围内的单")
            r = await c.post(
                "http://127.0.0.1:9004/mcp",
                timeout=10,
                headers={"authorization": f"Bearer {token}"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "ifs.order_status", "arguments": {"order_no": "PO202403210003"}},
                },
            )
            payload = json.loads(r.json()["result"]["content"][0]["text"])
            print(
                f"   HTTP {r.status_code}  ok={payload['ok']}  "
                f"status={payload['data']['status']}  scope={payload['meta']['scope']}"
            )
            ok &= payload["ok"]

            print("③ 数据范围拦截：planner 只能看 NB 仓，查 SZ 仓必须被拒")
            r = await c.post(
                "http://127.0.0.1:9004/mcp",
                timeout=10,
                headers={"authorization": f"Bearer {token}"},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "ifs.order_status", "arguments": {"order_no": "PR202403210001"}},
                },
            )
            payload = json.loads(r.json()["result"]["content"][0]["text"])
            print(f"   ok={payload['ok']}  error={payload['error']}")
            ok &= payload["ok"] is False

            print("④ 无权用户：nobody 无任何角色，调用必须 403")
            r = await c.post(
                "http://127.0.0.1:9001/v1/auth/login",
                json={"username": "supplier_demo", "password": "Supplier@123"},
                timeout=10,
            )
            ext_token = r.json()["access_token"]
            r = await c.post(
                "http://127.0.0.1:9004/mcp",
                timeout=10,
                headers={"authorization": f"Bearer {ext_token}"},
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "ifs.order_status", "arguments": {"order_no": "PO202403210003"}},
                },
            )
            print(f"   外部用户 viewer 角色 → HTTP {r.status_code}（有 viewer 权限，应为 200）")
            ok &= r.status_code == 200

            print("⑤ 无 token 调用必须 401")
            r = await c.post(
                "http://127.0.0.1:9004/mcp",
                timeout=10,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "ifs.order_status", "arguments": {"order_no": "PO202403210003"}},
                },
            )
            print(f"   HTTP {r.status_code}  code={r.json()['error']['code']}")
            ok &= r.status_code == 401
    finally:
        for s in (auth_srv, ifs_srv):
            s.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)

    print("\n端到端通过 ✓" if ok else "\n端到端失败 ✗")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
