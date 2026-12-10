"""人工卡点（human-in-the-loop）的持久化底座。

为什么用 LangGraph 原生 interrupt + 持久 checkpointer，而不是"挂起后回放"：
    回放的语义是"把上游再算一遍"，不是"从卡点继续"：
      · 审批可能等几小时甚至几天，期间服务会重启 —— 内存 checkpointer 全丢
      · 回放要重新调模型/工具，既慢又可能拿到不同的数据（结论不可复现）
    interrupt 把图状态写进 checkpointer，恢复时从那个节点继续，
    完成的节点不会重跑 —— 这才是"卡点"应有的语义。

为什么用 SQLite 而不是 MySQL：
    LangGraph 官方 checkpointer 支持 sqlite/postgres；MySQL 没有官方实现，
    自己写一个等于维护一个状态序列化协议（出问题最难查）。
    SQLite 单文件放在 data/ 下，随项目备份即可；换来的是"零自研状态机"。
    代价：多一个存储（运维要知道它存在）。这个取舍写在 docs/FLOWS.md 里。
"""

from __future__ import annotations

from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

ROOT = Path(__file__).resolve().parent.parent.parent.parent
CKPT_DIR = ROOT / "data"
CKPT_FILE = CKPT_DIR / "flow-checkpoints.sqlite"

_saver: AsyncSqliteSaver | None = None
_cm: object | None = None


async def get_checkpointer() -> AsyncSqliteSaver:
    """进程内单例。

    坑：from_conn_string() 返回的是**异步上下文管理器**（asynccontextmanager），
    只留住它 yield 出来的 saver、不留住 CM 本身，CM 会被回收并关闭底层连接，
    之后任何 aget_tuple 都会报 "Connection closed"（真机踩过）。
    """
    global _saver, _cm
    if _saver is None:
        CKPT_DIR.mkdir(parents=True, exist_ok=True)
        _cm = AsyncSqliteSaver.from_conn_string(str(CKPT_FILE))
        _saver = await _cm.__aenter__()  # type: ignore[attr-defined]
    return _saver


async def close_checkpointer() -> None:
    global _saver, _cm
    if _cm is not None:
        await _cm.__aexit__(None, None, None)  # type: ignore[attr-defined]
    _saver = None
    _cm = None


def thread_config(run_id: str) -> dict:
    """一次运行 = 一个 thread。审批后恢复用同一个 thread_id。"""
    return {"configurable": {"thread_id": run_id}}
