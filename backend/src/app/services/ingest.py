"""Feed ingestion (SPEC §9, pipeline stages fetched/fulltext).

Blocking work (feedparser) runs via anyio.to_thread. Every stage emits activity
events and persists article state immediately.
"""

import asyncio
import calendar
import logging
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import anyio
import feedparser
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.models import Article, Feed
from app.services import activity, video_detect, youtube
from app.services.fulltext import fetch_full_text

logger = logging.getLogger(__name__)

TRACKING_PARAMS_PREFIXES = ("utm_",)
TRACKING_PARAMS_EXACT = {"fbclid", "gclid", "mc_cid", "mc_eid", "igshid", "ref"}

USER_AGENT = "NewsGator/0.1 (+self-hosted feed reader)"


def parse_opml(content: bytes) -> list[tuple[str, str]]:
    """Extract (title, xmlUrl) pairs from an OPML subscription list.

    Runs synchronously — call via anyio.to_thread for large files.
    """
    from defusedxml import ElementTree as SafeET

    root = SafeET.fromstring(content)
    feeds: list[tuple[str, str]] = []
    for outline in root.iter("outline"):
        url = outline.get("xmlUrl")
        if url:
            title = outline.get("title") or outline.get("text") or ""
            feeds.append((title, url))
    return feeds


def render_opml(feeds: list[Feed]) -> str:
    """Render RSS-kind feeds as an OPML 2.0 subscription list (mirrors parse_opml).

    Mail feeds are excluded — their pseudo-URL (`newsletter:{sender_email}`) is
    not a fetchable feed URL, so re-importing it elsewhere would be meaningless.
    """
    import xml.etree.ElementTree as ET

    root = ET.Element("opml", version="2.0")
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = "NewsGator subscriptions"
    body = ET.SubElement(root, "body")
    for feed in feeds:
        if feed.kind != "rss":
            continue
        title = feed.title or feed.url
        ET.SubElement(
            body,
            "outline",
            text=title,
            title=title,
            type="rss",
            xmlUrl=feed.url,
        )
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def canonicalize_url(url: str) -> str:
    """Strip tracking params and normalize — used for cross-feed dedupe (SPEC §9).

    Any YouTube video URL (watch, youtu.be, /shorts, /live, /embed, m./music.) collapses to
    `https://www.youtube.com/watch?v=<id>`; `si`, `t`, `list`, … are dropped (YOUTUBE_PLAN 3.4).
    """
    video_url = youtube.canonical_url(url)
    if video_url:
        return video_url
    parts = urlparse(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query)
        if not k.startswith(TRACKING_PARAMS_PREFIXES) and k not in TRACKING_PARAMS_EXACT
    ]
    scheme = parts.scheme.lower() or "https"
    netloc = parts.netloc.lower()
    return urlunparse((scheme, netloc, parts.path, "", urlencode(query), ""))


async def _http_get(feed: Feed) -> tuple[int, bytes, dict[str, str]]:
    """Fetch feed bytes honoring ETag/Last-Modified. Returns (status, body, headers).

    Isolated for testability (tests monkeypatch this).
    """
    headers = {"User-Agent": USER_AGENT}
    if feed.etag:
        headers["If-None-Match"] = feed.etag
    if feed.last_modified:
        headers["If-Modified-Since"] = feed.last_modified
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        resp = await client.get(feed.url, headers=headers)
    return resp.status_code, resp.content, dict(resp.headers)


def _parse_entries(content: bytes) -> tuple[str, list[feedparser.FeedParserDict]]:
    """Blocking feedparser — runs in a thread via caller."""
    parsed = feedparser.parse(content)
    return str(parsed.feed.get("title", "")), list(parsed.entries)


def _entry_guid(entry: feedparser.FeedParserDict) -> str:
    return str(entry.get("id") or entry.get("link") or entry.get("title", ""))


def _entry_published(entry: feedparser.FeedParserDict) -> datetime | None:
    for key in ("published", "updated"):
        raw = entry.get(key)
        if isinstance(raw, str) and raw:
            try:
                dt = parsedate_to_datetime(raw)
                return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
            except (TypeError, ValueError):
                pass  # ISO 8601 (Atom) — fall through to feedparser's parsed struct
        struct = entry.get(f"{key}_parsed")
        if isinstance(struct, tuple):
            return datetime.fromtimestamp(calendar.timegm(struct), tz=UTC)
    return None


def _entry_image(entry: feedparser.FeedParserDict) -> str | None:
    """First image URL from the RSS entry.

    Priority: media:content → media:thumbnail → image/* enclosures/links →
    first meaningful <img> in the entry's own HTML body (WordPress feeds like
    bbox-mag embed the lead image there instead of using media tags).
    """
    for media in entry.get("media_content") or []:
        url = media.get("url")
        medium = media.get("medium", "")
        mtype = str(media.get("type", ""))
        if url and (medium == "image" or mtype.startswith("image/") or not medium):
            return str(url)
    for thumb in entry.get("media_thumbnail") or []:
        if thumb.get("url"):
            return str(thumb["url"])
    for enc in entry.get("enclosures") or []:
        if enc.get("href") and str(enc.get("type", "")).startswith("image/"):
            return str(enc["href"])
    for link in entry.get("links") or []:
        if (
            link.get("rel") == "enclosure"
            and link.get("href")
            and str(link.get("type", "")).startswith("image/")
        ):
            return str(link["href"])
    return _inline_image(entry)


_IMG_SRC_RE = re.compile(r"<img\b[^>]*?src=[\"']([^\"']+)[\"'][^>]*>", re.IGNORECASE)
_PIXEL_RE = re.compile(r"\b(?:width|height)\s*=\s*[\"']?1(?:px)?[\"']?[\s>]", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(
    r"/(?:placeholder|spacer|blank|transparent)[^/]*\.(?:svg|gif|png)$", re.IGNORECASE
)


def inline_image_from_html(html: str, base: str = "") -> str | None:
    """First real <img src> in HTML.

    Skips data: URIs, 1x1 tracking pixels, emoji/smiley sprites, and lazy-load
    placeholders (e.g. PlayStation Blog ships src="placeholder.svg" with the
    real URL in data-src — which feedparser's sanitizer strips — so the entry
    counts as image-less and fulltext's og:image recovery takes over).
    """
    for match in _IMG_SRC_RE.finditer(html):
        src, tag = match.group(1), match.group(0)
        if src.startswith(("data:", "//feedsportal.com", "//feedburner.com")):
            continue
        if _PIXEL_RE.search(tag) or "emoji" in src or "smiley" in src:
            continue
        if _PLACEHOLDER_RE.search(src):
            continue
        if src.startswith("//"):
            return "https:" + src
        if src.startswith(("http://", "https://")):
            return src
        return urljoin(base, src) if base else None
    return None


def _inline_image(entry: feedparser.FeedParserDict) -> str | None:
    """First real <img src> in the entry's HTML content/summary."""
    html = ""
    if entry.get("content"):
        html = str(entry.content[0].get("value", ""))
    elif entry.get("summary"):
        html = str(entry.summary)
    return inline_image_from_html(html, str(entry.get("link", "")))


def effective_interval_min(feed: Feed) -> int:
    """Adaptive polling (SPEC §9): slow down on empty polls and on failures."""
    cfg = settings
    base: int = feed.poll_interval_min or 30
    failures: int = feed.consecutive_failures or 0
    if failures > 0:
        # Exponential backoff, capped ~12h
        backoff = base * (2 ** min(failures, 6))
        return int(min(backoff, 12 * 60))
    # No new items → double interval up to the configured max
    empty_factor = 2 ** min(feed.empty_polls or 0, 3)
    return int(min(base * empty_factor, cfg.poll_interval_max_minutes))


def is_due(feed: Feed, now: datetime) -> bool:
    if not feed.is_enabled:
        return False
    if feed.last_fetched_at is None:
        return True
    return feed.last_fetched_at + timedelta(minutes=effective_interval_min(feed)) <= now


async def poll_feed(session: AsyncSession, feed: Feed) -> int:
    """Poll one feed: fetch, dedupe, store new articles, fetch full text.

    Returns number of new articles. All state persisted per-stage; failures update
    the failure policy counters (SPEC §9) and never raise to the scheduler.
    """
    await activity.emit(session, "ingest", "feed_poll_start", {"feed": feed.title or feed.url})
    await session.commit()
    try:
        new_count = await _poll_feed_inner(session, feed)
    except Exception as exc:
        logger.warning("feed poll failed: %s", feed.url, exc_info=True)
        await _record_failure(session, feed, exc)
        return 0

    feed.last_fetched_at = datetime.now(UTC)
    feed.consecutive_failures = 0
    feed.first_failure_at = None
    feed.last_error = None
    feed.empty_polls = 0 if new_count > 0 else feed.empty_polls + 1
    await activity.emit(
        session,
        "ingest",
        "feed_poll_done",
        {"feed": feed.title or feed.url, "new_articles": new_count},
    )
    await session.commit()
    return new_count


async def _fetch_entries(feed: Feed) -> list[feedparser.FeedParserDict] | None:
    """Conditional GET + parse. None when the feed is not modified."""
    status_code, content, headers = await _http_get(feed)

    if status_code == HTTPStatus.NOT_MODIFIED:  # not modified
        return None
    if status_code >= HTTPStatus.BAD_REQUEST:
        raise RuntimeError(f"HTTP {status_code}")

    feed.etag = headers.get("etag")
    feed.last_modified = headers.get("last-modified")

    title, entries = await anyio.to_thread.run_sync(_parse_entries, content)
    if title and not feed.title:
        feed.title = title
    return entries


async def _poll_feed_inner(session: AsyncSession, feed: Feed) -> int:
    entries = await _fetch_entries(feed)
    if entries is None:
        return 0

    cutoff, window = _backfill_cutoff(feed)

    new_count = 0
    skipped_old = 0
    llm_handoff: list[int] = []
    # Articles needing a full-text fetch. We do NOT fetch inline here: the INSERT
    # below would otherwise hold SQLite's single writer lock across the whole
    # robots → direct → archive.is network chain (tens of seconds per article),
    # starving every other writer (scheduler / LLM worker / API). Fetch full text
    # AFTER the batch commit, in a short per-article transaction instead.
    fulltext_pending: list[int] = []
    for entry in entries:
        guid = _entry_guid(entry)
        link = str(entry.get("link", ""))
        if not guid or not link:
            continue
        published = _entry_published(entry)
        # Undated entries are kept: over-including once is harmless (dedupe),
        # dropping an un-dateable new item would lose it forever.
        if cutoff is not None and published is not None and published < cutoff:
            skipped_old += 1
            continue
        if await _is_duplicate(session, feed, guid, link):
            continue

        article = _new_article(feed, entry, guid, link, published)
        session.add(article)
        await session.flush()  # assign id before fulltext stage

        if feed.fetch_fulltext:
            fulltext_pending.append(article.id)
        else:
            article.processing_state = "fulltext"
            llm_handoff.append(article.id)
        new_count += 1

    if skipped_old:
        await activity.emit(
            session,
            "ingest",
            "backfill_skipped",
            {
                "feed": feed.title or feed.url,
                "skipped_old": skipped_old,
                "backfill_days": window if window is not None else 0,
            },
        )
    await session.commit()
    await _fetch_pending_fulltext(session, feed, fulltext_pending, llm_handoff)
    # Hand off to the LLM queue (summarize → embed → cluster) only AFTER the
    # commit: the worker reads through a fresh session, so enqueuing earlier
    # races the commit and silently drops the article (stuck in 'fulltext').
    if llm_handoff:
        from app.services.process import enqueue_article

        for article_id in llm_handoff:
            enqueue_article(article_id)
    return new_count


def _backfill_cutoff(feed: Feed) -> tuple[datetime | None, int | None]:
    """Backfill window (SPEC §9): only on the very first poll, skip entries older
    than the feed's window (settings default when unset, 0 = everything).
    Later polls rely on (feed_id, guid)/URL dedupe — the window never re-applies.
    Returns (cutoff, window days).
    """
    cutoff: datetime | None = None
    window: int | None = None
    if feed.last_fetched_at is None:
        window = feed.backfill_days
        if window is None:
            window = settings.feed_backfill_days
        if window > 0:
            cutoff = datetime.now(UTC) - timedelta(days=window)
    return cutoff, window


def _new_article(
    feed: Feed,
    entry: feedparser.FeedParserDict,
    guid: str,
    link: str,
    published: datetime | None,
) -> Article:
    raw_content = ""
    if entry.get("content"):
        raw_content = str(entry.content[0].get("value", ""))
    elif entry.get("summary"):
        raw_content = str(entry.summary)

    return Article(
        feed_id=feed.id,
        guid=guid,
        url=canonicalize_url(link),
        title=str(entry.get("title", "")),
        image_url=_entry_image(entry),
        raw_content=raw_content,
        published_at=published,
        processing_state="fetched",
        **video_detect.youtube_video_fields(canonicalize_url(link)),
    )


async def _fetch_pending_fulltext(
    session: AsyncSession, feed: Feed, pending: list[int], llm_handoff: list[int]
) -> None:
    """Full-text fetch AFTER the batch commit released the writer lock. Each
    article commits on its own (fetch_full_text leaves the state at 'fulltext'),
    so the lock is only held for the quick UPDATE, never across the network.
    """
    for article_id in pending:
        art = await session.get(Article, article_id)
        if art is None:
            continue
        await fetch_full_text(session, art, feed)
        await session.commit()
        llm_handoff.append(article_id)


async def _is_duplicate(session: AsyncSession, feed: Feed, guid: str, link: str) -> bool:
    """Dedupe layers (SPEC §9): (feed_id, guid) then canonical URL."""
    by_guid = await session.scalar(
        select(Article.id).where(Article.feed_id == feed.id, Article.guid == guid)
    )
    if by_guid is not None:
        return True
    canonical = canonicalize_url(link)
    by_url = await session.scalar(select(Article.id).where(Article.url == canonical))
    return by_url is not None


async def _record_failure(session: AsyncSession, feed: Feed, exc: Exception) -> None:
    """Failure policy (SPEC §9): backoff counters; auto-disable after N days."""
    now = datetime.now(UTC)
    feed.consecutive_failures += 1
    if feed.first_failure_at is None:
        feed.first_failure_at = now
    feed.last_error = f"{type(exc).__name__}: {exc}"[:1000]
    feed.last_fetched_at = now  # backoff is measured from last attempt

    disabled = False
    if now - feed.first_failure_at >= timedelta(days=settings.feed_disable_after_days):
        feed.is_enabled = False
        disabled = True

    await activity.emit(
        session,
        "ingest",
        "feed_disabled" if disabled else "feed_poll_error",
        {
            "feed": feed.title or feed.url,
            "error": feed.last_error,
            "consecutive_failures": feed.consecutive_failures,
        },
        level="error",
    )
    await session.commit()


# Strong references to in-flight background polls (the loop only weak-refs tasks).
_background_tasks: set[asyncio.Task[None]] = set()


def poll_feeds_background(feed_ids: list[int]) -> None:
    """Kick an immediate background poll for newly added feeds.

    Uses its own DB session (the request session is closed by then); per-feed
    errors are contained by poll_feed. Skipped when ENVIRONMENT=test, same as
    the scheduler.
    """
    if not feed_ids or settings.environment == "test":
        return
    unique_ids = list(dict.fromkeys(feed_ids))
    task = asyncio.create_task(poll_feeds_by_id(unique_ids))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def poll_feeds_by_id(feed_ids: list[int]) -> None:
    """Poll the given feeds now (enabled ones only), each failure isolated."""
    async for session in get_session():
        for feed_id in feed_ids:
            feed = await session.get(Feed, feed_id)
            if feed is not None and feed.is_enabled:
                await poll_feed(session, feed)
        break
