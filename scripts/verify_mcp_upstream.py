"""MCP 上游验收脚本：判定一个真实 MCP 服务能否被平台接入。

不需要启动平台，只针对目标服务做兼容性体检。跑完给三样东西：
  1. 兼容性结论（能不能接）
  2. 必须先改的问题（业务方要动的地方）
  3. 一条可直接用于平台「发布服务」的参数清单

用法：
  # 静态 Bearer
  python scripts/verify_mcp_upstream.py --base-url http://10.0.0.8:8080 \
      --auth-type bearer --secret <appKey>

  # 自定义头
  python scripts/verify_mcp_upstream.py --base-url ... --auth-type header \
      --header-name X-Api-Key --secret <key>

  # 顺便真调一次工具
  python scripts/verify_mcp_upstream.py --base-url ... --auth-type bearer --secret <key> \
      --tool ifs.order_status --args '{"order_no":"PO202403210003"}'
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from typing import Any

import httpx

CHECK_OK = "✓"
CHECK_BAD = "✗"
CHECK_WARN = "!"


def _headers(auth_type: str, secret: str, header_name: str) -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if auth_type == "bearer" and secret:
        h["Authorization"] = f"Bearer {secret}"
    elif auth_type == "header" and secret:
        h[header_name or "X-Api-Key"] = secret
    # 平台真实调用时还会带这两个头，验收时一并模拟，确认下游不会因未知头报错
    h["X-EAP-User-Id"] = "verify-bot"
    h["X-EAP-Data-Scope"] = "warehouse=NB"
    return h


async def rpc(client: httpx.AsyncClient, url: str, headers: dict[str, str], method: str, params: dict | None = None):
    payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex[:8], "method": method}
    if params is not None:
        payload["params"] = params
    start = time.perf_counter()
    resp = await client.post(url, json=payload, headers=headers)
    elapsed = round((time.perf_counter() - start) * 1000, 1)
    return resp, elapsed


async def main() -> int:
    ap = argparse.ArgumentParser(description="MCP 上游兼容性验收")
    ap.add_argument("--base-url", required=True, help="MCP 服务根地址，平台会向 {base_url}/mcp 发请求")
    ap.add_argument("--path", default="/mcp", help="JSON-RPC 路径，默认 /mcp")
    ap.add_argument("--auth-type", default="bearer", choices=["bearer", "header", "none"])
    ap.add_argument("--header-name", default="X-Api-Key")
    ap.add_argument("--secret", default="")
    ap.add_argument("--tool", default="", help="可选：顺手真调一次这个工具")
    ap.add_argument("--args", default="{}", help="可选：工具参数 JSON")
    ap.add_argument("--timeout", type=float, default=15.0)
    a = ap.parse_args()

    url = a.base_url.rstrip("/") + a.path
    headers = _headers(a.auth_type, a.secret, a.header_name)
    problems: list[str] = []
    warns: list[str] = []

    print(f"\n=== MCP 上游验收：{url} ===")
    print(f"鉴权方式：{a.auth_type}" + ("（已带凭据）" if a.secret else "（未带凭据）"))

    async with httpx.AsyncClient(timeout=a.timeout) as client:
        # 1) 可达性
        try:
            resp, ms = await rpc(client, url, headers, "initialize", {})
        except httpx.HTTPError as exc:
            print(f"{CHECK_BAD} 不可达：{type(exc).__name__} {exc}")
            print("\n结论：接不了。先确认地址/端口/网络策略。")
            return 1
        if resp.status_code in (401, 403):
            print(f"{CHECK_BAD} 鉴权被拒（HTTP {resp.status_code}）：凭据不对或 auth-type 选错")
            return 1
        if resp.status_code >= 400:
            print(f"{CHECK_BAD} HTTP {resp.status_code}：{resp.text[:160]}")
            return 1
        print(f"{CHECK_OK} 可达（HTTP {resp.status_code}, {ms}ms）")

        # 2) initialize 结构
        try:
            body = resp.json()
            info = (body.get("result") or {}).get("serverInfo") or {}
            version = info.get("version") or "?"
            print(f"{CHECK_OK} initialize 正常：{info.get('name', '?')} v{version}")
        except Exception:
            print(f"{CHECK_BAD} 响应不是 JSON-RPC：{resp.text[:160]}")
            return 1

        # 3) tools/list
        resp, ms = await rpc(client, url, headers, "tools/list")
        if resp.status_code != 200:
            print(f"{CHECK_BAD} tools/list HTTP {resp.status_code}")
            return 1
        data = resp.json()
        if data.get("error"):
            print(f"{CHECK_BAD} tools/list 返回错误：{str(data['error'])[:160]}")
            return 1
        tools: list[dict[str, Any]] = (data.get("result") or {}).get("tools") or []
        print(f"{CHECK_OK} tools/list 返回 {len(tools)} 个工具（{ms}ms）")
        if not tools:
            problems.append("tools/list 没有返回任何工具（result.tools 为空）")

        # 4) 逐个检查契约：inputSchema 与风险标注
        write_like = []
        no_schema = []
        for t in tools:
            name = t.get("name") or "(无名)"
            if not isinstance(t.get("inputSchema"), dict):
                no_schema.append(name)
            ann = t.get("annotations") or {}
            if ann.get("readOnlyHint") is not True:
                write_like.append(name)

        if no_schema:
            problems.append(f"缺 inputSchema（平台无法做参数校验）：{', '.join(no_schema[:5])}")
        if write_like:
            warns.append(
                "以下工具没声明 readOnlyHint=true，平台会**按写操作拦下**"
                f"（若确实是查询类，请补 annotations.readOnlyHint）：{', '.join(write_like[:8])}"
            )

        # 5) 可选真调
        if a.tool:
            try:
                args = json.loads(a.args)
            except json.JSONDecodeError:
                print(f"{CHECK_BAD} --args 不是合法 JSON")
                return 1
            resp, ms = await rpc(client, url, headers, "tools/call", {"name": a.tool, "arguments": args})
            print(f"\n--- 试调 {a.tool} → HTTP {resp.status_code} / {ms}ms")
            if resp.status_code != 200:
                problems.append(f"tools/call 返回 HTTP {resp.status_code}")
                print(f"{CHECK_BAD} {resp.text[:300]}")
            else:
                body = resp.json()
                if body.get("error"):
                    problems.append(f"tools/call 返回 JSON-RPC 错误：{str(body['error'])[:120]}")
                    print(f"{CHECK_BAD} 错误：{str(body['error'])[:300]}")
                else:
                    content = (body.get("result") or {}).get("content") or []
                    text = content[0].get("text") if content else ""
                    try:
                        parsed = json.loads(text)
                        print(f"{CHECK_OK} 返回可解析 JSON，样例键：{list(parsed)[:6]}")
                        if isinstance(parsed, dict) and "ok" in parsed and "data" in parsed:
                            print(f"{CHECK_OK} 结构符合平台约定 {{ok, data}}")
                        else:
                            warns.append("返回体不是 {ok, data} 结构，平台会把原文透给模型（能用，但不便于展示）")
                    except Exception:
                        warns.append("tools/call 的 content[0].text 不是 JSON 字符串，模型会看到纯文本")
                        print(f"{CHECK_WARN} 返回非 JSON 文本：{text[:120]}")

    # 6) 结论
    print("\n=== 结论 ===")
    if problems:
        print(f"{CHECK_BAD} 不能直接接入，需先修：")
        for p in problems:
            print(f"   - {p}")
    else:
        print(f"{CHECK_OK} 可以接入（协议与契约通过）")
    for w in warns:
        print(f"{CHECK_WARN} 建议处理：{w}")

    print("\n=== 平台「发布服务」参数 ===")
    print(f"  服务地址      {a.base_url.rstrip('/')}")
    print(f"  下游鉴权      {a.auth_type}")
    if a.auth_type == "header":
        print(f"  请求头名称    {a.header_name}")
    if a.secret:
        print(f"  凭据          已提供（{len(a.secret)} 字符，尾号 {a.secret[-4:]}）")
    print("  发布后点「发布并测试连接」应看到 ok=true")

    if problems:
        return 1
    print("\n  ⚠ 数据权限：平台会通过 X-EAP-User-Id / X-EAP-Data-Scope 传上下文，")
    print("     下游是否据此过滤需人工确认（脚本无法自动判定）。")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
