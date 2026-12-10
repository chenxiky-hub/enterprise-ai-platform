"""应用工厂 lifespan 契约回归。

背景故障：extra_lifespan 传入了已装饰的 @asynccontextmanager 函数，
工厂里又包一层 asynccontextmanager，双重包装导致网关启动即崩
（TypeError: '_AsyncGeneratorContextManager' object is not an async iterator）。
集成测试用 ASGITransport 不跑 lifespan，所以没拦住——必须真启动一次。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from tests.conftest import make_settings

S = make_settings(db={"auto_create": True}, auth={"mode": "disabled"})


def _app(extra_lifespan) -> object:
    from eap.app_factory import create_service_app

    return create_service_app(
        service_name="test",
        title="t",
        settings=S,
        enable_db=False,
        extra_lifespan=extra_lifespan,
    )


@pytest.mark.parametrize("decorated", [False, True])
async def test_extra_lifespan_runs_and_teardown(decorated: bool, tmp_path) -> None:
    events: list[str] = []

    async def raw(app: object) -> AsyncIterator[None]:
        events.append("enter")
        yield
        events.append("exit")

    if decorated:
        extra = asynccontextmanager(raw)
    else:
        extra = raw

    app = _app(extra)
    # 直接驱动 lifespan（ASGITransport 不执行 lifespan——这正是当初漏掉该 bug 的原因）
    async with app.router.lifespan_context(app):
        pass
    assert events == ["enter", "exit"]
