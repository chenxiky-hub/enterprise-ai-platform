"""新建用户 / 重置密码（管理员侧）。

三种主体分开处理，因为必填字段本来就不同：

| user_type | 谁 | 必填 | 建议 |
|---|---|---|---|
| `dingtalk_employee` | 钉钉在职员工 | dingtalk_user_id | **优先用同步**，手建会和同步打架 |
| `external` | 供应商 / 外部合作方 | 公司名 | 建议填手机号 + 有效期数据范围 |
| `local` | 本地服务账号 / 测试号 | 账号 + 口令 | 没有钉钉的岗位、CI 账号 |

两条硬规则：
  1. **初始口令必须强制改**（`must_change_password=True`）——
     管理员知道口令，就等于他能一直冒充这个人
  2. **新建账号默认没有角色** —— 不默认给 viewer，
     否则外部供应商一建出来就能看到工具清单
"""

from __future__ import annotations

import logging
import secrets
import string

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import Role, User, UserRole
from eap.errors import Conflict, InvalidRequest, NotFound
from eap.observability.audit_db import record as record_audit
from eap.security import Identity
from eap.security.passwords import hash_password
from eap.security.rbac import require_permission

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["users"])


def _random_password() -> str:
    """16 位初始口令，去掉易混字符 0/O/1/l/I。"""
    alphabet = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    return "".join(secrets.choice(alphabet) for _ in range(16))


class UserCreate(BaseModel):
    user_type: str = Field(pattern="^(dingtalk_employee|external|local)$")
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    display_name: str = Field(min_length=1, max_length=64)
    password: str = Field(default="", max_length=128)
    mobile: str = Field(default="", max_length=32)
    email: str = Field(default="", max_length=128)
    department: str = Field(default="", max_length=128)

    dingtalk_user_id: str = Field(default="", max_length=64)
    company_name: str = Field(default="", max_length=128)

    data_scope: str = Field(default="", max_length=128)
    role_ids: list[str] = Field(default_factory=list)

    @field_validator("username")
    @classmethod
    def _normalize(cls, v: str) -> str:
        return v.strip().lower()


@router.post("/admin/users")
async def create_user(
    body: UserCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:user:write")),
) -> dict:
    # ---- 按类型校验必填（与 CHECK 约束一一对应，提示要能直接看懂）----
    if body.user_type == "dingtalk_employee" and not body.dingtalk_user_id.strip():
        raise InvalidRequest("钉钉员工必须填钉钉 userid。如果要建的是没有钉钉的账号，请把类型选成「本地账号」。")
    if body.user_type == "external" and not body.company_name.strip():
        raise InvalidRequest("外部用户必须填所属公司名称")

    # ---- 唯一性 ----
    dup = (await session.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if dup is not None:
        raise Conflict(f"账号已存在：{body.username}", details={"user_id": dup.id})
    if body.mobile.strip():
        m = (await session.execute(select(User).where(User.mobile == body.mobile.strip()))).scalar_one_or_none()
        if m is not None:
            raise Conflict(f"手机号已被账号 {m.username} 使用")
    if body.user_type == "dingtalk_employee":
        d = (
            await session.execute(select(User).where(User.dingtalk_user_id == body.dingtalk_user_id.strip()))
        ).scalar_one_or_none()
        if d is not None:
            raise Conflict(f"该钉钉账号已绑定到 {d.username}", details={"user_id": d.id})

    # ---- 口令：不填就随机生成；无论如何强制首登改密 ----
    plain = body.password.strip() or _random_password()
    if len(plain) < 8:
        raise InvalidRequest("初始口令至少 8 位")

    # 角色先校验，再落库（避免建出没有角色的半成品）
    valid_roles: set[str] = set()
    if body.role_ids:
        wanted = set(body.role_ids)
        valid_roles = {r.id for r in (await session.execute(select(Role).where(Role.id.in_(wanted)))).scalars().all()}
        if wanted - valid_roles:
            raise InvalidRequest(f"角色不存在：{sorted(wanted - valid_roles)}")

    user = User(
        id=f"u_{secrets.token_hex(8)}",
        user_type=body.user_type,
        username=body.username,
        display_name=body.display_name.strip(),
        password_hash=hash_password(plain),
        must_change_password=True,
        mobile=body.mobile.strip(),
        email=body.email.strip(),
        department=body.department.strip(),
        dingtalk_user_id=body.dingtalk_user_id.strip() or None,
        company_name=body.company_name.strip(),
        data_scope=body.data_scope.strip(),
        status="active",
        is_superuser=False,
    )
    session.add(user)
    await session.flush()
    for rid in sorted(valid_roles):
        session.add(UserRole(user_id=user.id, role_id=rid, source="manual"))
    await session.commit()

    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.user.create",
        actor=identity.user_id,
        subject=user.id,
        outcome="ok",
        detail={"user_type": body.user_type, "username": body.username, "roles": sorted(valid_roles)},
    )
    return {
        "ok": True,
        "id": user.id,
        "username": user.username,
        "user_type": user.user_type,
        # 明文只在这一个响应里出现一次
        "initial_password": plain,
        "must_change_password": True,
        "hint": "初始口令只显示这一次；对方首次登录会被要求改密",
    }


class ResetIn(BaseModel):
    password: str = Field(default="", max_length=128)


@router.post("/admin/users/{user_id}/reset-password")
async def reset_password(
    user_id: str,
    body: ResetIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:user:write")),
) -> dict:
    """管理员重置口令：立刻踢掉该用户所有会话，并要求下次登录改密。"""
    user = await session.get(User, user_id)
    if user is None:
        raise NotFound(f"用户不存在：{user_id}")

    plain = body.password.strip() or _random_password()
    if len(plain) < 8:
        raise InvalidRequest("口令至少 8 位")

    user.password_hash = hash_password(plain)
    user.must_change_password = True
    user.token_version += 1  # 已签发 token 全部失效
    await session.commit()

    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.user.reset_password",
        actor=identity.user_id,
        subject=user.id,
        outcome="ok",
        detail={},
    )
    return {"ok": True, "id": user.id, "initial_password": plain, "must_change_password": True}
