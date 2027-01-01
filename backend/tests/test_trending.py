"""Trending words API: window bucketing, multilingual stopwords, ranking."""

import importlib.util
import subprocess
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
import spacy
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.conftest import setup_admin

from app.api import trending
from app.core.config import settings
from app.models import Article, Feed, UserFeed, utcnow

_PL_MODEL_INSTALLED = importlib.util.find_spec("pl_core_news_sm") is not None


@pytest.fixture(autouse=True)
def _hermetic_pos(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep trending tests hermetic: no spaCy model is loaded or downloaded
    unless a test opts in (the Polish end-to-end test does)."""
    monkeypatch.setattr(settings, "trending_pos_enabled", False)
    # feature gate on so the endpoint tests below exercise ranking, not the 404
    monkeypatch.setattr(settings, "trending_enabled", True)
    trending._nlp_cache.clear()
    trending._token_cache.clear()
    yield
    trending._nlp_cache.clear()
    trending._token_cache.clear()


SeedItem = tuple[datetime | None, str, str | None]  # (published_at, title, headline)


async def _seed(factory: async_sessionmaker[AsyncSession], items: Sequence[SeedItem]) -> None:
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


async def test_disabled_flag_returns_404(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "trending_enabled", False)
    await setup_admin(client)  # auth runs before the gate; 401 would mask it
    r = await client.get("/api/trending")
    assert r.status_code == 404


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


async def test_short_single_words_included(
    client: AsyncClient, db_session: async_sessionmaker[AsyncSession]
) -> None:
    """Short words (2-3 chars) rank as unigrams too — no length threshold;
    the >=2 mention floor keeps one-off noise out."""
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

    usa = _item(payload, "unigrams", "usa")
    assert usa is not None  # 3 chars — no >3 threshold anymore
    assert usa["count"] == 2
    ai = _item(payload, "unigrams", "ai")
    assert ai is not None  # 2 chars
    assert ai["count"] == 2
    governance = _item(payload, "unigrams", "governance")
    assert governance is not None
    assert governance["count"] == 2
    # one-off words stay out via the mention floor, not via length
    assert _item(payload, "unigrams", "plan") is None
    bigram = _item(payload, "bigrams", "usa ai")
    assert bigram is not None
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
    """Each term shows at most 10 samples and they must be the newest articles."""
    now = utcnow()
    await setup_admin(client)
    ordinals = [
        "pierwsze",
        "drugie",
        "trzecie",
        "czwarte",
        "piąte",
        "szóste",
        "siódme",
        "ósme",
        "dziewiąte",
        "dziesiąte",
        "jedenaste",
    ]
    # 11 articles per term: a term appearing in every seeded article would trip
    # the background-term cap (terms in >half the window's articles are dropped),
    # so the second term keeps the cap from filtering the one under test
    await _seed(
        db_session,
        [
            (now - timedelta(hours=i + 1), f"Kartofle {ordinal}", None)
            for i, ordinal in enumerate(ordinals)
        ]
        + [
            (now - timedelta(hours=i + 13), f"Marchewka {ordinal}", None)
            for i, ordinal in enumerate(ordinals)
        ],
    )
    payload = await _get(client, days=3)
    kartofle = _item(payload, "unigrams", "kartofle")
    assert kartofle is not None
    assert kartofle["count"] == 11
    assert [s["title"] for s in kartofle["samples"]] == [
        f"Kartofle {ordinal}" for ordinal in ordinals[:10]
    ]


# --- POS filtering (trending_pos_enabled) ----------------------------------


def _fake_nlp(tags: dict[str, str], lemmas: dict[str, str] | None = None) -> Any:
    """Minimal spaCy-like pipeline: tags each whitespace-separated word by lookup."""

    class _Token:
        def __init__(self, text: str, pos: str, lemma: str) -> None:
            self.text = text
            self.pos_ = pos
            self.lemma_ = lemma

    class _Nlp:
        def __call__(self, text: str) -> list[_Token]:
            return [
                _Token(word, tags.get(word, "X"), (lemmas or {}).get(word, word))
                for word in text.split()
            ]

    return _Nlp()


def test_article_tokens_keeps_only_nouns_and_verbs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "trending_pos_enabled", True)
    monkeypatch.setattr(
        trending,
        "_get_nlp",
        lambda lang: _fake_nlp(
            {
                "Prezydent": "PROPN",
                "widzi": "VERB",
                "miasto": "NOUN",
                "szybko": "ADV",
                "w": "ADP",
                "42": "NOUN",  # digits are dropped even with a kept tag
                "nie": "NOUN",  # the stopword list must NOT apply on the POS path
                "jest": "AUX",  # copula: dropped by tag
                "może": "VERB",  # modal verb: dropped by lemma, not by tag
            },
            lemmas={"może": "móc"},
        ),
    )
    tokens = trending._article_tokens("Prezydent szybko widzi miasto w 42 nie jest może", "pl")
    assert tokens == ["prezydent", "widzi", "miasto", "nie"]


def test_article_tokens_uses_stored_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "trending_pos_enabled", True)
    asked: list[str | None] = []
    detected: list[str] = []

    def fake_get_nlp(lang: str | None) -> None:
        asked.append(lang)

    def fake_detect(text: str) -> str:
        detected.append(text)
        return "en"

    monkeypatch.setattr(trending, "_get_nlp", fake_get_nlp)
    monkeypatch.setattr(trending, "detect", fake_detect)

    trending._article_tokens("Prezydent widzi miasto", "pl")  # stored language: no detect
    assert asked == ["pl"]
    assert detected == []

    trending._article_tokens("The president speaks", "")  # empty: detect fallback
    assert asked == ["pl", "en"]
    assert detected == ["The president speaks"]

    trending._article_tokens("jakaś treść", "zh-cn")  # normalised to two letters
    assert asked == ["pl", "en", "zh"]


def test_get_nlp_short_circuits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "trending_pos_enabled", False)
    assert trending._get_nlp("pl") is None  # disabled: never loads

    monkeypatch.setattr(settings, "trending_pos_enabled", True)
    assert trending._get_nlp("ja") is None  # no model for the language
    assert trending._get_nlp(None) is None
    assert trending._nlp_cache == {}  # nothing was even attempted


def test_load_model_failure_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[str] = []

    def fake_load(name: str) -> Any:
        loads.append(name)
        raise OSError("not installed")

    def fake_run(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.CalledProcessError(1, "spacy download")

    monkeypatch.setattr(settings, "trending_pos_enabled", True)
    monkeypatch.setattr(spacy, "load", fake_load)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert trending._get_nlp("pl") is None  # load fails, download fails
    assert loads == ["pl_core_news_sm"]
    assert trending._get_nlp("pl") is None  # cached failure: no second attempt
    assert loads == ["pl_core_news_sm"]


def test_load_model_non_oserror_failure_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    # A corrupt/incompatible model raises ValueError, not OSError — it must
    # still fall back instead of 500-ing the endpoint.
    loads: list[str] = []

    def fake_load(name: str) -> Any:
        loads.append(name)
        raise ValueError("corrupt model")

    def fake_run(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.CalledProcessError(1, "spacy download")

    monkeypatch.setattr(settings, "trending_pos_enabled", True)
    monkeypatch.setattr(spacy, "load", fake_load)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert trending._get_nlp("pl") is None
    assert trending._get_nlp("pl") is None  # cached: no second attempt
    assert loads == ["pl_core_news_sm"]


@pytest.mark.skipif(not _PL_MODEL_INSTALLED, reason="pl_core_news_sm not installed")
async def test_pos_filtering_end_to_end_pl(
    client: AsyncClient,
    db_session: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the Polish model available, adjectives, copula and modal verbs drop
    out and nouns survive — the fix for function words like "może"/"jest"
    reaching trending."""
    monkeypatch.setattr(settings, "trending_pos_enabled", True)
    monkeypatch.setattr(trending, "detect", lambda text: "pl")
    now = utcnow()
    await setup_admin(client)
    await _seed(
        db_session,
        [
            (now - timedelta(hours=1), "Prezydent podpisał ustawę", None),
            (now - timedelta(hours=2), "Prezydent odwiedza senat", None),
            (now - timedelta(hours=3), "Nowy prezydent", None),
            (now - timedelta(hours=4), "Nowy senat", None),
            (now - timedelta(hours=5), "Senat i prezydent", None),
            (now - timedelta(hours=6), "Prezydent może podpisać ustawę", None),
            (now - timedelta(hours=7), "Senat jest nowy", None),
        ],
    )
    payload = await _get(client, days=3)
    prezydent = _item(payload, "unigrams", "prezydent")
    assert prezydent is not None  # proper noun survives
    assert prezydent["count"] == 5  # articles 1, 2, 3, 5, 6
    assert _item(payload, "unigrams", "senat") is not None  # noun survives
    # adjective: appears three times and would rank without POS filtering
    assert _item(payload, "unigrams", "nowy") is None
    # modal verb (VERB-tagged, lemma "móc") and copula (AUX) are function words
    assert _item(payload, "unigrams", "może") is None
    assert _item(payload, "unigrams", "jest") is None
