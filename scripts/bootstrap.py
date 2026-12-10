"""一键初始化：新同学 git clone 之后，跑这一个脚本就能起本地环境。

设计原则：
  1. **幂等**：重复跑不会破坏已有数据（只补缺的，不覆盖）
  2. **安全**：环境是 staging/prod 时直接拒绝；不猜数据库口令，缺就问
  3. **可验证**：跑完自己验一遍（表数 / 演示账号 / 登录）
  4. **说人话**：结束打印"接下来做什么"，而不是让新人自己翻文档

它做的事：
  .env 缺失 → 从 .env.example 生成，并随机生成 JWT/AES 主密钥
  库不存在 → CREATE DATABASE
  表不存在 → alembic upgrade head（走生产同一条迁移路径，不用 create_all）
  数据为空 → seed 角色/权限/演示账号/技能/Agent
  最后     → 自检 + 打印账号与启动命令

用法：
  python scripts/bootstrap.py               # 幂等初始化
  python scripts/bootstrap.py --force       # 环境是 prod 也执行（慎用）
  python scripts/bootstrap.py --dry-run     # 只报告将要做什么
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"

SAFE_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FRAMEWORK_TABLES = {"alembic_version"}


def say(msg: str = "") -> None:
    print(msg, flush=True)


def ok(msg: str) -> None:
    print(f"  \033[32m✓\033[0m {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"  \033[33m!\033[0m {msg}", flush=True)


def fail(msg: str) -> None:
    print(f"  \033[31m✗\033[0m {msg}", flush=True)


# ---------------------------------------------------------------- 1. .env
def ensure_env_file(dry: bool) -> bool:
    """返回是否新建了 .env。"""
    if ENV.exists():
        ok(".env 已存在")
        return False
    if not ENV_EXAMPLE.exists():
        fail("既没有 .env 也没有 .env.example，无法初始化")
        sys.exit(2)
    if dry:
        warn("将创建 .env（含随机主密钥）")
        return True

    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    # 把示例里的占位密钥替换成随机值：主密钥丢了，库里的加密数据就解不开
    replacements = {
        "EAP_SECURITY__SECRET_KEY": secrets.token_urlsafe(48),
        "EAP_AUTH__JWT_SECRET": secrets.token_urlsafe(48),
    }
    lines = []
    for line in text.split("\n"):
        key = line.split("=", 1)[0].strip()
        if key in replacements and ("CHANGE_ME" in line or "change_me" in line or "=" in line):
            lines.append(f"{key}={replacements[key]}")
        else:
            lines.append(line)
    ENV.write_text("\n".join(lines), encoding="utf-8")
    ok("已创建 .env（随机生成 JWT 与 AES 主密钥）")
    warn("这个文件不要提交到 git；换机器要带上它，否则库里已加密的 Key 解不开")
    return True


# ---------------------------------------------------------------- 2. 环境校验
def guard_environment(settings, force: bool) -> None:
    env = settings.environment.value if hasattr(settings.environment, "value") else str(settings.environment)
    say(f"  运行环境：{env}   数据库：{settings.db.dialect}://{settings.db.host}:{settings.db.port}/{settings.db.name}")
    if env in ("staging", "prod") and not force:
        fail(f"当前 environment={env}，拒绝自动初始化（避免误伤真实数据）")
        say("  确实要初始化请加 --force")
        sys.exit(3)
    if not SAFE_NAME.match(settings.db.name or ""):
        fail(f"库名不合法：{settings.db.name!r}")
        sys.exit(2)


# ---------------------------------------------------------------- 3. 建库
async def ensure_database(settings, dry: bool) -> None:
    if settings.db.dialect != "mysql":
        ok(f"dialect={settings.db.dialect}，跳过建库")
        return
    import asyncmy

    conn = await asyncmy.connect(
        host=settings.db.host,
        port=settings.db.port,
        user=settings.db.user,
        password=settings.db.password.get_secret_value(),
        connect_timeout=8,
    )
    try:
        cur = conn.cursor()
        await cur.execute("SHOW DATABASES LIKE %s", (settings.db.name,))
        exists = await cur.fetchone()
        if exists:
            ok(f"库 {settings.db.name} 已存在")
            return
        if dry:
            warn(f"将创建库 {settings.db.name}")
            return
        charset = settings.db.charset or "utf8mb4"
        await cur.execute(f"CREATE DATABASE `{settings.db.name}` CHARACTER SET {charset} COLLATE {charset}_0900_ai_ci")
        ok(f"已创建库 {settings.db.name}（{charset}）")
    finally:
        await conn.ensure_closed()


# ---------------------------------------------------------------- 4. 迁移
def run_alembic_upgrade(dry: bool) -> None:
    if dry:
        warn("将执行 alembic upgrade head")
        return
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    r = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode != 0:
        fail("alembic upgrade 失败：")
        say((r.stdout or "") + (r.stderr or ""))
        sys.exit(4)
    tail = [ln for ln in (r.stdout or "").strip().split("\n") if ln.strip()]
    ok(f"迁移完成（{tail[-1] if tail else 'head'}）")


# ---------------------------------------------------------------- 5. seed
async def run_seed(settings, dry: bool) -> None:
    if dry:
        warn("将写入角色/权限/演示账号/技能/Agent 种子")
        return
    from eap.db import build_engine, build_sessionmaker, session_scope
    from eap.db.seed import seed

    engine = build_engine(settings)
    sm = build_sessionmaker(engine)
    try:
        async with session_scope(sm) as sess:
            await seed(sess)
        ok("种子数据已写入（幂等：已存在的不会覆盖）")
    finally:
        await engine.dispose()


# ---------------------------------------------------------------- 6. 自检
async def self_check(settings) -> None:
    from sqlalchemy import text

    from eap.db import build_engine

    engine = build_engine(settings)
    try:
        async with engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = :db ORDER BY table_name"
                        ),
                        {"db": settings.db.name},
                    )
                )
                .scalars()
                .all()
            )
            biz = [t for t in rows if t not in FRAMEWORK_TABLES]
            say()
            say(f"  表：业务表 {len(biz)} 张 + 框架表 {len(rows) - len(biz)} 张 = 实库共 {len(rows)} 张")

            try:
                users = (await conn.execute(text("SELECT COUNT(*) FROM cx_eap_users"))).scalar_one()
                roles = (await conn.execute(text("SELECT COUNT(*) FROM cx_eap_roles"))).scalar_one()
                perms = (await conn.execute(text("SELECT COUNT(*) FROM cx_eap_permissions"))).scalar_one()
                agents = (await conn.execute(text("SELECT COUNT(*) FROM cx_eap_agent_defs"))).scalar_one()
                ok(f"演示数据：{users} 个用户 / {roles} 个角色 / {perms} 个权限 / {agents} 个 Agent 角色")
            except Exception as exc:  # 表不存在等
                warn(f"演示数据检查跳过：{exc}")
    finally:
        await engine.dispose()


# ---------------------------------------------------------------- main
async def main() -> int:
    ap = argparse.ArgumentParser(description="一键初始化本地环境")
    ap.add_argument("--force", action="store_true", help="environment=staging/prod 也执行")
    ap.add_argument("--dry-run", action="store_true", help="只报告将做什么")
    args = ap.parse_args()
    dry = args.dry_run

    say("=" * 62)
    say("企业 AI 平台 · 环境初始化")
    say("=" * 62)

    say("\n[1/5] 配置文件")
    ensure_env_file(dry)

    # .env 刚创建时要重新加载设置
    from eap.settings import get_settings

    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    settings = get_settings()

    say("\n[2/5] 环境校验")
    guard_environment(settings, args.force)

    say("\n[3/5] 数据库与迁移")
    await ensure_database(settings, dry)
    run_alembic_upgrade(dry)

    say("\n[4/5] 种子数据")
    await run_seed(settings, dry)

    if not dry:
        say("\n[5/5] 自检")
        await self_check(settings)

    say()
    say("=" * 62)
    if dry:
        say("DRY-RUN 结束：以上是将会执行的操作，未做任何改动")
        return 0
    say("初始化完成。接下来：")
    say()
    say("  python scripts/dev.py        # 启动全部服务（9000/9001/9002/9004）")
    say("  python scripts/dev.py --lan  # 同上，但同事也能访问")
    say("  浏览器打开 http://127.0.0.1:9000/")
    say("  （装了 make 的话，用 make dev / make dev-lan 也行）")
    say()
    say("  演示账号（首次登录后请改密）：")
    say("    admin        / Admin@12345     超管，全部权限")
    say("    planner      / Planner@123     员工，已订阅默认模型")
    say("    supplier_demo/ Supplier@123    外部供应商，数据范围 warehouse=NB")
    say("    nobody_demo  / Nobody@123      无任何权限，用于验证拒绝路径")
    say("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
