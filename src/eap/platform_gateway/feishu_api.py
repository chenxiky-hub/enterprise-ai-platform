"""飞书通讯录的管理员导入与查看。"""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap import feishu
from eap.db import get_session
from eap.db.models import ExternalIdentity, User
from eap.errors import AppError, InvalidRequest
from eap.observability.audit_db import record as record_audit
from eap.security import Identity
from eap.security.rbac import require_permission
from eap.settings import FeishuSettings

router = APIRouter(prefix="/v1/admin/feishu", tags=["feishu"])


@router.get("/directory")
async def directory(
    request: Request,
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:read")),
) -> dict:
    cfg: FeishuSettings = request.app.state.settings.feishu
    filters = feishu.identity_filter(cfg)
    size = 50
    total = await session.scalar(select(func.count()).select_from(ExternalIdentity).where(*filters))
    users = (
        await session.scalars(
            select(User)
            .join(ExternalIdentity, ExternalIdentity.user_id == User.id)
            .where(*filters)
            .order_by(User.department, User.display_name, User.id)
            .offset(offset)
            .limit(size)
        )
    ).all()
    return {
        "configured": cfg.configured and cfg.directory_enabled,
        "total": total or 0,
        "page_size": size,
        "items": [
            {"id": user.id, "display_name": user.display_name, "department": user.department, "status": user.status}
            for user in users
        ],
    }


@router.post("/sync")
async def sync_feishu(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:write")),
) -> dict:
    cfg: FeishuSettings = request.app.state.settings.feishu
    if not cfg.configured or not cfg.directory_enabled:
        raise InvalidRequest("飞书通讯录同步未启用")
    trace_id = getattr(request.state, "trace_id", "")
    sessionmaker = request.app.state.sessionmaker
    try:
        members, departments = await feishu.load_directory(cfg)
        role = await feishu.default_role(session, cfg)
        created = 0
        for member in members.values():
            user, is_new = await feishu.resolve_user(session, cfg, member.info, allow_create=True, role=role)
            if member.info.get("name"):
                user.display_name = str(member.info["name"])[:64]
            user.department = "、".join(sorted(member.departments))[:128]
            created += is_new
        await session.commit()
    except AppError as exc:
        await session.rollback()
        await record_audit(
            sessionmaker,
            kind="org.feishu_sync",
            actor=identity.user_id,
            subject="directory",
            outcome="error",
            detail={"code": exc.code},
            trace_id=trace_id,
        )
        raise
    result = {"departments": departments, "members": len(members), "created": created}
    await record_audit(
        sessionmaker,
        kind="org.feishu_sync",
        actor=identity.user_id,
        subject="directory",
        outcome="ok",
        detail=result,
        trace_id=trace_id,
    )
    return result
