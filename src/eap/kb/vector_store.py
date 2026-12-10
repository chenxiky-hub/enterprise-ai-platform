"""向量库适配器（Qdrant 兼容 REST）+ 三种检索模式。

为什么要有"两种切片存储"：
  测试阶段每次入库/重建都会调 embedding，切片多、改参数频繁时**很费 token**。
  所以切片默认存 MySQL 走全文检索（零 token），只在需要语义能力时才升级。

三种模式（存在知识库上，逐库可选）：

| 模式 | 切片存哪 | 每次检索的 token | 适用 |
|---|---|---|---|
| `fulltext` | MySQL | **0** | 测试、制度类关键词查询、不想花钱 |
| `hybrid`   | MySQL（含向量 JSON）| 1 次 query embedding | 默认推荐，召回最好 |
| `vector`   | 外部向量库（Qdrant）| 1 次 query embedding | 切片量大（十万级）、要多实例共享 |

设计约束：
  * 未配置向量库时，`vector` 模式**明确报错**，不静默退回全文——否则用户以为在用向量
  * 向量库挂了，`vector` 模式退化为全文并**在结果里标记 degraded**，不假装正常
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

MODES = ("fulltext", "hybrid", "vector")
_NS = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")


def point_id(chunk_id: str) -> str:
    """Qdrant 只认 uint64/UUID，我们的切片 ID 是 kbc_xxx → 稳定映射成 UUID5。"""
    return str(uuid.uuid5(_NS, chunk_id))


@dataclass(frozen=True)
class VectorStoreConfig:
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    collection: str = "eap_kb"
    dim: int = 1024
    timeout_s: float = 15.0

    @property
    def ready(self) -> bool:
        return bool(self.enabled and self.base_url)


class VectorStoreUnavailable(RuntimeError):
    """向量库不可用（未配置或调用失败）。调用方决定降级还是报错。"""


class QdrantStore:
    """Qdrant REST 的最小实现：建集合 / 写入 / 检索 / 删除。"""

    def __init__(self, cfg: VectorStoreConfig) -> None:
        self.cfg = cfg

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            h["api-key"] = self.cfg.api_key
        return h

    async def ensure_collection(self) -> None:
        url = f"{self.cfg.base_url.rstrip('/')}/collections/{self.cfg.collection}"
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as http:
            r = await http.get(url, headers=self._headers())
            if r.status_code == 200:
                return
            r = await http.put(
                url,
                headers=self._headers(),
                json={"vectors": {"size": self.cfg.dim, "distance": "Cosine"}},
            )
            if r.status_code >= 400:
                raise VectorStoreUnavailable(f"建集合失败 {r.status_code}: {r.text[:160]}")

    async def upsert(self, points: list[dict[str, Any]]) -> None:
        """points: [{chunk_id, vector, payload}]"""
        if not points:
            return
        url = f"{self.cfg.base_url.rstrip('/')}/collections/{self.cfg.collection}/points?wait=true"
        body = {
            "points": [
                {"id": point_id(p["chunk_id"]), "vector": p["vector"], "payload": p["payload"]} for p in points
            ]
        }
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as http:
            r = await http.put(url, headers=self._headers(), json=body)
            if r.status_code >= 400:
                raise VectorStoreUnavailable(f"写入失败 {r.status_code}: {r.text[:160]}")

    async def search(self, vector: list[float], base_ids: list[str], limit: int = 20) -> list[dict[str, Any]]:
        url = f"{self.cfg.base_url.rstrip('/')}/collections/{self.cfg.collection}/points/search"
        body = {
            "vector": vector,
            "limit": limit,
            "with_payload": True,
            "filter": {"must": [{"key": "base_id", "match": {"any": base_ids}}]},
        }
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as http:
            r = await http.post(url, headers=self._headers(), json=body)
            if r.status_code >= 400:
                raise VectorStoreUnavailable(f"检索失败 {r.status_code}: {r.text[:160]}")
            data = r.json().get("result") or []
        return [
            {"chunk_id": (item.get("payload") or {}).get("chunk_id", ""), "score": float(item.get("score") or 0)}
            for item in data
        ]

    async def delete_points(self, chunk_ids: list[str]) -> None:
        if not chunk_ids:
            return
        url = f"{self.cfg.base_url.rstrip('/')}/collections/{self.cfg.collection}/points/delete?wait=true"
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as http:
            r = await http.post(url, headers=self._headers(), json={"points": [point_id(c) for c in chunk_ids]})
            if r.status_code >= 400:
                log.warning("删除向量失败 %s: %s", r.status_code, r.text[:120])

    async def delete_by_base(self, base_id: str) -> None:
        url = f"{self.cfg.base_url.rstrip('/')}/collections/{self.cfg.collection}/points/delete?wait=true"
        body = {"filter": {"must": [{"key": "base_id", "match": {"value": base_id}}]}}
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as http:
            r = await http.post(url, headers=self._headers(), json=body)
            if r.status_code >= 400:
                log.warning("按库删除向量失败 %s: %s", r.status_code, r.text[:120])


_STORE_CACHE: dict[str, Any] = {"at": 0.0, "cfg": None}
_TTL = 5.0


async def resolve_store(session: Any, settings: Any, *, force: bool = False) -> QdrantStore | None:
    """从运行时配置读向量库参数；没配返回 None（调用方决定行为）。"""
    import time

    from sqlalchemy import select

    from eap.db.models import RuntimeConfig
    from eap.security.secrets import SecretBox

    now = time.monotonic()
    if not force and _STORE_CACHE["cfg"] is not None and now - float(_STORE_CACHE["at"]) < _TTL:
        cfg = _STORE_CACHE["cfg"]
        return QdrantStore(cfg) if isinstance(cfg, VectorStoreConfig) and cfg.ready else None

    cfg = VectorStoreConfig()
    try:
        rows = (await session.execute(select(RuntimeConfig).where(RuntimeConfig.key == "vector_store"))).scalars().all()
        row = rows[0] if rows else None
        if row is not None and row.value:
            v = dict(row.value)
            key = ""
            if v.get("api_key_ct"):
                try:
                    key = SecretBox(settings.security.secret_key.get_secret_value()).decrypt(str(v["api_key_ct"]))
                except Exception as exc:
                    log.warning("向量库凭据解密失败：%s", type(exc).__name__)
            cfg = VectorStoreConfig(
                enabled=bool(v.get("enabled", False)),
                base_url=str(v.get("base_url", "")),
                api_key=key,
                collection=str(v.get("collection", "eap_kb")),
                dim=int(v.get("dim", 1024) or 1024),
            )
    except Exception as exc:
        log.debug("读取向量库配置失败：%s", exc)

    _STORE_CACHE["cfg"] = cfg
    _STORE_CACHE["at"] = now
    return QdrantStore(cfg) if cfg.ready else None


async def save_store(session: Any, settings: Any, values: dict[str, Any], actor: str = "") -> dict[str, Any]:
    from sqlalchemy import select

    from eap.db.models import RuntimeConfig
    from eap.security.secrets import SecretBox

    rows = (await session.execute(select(RuntimeConfig).where(RuntimeConfig.key == "vector_store"))).scalars().all()
    row = rows[0] if rows else None
    current = dict(row.value) if row is not None and row.value else {}

    if "api_key" in values:
        raw = str(values.pop("api_key") or "").strip()
        current["api_key_ct"] = (
            SecretBox(settings.security.secret_key.get_secret_value()).encrypt(raw) if raw else ""
        )
    current.update(values)

    if row is None:
        session.add(RuntimeConfig(key="vector_store", value=current, updated_by=actor))
    else:
        row.value = current
        row.updated_by = actor
    await session.commit()
    _STORE_CACHE["cfg"] = None
    _STORE_CACHE["at"] = 0.0
    return current
