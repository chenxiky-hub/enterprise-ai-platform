"""向量检索：embedding 调用 + 余弦相似度 + 混合打分。

为什么写成"可插拔 + 可降级"：
  企业内部能不能用向量，取决于"有没有一个可用的 embedding 端点"。
  没配就自动退回纯全文检索（而不是报错、也不是假装有向量）——
  **假装有向量比没有更危险**：用户会以为"语义检索"生效了，其实只是噪声。

凭据来源优先级：
  1. EAP_EMBEDDING__BASE_URL + API_KEY + MODEL（最直接）
  2. EAP_EMBEDDING__VENDOR_ID：复用模型目录里那个厂商的 base_url 与 Key
     （典型：配好智谱/阿里厂商后，embedding 直接借它的凭据，不用二次录入）
  3. 都没有 → disabled，只走 FULLTEXT
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmbeddingProvider:
    base_url: str
    api_key: str
    model: str
    timeout_s: float = 20.0
    batch: int = 16

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """批量取向量。失败抛异常，由调用方决定降级还是报错。"""
        out: list[list[float]] = []
        async with httpx.AsyncClient(timeout=self.timeout_s) as http:
            for i in range(0, len(texts), max(1, self.batch)):
                chunk = texts[i : i + max(1, self.batch)]
                headers = {"Content-Type": "application/json"}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"
                resp = await http.post(
                    f"{self.base_url.rstrip('/')}/embeddings",
                    json={"model": self.model, "input": chunk},
                    headers=headers,
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"embedding 端点返回 {resp.status_code}: {resp.text[:200]}")
                data = resp.json().get("data") or []
                if len(data) != len(chunk):
                    raise RuntimeError(f"embedding 返回条数不匹配：请求 {len(chunk)} 条，返回 {len(data)} 条")
                out.extend([list(map(float, item["embedding"])) for item in data])
        return out


async def resolve_provider(session: object, settings: object) -> EmbeddingProvider | None:
    """按优先级解析出可用的 provider；解析不出来返回 None（=只用全文检索）。"""
    cfg = await load_runtime(session, settings)
    if not cfg.ready:
        return None

    base_url, api_key = cfg.base_url, cfg.api_key

    if not (base_url and cfg.model) and cfg.vendor_id:
        from sqlalchemy import select

        from eap.db.models import ModelVendor
        from eap.security.secrets import SecretBox

        rows = (await session.execute(select(ModelVendor).where(ModelVendor.id == cfg.vendor_id))).scalars().all()
        if rows:
            row = rows[0]
            base_url = base_url or row.base_url
            if not api_key and row.api_key_ct:
                try:
                    api_key = SecretBox(settings.security.secret_key.get_secret_value()).decrypt(row.api_key_ct)
                except Exception as exc:
                    log.warning("embedding 厂商凭据解密失败：%s", type(exc).__name__)
        else:
            log.warning("embedding 配置的 vendor_id 不存在：%s", cfg.vendor_id)

    if not base_url or not cfg.model:
        log.warning("embedding 已启用但缺少 base_url/model，本次只用全文检索")
        return None

    timeout_s = getattr(settings.embedding, "timeout_s", 20.0)
    batch = getattr(settings.embedding, "batch", 16)
    return EmbeddingProvider(base_url=base_url, api_key=api_key, model=cfg.model, timeout_s=timeout_s, batch=batch)


def cosine(a: list[float], b: list[float]) -> float:
    """纯 Python 余弦：候选集只有几十条，不值得为此引入 numpy。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def blend(fts: float, vec: float, weight: float) -> float:
    """混合打分：把全文相关性归一到 0–1 后与余弦加权。

    weight=0.6 的意思是"仍然以全文为主，向量修正排序"——
    因为 nGram 对中文关键词极准，向量擅长的是"换个说法也能搜到"。
    """
    w = max(0.0, min(1.0, weight))
    return round((1 - w) * fts + w * max(0.0, vec), 4)


# ---------------------------------------------------------------- 界面可配（DB 存、5 秒热生效）

_STORE_KEY = "embedding"
_CACHE: dict[str, object] = {"at": 0.0, "cfg": None}
_TTL = 5.0


@dataclass(frozen=True)
class EmbeddingRuntime:
    enabled: bool = False
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    dim: int = 0
    weight: float = 0.6
    vendor_id: str = ""

    @property
    def ready(self) -> bool:
        return bool(self.enabled and self.base_url and self.model)


def _decrypt(value: str, settings: object) -> str:
    if not value:
        return ""
    try:
        from eap.security.secrets import SecretBox

        return SecretBox(settings.security.secret_key.get_secret_value()).decrypt(value)
    except Exception as exc:
        log.warning("embedding 凭据解密失败：%s", type(exc).__name__)
        return ""


async def load_runtime(session: object, settings: object, *, force: bool = False) -> EmbeddingRuntime:
    """读运行时配置：数据库优先，5 秒缓存；没配过就退回 .env。

    为什么数据库优先、为什么 5 秒：
      换 embedding 厂商/换 key 是运维动作，不该要求"改 .env 再重启"。
      5 秒既能让界面改完立刻生效，又不会每次检索都打一次库。
    """
    import time

    now = time.monotonic()
    if not force and _CACHE["cfg"] is not None and now - float(_CACHE["at"]) < _TTL:
        return _CACHE["cfg"]  # type: ignore[return-value]

    cfg = EmbeddingRuntime(
        enabled=getattr(settings.embedding, "enabled", False),
        base_url=getattr(settings.embedding, "base_url", ""),
        model=getattr(settings.embedding, "model", ""),
        dim=getattr(settings.embedding, "dim", 0),
        weight=getattr(settings.embedding, "weight", 0.6),
        vendor_id=getattr(settings.embedding, "vendor_id", ""),
    )

    try:
        from sqlalchemy import select

        from eap.db.models import RuntimeConfig

        rows = (await session.execute(select(RuntimeConfig).where(RuntimeConfig.key == _STORE_KEY))).scalars().all()
        row = rows[0] if rows else None
        if row is not None and row.value:
            v = dict(row.value)
            cfg = EmbeddingRuntime(
                enabled=bool(v.get("enabled", False)),
                base_url=str(v.get("base_url", "")),
                model=str(v.get("model", "")),
                api_key=_decrypt(str(v.get("api_key_ct", "")), settings),
                dim=int(v.get("dim", 0) or 0),
                weight=float(v.get("weight", 0.6) or 0.6),
                vendor_id=str(v.get("vendor_id", "")),
            )
    except Exception as exc:
        log.debug("读取 embedding 运行时配置失败（用默认值）：%s", exc)

    _CACHE["cfg"] = cfg
    _CACHE["at"] = now
    return cfg


async def save_runtime(
    session: object, settings: object, values: dict[str, object], actor: str = ""
) -> EmbeddingRuntime:
    """保存到数据库（key 加密）并立刻失效缓存，下一次调用即生效。"""
    from sqlalchemy import select

    from eap.db.models import RuntimeConfig
    from eap.security.secrets import SecretBox

    row = (await session.execute(select(RuntimeConfig).where(RuntimeConfig.key == _STORE_KEY))).scalar_one_or_none()
    current = dict(row.value) if row is not None and row.value else {}

    # api_key 三种语义：不传=保持不变；空串=清除；给了值=加密覆盖
    if "api_key" in values:
        raw = str(values.pop("api_key") or "").strip()
        if raw:
            current["api_key_ct"] = SecretBox(settings.security.secret_key.get_secret_value()).encrypt(raw)
        else:
            current["api_key_ct"] = ""
    current.update({k: v for k, v in values.items() if k != "api_key"})

    if row is None:
        session.add(RuntimeConfig(key=_STORE_KEY, value=current, updated_by=actor))
    else:
        row.value = current
        row.updated_by = actor

    await session.commit()
    _CACHE["cfg"] = None
    _CACHE["at"] = 0.0
    return await load_runtime(session, settings, force=True)


def mask_key(runtime: EmbeddingRuntime) -> str:
    """只回末 4 位，避免界面把明文带出去。"""
    key = runtime.api_key or ""
    return f"****{key[-4:]}" if len(key) > 4 else ("已配置" if key else "")
