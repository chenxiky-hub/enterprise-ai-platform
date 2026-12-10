"""临时假服务：对所有请求返回 302 到 SSO 登录页。

用于验证平台能否正确识别"被 SSO/权限过滤器拦截"这类问题
（而不是笼统地报"离线"）。

启动：python scripts/mock_sso_redirect.py 8083
"""

from __future__ import annotations

import sys

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse

app = FastAPI()

SSO = "http://120.76.129.234:8081/sso/server/login?platformCode=ruoyi"


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def redirect_everything(path: str, request: Request) -> RedirectResponse:
    return RedirectResponse(url=SSO, status_code=302)


if __name__ == "__main__":
    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8083
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
