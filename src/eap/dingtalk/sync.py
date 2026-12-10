"""把钉钉通讯录同步到平台用户表（幂等）。

三条不可妥协的规则：
  1. **按 dingtalk_user_id 幂等 upsert** —— 重跑不会造重复账号
  2. **不删人，只停用** —— 离职/调岗的人若直接删，他名下的会话、审计、用量归属就断了
  3. **不覆盖本地角色** —— 同步只管"人是否存在"，权限授予仍走平台 RBAC
     （否则每次同步都会把管理员手工调的权限冲掉）
"""

from __future__ import annotations

import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import (
    Department,
    DeptRoleMapping,
    DingTalkSyncLog,
    Role,
    User,
    UserDepartment,
    UserRole,
)
from eap.dingtalk.client import DingTalkClient, DingTalkDept, DingTalkUser

log = logging.getLogger(__name__)


@dataclass
class SyncResult:
    sync_id: str
    status: str = "running"
    depts: int = 0
    users_created: int = 0
    users_updated: int = 0
    users_disabled: int = 0
    roles_granted: int = 0
    roles_revoked: int = 0
    errors: list[str] = field(default_factory=list)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def as_dict(self) -> dict[str, Any]:
        return {
            "sync_id": self.sync_id,
            "status": self.status,
            "depts_synced": self.depts,
            "users_created": self.users_created,
            "users_updated": self.users_updated,
            "users_disabled": self.users_disabled,
            "roles_granted": self.roles_granted,
            "roles_revoked": self.roles_revoked,
            "errors": self.errors[:10],
            "started_at": self.started_at.isoformat(),
        }


async def collect_tree(
    client: DingTalkClient, root: str = "1"
) -> tuple[list[DingTalkDept], dict[str, list[DingTalkUser]]]:
    """BFS 拉全部门树 + 每个部门的成员。

    先收全部，再落库：中途失败不会留下"半棵树"。
    """
    depts: list[DingTalkDept] = []
    members: dict[str, list[DingTalkUser]] = {}
    seen: set[str] = set()

    # 根部门本身也算一个部门（名字通常是公司名），否则它名下的成员会被记成"根部门"
    root_detail = await client.dept_detail(root)
    if root_detail is not None and root_detail.name:
        depts.append(root_detail)

    queue = [root]
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        is_root = current == root
        try:
            subs = await client.sub_departments(current)
        except Exception as exc:
            # 根部门都读不到 = 凭据 / 网络 / 通讯录权限有问题，必须整体失败；
            # 子部门失败则容忍：某个部门没开权限不该让全公司同步不了
            if is_root:
                raise
            log.warning("读取部门 %s 的子部门失败：%s", current, exc)
            subs = []
        depts.extend(subs)
        try:
            members[current] = await client.users_in_dept(current)
        except Exception as exc:
            if is_root:
                raise
            log.warning("读取部门 %s 的成员失败：%s", current, exc)
            members[current] = []
        queue.extend(d.dept_id for d in subs)
    return depts, members


def _username_for(u: DingTalkUser) -> str:
    """登录名：优先工号，其次 userid。都能唯一定位，且不暴露手机号。"""
    base = (u.job_number or u.userid or "").strip()
    return base[:64] or f"dt_{uuid.uuid4().hex[:8]}"


async def sync(
    sm: async_sessionmaker[AsyncSession],
    client: DingTalkClient,
    *,
    triggered_by: str = "system",
    root_dept: str = "1",
    default_role: str = "viewer",
    disable_missing: bool = False,
) -> SyncResult:
    result = SyncResult(sync_id=uuid.uuid4().hex)

    async with sm() as session:
        session.add(DingTalkSyncLog(id=result.sync_id, triggered_by=triggered_by, status="running"))
        await session.commit()

    try:
        depts, members = await collect_tree(client, root_dept)

        # 部门 → 名称查表（建 path 用）
        name_by_id = {d.dept_id: d.name for d in depts}
        name_by_id.setdefault(root_dept, "根部门")

        async with sm() as session:
            # ---- 部门 ----
            for d in depts:
                row = await session.get(Department, d.dept_id)
                path = _build_path(d.dept_id, depts, name_by_id, root_dept)
                count = len(members.get(d.dept_id, []))
                if row is None:
                    session.add(
                        Department(
                            dept_id=d.dept_id,
                            parent_id=d.parent_id,
                            name=d.name,
                            path=path,
                            order_no=d.order_no,
                            member_count=count,
                        )
                    )
                else:
                    row.parent_id = d.parent_id
                    row.name = d.name
                    row.path = path
                    row.order_no = d.order_no
                    row.member_count = count
                    row.synced_at = datetime.now(UTC)
                result.depts += 1
            await session.commit()

            # ---- 用户（同一 userid 可能出现在多个部门）----
            merged: dict[str, DingTalkUser] = {}
            dept_of: dict[str, list[str]] = {}
            for dept_id, users in members.items():
                for u in users:
                    if not u.userid:
                        continue
                    merged.setdefault(u.userid, u)
                    # 部门归属以**用户自身的 dept_id_list** 为准。
                    # 钉钉根部门(1)的成员列表返回的是全公司的人，若按"从哪个部门查到"来归属，
                    # 所有人都会被记成根部门（公司名），真实部门就丢了。
                    real = [d for d in u.dept_ids if d]
                    if real:
                        for d in real:
                            if d not in dept_of.setdefault(u.userid, []):
                                dept_of[u.userid].append(d)
                    else:
                        dept_of.setdefault(u.userid, []).append(dept_id)

            default_role_row = (
                await session.execute(select(Role).where(Role.code == default_role))
            ).scalar_one_or_none()

            seen_user_ids: list[str] = []
            for userid, u in merged.items():
                row = (await session.execute(select(User).where(User.dingtalk_user_id == userid))).scalar_one_or_none()
                # 主部门取"最具体的"：跳过根部门（根部门只是全公司兜底）
                depts_of_user = dept_of.get(userid, [""])
                primary_dept = next((d for d in depts_of_user if d != str(root_dept)), depts_of_user[0])
                dept_name = name_by_id.get(primary_dept, "")

                if row is None:
                    uid = f"u_{uuid.uuid4().hex[:12]}"
                    session.add(
                        User(
                            id=uid,
                            user_type="dingtalk_employee",
                            username=await _unique_username(session, _username_for(u)),
                            display_name=u.name or userid,
                            password_hash=_random_password_hash(),  # 扫码登录，不用密码
                            dingtalk_user_id=userid,
                            department=dept_name,
                            contact_person=u.name or "",
                            mobile=u.mobile or "",
                            email=u.email or "",
                            data_scope="all",
                            status="active",
                            is_superuser=False,
                        )
                    )
                    await session.flush()
                    seen_user_ids.append(uid)
                    if default_role_row is not None:
                        session.add(UserRole(user_id=uid, role_id=default_role_row.id))
                    result.users_created += 1
                else:
                    row.display_name = u.name or row.display_name
                    row.department = dept_name or row.department
                    row.mobile = u.mobile or row.mobile
                    row.email = u.email or row.email
                    row.status = "active"  # 曾经被误停用的，回来就恢复
                    seen_user_ids.append(row.id)
                    result.users_updated += 1

                # 用户-部门关系重建（简单可靠，量级小）
                if seen_user_ids:
                    uid_for_dept = seen_user_ids[-1]
                    await session.execute(delete(UserDepartment).where(UserDepartment.user_id == uid_for_dept))
                    ordered = sorted(dept_of.get(userid, []), key=lambda d: (d == str(root_dept), d))
                    for i, dept_id in enumerate(ordered):
                        session.add(UserDepartment(user_id=uid_for_dept, dept_id=dept_id, is_primary=(i == 0)))
            await session.commit()

            # ---- 按部门映射授角色 ----
            granted, revoked = await _apply_dept_roles(session, user_ids=seen_user_ids, default_role=default_role)
            result.roles_granted = granted
            result.roles_revoked = revoked
            await session.commit()

            # ---- 钉钉里已经没有的人：停用而不是删除 ----
            # 两道保险：
            #   ① 默认不停用（disable_missing=False）—— 首次接入通讯录往往不全
            #   ② 即使开启，也绝不停用平台管理员 —— 否则一次同步能把运维锁在门外
            if seen_user_ids and disable_missing:
                stale = (
                    (
                        await session.execute(
                            select(User).where(
                                User.user_type == "dingtalk_employee",
                                User.status == "active",
                                User.id.notin_(seen_user_ids),
                                User.id.notin_(
                                    select(UserRole.user_id)
                                    .join(Role, Role.id == UserRole.role_id)
                                    .where(Role.code == "platform_admin")
                                ),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for row in stale:
                    row.status = "disabled"
                    row.token_version += 1  # 立刻失效已签发的 token
                    result.users_disabled += 1
                await session.commit()

        result.status = "ok"
    except Exception as exc:
        result.status = "failed"
        result.errors.append(str(exc)[:300])
        log.exception("钉钉同步失败")

    async with sm() as session:
        log_row = await session.get(DingTalkSyncLog, result.sync_id)
        if log_row is not None:
            log_row.status = result.status
            log_row.depts_synced = result.depts
            log_row.users_created = result.users_created
            log_row.users_updated = result.users_updated
            log_row.users_disabled = result.users_disabled
            log_row.error = "; ".join(result.errors)[:500]
            log_row.finished_at = datetime.now(UTC)
            await session.commit()

    log.info(
        "钉钉同步完成 status=%s 部门=%s 新建=%s 更新=%s 停用=%s",
        result.status,
        result.depts,
        result.users_created,
        result.users_updated,
        result.users_disabled,
    )
    return result


def _build_path(dept_id: str, depts: list[DingTalkDept], names: dict[str, str], root: str) -> str:
    """路径相对于根部门（根部门本身不写进 path）。

    例：root=1 时，平台组的 path 是 "IT 中心/平台组"，而不是 "根部门/IT 中心/平台组"。
    根部门的名字各家不一（有的叫公司全称），拼进去反而不可读。
    """
    parent_of = {d.dept_id: d.parent_id for d in depts}
    parts: list[str] = []
    cur = dept_id
    guard = 0
    while cur and guard < 32:
        if cur == root:
            break
        parts.append(names.get(cur, cur))
        cur = parent_of.get(cur, "")
        guard += 1
    return "/".join(reversed(parts)) or names.get(dept_id, dept_id)


async def _unique_username(session: AsyncSession, base: str) -> str:
    """登录名唯一：撞了就加后缀（重名/空工号是真实存在的）。"""
    candidate = base[:64]
    suffix = 1
    while True:
        exists = (await session.execute(select(User.id).where(User.username == candidate))).scalar_one_or_none()
        if exists is None:
            return candidate
        suffix += 1
        tail = f"_{suffix}"
        candidate = f"{base[: 64 - len(tail)]}{tail}"


def _random_password_hash() -> str:
    """钉钉用户不走密码登录，但仍要一个不可用的哈希占位。"""
    return f"!disabled-password!{secrets.token_hex(16)}"


async def _apply_dept_roles(
    session: AsyncSession,
    *,
    user_ids: list[str],
    default_role: str,
) -> tuple[int, int]:
    """按部门映射授角色，并回收「不再匹配」的自动角色。

    三条边界：
      1. 只管理 **source=dingtalk** 的授予，手工授予的角色永不动
      2. 默认角色始终保留（否则新人同步完会变成"无角色"）
      3. 映射带 include_children 时，人的**祖先部门**也算命中
    """
    maps = (await session.execute(select(DeptRoleMapping).where(DeptRoleMapping.enabled.is_(True)))).scalars().all()
    if not maps and not default_role:
        return (0, 0)

    # 部门 → 祖先链（含自身），用于 include_children 匹配
    dept_rows = (await session.execute(select(Department))).scalars().all()
    parent_of = {d.dept_id: d.parent_id for d in dept_rows}
    ancestors: dict[str, set[str]] = {}

    def chain(dept_id: str) -> set[str]:
        if dept_id in ancestors:
            return ancestors[dept_id]
        out: set[str] = set()
        cur = dept_id
        guard = 0
        while cur and guard < 32:
            out.add(cur)
            cur = parent_of.get(cur, "")
            guard += 1
        ancestors[dept_id] = out
        return out

    default_row = (
        (await session.execute(select(Role).where(Role.code == default_role))).scalar_one_or_none()
        if default_role
        else None
    )

    granted = revoked = 0
    # user_id → 该人的部门集合。dept_of 的键是钉钉 userid，这里用 User 行换算
    rows = (await session.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()
    user_depts: dict[str, set[str]] = {}
    for u in rows:
        depts = {
            link.dept_id
            for link in (await session.execute(select(UserDepartment).where(UserDepartment.user_id == u.id)))
            .scalars()
            .all()
        }
        user_depts[u.id] = set().union(*[chain(d) for d in depts]) if depts else set()

    for uid, depts in user_depts.items():
        desired: set[str] = set()
        if default_row is not None:
            desired.add(default_row.id)
        for m in maps:
            if m.dept_id in depts:
                desired.add(m.role_id)

        existing = {
            link.role_id: link
            for link in (await session.execute(select(UserRole).where(UserRole.user_id == uid))).scalars().all()
        }
        for role_id in desired:
            if role_id not in existing:
                session.add(UserRole(user_id=uid, role_id=role_id, source="dingtalk"))
                granted += 1
            elif existing[role_id].source == "dingtalk":
                pass
            else:
                continue  # 手工授予的，保持不动
        for role_id, link in existing.items():
            if link.source == "dingtalk" and role_id not in desired:
                await session.delete(link)
                revoked += 1
    return (granted, revoked)
