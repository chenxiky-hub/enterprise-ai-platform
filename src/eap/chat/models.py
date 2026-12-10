"""模型目录：多厂商注册与解析。

设计要点：
1. **目录是唯一的"可选模型"来源**。前端下拉、后端校验、事件回传都走这里，
   避免"界面能选但后端不认识"。
2. **id 与 alias 两级解析**：id 是稳定标识（建议=厂商模型名），alias 是兼容别名
   （fast/default/strong）。老配置只写 allowed_models 时，会自动合成为"每个别名一个模型"。
3. 配置错误在**启动时**就报出来（vendor 不存在 / id 重复 / alias 冲突），
   而不是等到用户选了那个模型才 500。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from eap.errors import InvalidRequest

if TYPE_CHECKING:
    from eap.settings import Settings

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Vendor:
    name: str
    base_url: str
    api_key: str
    timeout_s: float = 120.0
    extra_headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Spec:
    id: str
    vendor: str
    model: str
    label: str
    aliases: tuple[str, ...] = ()
    reasoning: bool = False
    # 降级选路的能力标注：带工具的请求绝不切到不支持 function calling 的模型。
    # 数据库目录暂未建模该字段，DB 条目按 True 处理（.env 里可显式标注）。
    supports_tools: bool = True


def build_catalog(settings: Settings) -> tuple[dict[str, Vendor], list[Spec]]:
    """把两种配置风格归一成 (vendors, specs)。任何不一致直接抛 ConfigError。"""
    ch = settings.chat

    vendors: dict[str, Vendor] = {}
    if ch.vendors:
        for name, v in ch.vendors.items():
            vendors[name] = Vendor(
                name=name,
                base_url=v.base_url,
                api_key=v.api_key.get_secret_value(),
                timeout_s=v.timeout_s,
                extra_headers=dict(v.extra_headers),
            )
    else:
        # 风格 B：单厂商，键名固定为 default
        vendors["default"] = Vendor(
            name="default",
            base_url=ch.base_url or settings.gateway_base_url,
            api_key=(ch.api_key or settings.gateway_api_key).get_secret_value(),
            timeout_s=ch.timeout_s,
        )

    if ch.models:
        specs = [
            Spec(
                id=m.id,
                vendor=m.vendor,
                model=m.model,
                label=m.label or m.id,
                aliases=tuple(m.aliases),
                reasoning=m.reasoning,
                supports_tools=m.supports_tools,
            )
            for m in ch.models
        ]
    else:
        # 风格 B：每个别名合成一个模型，vendor 固定 default
        specs = [
            Spec(id=a, vendor="default", model=ch.model_map.get(a, a), label=a, aliases=(a,)) for a in ch.allowed_models
        ]

    _validate(vendors, specs)
    return vendors, specs


def _validate(vendors: dict[str, Vendor], specs: list[Spec]) -> None:
    if not specs:
        raise ValueError("模型目录为空：请配置 EAP_CHAT__MODELS（或 EAP_CHAT__ALLOWED_MODELS）")

    seen_ids: set[str] = set()
    seen_alias: dict[str, str] = {}
    for s in specs:
        if s.vendor not in vendors:
            raise ValueError(f"模型 {s.id!r} 指向不存在的厂商 {s.vendor!r}；已配置厂商: {sorted(vendors)}")
        if s.id in seen_ids:
            raise ValueError(f"模型 id 重复: {s.id!r}")
        seen_ids.add(s.id)
        for a in s.aliases:
            if a in seen_alias and seen_alias[a] != s.id:
                raise ValueError(f"别名 {a!r} 被多个模型占用: {seen_alias[a]!r} 与 {s.id!r}（别名必须唯一）")
            seen_alias[a] = s.id
            if a in seen_ids and a != s.id:
                raise ValueError(f"别名 {a!r} 与另一个模型的 id 冲突")


class ModelRegistry:
    """模型目录。可由 .env 构建，也可由数据库构建（界面可管）。"""

    @classmethod
    def from_parts(cls, vendors: dict[str, Vendor], specs: list[Spec], default_id: str = "") -> ModelRegistry:
        self = cls.__new__(cls)
        self._vendors, self._specs = vendors, specs
        self._by_id = {s.id: s for s in specs}
        self._by_alias = {a: s for s in specs for a in s.aliases}
        if not specs:
            # 厂商配好了但还没加模型：这是**中间态**，不是错误。
            # 绝不能静默回退到 .env —— 那会让用户以为"配了 Key 却在回放"。
            self._default = ""
            log.warning("模型目录为空：请为已配置的厂商添加模型")
            return self
        if default_id and self.is_known(default_id):
            self._default = self.resolve(default_id)[0].id
        elif default_id:
            raise ValueError(f"默认模型不存在: {default_id}")
        else:
            self._default = specs[0].id
        log.info("模型目录就绪：%d 个厂商 / %d 个模型 / 默认 %s", len(vendors), len(specs), self._default)
        return self

    def __init__(self, settings: Settings) -> None:
        self._vendors, self._specs = build_catalog(settings)
        self._by_id = {s.id: s for s in self._specs}
        self._by_alias = {a: s for s in self._specs for a in s.aliases}

        ch = settings.chat
        # 默认模型：显式指定则必须存在（配错就在启动时报错）；
        # 未指定时优先用 model 字段（老配置里常是 default/fast），再不济取目录第一项。
        if ch.default_model:
            self._default = self.resolve(ch.default_model)[0].id
        else:
            cand = self._by_id.get(ch.model) or self._by_alias.get(ch.model)
            self._default = cand.id if cand else self._specs[0].id

        log.info(
            "模型目录就绪：%d 个厂商 / %d 个模型 / 默认 %s",
            len(self._vendors),
            len(self._specs),
            self._default,
        )

    # ---------------- 查询 ----------------
    def resolve(self, name: str) -> tuple[Spec, Vendor]:
        """按 id 或 alias 解析；未知模型抛 InvalidRequest（400），并回传可选列表。"""
        if not self._specs:
            raise InvalidRequest(
                "模型目录为空：请到「模型设置 → 模型目录」为已配置的厂商添加模型",
                details={"vendors": sorted(self._vendors)},
            )
        spec = self._by_id.get(name) or self._by_alias.get(name)
        if spec is None:
            raise InvalidRequest(
                f"未知模型: {name}",
                details={"available": [s.id for s in self._specs]},
            )
        return spec, self._vendors[spec.vendor]

    def vendor_of(self, spec: Spec) -> Vendor:
        return self._vendors[spec.vendor]

    @property
    def default_id(self) -> str:
        return self._default

    def catalog(self) -> list[dict[str, Any]]:
        """给前端的选择器用。按厂商分组顺序稳定，便于界面渲染。"""
        out: list[dict[str, Any]] = []
        for s in self._specs:
            out.append(
                {
                    "id": s.id,
                    "label": s.label,
                    "vendor": s.vendor,
                    "model": s.model,
                    "aliases": list(s.aliases),
                    "reasoning": s.reasoning,
                    "supports_tools": s.supports_tools,
                    "is_default": s.id == self._default,
                }
            )
        return out

    def is_known(self, name: str) -> bool:
        return name in self._by_id or name in self._by_alias


def build_registry(settings: Settings) -> ModelRegistry:
    return ModelRegistry(settings)
