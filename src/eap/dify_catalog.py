"""Dify 应用目录同步：Dify 里每发布一个工作流，平台就多一个工具。

为什么要"同步"而不是"手工注册"：
  手工注册的结果是"Dify 加了 10 个工作流，平台上有 1 个工具"，
  而且谁都不记得上次是什么时候注册的。目录同步把"有哪些工作流"
  这件事变成一次可重复执行的动作，而不是一段记忆。

工具命名：
  模型看到的工具名必须 ASCII 安全（很多客户端只接受 [a-zA-Z0-9_-]），
  所以中文应用名不能直接当工具名。规则：
    * 名字里能提取出 ASCII 词 → `dify.<slug>`（如 "purchase-summary"）
    * 否则 → `dify.wf_<app_id 前 6 位>`，中文名放在 description 里给模型看
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import DifyApp
from eap.security.secrets import SecretBox
from eap.servers.dify.console import DifyConsoleClient
from eap.settings import DifySettings

log = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str, app_id: str) -> str:
    """中文名提取不出 ASCII 词，用 app_id 前缀兜底。"""
    ascii_part = re.sub(r"[^\x00-\x7f]", " ", name or "").lower()
    slug = _SLUG_RE.sub("-", ascii_part).strip("-")
    slug = slug[:32]
    if len(slug) < 3:
        return f"wf_{app_id[:6]}"
    return slug


def tool_name_of(name: str, app_id: str) -> str:
    return f"dify.{slugify(name, app_id)}"


def schema_from_parameters(params: dict[str, Any]) -> dict[str, Any]:
    """把 Dify 的 user_input_form 转成 JSON Schema。

    Dify 的结构是 [{ "text-input": {...} }, { "select": {...} }]，不是 JSON Schema；
    直接透给模型，模型会按 JSON Schema 猜字段，猜错就调用失败（实测编造过 order_id）。
    """
    props: dict[str, Any] = {}
    required: list[str] = []
    for item in params.get("user_input_form") or []:
        for kind, conf in item.items():
            var = conf.get("variable") or ""
            if not var:
                continue
            label = conf.get("label") or var
            desc = f"{label}（Dify 变量 {var}）"
            if kind == "select":
                opts = [o.get("value") for o in (conf.get("options") or []) if o.get("value")]
                props[var] = {"type": "string", "description": desc, "enum": opts or None}
            elif kind == "number":
                props[var] = {"type": "number", "description": desc}
            elif kind == "paragraph":
                props[var] = {"type": "string", "description": desc}
            else:
                props[var] = {"type": "string", "description": desc}
            if conf.get("required"):
                required.append(var)
    return {"type": "object", "properties": props, "required": required}


async def _fetch_parameters(api_base: str, app_key: str, timeout_s: float = 20.0) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=timeout_s) as c:
        r = await c.get(f"{api_base.rstrip('/')}/parameters", headers={"Authorization": f"Bearer {app_key}"})
    if r.status_code != 200:
        # 常见：app_unavailable（应用未发布）。只说 HTTP 400 等于让用户猜。
        try:
            msg = (r.json() or {}).get("message") or ""
            code = (r.json() or {}).get("code") or ""
        except Exception:
            msg, code = r.text[:120], ""
        raise RuntimeError(f"HTTP {r.status_code} {code} {msg}".strip())
    return r.json()


async def sync_catalog(
    session: AsyncSession,
    settings: DifySettings,
    *,
    box: SecretBox,
    default_key: str = "",
) -> dict[str, Any]:
    """同步一次。返回 {created, updated, need_key:[...], errors:[...]}。

    `default_key`：若某个应用没单独配 key，但它是旧配置里的默认应用，
    就沿用它 —— 让老部署升级后不用手工补 key。
    """
    console = DifyConsoleClient(settings)
    if not console.configured:
        return {
            "ok": False,
            "reason": "Dify 控制台未配置（console_email / console_password）",
            "created": 0,
            "updated": 0,
        }

    apps = await console.list_apps()
    # 只有"唯一一个应用"或"名字等于旧配置的默认工作流"时，才允许沿用 env 里的那把 key。
    # 否则会把 A 应用的 key 用去跑 B 应用（Dify 的 App Key 是每个应用独立的），
    # 结果是"点了订单风险提示，实际跑的是采购摘要"——这种错很难被发现。
    workflow_apps = [a for a in apps if str(a.get("mode")) in ("workflow", "advanced-chat")]
    allow_default_for = ""
    if len(workflow_apps) == 1:
        allow_default_for = str(workflow_apps[0].get("id") or "")
    elif settings.default_workflow:
        match = next((a for a in workflow_apps if a.get("name") == settings.default_workflow), None)
        allow_default_for = str(match.get("id") or "") if match else ""
    rows = {r.app_id: r for r in (await session.execute(select(DifyApp))).scalars().all()}

    created = updated = 0
    need_key: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    for app in apps:
        app_id = str(app.get("id") or "")
        name = str(app.get("name") or "")
        mode = str(app.get("mode") or "")
        if not app_id or mode not in ("workflow", "advanced-chat"):
            continue  # 只有这两类能用 /v1/workflows/run

        row = rows.get(app_id)
        tool_name = row.tool_name if row else tool_name_of(name, app_id)
        app_key = ""
        if row and row.api_key_enc:
            app_key = box.decrypt(row.api_key_enc)
        if not app_key and default_key and app_id == allow_default_for:
            app_key = default_key

        schema: dict[str, Any] = (row.input_schema if row else {}) or {}
        sync_error = ""
        if app_key:
            try:
                params = await _fetch_parameters(settings.api_base, app_key)
                schema = schema_from_parameters(params)
            except Exception as exc:
                sync_error = f"取参数失败: {type(exc).__name__}"
                errors.append({"app": name, "error": sync_error})
        else:
            sync_error = "缺少 App Key：在 Dify 应用「访问 API」里复制后填进来"
            need_key.append({"app_id": app_id, "name": name, "tool_name": tool_name})

        if row is None:
            session.add(
                DifyApp(
                    id=uuid.uuid4().hex,
                    app_id=app_id,
                    name=name[:128],
                    mode=mode,
                    tool_name=tool_name[:64],
                    api_key_enc=box.encrypt(app_key) if app_key else "",
                    input_schema=schema or {},
                    last_sync_at=datetime.now(UTC),
                    sync_error=sync_error[:255],
                )
            )
            created += 1
        else:
            row.name = name[:128]
            row.mode = mode
            if not row.api_key_enc and app_key:
                row.api_key_enc = box.encrypt(app_key)
            row.input_schema = schema or {}
            row.last_sync_at = datetime.now(UTC)
            row.sync_error = sync_error[:255]
            updated += 1

    await session.commit()
    log.info("Dify 目录同步：新建 %s / 更新 %s / 缺 key %s", created, updated, len(need_key))
    return {
        "ok": True,
        "created": created,
        "updated": updated,
        "need_key": need_key,
        "errors": errors,
        "total": len(apps),
    }


async def enabled_apps(session: AsyncSession, box: SecretBox) -> list[dict[str, Any]]:
    """给适配器用的目录快照（含明文 key，只在内存里拼装，不写日志）。"""
    rows = (
        (await session.execute(select(DifyApp).where(DifyApp.enabled.is_(True)).order_by(DifyApp.name))).scalars().all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        # 没 key 或同步有错（未发布/取参数失败）都不下发：
        # 让模型看见一个必然失败的工具，比看不见更糟——它会反复尝试并编造理由。
        if not r.api_key_enc or r.sync_error:
            continue
        out.append(
            {
                "tool_name": r.tool_name,
                "name": r.name,
                "app_id": r.app_id,
                "mode": r.mode,
                "api_key": box.decrypt(r.api_key_enc),
                "input_schema": r.input_schema or {},
            }
        )
    return out
