"""内容留存：截断要诚实、脱敏要真做、保留期要真删。

这三条都是"看起来做了、其实没做"的高发区：
  * 截断不标记 → 界面像全文，排障时被误导
  * 脱敏只在展示层做 → 库里仍是明文，读库即泄露
  * 保留期只写配置不删 → 永久保留，合规上是硬伤
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import LlmContent
from eap.observability.content import clip, purge, redact, stats
from tests.conftest import make_settings


def test_clip_marks_truncation():
    short = "短文本"
    assert clip(short, 100) == (short, False)

    long_text = "字" * 5000
    body, truncated = clip(long_text, 2000)
    assert truncated is True
    assert "省略" in body
    assert len(body) < 2200  # 头尾 + 省略标记，不会原样返回


def test_redact_removes_secrets():
    raw = "我的手机 13812345678，邮箱 a.b@corp.com，key sk-live-abcdefgh1234，身份证 11010519491231002X"
    out, changed = redact(raw)
    assert changed is True
    assert "13812345678" not in out
    assert "a.b@corp.com" not in out
    assert "sk-live-abcdefgh1234" not in out
    assert "11010519491231002X" not in out


def test_redact_keeps_normal_text():
    raw = "订单 PO202403210003 已全部开票，金额 1234.56 元"
    out, changed = redact(raw)
    assert changed is False
    assert out == raw  # 订单号是业务标识，不该被吞
    assert "PO202403210003" in out


@pytest.fixture()
async def sm(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'content.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = build_sessionmaker(engine)
    yield maker
    await engine.dispose()


async def test_purge_deletes_only_expired(sm):
    now = datetime.now(UTC)
    async with session_scope(sm) as sess:
        sess.add(
            LlmContent(
                trace_id="t-old",
                role="user",
                content="旧内容",
                chars=3,
                created_at=now - timedelta(days=120),
            )
        )
        sess.add(
            LlmContent(
                trace_id="t-new",
                role="user",
                content="新内容",
                chars=3,
                created_at=now - timedelta(days=1),
            )
        )

    async with session_scope(sm) as sess:
        n = await purge(sess, keep_days=90)
    assert n == 1

    async with session_scope(sm) as sess:
        st = await stats(sess)
        assert st["rows"] == 1


async def test_purge_zero_keeps_everything(sm):
    async with session_scope(sm) as sess:
        sess.add(
            LlmContent(
                trace_id="t",
                role="user",
                content="x",
                chars=1,
                created_at=datetime.now(UTC) - timedelta(days=999),
            )
        )
    async with session_scope(sm) as sess:
        assert await purge(sess, keep_days=0) == 0
    async with session_scope(sm) as sess:
        assert (await stats(sess))["rows"] == 1
