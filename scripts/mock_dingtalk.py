"""假钉钉服务：本地联调通讯录同步，不需要真实 appKey/appSecret。

用法：
    PYTHONPATH=src ./.venv/Scripts/python.exe -m uvicorn scripts.mock_dingtalk:app \
        --host 127.0.0.1 --port 9200

然后在 .env 里指过去：
    EAP_DINGTALK__ENABLED=true
    EAP_DINGTALK__APP_KEY=mock-key
    EAP_DINGTALK__APP_SECRET=mock-secret
    EAP_DINGTALK__BASE_URL=http://127.0.0.1:9200

造的数据：一个三级部门树 + 6 个人（含 1 个同时在两个部门的）。
"""

from __future__ import annotations

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="mock-dingtalk")

DEPTS = {
    "1": {"dept_id": 1, "parent_id": 0, "name": "示例科技", "order": 0},
    "100": {"dept_id": 100, "parent_id": 1, "name": "IT 中心", "order": 1},
    "110": {"dept_id": 110, "parent_id": 100, "name": "平台组", "order": 1},
    "120": {"dept_id": 120, "parent_id": 100, "name": "应用组", "order": 2},
    "200": {"dept_id": 200, "parent_id": 1, "name": "采购部", "order": 2},
}

USERS = {
    "1001": {
        "userid": "1001",
        "name": "吴传榜",
        "mobile": "13800000001",
        "email": "wcb@example.com",
        "title": "IT 负责人",
        "job_number": "S0001",
        "dept_id_list": [100, 110],
    },
    "1002": {
        "userid": "1002",
        "name": "林小雨",
        "mobile": "13800000002",
        "email": "linxy@example.com",
        "title": "平台工程师",
        "job_number": "S0002",
        "dept_id_list": [110],
    },
    "1003": {
        "userid": "1003",
        "name": "陈默",
        "mobile": "13800000003",
        "email": "chenmo@example.com",
        "title": "应用工程师",
        "job_number": "S0003",
        "dept_id_list": [120],
    },
    "1004": {
        "userid": "1004",
        "name": "赵一鸣",
        "mobile": "13800000004",
        "email": "zhaoym@example.com",
        "title": "采购经理",
        "job_number": "S0004",
        "dept_id_list": [200],
    },
    "1005": {
        "userid": "1005",
        "name": "周可",
        "mobile": "13800000005",
        "email": "zhouke@example.com",
        "title": "采购专员",
        "job_number": "S0005",
        "dept_id_list": [200],
    },
    "1006": {
        "userid": "1006",
        "name": "孙悦",
        "mobile": "13800000006",
        "email": "sunyue@example.com",
        "title": "实习生",
        "job_number": "",  # 故意没有工号，验证用户名兜底
        "dept_id_list": [110],
    },
}

# 成员归属（部门 → userid 列表），一人可出现在多个部门
MEMBERS = {dept: [u for u, v in USERS.items() if int(dept) in v["dept_id_list"]] for dept in DEPTS}

STATE = {"token_calls": 0, "requests": []}


@app.get("/gettoken")
async def gettoken(appkey: str = "", appsecret: str = "") -> dict:
    if not appkey or not appsecret:
        return {"errcode": 40001, "errmsg": "缺少 appkey/appsecret"}
    STATE["token_calls"] += 1
    return {"errcode": 0, "errmsg": "ok", "access_token": "mock-access-token", "expires_in": 7200}


def _check(request: Request) -> JSONResponse | None:
    if request.query_params.get("access_token") != "mock-access-token":
        return JSONResponse({"errcode": 40014, "errmsg": "不合法的 access_token"})
    return None


@app.post("/topapi/v2/department/listsub")
async def listsub(request: Request) -> dict:
    body = await request.json()
    dept_id = str(body.get("dept_id"))
    subs = [d for d in DEPTS.values() if str(d["parent_id"]) == dept_id]
    return {
        "errcode": 0,
        "result": [
            {"dept_id": d["dept_id"], "parent_id": d["parent_id"], "name": d["name"], "order": d["order"]} for d in subs
        ],
    }


@app.post("/topapi/v2/department/get")
async def dept_get(request: Request, access_token: str = Query(default="")) -> dict:
    if access_token != "mock-access-token":
        return {"errcode": 40014, "errmsg": "不合法的 access_token"}
    body = await request.json()
    d = DEPTS.get(str(body.get("dept_id")))
    if d is None:
        return {"errcode": 60003, "errmsg": "部门不存在"}
    return {
        "errcode": 0,
        "result": {"dept_id": d["dept_id"], "parent_id": d["parent_id"], "name": d["name"], "order": d["order"]},
    }


@app.post("/topapi/v2/user/list")
async def user_list(request: Request, access_token: str = Query(default="")) -> dict:
    if access_token != "mock-access-token":
        return {"errcode": 40014, "errmsg": "不合法的 access_token"}
    body = await request.json()
    dept_id = str(body.get("dept_id"))
    cursor = int(body.get("cursor", 0))
    size = int(body.get("size", 100))
    ids = MEMBERS.get(dept_id, [])
    page = ids[cursor : cursor + size]
    has_more = cursor + size < len(ids)
    return {
        "errcode": 0,
        "result": {
            "list": [
                {
                    "userid": USERS[u]["userid"],
                    "name": USERS[u]["name"],
                    "mobile": USERS[u]["mobile"],
                    "email": USERS[u]["email"],
                    "title": USERS[u]["title"],
                    "job_number": USERS[u]["job_number"],
                    "dept_id_list": USERS[u]["dept_id_list"],
                }
                for u in page
            ],
            "has_more": has_more,
            "next_cursor": cursor + size if has_more else 0,
        },
    }


@app.post("/topapi/v2/user/get")
async def user_get(request: Request, access_token: str = Query(default="")) -> dict:
    if access_token != "mock-access-token":
        return {"errcode": 40014, "errmsg": "不合法的 access_token"}
    body = await request.json()
    u = USERS.get(str(body.get("userid")))
    if u is None:
        return {"errcode": 60121, "errmsg": "找不到该用户"}
    return {"errcode": 0, "result": u}


@app.post("/topapi/v2/user/getbymobile")
async def user_by_mobile(request: Request, access_token: str = Query(default="")) -> dict:
    if access_token != "mock-access-token":
        return {"errcode": 40014, "errmsg": "不合法的 access_token"}
    body = await request.json()
    mobile = str(body.get("mobile"))
    for u in USERS.values():
        if u["mobile"] == mobile:
            return {"errcode": 0, "result": {"userid": u["userid"], "name": u["name"]}}
    return {"errcode": 60121, "errmsg": "找不到该手机号对应的用户"}


@app.get("/mock/state")
async def state() -> dict:
    """联调辅助：确认 token 只取了一次（验证缓存生效）。"""
    return STATE
