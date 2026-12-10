"""开发演示台（仅 local/dev/test 挂载，生产环境不会注册该路由）。

目的：让评审者不读代码、不装工具，直接在浏览器里点完整链路：
  登录 → 拿真实 JWT → 带 token 调 MCP 工具 → 观察数据范围拦截 / 无 token 401

页面在 /demo，后端代理在 /demo/run（同源，避免 CORS 与跨域配置）。
所有调用都是真 HTTP，打到真实服务，不是 mock。
"""

from __future__ import annotations

import base64
import json
import logging

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from eap.settings import Settings

log = logging.getLogger(__name__)
router = APIRouter()

PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Enterprise AI Platform · 演示台</title>
<style>
  :root { --fg:#e8eaed; --muted:#9aa0a6; --bg:#111317; --card:#1a1d23; --line:#2a2f37;
          --ok:#34d399; --bad:#f87171; --accent:#60a5fa; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--fg);
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
         font-size:14px; line-height:1.6; }
  .wrap { max-width:1020px; margin:0 auto; padding:28px 20px 60px; }
  h1 { font-size:20px; margin:0 0 4px; font-weight:600; }
  .sub { color:var(--muted); margin-bottom:22px; font-size:13px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px;
          padding:16px 18px; margin-bottom:14px; }
  .card h2 { font-size:13px; font-weight:600; margin:0 0 12px; color:var(--muted);
             letter-spacing:.04em; text-transform:uppercase; }
  button { background:#232830; color:var(--fg); border:1px solid var(--line); border-radius:7px;
           padding:9px 15px; font-size:13px; cursor:pointer; margin:0 8px 8px 0; font-family:inherit; }
  button:hover { border-color:var(--accent); color:#fff; }
  button.primary { background:#1d4ed8; border-color:#1d4ed8; }
  button:disabled { opacity:.45; cursor:not-allowed; }
  pre { background:#0d0f12; border:1px solid var(--line); border-radius:7px; padding:12px;
        overflow:auto; font-size:12px; line-height:1.55; margin:10px 0 0;
        font-family:ui-monospace,Consolas,monospace; max-height:340px; }
  .row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
  .tag { display:inline-block; padding:2px 8px; border-radius:20px; font-size:12px;
         border:1px solid var(--line); color:var(--muted); }
  .ok { color:var(--ok); } .bad { color:var(--bad); } .mut { color:var(--muted); }
  .step { border-left:2px solid var(--line); padding-left:12px; margin-bottom:12px; }
  .step.done { border-left-color:var(--ok); }
  code { color:var(--accent); }
</style>
</head>
<body>
<div class="wrap">
  <h1>Enterprise AI Platform · 演示台</h1>
  <div class="sub">真实服务 · 真实 JWT · 真实数据范围拦截（页面调用同源代理，服务器侧打真实 HTTP）</div>

  <div class="card">
    <h2>① 登录</h2>
    <div class="row">
      <button class="primary" onclick="run('login')">以 planner 登录（钉钉员工 / warehouse=NB）</button>
      <button onclick="run('login_ext')">以 supplier_demo 登录（外部用户）</button>
    </div>
    <div id="who" class="mut" style="margin-top:8px">未登录</div>
  </div>

  <div class="card">
    <h2>② 带 token 调用 MCP 工具（IFS 订单状态）</h2>
    <div class="row">
      <button onclick="run('nb')">查 NB 仓的单（PO202403210003）</button>
      <button onclick="run('sz')">查 SZ 仓的单（PR202403210001）→ 应被数据范围拒绝</button>
      <button onclick="run('nobody')">用无角色用户调（应 403）</button>
    </div>
  </div>

  <div class="card">
    <h2>③ 反向用例</h2>
    <div class="row">
      <button onclick="run('notoken')">不带 token 调用（应 401）</button>
      <button onclick="run('badpass')">错误口令登录（应 401）</button>
    </div>
  </div>

  <div class="card">
    <h2>执行记录</h2>
    <div id="log" class="mut">点上面的按钮开始。</div>
  </div>
</div>

<script>
let token = sessionStorage.getItem("eap_token") || "";
let who = sessionStorage.getItem("eap_who") || "";
const logEl = document.getElementById("log");
const whoEl = document.getElementById("who");
function paintWho() { whoEl.innerHTML = who ? '<span class="ok">已登录</span> · ' + who : "未登录"; }
paintWho();

function esc(s) {
  return String(s).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
}

async function run(action) {
  logEl.innerHTML = '<span class="mut">执行中…</span>';
  const res = await fetch("/demo/run", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action, token})
  });
  const data = await res.json();
  if (data.token) { token = data.token; sessionStorage.setItem("eap_token", token); }
  if (data.who) { who = data.who; sessionStorage.setItem("eap_who", who); paintWho(); }
  const cls = data.ok ? "ok" : "bad";
  logEl.innerHTML =
    '<div class="step done"><b class="' + cls + '">' + esc(data.title) + '</b></div>' +
    '<pre>' + esc(data.detail) + '</pre>';
}
</script>
</body>
</html>
"""


class RunIn(BaseModel):
    action: str
    token: str = ""


def _rpc_call(order_no: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "ifs.order_status", "arguments": {"order_no": order_no}},
    }


@router.get("/demo", response_class=HTMLResponse)
async def demo_page() -> str:
    return PAGE


@router.post("/demo/run")
async def demo_run(body: RunIn, request: Request) -> dict:
    settings: Settings = request.app.state.settings
    auth_base = str(request.base_url).rstrip("/")
    ifs_base = settings.urls.ifs.rstrip("/")

    async with httpx.AsyncClient(timeout=15) as http:
        if body.action in ("login", "login_ext"):
            creds = (
                {"username": "planner", "password": "Planner@123"}
                if body.action == "login"
                else {"username": "supplier_demo", "password": "Supplier@123"}
            )
            r = await http.post(f"{auth_base}/v1/auth/login", json=creds)
            d = r.json()
            if r.status_code != 200:
                return {"ok": False, "title": f"登录失败 HTTP {r.status_code}", "detail": d}
            u = d["user"]
            token = d["access_token"]
            claims = token.split(".")[1]
            payload = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
            return {
                "ok": True,
                "token": token,
                "who": f"{u['username']} · {u['user_type']} · scope={u['data_scope'] or '全部'}",
                "title": f"登录成功 · {u['username']}（{u['user_type']}）",
                "detail": json.dumps(
                    {
                        "user": u,
                        "token_preview": token[:48] + "…",
                        "jwt_claims": {
                            k: payload[k] for k in ("sub", "user_type", "roles", "data_scope", "exp") if k in payload
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            }

        if body.action == "badpass":
            r = await http.post(f"{auth_base}/v1/auth/login", json={"username": "planner", "password": "wrong"})
            return {
                "ok": r.status_code == 401,
                "title": f"错误口令 → HTTP {r.status_code}（预期 401）",
                "detail": json.dumps(r.json(), ensure_ascii=False, indent=2),
            }

        if body.action == "notoken":
            r = await http.post(f"{ifs_base}/mcp", json=_rpc_call("PO202403210003"))
            return {
                "ok": r.status_code == 401,
                "title": f"无 token 调用 → HTTP {r.status_code}（预期 401）",
                "detail": json.dumps(r.json(), ensure_ascii=False, indent=2),
            }

        if body.action == "nobody":
            lr = await http.post(
                f"{auth_base}/v1/auth/login", json={"username": "nobody_demo", "password": "Nobody@123"}
            )
            if lr.status_code != 200:
                return {"ok": False, "title": "nobody_demo 账号不存在，请先运行 seed 脚本", "detail": lr.text}
            r = await http.post(
                f"{ifs_base}/mcp",
                json=_rpc_call("PO202403210003"),
                headers={"authorization": f"Bearer {lr.json()['access_token']}"},
            )
            return {
                "ok": r.status_code == 403,
                "title": f"无角色用户调用 → HTTP {r.status_code}（预期 403 无权限）",
                "detail": json.dumps(r.json(), ensure_ascii=False, indent=2),
            }

        if body.action in ("nb", "sz"):
            if not body.token:
                return {"ok": False, "title": "请先登录", "detail": "点击上方登录按钮"}
            order = "PO202403210003" if body.action == "nb" else "PR202403210001"
            r = await http.post(
                f"{ifs_base}/mcp", json=_rpc_call(order), headers={"authorization": f"Bearer {body.token}"}
            )
            d = r.json()
            payload = json.loads(d["result"]["content"][0]["text"]) if "result" in d else d
            if body.action == "nb":
                passed = payload.get("ok") is True
                title = f"{order} → 查询成功（在授权数据范围内）" if passed else f"{order} → 意外失败"
            else:
                passed = payload.get("ok") is False
                title = f"{order} → 被正确拦截（超出 data_scope）" if passed else f"{order} → 拦截失效！"
            return {
                "ok": passed,
                "title": title,
                "detail": json.dumps(
                    {"http_status": r.status_code, "mcp_result": payload}, ensure_ascii=False, indent=2
                ),
            }

    return {"ok": False, "title": f"未知动作: {body.action}", "detail": ""}
