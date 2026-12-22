"""Trending words API: window bucketing, multilingual stopwords, ranking."""

from datetime import datetime, timedelta
from typing import Any, cast

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.conftest import setup_admin

from app.models import Article, Feed, UserFeed, utcnow

SeedItem = tuple[datetime | None, str, str | None]  # (published_at, title, headline)


async def _seed(factory: async_sessionmaker[AsyncSession], items: list[SeedItem]) -> None:
    async with factory() as s:
        feed = Feed(url="https://trending.example.com/rss")
        s.add(feed)
        await s.flush()
        # trending only counts the user's own subscriptions (setup_admin creates user 1)
        s.add(UserFeed(user_id=1, feed_id=feed.id))
        for i, (published_at, title, headline) in enumerate(items):
            s.add(
                Article(
                    feed_id=feed.id,
                    guid=f"g{i}",
                    url=f"https://trending.example.com/{i}",
                    title=title,
                    headline=headline,
                    published_at=published_at,
                )
            )
        await s.commit()


async def _get(client: AsyncClient, days: int = 3) -> dict[str, Any]:
    r = await client.get(f"/api/trending?days={days}")
    assert r.status_code == 200, r.text
    return cast("dict[str, Any]", r.json())


def _item(payload: dict[str, Any], mode: str, term: str) -> dict[str, Any] | None:
    return next((w for w in payload[mode] if w["term"] == term), None)


async def test_trending_requires_auth(client: AsyncClient) -> None:
    r = await client.get("/api/trending")
    assert r.status_code == 401


async def test_unigram_and_bigram_ranking(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    now = utcnow()
    # setup first: /auth/setup subscribes the admin to every pre-existing feed,
    # which would collide with the explicit UserFeed rows _seed adds
    await setup_admin(client)
    await _seed(
        db_session,
        [
            # current window (days=3): [now-3d, now)
            (
                now - timedelta(hours=1),
                "Owsiak rezygnuje z funkcji prezesa WOŚP",
                "Owsiak rezygnuje z WOŚP przed finałem",
            ),
            (now - timedelta(hours=5), "Owsiak i WOŚP: kolejny rozdział", None),
            (now - timedelta(hours=9), "WOŚP: Owsiak komentuje", None),
            (now - timedelta(days=2, hours=1), "Tekst o WOŚP i Owsiak", None),
            # previous window: [now-6d, now-3d)
            (now - timedelta(days=5), "Owsiak: archiwum WOŚP", None),
        ],
    )
    payload = await _get(client, days=3)

    owsiak = _item(payload, "unigrams", "owsiak")
    assert owsiak is not None
    # a1 title+headline = 2, a2 = 1, a3 = 1, a4 = 1 → 5; previous window had 1
    assert owsiak["count"] == 5
    assert owsiak["delta"] == 4
    assert owsiak["articles"] == 4
    # headline is preferred over the raw title in samples; each sample carries
    # its story_id (or the external url for unclustered articles) for linking
    titles = [s["title"] for s in owsiak["samples"]]
    assert "Owsiak rezygnuje z WOŚP przed finałem" in titles
    assert all(s["story_id"] is None and s["url"] for s in owsiak["samples"])

    assert _item(payload, "unigrams", "wośp") is not None
    assert _item(payload, "unigrams", "rezygnuje") is not None  # count 2 passes filter
    # single occurrences are noise
    assert _item(payload, "unigrams", "kolejny") is None
    assert _item(payload, "unigrams", "komentuje") is None
    # previous-window-only term must not appear
    assert _item(payload, "unigrams", "archiwum") is None

    # bigrams: consecutive non-stopword pairs ("i", "z" dropped before pairing)
    bigram = _item(payload, "bigrams", "owsiak rezygnuje")
    assert bigram is not None
    assert bigram["count"] == 2  # a1 title + a1 headline
    assert _item(payload, "bigrams", "owsiak wośp") is None  # only a2 → count 1


async def test_stopwords_are_filtered(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    now = utcnow()
    await setup_admin(client)
    await _seed(
        db_session,
        [
            (now - timedelta(hours=1), "To nie jest test, to nie jest stopword", None),
            (now - timedelta(hours=2), "To nie jest test, tylko stopword", None),
            # English articles must be filtered by the same mechanism
            (now - timedelta(hours=3), "The president met the chancellor", None),
            (now - timedelta(hours=4), "President speaks about chancellor policy", None),
        ],
    )
    payload = await _get(client, days=3)

    for stop in ("to", "nie", "jest", "the"):
        assert _item(payload, "unigrams", stop) is None
    test_word = _item(payload, "unigrams", "test")
    assert test_word is not None
    assert test_word["count"] == 2
    president = _item(payload, "unigrams", "president")
    assert president is not None
    assert president["count"] == 2


async def test_article_cap_drops_background_terms(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    """A term in over half the window's articles is background, not a buzz."""
    now = utcnow()
    items: list[SeedItem] = [
        (now - timedelta(hours=i), f"Artykuł numer {i} o tle", None) for i in range(6)
    ]
    items += [
        (now - timedelta(hours=10 + i), f"Rzadki tekst {i} z akcentem", None) for i in range(2)
    ]
    items += [(now - timedelta(hours=20 + i), f"Inny tekst {i}", None) for i in range(2)]
    await setup_admin(client)
    await _seed(db_session, items)
    payload = await _get(client, days=3)

    # 10 articles in window → cap = 5; "tle" appears in 6 of them
    assert _item(payload, "unigrams", "tle") is None
    assert _item(payload, "unigrams", "artykuł") is None
    # "rzadki" appears in 2 ≤ 5 → survives
    assert _item(payload, "unigrams", "rzadki") is not None


async def test_window_boundary_excludes_old_articles(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    now = utcnow()
    await setup_admin(client)
    await _seed(
        db_session,
        [
            (now - timedelta(hours=2), "Neon świeci nad Wisłą: neon", None),
            (now - timedelta(days=10), "Neon: archiwum neon", None),
        ],
    )
    payload = await _get(client, days=3)

    neon = _item(payload, "unigrams", "neon")
    assert neon is not None
    # only the recent article counts; the 10-day-old one is outside both windows
    assert neon["count"] == 2
    assert neon["articles"] == 1


async def test_short_single_words_excluded(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    """Single words need more than 3 characters; bigrams keep short parts."""
    now = utcnow()
    await setup_admin(client)
    await _seed(
        db_session,
        [
            (now - timedelta(hours=1), "USA AI governance plan", None),
            (now - timedelta(hours=2), "USA AI governance rules", None),
        ],
    )
    payload = await _get(client, days=3)

    assert _item(payload, "unigrams", "usa") is None  # 3 chars is not >3
    assert _item(payload, "unigrams", "ai") is None  # 2 chars
    governance = _item(payload, "unigrams", "governance")
    assert governance is not None
    assert governance["count"] == 2
    bigram = _item(payload, "bigrams", "usa ai")
    assert bigram is not None  # bigrams keep the short words
    assert bigram["count"] == 2


async def test_only_subscribed_feeds_are_counted(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    """Regression: articles from feeds without a UserFeed row must not leak in."""
    now = utcnow()
    await setup_admin(client)
    async with db_session() as s:
        own = Feed(url="https://trending.example.com/rss")
        other = Feed(url="https://other.example.com/rss")
        s.add_all([own, other])
        await s.flush()
        s.add(UserFeed(user_id=1, feed_id=own.id))
        # twice in the subscribed feed → count passes _MIN_MENTIONS on its own
        for i, title in enumerate(("Owsiak komentuje", "Owsiak: komentarz dnia")):
            s.add(
                Article(
                    feed_id=own.id,
                    guid=f"own{i}",
                    url=f"https://trending.example.com/{i}",
                    title=title,
                    headline=None,
                    published_at=now - timedelta(hours=1 + i),
                )
            )
        # twice in the unsubscribed feed → would pass _MIN_MENTIONS if it leaked
        for i in range(2):
            s.add(
                Article(
                    feed_id=other.id,
                    guid=f"o{i}",
                    url=f"https://other.example.com/{i}",
                    title="Bunkier pod ministerstwem",
                    headline=None,
                    published_at=now - timedelta(hours=1 + i),
                )
            )
        await s.commit()
    payload = await _get(client, days=3)
    assert _item(payload, "unigrams", "owsiak") is not None
    assert _item(payload, "unigrams", "bunkier") is None


async def test_no_feeds_returns_empty_payload(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    """A user with no subscriptions gets an empty result, not the whole archive."""
    now = utcnow()
    # setup runs before the feed exists → the admin subscribes to nothing
    await setup_admin(client)
    async with db_session() as s:
        feed = Feed(url="https://trending.example.com/rss")
        s.add(feed)
        await s.flush()
        s.add(
            Article(
                feed_id=feed.id,
                guid="g0",
                url="https://trending.example.com/0",
                title="Owsiak rezygnuje",
                headline=None,
                published_at=now - timedelta(hours=1),
            )
        )
        await s.commit()
    payload = await _get(client, days=3)
    assert payload["unigrams"] == []
    assert payload["bigrams"] == []


async def test_samples_are_newest_first(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    """Each term shows at most 3 samples and they must be the newest articles."""
    now = utcnow()
    await setup_admin(client)
    await _seed(
        db_session,
        [
            (now - timedelta(hours=1), "Kartofle pierwsze", None),
            (now - timedelta(hours=2), "Kartofle drugie", None),
            (now - timedelta(hours=3), "Kartofle trzecie", None),
            (now - timedelta(hours=4), "Kartofle czwarte", None),  # oldest → dropped
        ],
    )
    payload = await _get(client, days=3)
    kartofle = _item(payload, "unigrams", "kartofle")
    assert kartofle is not None
    assert kartofle["count"] == 4
    assert [s["title"] for s in kartofle["samples"]] == [
        "Kartofle pierwsze",
        "Kartofle drugie",
        "Kartofle trzecie",
    ]
