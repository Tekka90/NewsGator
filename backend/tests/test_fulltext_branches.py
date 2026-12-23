"""Characterization of the fetch_full_text chain outcomes (direct → archive.is → RSS)."""

import json

import pytest
from sqlalchemy import select

from app.models import ActivityEvent, Article, Feed
from app.services import fulltext

GOOD = "Long extracted article body. " * 30
PAYWALLED = ("Please subscribe to continue reading this. " * 20).strip()
SHORT = "too short"
NO_CREDENTIALS = "source does not provide full articles; requires credentials"

# (direct text, archive page present, archive text, status, warning, path, reason)
CASES = [
    (PAYWALLED, False, None, "partial", "paywall detected", "rss_only", "paywall detected"),
    (
        SHORT,
        False,
        None,
        "partial",
        "extracted text too short",
        "rss_only",
        "extracted text too short",
    ),
    (None, False, None, "partial", NO_CREDENTIALS, "rss_only", None),
    (
        SHORT,
        True,
        SHORT,
        "partial",
        "extracted text too short",
        "rss_only",
        "extracted text too short",
    ),
    (
        SHORT,
        True,
        PAYWALLED,
        "partial",
        "extracted text too short",
        "rss_only",
        "extracted text too short",
    ),
    (SHORT, True, GOOD, "full", None, "archive.is", "extracted text too short"),
    (GOOD, False, None, "full", None, "direct", None),
]


@pytest.mark.parametrize(
    ("direct", "has_archive", "archive_text", "status", "warning", "path", "reason"), CASES
)
async def test_fetch_full_text_outcomes(
    db_session, monkeypatch, direct, has_archive, archive_text, status, warning, path, reason
) -> None:
    fulltext._archive_failures.clear()
    fulltext._domain_last_fetch.clear()
    fulltext._robots_cache.clear()

    async def fake_fetch(url: str, cookies: dict[str, str] | None = None) -> str | None:
        if url.startswith("https://archive.is"):
            return "ARCHIVE" if has_archive else None
        return "DIRECT"

    monkeypatch.setattr(fulltext, "_fetch_page", fake_fetch)
    monkeypatch.setattr(fulltext, "_strip_archive_chrome", lambda html: html)
    monkeypatch.setattr(
        fulltext, "_extract_text", lambda html: direct if html == "DIRECT" else archive_text
    )
    async with db_session() as s:
        feed = Feed(url="https://news.example.com/rss")
        s.add(feed)
        await s.flush()
        art = Article(
            feed_id=feed.id,
            guid="g",
            url="https://news.example.com/story",
            title="T",
            raw_content="rss excerpt",
        )
        s.add(art)
        await s.flush()
        await fulltext.fetch_full_text(s, art, feed)
        await s.commit()
        assert art.content_status == status
        assert art.content_warning == warning
        assert art.processing_state == "fulltext"
        assert art.full_text == ("rss excerpt" if status == "partial" else (archive_text or direct))
        ev = await s.scalar(select(ActivityEvent).where(ActivityEvent.action == "fulltext_fetch"))
        assert ev is not None
        detail = json.loads(ev.detail)
        assert detail["path"] == path and detail["reason"] == reason
        assert ev.level == ("warn" if path == "rss_only" else "info")
        assert (art.url in fulltext._archive_failures) == (status == "partial")
