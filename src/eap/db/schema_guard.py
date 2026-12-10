"""启动期 schema 校验：库里的 alembic 版本必须等于代码里的 head。

为什么需要它（真实踩坑）：
    权限码（``admin:org:read`` 等）是 alembic 迁移**写进库**的。若部署顺序反了
    ——先重启服务、后跑迁移——代码已经在查新权限码，库里还没有这条记录。
    表现是"菜单在、按钮没了"，而且**不报错**：日志干净、测试全绿，
    排查方向会被带偏成"前端权限写错了"。

判定结果：
    ok            与代码 head 一致
    behind        库落后（最常见：忘了 upgrade）→ 严格模式拒绝启动
    ahead         库超前（回滚了代码没回滚库）→ 同样拒绝，旧代码不认识新结构
    uninitialized 库里有没 alembic_version 表（本地 create_all 建的空库）
    unknown       读不到 head（镜像里没带 alembic 目录）→ 放行，不阻塞

设计取舍：**默认放行、严格模式才拒启动**。校验本身出错（比如临时连不上库）
不应该让服务起不来——那是 /readyz 的职责，不是启动期的。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

if TYPE_CHECKING:  # 只为类型标注；alembic 到真正校验时才导入，别给服务启动加成本
    from alembic.script import ScriptDirectory

log = logging.getLogger(__name__)

State = Literal["ok", "behind", "ahead", "uninitialized", "unknown"]
Mode = Literal["off", "warn", "strict"]

_PROBLEM_STATES: frozenset[str] = frozenset({"behind", "ahead"})


@dataclass(frozen=True)
class SchemaStatus:
    state: State
    current: str | None
    head: str | None
    detail: str
    ok: bool

    def as_dict(self) -> dict:
        return {"state": self.state, "current": self.current, "head": self.head, "ok": self.ok}


def _repo_root() -> Path | None:
    """从本文件往上找带 alembic.ini 的目录。找不到返回 None（打包分发场景）。"""
    for parent in Path(__file__).resolve().parents:
        if (parent / "alembic.ini").is_file():
            return parent
    return None


@lru_cache(maxsize=1)
def _script() -> ScriptDirectory | None:
    """加载 alembic 迁移脚本目录。只在进程内加载一次。

    迁移目录在运行时不会变，而 /readyz 会被探针频繁调用（每 10 秒一次），
    每次重扫文件夹既浪费又容易在磁盘抖动时报错。
    """
    ini = os.environ.get("EAP_ALEMBIC_INI")
    root = Path(ini) if ini else _repo_root()
    if root is None:
        return None
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg_path = root if root.is_file() else root / "alembic.ini"
        if not cfg_path.is_file():
            return None
        cfg = Config(str(cfg_path))
        # script_location 在 alembic.ini 里通常是相对路径（=alembic），
        # 而进程的 cwd 未必是仓库根（服务可能从别处拉起），必须补成绝对路径。
        script_loc = Path(cfg.get_main_option("script_location") or "alembic")
        if not script_loc.is_absolute():
            script_loc = cfg_path.parent / script_loc
        cfg.set_main_option("script_location", str(script_loc))
        return ScriptDirectory.from_config(cfg)
    except Exception as exc:  # 迁移目录缺失/写坏了都不该影响服务启动
        log.warning("schema guard: 无法解析 alembic 迁移目录（%s）", exc)
        return None


@lru_cache(maxsize=1)
def expected_heads() -> tuple[str, ...]:
    """代码侧 head 版本号。多个 head（分支迁移未合并）会全部返回。"""
    script = _script()
    if script is None:
        return ()
    try:
        return tuple(sorted(script.get_heads()))
    except Exception:
        return ()


@lru_cache(maxsize=1)
def _known_revisions() -> frozenset[str]:
    """迁移历史里的全部 revision：用来区分"落后"和"版本对不上"。"""
    script = _script()
    if script is None:
        return frozenset()
    try:
        return frozenset(r.revision for r in script.walk_revisions())
    except Exception:
        return frozenset()


def _missing_version_table(exc: Exception) -> bool:
    """区分"表不存在"和"其它错误"。

    表不存在 = 还没迁移过（本地 create_all 的库就是这种），属于可解释状态；
    其它错误（连不上、权限不足）不该被误判成"落后"。
    """
    msg = str(exc).lower()
    if "alembic_version" not in msg:
        return False
    return any(k in msg for k in ("no such table", "doesn't exist", "does not exist", "not found"))


async def read_db_revision(engine: AsyncEngine) -> tuple[str | None, bool]:
    """返回 (版本号, 表是否存在)。版本号为 "" 表示表在但空。"""
    async with engine.connect() as conn:
        try:
            res = await conn.execute(text("SELECT version_num FROM alembic_version"))
        except Exception as exc:
            if _missing_version_table(exc):
                return None, False
            raise
        rows = res.fetchall()
    return (rows[0][0] if rows else ""), True


async def check_schema(engine: AsyncEngine, *, allow_uninitialized: bool = False) -> SchemaStatus:
    """比对库版本与代码 head。不抛异常（连不上库返回 unknown）。"""
    heads = expected_heads()
    if not heads:
        return SchemaStatus("unknown", None, None, "无法确定代码 head（缺 alembic 目录）", True)
    head = heads[0]
    try:
        current, has_table = await read_db_revision(engine)
    except Exception as exc:
        return SchemaStatus("unknown", None, head, f"读取库版本失败：{type(exc).__name__}", True)

    if not has_table:
        return SchemaStatus(
            "uninitialized",
            None,
            head,
            "库中无 alembic_version 表（从未迁移）",
            allow_uninitialized,
        )
    if current == head:
        return SchemaStatus("ok", current, head, "与代码 head 一致", True)

    if current in _known_revisions():
        detail = f"库落后：{current or '(空)'} → 需升到 {head}"
        return SchemaStatus("behind", current, head, detail, False)
    detail = f"库版本 {current} 不在代码迁移历史里（代码回滚了但库没回滚？）"
    return SchemaStatus("ahead", current, head, detail, False)


@lru_cache(maxsize=1)
def _known_revisions() -> frozenset[str]:
    """迁移历史里的全部 revision：用来区分"落后"和"版本对不上"。"""
    script = _script()
    if script is None:
        return frozenset()
    try:
        return frozenset(r.revision for r in script.walk_revisions())
    except Exception:
        return frozenset()


def log_status(status: SchemaStatus, *, service: str = "") -> None:
    """把判定结果写成一条可操作的日志。"""
    extra = {
        "extra_fields": {
            "service": service,
            "schema_state": status.state,
            "db_revision": status.current,
            "code_head": status.head,
        }
    }
    if status.state == "ok":
        return
    if status.ok:
        # 未初始化（本地 create_all）/ 未知（镜像裁剪）：调试级别，不刷屏
        log.debug("schema 状态：%s（%s）", status.state, status.detail)
        return
    log.critical(
        "数据库结构与代码不一致，%s。请先执行 `alembic upgrade head` 再重启服务"
        "（顺序反了会让权限码缺失，表现为菜单在、按钮消失）。",
        status.detail,
        extra=extra,
    )


async def startup_check(
    engine: AsyncEngine,
    *,
    mode: Mode = "warn",
    allow_uninitialized: bool = False,
    service: str = "",
) -> SchemaStatus:
    """启动期调用。严格模式下不一致直接抛错，让容器/守护进程立刻暴露问题。"""
    if mode == "off":
        return SchemaStatus("unknown", None, None, "校验已关闭", True)
    status = await check_schema(engine, allow_uninitialized=allow_uninitialized)
    log_status(status, service=service)
    if mode == "strict" and not status.ok:
        raise RuntimeError(
            f"schema 校验失败（{status.state}）：{status.detail}。部署顺序必须先 `alembic upgrade head`，再启动服务。"
        )
    return status
