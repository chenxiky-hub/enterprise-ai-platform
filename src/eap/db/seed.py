"""初始化数据（幂等）。

用法：
    EAP_ENVIRONMENT=local python -m eap.db.seed

生产环境不执行本脚本；生产用户由「统一身份同步 + 管理员手工授权」建立。
"""

from __future__ import annotations

import asyncio
import logging
import os

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import Permission, Role, RolePermission, User, UserRole
from eap.security.passwords import hash_password
from eap.settings import get_settings

log = logging.getLogger(__name__)

PERMISSIONS: list[tuple[str, str]] = [
    # ---- 菜单可见性（决定登录后能看到哪些 tab）----
    ("menu:chat", "菜单：对话"),
    ("menu:mcp", "菜单：MCP 广场"),
    ("menu:skills", "菜单：技能"),
    ("menu:agents", "菜单：多 Agent"),
    ("menu:usage", "菜单：用量"),
    ("menu:approvals", "菜单：审批与权限"),
    ("admin:approval:decide", "审批：处理他人的权限/写操作申请"),
    ("menu:knowledge", "菜单：知识库"),
    ("menu:workflows", "菜单：工作流（Dify 应用目录）"),
    ("menu:traces", "菜单：链路追踪"),
    ("admin:trace:content", "查看链路中的模型输入输出内容"),
    ("admin:kb:read", "知识库：查看库与文档"),
    ("admin:kb:write", "知识库：建库/上传/删除文档"),
    ("kb:read", "知识库：检索（普通用户）"),
    ("menu:org", "菜单：组织架构"),
    ("menu:system", "菜单：系统管理（用户/角色/权限）"),
    ("tool:ifs.order_status:call", "调用 IFS 订单状态查询"),
    ("tool:dify.workflow_run:call", "运行 Dify 工作流"),
    ("admin:user:read", "查看用户列表与各自的 API Key"),
    ("admin:user:write", "创建/维护用户"),
    ("admin:role:write", "维护角色与授权"),
    ("agent:purchase:use", "使用采购智能助手"),
    ("admin:model:read", "查看模型厂商与目录配置"),
    ("admin:model:write", "增删改模型厂商、API Key 与模型目录"),
    ("admin:mcp:read", "查看 MCP 服务广场"),
    ("menu:apps", "菜单：应用（业务系统接入）"),
    ("admin:app:read", "应用：查看注册表与按应用用量"),
    ("admin:app:write", "应用：注册/停用/维护应用"),
    ("menu:flows", "菜单：服务编排"),
    ("admin:flow:read", "编排：查看流程与运行记录"),
    ("admin:flow:write", "编排：编辑/发布/运行流程"),
    # 读用 read、写用 write：读接口若挂写权限，只有菜单没有写权限的角色会看到空白页
    ("admin:org:read", "组织架构：查看部门与成员、预览钉钉/飞书通讯录"),
    ("admin:org:write", "组织架构：同步钉钉/飞书通讯录"),
    ("menu:monitor", "菜单：监控（指标视图与告警）"),
    ("admin:alert:read", "监控告警：查看指标、规则与事件"),
    ("admin:alert:write", "监控告警：维护规则、认领/关闭事件"),
    ("menu:evals", "菜单：评测（用例与报告）"),
    ("admin:eval:read", "评测：查看用例与评测报告"),
    ("admin:eval:write", "评测：维护用例、触发评测"),
    ("admin:quota:read", "配额与成本告警：查看额度、用量与待处理告警"),
    ("admin:quota:write", "配额与成本告警：设置额度、确认告警"),
    ("admin:agent:read", "Agent 管理：查看角色与版本"),
    ("admin:agent:write", "Agent 管理：新增/修改/删除协同角色"),
    ("admin:mcp:write", "维护 MCP 服务的展示信息（名称/分类/负责人/文档）"),
    ("model:key:create", "模型密钥：自助创建平台虚拟 Key（经审批授予）"),
    ("skill:*:use", "技能：使用全部技能（经审批授予）"),
    ("tool:*", "全部工具调用权限（通配，仅授予平台管理员）"),
    ("admin:*", "全部管理权限（通配）"),
]

ROLES: dict[str, tuple[str, list[str]]] = {
    "platform_admin": (
        "平台管理员",
        [
            "admin:user:read",
            "admin:user:write",
            "admin:role:write",
            "admin:model:read",
            "admin:model:write",
            "admin:mcp:read",
            "admin:agent:read",
            "admin:quota:read",
            "menu:approvals",
            "admin:approval:decide",
            "admin:agent:write",
            "admin:mcp:write",
            "menu:apps",
            "admin:app:read",
            "admin:app:write",
            "menu:flows",
            "admin:flow:read",
            "admin:flow:write",
            "menu:chat",
            "menu:mcp",
            "menu:skills",
            "menu:agents",
            "menu:usage",
            "menu:monitor",
            "admin:alert:read",
            "admin:alert:write",
            "menu:traces",
            "menu:knowledge",
            "menu:workflows",
            "admin:trace:content",
            "menu:org",
            "admin:org:read",
            "menu:system",
            "tool:*",
        ],
    ),
    "purchase_planner": (
        "采购计划员",
        [
            "agent:purchase:use",
            "tool:ifs.order_status:call",
            "tool:dify.workflow_run:call",
            "menu:chat",
            "menu:mcp",
            "menu:skills",
            "menu:agents",
            "menu:usage",
            "menu:knowledge",
            "kb:read",
        ],
    ),
    "viewer": (
        "只读用户",
        [
            "tool:ifs.order_status:call",
            "menu:chat",
            "menu:mcp",
            "menu:skills",
            "menu:usage",
            "menu:knowledge",
            "kb:read",
        ],
    ),
}

# (username, password, user_type, roles, data_scope, 额外字段)
USERS = [
    (
        "admin",
        "Admin@12345",
        "dingtalk_employee",
        ["platform_admin"],
        "",
        {"dingtalk_user_id": "DT0001", "department": "IT中心", "is_superuser": True},
    ),
    (
        "planner",
        "Planner@123",
        "dingtalk_employee",
        ["purchase_planner"],
        "warehouse=NB",
        {"dingtalk_user_id": "DT0002", "department": "采购部"},
    ),
    (
        "supplier_demo",
        "Supplier@123",
        "external",
        ["viewer"],
        "warehouse=NB",
        {"company_name": "示例供应商", "contact_person": "张三", "mobile": "13800000000"},
    ),
    # 故意不给任何角色：用于演示"有身份但无授权 → 403"
    ("nobody_demo", "Nobody@123", "external", [], "", {"company_name": "演示-无授权账号"}),
]


SKILLS: list[dict] = [
    {
        "id": "order_status",
        "name": "查订单状态",
        "description": "输入采购单号，查当前审批/执行状态、供应商与数量。",
        "category": "采购",
        "prompt": "帮我查一下采购订单 {{单号}} 现在是什么状态？供应商是谁？数量多少？",
        "tools": ["ifs.order_status"],
        "sort_order": 0,
    },
    {
        "id": "stock_check",
        "name": "库存速查",
        "description": "按仓库维度看某种物料的可用库存与占用情况。",
        "category": "仓储",
        "prompt": "帮我看看 {{仓库}} 仓里 {{物料}} 的可用库存和占用量，是否需要补货？",
        "tools": [],
        "sort_order": 10,
    },
    {
        "id": "supplier_risk",
        "name": "供应商交付风险",
        "description": "汇总某供应商近期订单状态，识别延迟交付风险。",
        "category": "采购",
        "prompt": "汇总供应商 {{供应商编码}} 最近的订单状态，指出哪些存在交付延迟风险，并给出跟进建议。",
        "tools": ["ifs.order_status"],
        "sort_order": 20,
    },
]


async def seed_skills(session: AsyncSession) -> None:
    """技能种子：幂等，已存在则不覆盖（避免冲掉用户改过的提示词）。"""
    from eap.db.models import Skill

    for item in SKILLS:
        if await session.get(Skill, item["id"]) is None:
            session.add(Skill(**item))


async def seed(session: AsyncSession) -> None:
    for code, desc in PERMISSIONS:
        if await session.get(Permission, code) is None:
            session.add(Permission(id=code, code=code, description=desc))

    for code, (name, perms) in ROLES.items():
        role = (await session.execute(select(Role).where(Role.code == code))).scalar_one_or_none()
        if role is None:
            role = Role(id=f"r_{code}", code=code, name=name)
            session.add(role)
            await session.flush()
        existing = {
            r[0]
            for r in (
                await session.execute(select(RolePermission.permission_code).where(RolePermission.role_id == role.id))
            )
        }
        for p in perms:
            if p not in existing:
                session.add(RolePermission(role_id=role.id, permission_code=p))

    for username, password, user_type, roles, scope, extra in USERS:
        user = (await session.execute(select(User).where(User.username == username))).scalar_one_or_none()
        if user is None:
            user = User(
                id=f"u_{username}",
                username=username,
                user_type=user_type,
                display_name=extra.get("department") or extra.get("company_name") or username,
                password_hash=hash_password(password),
                dingtalk_user_id=extra.get("dingtalk_user_id"),
                department=extra.get("department", ""),
                company_name=extra.get("company_name", ""),
                contact_person=extra.get("contact_person", ""),
                mobile=extra.get("mobile", ""),
                data_scope=scope,
                is_superuser=bool(extra.get("is_superuser", False)),
            )
            session.add(user)
            await session.flush()
            for code in roles:
                role = (await session.execute(select(Role).where(Role.code == code))).scalar_one()
                session.add(UserRole(user_id=user.id, role_id=role.id))
    await seed_skills(session)

    from eap.db.seed_agents import seed_agents

    await seed_agents(session)
    log.info(
        "seed 完成：%d 权限 / %d 角色 / %d 用户 / %d 技能",
        len(PERMISSIONS),
        len(ROLES),
        len(USERS),
        len(SKILLS),
    )


async def main() -> None:
    settings = get_settings()
    # 生产默认拒绝灌种子（演示账号/演示数据不该出现在正式库）。
    # 但"新装一台、先带演示账号给人看"是合理需求，所以留一个显式开关：
    #   EAP_SEED_ALLOW_PROD=1 python -m eap.db.seed
    allow_prod = os.environ.get("EAP_SEED_ALLOW_PROD", "").strip() in ("1", "true", "yes")
    if settings.is_prod and not allow_prod:
        raise SystemExit("生产环境禁止执行 seed（如确需灌入演示数据：EAP_SEED_ALLOW_PROD=1）")
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as session:
        await seed(session)
    await engine.dispose()
    print("seed done")
    print("  admin        / Admin@12345    (超级管理员)")
    print("  planner      / Planner@123    (采购计划员, warehouse=NB)")
    print("  supplier_demo/ Supplier@123   (外部用户, warehouse=NB)")
    print("⚠️  以上为默认口令，接入生产前必须全部重置")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
