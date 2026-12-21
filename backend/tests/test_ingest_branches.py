"""Characterization of ingest._poll_feed_inner: statuses, backfill window, full-text handoff."""

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import ActivityEvent, Article, Feed
from app.services import ingest, process


def _date(days_ago: int) -> str:
    return format_datetime(datetime.now(UTC) - timedelta(days=days_ago))


def _rss() -> bytes:
    return f"""<?xml version="1.0"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<title>Chan</title>
<item><title>Old</title><link>https://n.example.com/old</link><guid>old</guid>
<pubDate>{_date(30)}</pubDate><description>old</description></item>
<item><title>Fresh</title><link>https://n.example.com/fresh</link><guid>fresh</guid>
<pubDate>{_date(0)}</pubDate><content:encoded>full body</content:encoded></item>
<item><title>Undated</title><link>https://n.example.com/undated</link><guid>undated</guid>
<description>summary body</description></item>
<item><title>No link</title><guid isPermaLink="false">nolink</guid></item>
<item><title>Dup</title><link>https://n.example.com/fresh2</link><guid>fresh</guid></item>
</channel></rss>""".encode()


def _serve(status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> Any:
    async def fake(feed: Feed) -> tuple[int, bytes, dict[str, str]]:
        return status, body, headers or {}

    return fake


async def _feed(factory: Any, **kw: Any) -> Feed:
    async with factory() as s:
        feed = Feed(url="https://n.example.com/rss", **kw)
        s.add(feed)
        await s.commit()
        return feed


async def test_poll_inner_http_statuses(db_session, monkeypatch) -> None:
    feed = await _feed(db_session)
    async with db_session() as s:
        f = await s.get(Feed, feed.id)
        assert f is not None
        monkeypatch.setattr(ingest, "_http_get", _serve(304))
        assert await ingest._poll_feed_inner(s, f) == 0
        monkeypatch.setattr(ingest, "_http_get", _serve(503))
        with pytest.raises(RuntimeError, match="HTTP 503"):
            await ingest._poll_feed_inner(s, f)
        assert f.etag is None


@pytest.mark.parametrize(
    ("backfill_days", "default_days", "expected_guids", "skipped"),
    [
        (5, 0, {"fresh", "undated"}, 5),
        (None, 7, {"fresh", "undated"}, 7),
        (None, 0, {"old", "fresh", "undated"}, None),
        (0, 7, {"old", "fresh", "undated"}, None),
    ],
)
async def test_poll_inner_backfill_window(
    db_session, monkeypatch, backfill_days, default_days, expected_guids, skipped
) -> None:
    monkeypatch.setattr(settings, "feed_backfill_days", default_days)
    monkeypatch.setattr(
        ingest, "_http_get", _serve(200, _rss(), {"etag": "e1", "last-modified": "lm"})
    )
    queued: list[int] = []
    monkeypatch.setattr(process, "enqueue_article", queued.append)
    feed = await _feed(db_session, fetch_fulltext=False, backfill_days=backfill_days)
    async with db_session() as s:
        f = await s.get(Feed, feed.id)
        assert f is not None
        assert await ingest._poll_feed_inner(s, f) == len(expected_guids)
        assert (f.etag, f.last_modified, f.title) == ("e1", "lm", "Chan")
        arts = (await s.scalars(select(Article).order_by(Article.id))).all()
        assert {a.guid for a in arts} == expected_guids
        assert [a.id for a in arts] == queued
        assert {a.processing_state for a in arts} == {"fulltext"}
        by_guid = {a.guid: a for a in arts}
        assert by_guid["fresh"].raw_content == "full body"
        assert by_guid["undated"].raw_content == "summary body"
        events = (
            await s.scalars(select(ActivityEvent).where(ActivityEvent.action == "backfill_skipped"))
        ).all()
        if skipped is None:
            assert events == []
        else:
            assert [json.loads(e.detail) for e in events] == [
                {"feed": "Chan", "skipped_old": 1, "backfill_days": skipped}
            ]


async def test_poll_inner_fulltext_handoff(db_session, monkeypatch) -> None:
    monkeypatch.setattr(ingest, "_http_get", _serve(200, _rss()))
    monkeypatch.setattr(settings, "feed_backfill_days", 0)
    queued: list[int] = []
    monkeypatch.setattr(process, "enqueue_article", queued.append)
    fetched: list[int] = []

    async def fake_fulltext(session: AsyncSession, art: Article, feed: Feed) -> None:
        fetched.append(art.id)
        art.processing_state = "fulltext"

    monkeypatch.setattr(ingest, "fetch_full_text", fake_fulltext)
    real_get = AsyncSession.get
    vanished: list[int] = []

    async def fake_get(self: AsyncSession, entity: Any, ident: Any, *a: Any, **k: Any) -> Any:
        if entity is Article and not vanished:
            vanished.append(ident)  # first pending article disappeared before its fetch
            return None
        return await real_get(self, entity, ident, *a, **k)

    monkeypatch.setattr(AsyncSession, "get", fake_get)
    feed = await _feed(db_session, fetch_fulltext=True)
    async with db_session() as s:
        f = await real_get(s, Feed, feed.id)
        assert f is not None
        assert await ingest._poll_feed_inner(s, f) == 3
        arts = (await s.scalars(select(Article).order_by(Article.id))).all()
        assert [a.processing_state for a in arts] == ["fetched", "fulltext", "fulltext"]
        assert vanished == [arts[0].id]
        assert fetched == queued == [arts[1].id, arts[2].id]
