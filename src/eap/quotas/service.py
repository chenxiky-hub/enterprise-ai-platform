"""配额与成本告警。

两级同时生效，谁先超谁拦：
  * **厂商级**（scope=vendor）：公司统一的厂商额度，所有人共用
  * **个人级**（scope=user）  ：一个人本期总量，跨厂商合并

判定口径：
  * 用 **token** 做主口径（上游一定返回的事实），金额只做展示/告警
  * 周期是 UTC 自然日 / 自然月，与 llm_usage.created_at 一致
  * `token_limit=0` 表示不限制（规则存在只为告警）

为什么不做"预扣"：
  先扣后调会在上游失败时留下幽灵用量。这里用「调用前查已用量」——
  极端并发下可能略微超一点，但不会误拒，也不会凭空记账。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import Department, LlmUsage, ModelEntry, QuotaAlert, QuotaRule, UserDepartment
from eap.errors import QuotaExceeded

log = logging.getLogger(__name__)

SCOPE_VENDOR = "vendor"
SCOPE_USER = "user"
SCOPE_APP = "app"  # 应用级：一个业务系统本期用量上限（B 路线）
SCOPE_DEPT = "dept"  # 部门级：本期金额预算（只告警不拦截）

_LABELS = {SCOPE_VENDOR: "厂商", SCOPE_USER: "个人", SCOPE_APP: "应用", SCOPE_DEPT: "部门"}
PERIODS = ("day", "month")


def period_key(period: str, now: datetime | None = None) -> str:
    """周期标识：日=2026-10-24，月=2026-10。"""
    now = now or datetime.now(UTC)
    if period == "month":
        return f"{now.year:04d}-{now.month:02d}"
    return f"{now.year:04d}-{now.month:02d}-{now.day:02d}"


def period_start(period: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    if period == "month":
        return datetime(now.year, now.month, 1, tzinfo=UTC)
    return datetime(now.year, now.month, now.day, tzinfo=UTC)


async def used_tokens(
    session: AsyncSession,
    *,
    scope: str,
    scope_id: str,
    period: str,
    now: datetime | None = None,
) -> int:
    """本期已用量。

    刻意只收原始值（不收 ORM 对象）：调用方常在 commit 之后统计，
    而 commit 之后访问 ORM 属性会触发隐式 IO，在 async 下直接报 MissingGreenlet。
    """
    start = period_start(period, now)
    stmt = select(func.coalesce(func.sum(LlmUsage.total_tokens), 0)).where(LlmUsage.created_at >= start)
    if scope == SCOPE_VENDOR:
        stmt = stmt.where(LlmUsage.vendor == scope_id)
    elif scope == SCOPE_APP:
        stmt = stmt.where(LlmUsage.app_id == scope_id)
    elif scope == SCOPE_DEPT:
        members = await dept_members(session, scope_id)
        if not members:
            return 0
        stmt = stmt.where(LlmUsage.user_id.in_(members))
    else:
        stmt = stmt.where(LlmUsage.user_id == scope_id)
    return int((await session.execute(stmt)).scalar_one() or 0)


async def dept_members(session: AsyncSession, dept_id: str) -> list[str]:
    """部门成员（按**主部门**归属）。

    一人多部门时只算主部门：否则同一笔花费会在两个部门的预算里各算一次，
    账单加总会超过平台总花费——这种"看起来多花了钱"的假象最难解释。
    """
    rows = (
        (
            await session.execute(
                select(UserDepartment.user_id).where(
                    UserDepartment.dept_id == dept_id, UserDepartment.is_primary.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def primary_dept(session: AsyncSession, user_id: str) -> str:
    """用户的主部门 ID；没有主部门时退回任意一个所属部门，都没有返回空串。"""
    row = (
        await session.execute(
            select(UserDepartment.dept_id)
            .where(UserDepartment.user_id == user_id)
            .order_by(UserDepartment.is_primary.desc(), UserDepartment.dept_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    return str(row or "")


async def used_cost(
    session: AsyncSession,
    *,
    scope: str,
    scope_id: str,
    period: str,
    now: datetime | None = None,
) -> float:
    """本期已花金额（元）。金额来自 llm_usage.cost，即写入时按当时单价结算的事实。"""
    start = period_start(period, now)
    stmt = select(func.coalesce(func.sum(LlmUsage.cost), 0)).where(LlmUsage.created_at >= start)
    if scope == SCOPE_DEPT:
        members = await dept_members(session, scope_id)
        if not members:
            return 0.0
        stmt = stmt.where(LlmUsage.user_id.in_(members))
    elif scope == SCOPE_VENDOR:
        stmt = stmt.where(LlmUsage.vendor == scope_id)
    elif scope == SCOPE_APP:
        stmt = stmt.where(LlmUsage.app_id == scope_id)
    else:
        stmt = stmt.where(LlmUsage.user_id == scope_id)
    return round(float((await session.execute(stmt)).scalar_one() or 0), 4)


async def _rules_for(
    session: AsyncSession,
    *,
    user_id: str,
    vendor_id: str,
    app_id: str = "",
    extra_scopes: tuple[tuple[str, str], ...] = (),
) -> list[QuotaRule]:
    cond = ((QuotaRule.scope == SCOPE_VENDOR) & (QuotaRule.scope_id == vendor_id)) | (
        (QuotaRule.scope == SCOPE_USER) & (QuotaRule.scope_id == user_id)
    )
    if app_id:
        cond = cond | ((QuotaRule.scope == SCOPE_APP) & (QuotaRule.scope_id == app_id))
    dept_id = await primary_dept(session, user_id) if user_id else ""
    if dept_id:
        cond = cond | ((QuotaRule.scope == SCOPE_DEPT) & (QuotaRule.scope_id == dept_id))
    # 管理端刚建/改了某条规则时，调用方没有 user_id 可推部门，直接点名评估它
    for scope, scope_id in extra_scopes:
        cond = cond | ((QuotaRule.scope == scope) & (QuotaRule.scope_id == scope_id))
    rows = (await session.execute(select(QuotaRule).where(QuotaRule.enabled.is_(True), cond))).scalars().all()
    # 判定顺序：厂商（公司额度最硬）→ 应用（系统级，比个人更该先拦）→ 个人 → 部门（只告警，排最后）
    order = {SCOPE_VENDOR: 0, SCOPE_APP: 1, SCOPE_USER: 2, SCOPE_DEPT: 3}
    return sorted(rows, key=lambda r: order.get(r.scope, 9))


async def check(
    session: AsyncSession,
    *,
    user_id: str,
    vendor_id: str,
    app_id: str = "",
    now: datetime | None = None,
) -> None:
    """调用前检查。超限抛 QuotaExceeded（不会被当成 500）。"""
    for rule in await _rules_for(session, user_id=user_id, vendor_id=vendor_id, app_id=app_id):
        if rule.token_limit <= 0:
            continue
        used = await used_tokens(session, scope=rule.scope, scope_id=rule.scope_id, period=rule.period, now=now)
        if used >= rule.token_limit:
            raise QuotaExceeded(
                f"{_LABELS.get(rule.scope, rule.scope)}本{'月' if rule.period == 'month' else '日'}"
                f"额度已用完（{used}/{rule.token_limit} tokens）",
                details={
                    "scope": rule.scope,
                    "scope_id": rule.scope_id,
                    "period": rule.period,
                    "used": used,
                    "limit": rule.token_limit,
                    "hint": "联系管理员调整额度，或等下一个周期",
                },
            )


async def _record_alert(
    session: AsyncSession,
    *,
    rule_id: str,
    scope: str,
    scope_id: str,
    pkey: str,
    pct: int,
    level: str,
    used_tokens: int = 0,
    limit_tokens: int = 0,
    used_cost: float = 0.0,
    limit_cost: float = 0.0,
) -> bool:
    """落一条配额告警。同一规则同一周期同一阈值已存在时返回 False（幂等）。"""
    session.add(
        QuotaAlert(
            id=f"qa_{pkey}_{rule_id[:8]}_{pct}",
            rule_id=rule_id,
            scope=scope,
            scope_id=scope_id,
            period_key=pkey,
            threshold_pct=pct,
            used_tokens=used_tokens,
            limit_tokens=limit_tokens,
            used_cost=used_cost,
            limit_cost=limit_cost,
            level=level,
        )
    )
    try:
        await session.commit()
        return True
    except IntegrityError:
        await session.rollback()  # 同一周期同阈值已报过，忽略
        return False


async def _notify_budget(*, dept_name: str, pkey: str, used: float, limit: float, pct: int) -> None:
    """预算告警推钉钉（没配机器人就只落库，绝不因推送失败影响记账）。"""
    from eap.dingtalk.webhook import send_markdown

    over = "已超预算" if used >= limit else "接近预算"
    text = (
        f"### 部门预算{over}：{dept_name}\n\n"
        f"- 周期：{pkey}\n"
        f"- 已用：**¥{used:,.2f}** / 预算 ¥{limit:,.2f}（{used / limit * 100:.1f}%）\n"
        f"- 触发阈值：{pct}%\n\n"
        f"预算超支**不会自动拦截调用**（防止把成本问题变成业务事故）。\n"
        f"查看明细：平台 → 用量 → 成本账单。"
    )
    try:
        await send_markdown(f"部门预算告警：{dept_name}", text)
    except Exception:
        log.exception("预算告警推送失败 dept=%s（事件已落库）", dept_name)


async def evaluate_alerts(
    sm: async_sessionmaker[AsyncSession],
    *,
    user_id: str,
    vendor_id: str,
    app_id: str = "",
    extra_scopes: tuple[tuple[str, str], ...] = (),
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """记录用量之后调用：达到阈值就落告警（同一周期同一阈值只落一次）。

    两类规则都在这里评估：
      * token 额度（vendor/app/user）→ 达阈值告警，达 100% 时调用侧会 429 拦截
      * 金额预算（dept）→ 达阈值告警 + 推钉钉，**不拦截**
    """
    created: list[dict[str, Any]] = []
    async with sm() as session:
        rules = await _rules_for(
            session, user_id=user_id, vendor_id=vendor_id, app_id=app_id, extra_scopes=extra_scopes
        )
        for rule in rules:
            # 先取快照：commit 之后访问 ORM 属性会触发隐式 IO（MissingGreenlet）
            rule_id, scope, scope_id = rule.id, rule.scope, rule.scope_id
            token_limit, cost_limit = rule.token_limit, rule.cost_limit
            period, raw_pcts = rule.period, rule.alert_pcts
            if token_limit <= 0 and cost_limit <= 0:
                continue
            try:
                pcts = sorted({int(p) for p in json.loads(raw_pcts or "[80,100]")})
            except ValueError:
                pcts = [80, 100]
            pkey = period_key(period, now)

            if token_limit > 0:
                used = await used_tokens(session, scope=scope, scope_id=scope_id, period=period, now=now)
                for pct in pcts:
                    if used * 100 < token_limit * pct:
                        continue
                    if await _record_alert(
                        session,
                        rule_id=rule_id,
                        scope=scope,
                        scope_id=scope_id,
                        pkey=pkey,
                        pct=pct,
                        level="block" if pct >= 100 else "warn",
                        used_tokens=used,
                        limit_tokens=token_limit,
                    ):
                        created.append(
                            {
                                "id": f"qa_{pkey}_{rule_id[:8]}_{pct}",
                                "kind": "token",
                                "scope": scope,
                                "scope_id": scope_id,
                                "threshold_pct": pct,
                                "used": used,
                                "limit": token_limit,
                            }
                        )
                        log.warning(
                            "配额告警 scope=%s id=%s 阈值=%s%% 用量=%s/%s",
                            scope,
                            scope_id,
                            pct,
                            used,
                            token_limit,
                        )

            if cost_limit > 0:
                spent = await used_cost(session, scope=scope, scope_id=scope_id, period=period, now=now)
                for pct in pcts:
                    if spent * 100 < cost_limit * pct:
                        continue
                    if not await _record_alert(
                        session,
                        rule_id=rule_id,
                        scope=scope,
                        scope_id=scope_id,
                        pkey=pkey,
                        pct=pct,
                        level="budget" if pct >= 100 else "warn",
                        used_cost=spent,
                        limit_cost=cost_limit,
                    ):
                        continue
                    created.append(
                        {
                            "id": f"qa_{pkey}_{rule_id[:8]}_{pct}",
                            "kind": "cost",
                            "scope": scope,
                            "scope_id": scope_id,
                            "threshold_pct": pct,
                            "used_cost": spent,
                            "limit_cost": cost_limit,
                        }
                    )
                    log.warning(
                        "预算告警 scope=%s id=%s 阈值=%s%% 已用=%.2f/%.2f 元",
                        scope,
                        scope_id,
                        pct,
                        spent,
                        cost_limit,
                    )
                    if scope == SCOPE_DEPT:
                        dept_name = (
                            await session.execute(select(Department.name).where(Department.dept_id == scope_id))
                        ).scalar_one_or_none() or scope_id
                        await _notify_budget(dept_name=dept_name, pkey=pkey, used=spent, limit=cost_limit, pct=pct)
    return created


async def estimate_cost(
    session: AsyncSession, *, since: datetime, user_id: str = "", vendor: str = "", app_id: str = ""
) -> float:
    """按模型目录里的价格估算金额（元）。没配价格的模型按 0 计。"""
    stmt = (
        select(
            func.coalesce(
                func.sum(
                    LlmUsage.prompt_tokens * ModelEntry.price_in_per_m
                    + LlmUsage.completion_tokens * ModelEntry.price_out_per_m
                ),
                0,
            )
        )
        .select_from(LlmUsage)
        .join(ModelEntry, ModelEntry.id == LlmUsage.model_id, isouter=True)
        .where(LlmUsage.created_at >= since)
    )
    if user_id:
        stmt = stmt.where(LlmUsage.user_id == user_id)
    if vendor:
        stmt = stmt.where(LlmUsage.vendor == vendor)
    if app_id:
        stmt = stmt.where(LlmUsage.app_id == app_id)
    return round(float((await session.execute(stmt)).scalar_one() or 0) / 1_000_000, 4)
