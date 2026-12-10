"""价格唯一约束 + 成本补算标记

背景（都是实测出来的问题）：
  ① 价格表里存在同一 (model_id, effective_from) 的两条记录（重复提交），
     而 resolve_price 用 `order_by(effective_from desc).limit(1)`，
     同一时刻两条时取哪条是不确定的 → 同一笔调用可能算出两个金额。
  ② 535 条用量里 519 条成本为 0，原因是这些行写于价格表建立之前（price_id 为空）。
     补算需要标记"这条是补算出来的"，所以加 backfilled_at。

去重策略（写死在迁移里，避免"手工清理"变成不可复现的步骤）：
  同一 (model_id, effective_from) 只保留单价之和最高的一条。
  理由：0 价记录基本都是误填（真实免费的模型根本不需要价格行），
  保留高价那条至少不会把成本算成 0；真正的改价应该改 effective_from，而不是叠一条同刻记录。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b26f8d825e85"
down_revision: str | None = "003a67446374"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_llm_usage",
        sa.Column(
            "backfilled_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="成本补算时间；NULL = 原始结算值。补算只针对 price_id 为空的历史行",
        ),
    )

    # ---- 去重（用 Python 做，MySQL/SQLite 都能跑；不用 DELETE JOIN 方言语法）
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, model_id, effective_from, input_per_mtok, output_per_mtok "
            "FROM cx_eap_model_prices"
        )
    ).mappings().all()

    keep: dict[tuple[str, object], tuple[float, str]] = {}
    for r in rows:
        key = (r["model_id"], r["effective_from"])
        score = float(r["input_per_mtok"] or 0) + float(r["output_per_mtok"] or 0)
        cur = keep.get(key)
        # 分更高者胜；同分时保留 id 较小的那条（保证结果确定，不随机）
        if cur is None or score > cur[0] or (score == cur[0] and r["id"] < cur[1]):
            keep[key] = (score, r["id"])

    keep_ids = {v[1] for v in keep.values()}
    removed = 0
    for r in rows:
        if r["id"] not in keep_ids:
            conn.execute(sa.text("DELETE FROM cx_eap_model_prices WHERE id = :i"), {"i": r["id"]})
            removed += 1
    if removed:
        print(f"[迁移] 清理重复价格 {removed} 条（同模型同生效时刻只保留单价更高的一条）")

    op.create_unique_constraint(
        "uq_model_price_model_from", "cx_eap_model_prices", ["model_id", "effective_from"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_model_price_model_from", "cx_eap_model_prices", type_="unique")
    op.drop_column("cx_eap_llm_usage", "backfilled_at")