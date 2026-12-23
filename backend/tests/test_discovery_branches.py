"""Characterization tests for the branches of discovery's parse/probe/verification pipeline."""

import asyncio
import time
from typing import Any

import feedparser
import pytest
from tests import test_cov_svc_discovery as _base
from tests.test_cov_svc_discovery import _items, _rss

from app.services import discovery

net = _base.net

# --- _parse_feed_sync ---


def test_parse_feed_sync_uses_content_body_length(net) -> None:
    entries = "".join(
        f"<item><title>T{i}</title><link>https://site.test/a{i}</link>"
        f"<content:encoded xmlns:content='http://purl.org/rss/1.0/modules/content/'>"
        f"{'y' * 900}</content:encoded></item>"
        for i in range(2)
    )
    net["feeds"]["https://content.test/rss"] = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>C</title>'
        f"<link>https://content.test</link>{entries}</channel></rss>"
    )
    net["pages"]["https://site.test/a0"] = (200, "text/html", "<p>free</p>")
    net["pages"]["https://site.test/a1"] = (200, "text/html", "<p>free</p>")
    res = discovery._parse_feed_sync("https://content.test/rss")
    assert res is not None and res["access_level"] == "free_full"


def test_parse_feed_sync_non_http_links_skip_paywall_probe(net) -> None:
    net["feeds"]["https://rel.test/rss"] = _rss(
        [{"title": "T", "link": "/relative", "desc": "d"}]
    )
    res = discovery._parse_feed_sync("https://rel.test/rss")
    assert res is not None and res["access_level"] == "free_excerpt"
    assert net["calls"] == []


def test_parse_feed_sync_link_errors_and_non_200_do_not_mark_paywall(net) -> None:
    net["feeds"]["https://err.test/rss"] = _rss(
        [
            {"title": "A", "link": "https://boom.test/1", "desc": "d"},
            {"title": "B", "link": "https://gone.test/1", "desc": "d"},
        ]
    )
    net["boom"].add("https://boom.test/1")
    net["pages"]["https://gone.test/1"] = (404, "text/html", '<div class="paywall">')
    res = discovery._parse_feed_sync("https://err.test/rss")
    assert res is not None and res["access_level"] == "free_excerpt"


def test_parse_feed_sync_html_paywalled_flag_skips_link_probe(net) -> None:
    net["feeds"]["https://flag.test/rss"] = _rss(_items(2, desc="d"))
    res = discovery._parse_feed_sync("https://flag.test/rss", True)
    assert res is not None and res["access_level"] == "paywalled"
    assert net["calls"] == []


def test_parse_feed_sync_swallows_parser_errors(net, monkeypatch) -> None:
    def boom(_: str) -> Any:
        raise RuntimeError("parse failed")

    monkeypatch.setattr(feedparser, "parse", boom)
    assert discovery._parse_feed_sync("https://x.test/rss") is None


def test_parse_feed_sync_ignores_titleless_entries_and_undated_feed(net) -> None:
    net["feeds"]["https://mix.test/rss"] = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Mix</title>'
        "<link>https://mix.test</link>"
        "<item><link>https://mix.test/untitled</link><description>d</description></item>"
        "<item><title>Named</title><link>https://mix.test/n</link><description>d</description>"
        "</item></channel></rss>"
    )
    res = discovery._parse_feed_sync("https://mix.test/rss", True)
    assert res is not None
    assert res["newest_ts"] is None
    assert res["sample_titles"] == ["Named"]
    assert res["sample_articles"] == [
        {"title": "Named", "url": "https://mix.test/n", "published_at": ""}
    ]


# --- _probe_url ---


_ALT = '<link rel="alternate" type="application/rss+xml" href="{}">'


async def test_probe_url_skips_failing_alternate_and_takes_next(net) -> None:
    net["pages"]["https://alt.test/home"] = (
        200,
        "text/html; charset=utf-8",
        _ALT.format("/dead.xml") + _ALT.format("/live.xml"),
    )
    net["feeds"]["https://alt.test/live.xml"] = _rss(_items(1))
    res = await discovery._probe_url("https://alt.test/home")
    assert res is not None and res["url"] == "https://alt.test/live.xml"
    assert res["access_level"] == "free_excerpt"


async def test_probe_url_page_fetch_error_falls_back_to_common_paths(net) -> None:
    net["boom"].add("https://down.test/home")
    net["feeds"]["https://down.test/feed.xml"] = _rss(_items(1))
    res = await discovery._probe_url("https://down.test/home")
    assert res is not None and res["url"] == "https://down.test/feed.xml"


async def test_probe_url_non_html_or_error_pages_fall_back(net) -> None:
    net["pages"]["https://json.test/home"] = (200, "application/json", _ALT.format("/a.xml"))
    net["feeds"]["https://json.test/a.xml"] = _rss(_items(1))
    net["feeds"]["https://json.test/rss"] = _rss(_items(1), title="Common")
    res = await discovery._probe_url("https://json.test/home")
    assert res is not None and res["url"] == "https://json.test/rss"

    net["pages"]["https://nf.test/home"] = (404, "text/html", _ALT.format("/a.xml"))
    net["feeds"]["https://nf.test/a.xml"] = _rss(_items(1))
    assert await discovery._probe_url("https://nf.test/home") is None


async def test_probe_url_paywall_flag_reaches_common_paths_and_feedsearch(net) -> None:
    wall = '<script>{"isAccessibleForFree": false}</script>'
    net["pages"]["https://wall.test/home"] = (200, "text/html", wall)
    net["feeds"]["https://wall.test/atom.xml"] = _rss(_items(1, desc="d"))
    res = await discovery._probe_url("https://wall.test/home")
    assert res is not None and res["access_level"] == "paywalled"

    net["pages"]["https://wall2.test/home"] = (200, "text/html", wall)
    net["pages"]["https://feedsearch.dev/api/v1/search?url=wall2.test"] = (
        200,
        "application/json",
        '[{"url": "https://wall2.test/odd"}]',
    )
    net["feeds"]["https://wall2.test/odd"] = _rss(_items(1, desc="d"))
    res = await discovery._probe_url("https://wall2.test/home")
    assert res is not None and res["access_level"] == "paywalled"


async def test_probe_url_rejects_empty_host_and_blocked_hosts(net) -> None:
    assert await discovery._probe_url("not a url") is None
    for host in ("google.", "duckduckgo.", "bing.", "yahoo.", "youtube."):
        assert await discovery._probe_url(f"https://www.{host}com/x") is None
    for tail in ("/a.xml", "/a.atom", "/a.rss", "/x/feed", "/x/rss"):
        assert await discovery._probe_url(f"https://tail.test{tail}") is None


# --- discover_feeds verification stage ---


class _Run:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)


def _lead(name: str, **kw: Any) -> discovery._Lead:
    base: dict[str, Any] = {
        "site_url": f"https://{name}.test",
        "feed_url": f"https://{name}.test/feed",
        "title": name.upper(),
        "sources": {"directory"},
    }
    return discovery._Lead(**{**base, **kw})


def _result(name: str, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "url": f"https://{name}.test/feed",
        "title": f"{name} feed | Pub",
        "site_url": f"https://{name}.test",
        "description": "",
        "sample_titles": [],
        "sample_articles": [{"title": "t"}],
        "access_level": "free_full",
        "newest_ts": time.time() - 86400,
    }
    return {**base, **kw}


@pytest.fixture()
def pipeline(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "leads": [], "results": {}, "covers": {}, "probed": [], "yield_in_covers": False,
    }

    async def directory(
        themes: list[str], text: str, language: str | None
    ) -> tuple[list[discovery._Lead], int]:
        return state["leads"], 1

    async def probe(lead: discovery._Lead) -> dict[str, Any] | None:
        state["probed"].append(lead.title)
        return state["results"].get(lead.title)

    async def covers(session: Any, terms: list[str], res: dict[str, Any], lead: Any) -> bool:
        if state["yield_in_covers"]:
            await asyncio.sleep(0)
        return state["covers"].get(lead.title, True)

    async def no_news(term: str, language: str, country: str) -> dict[str, tuple[int, str]]:
        return {}

    async def same_term(session: Any, term: str, language: str) -> str:
        return term

    monkeypatch.setattr(discovery, "_news_mentions", no_news)
    monkeypatch.setattr(discovery, "_translate_term", same_term)
    monkeypatch.setattr(discovery, "_directory_leads", directory)
    monkeypatch.setattr(discovery, "_probe_lead", probe)
    monkeypatch.setattr(discovery, "_covers_topic", covers)
    monkeypatch.setattr(discovery, "_pre_score", lambda lead, m, t: float(lead.mentions))
    return state


async def _discover(db_session: Any, run: _Run, **kw: Any) -> list[dict[str, Any]]:
    async with db_session() as session:
        return await discovery.discover_feeds(
            session, mode="catalog", themes=["Tech"], emit=run.emit, **kw
        )


async def test_discover_feeds_scores_orders_and_describes(db_session, pipeline) -> None:
    pipeline["leads"] = [
        _lead("a", mentions=0, subscribers=1500),
        _lead("b", mentions=1, sources={"directory", "news"}),
        _lead("c", mentions=0),
    ]
    pipeline["results"] = {
        "A": _result("a"),
        "B": _result("b", newest_ts=None, site_url="", description="desc"),
        "C": _result("c", newest_ts=time.time() - 40 * 86400, sample_articles=[]),
    }
    run = _Run()
    feeds = await _discover(db_session, run, locale="fr_FR")
    # Scores: b is 2 (mention + language), a is 2 (language + fresh), c is 1 (language).
    # b is probed first, so the a/b tie keeps completion order.
    assert [f["url"] for f in feeds] == [
        "https://b.test/feed",
        "https://a.test/feed",
        "https://c.test/feed",
    ]
    b, a, c = feeds
    assert a["match_reason"] == "Curated list · 1,500 subscribers"
    assert b["match_reason"] == "Curated list, In the news"
    assert a["title"] == "Pub" and a["geographic_scope"] == "national"
    assert a["sources"] == ["directory"] and b["sources"] == ["directory", "news"]
    assert b["site_url"] == "https://b.test" and b["description"] == "desc"
    assert c["sample_articles"] == [] and c["access_level"] == "free_full"
    kinds = [e["type"] for e in run.events]
    assert kinds[0] == "stage" and kinds.count("progress") == 3 and kinds.count("feed") == 3
    assert [e["current"] for e in run.events if e["type"] == "progress"] == [1, 2, 3]
    assert {e["target"] for e in run.events if e["type"] == "progress"} == {"A", "B", "C"}


async def test_discover_feeds_without_language_gives_no_language_bonus(
    db_session, pipeline
) -> None:
    pipeline["leads"] = [_lead("a", mentions=0), _lead("b", mentions=0, title="")]
    pipeline["results"] = {
        "A": _result("a", newest_ts=time.time() - 400 * 86400),
        "": _result("b", title="", description=""),
    }
    pipeline["leads"][1].description = "lead desc"
    feeds = await _discover(db_session, _Run())
    assert [f["url"] for f in feeds] == ["https://b.test/feed"]
    assert feeds[0]["title"] == ""
    assert feeds[0]["description"] == "lead desc"


async def test_discover_feeds_drops_unprobed_duplicate_wrong_language_and_uncovered(
    db_session, pipeline
) -> None:
    pipeline["leads"] = [
        _lead("miss"),
        _lead("ok"),
        _lead("dup"),
        _lead("excl"),
        _lead("lang", language="en"),
        _lead("off"),
        _lead("alias"),
    ]
    pipeline["results"] = {
        "MISS": None,
        "OK": _result("ok"),
        "DUP": _result("ok"),
        "EXCL": _result("excl"),
        "LANG": _result("lang"),
        "OFF": _result("off"),
        "ALIAS": _result("excl"),
    }
    pipeline["covers"] = {"OFF": False}
    pipeline["yield_in_covers"] = True
    run = _Run()
    feeds = await _discover(
        db_session, run, locale="fr_FR", excluded_urls=["https://www.excl.test/feed/"]
    )
    assert [f["url"] for f in feeds] == ["https://ok.test/feed"]
    # excluded leads are never probed
    assert "EXCL" not in pipeline["probed"]
    assert len([e for e in run.events if e["type"] == "progress"]) == 6


async def test_discover_feeds_stops_probing_once_target_reached(
    db_session, pipeline, monkeypatch
) -> None:
    monkeypatch.setattr(discovery, "TARGET_RESULTS", 1)
    monkeypatch.setattr(discovery, "PROBE_CONCURRENCY", 1)
    pipeline["leads"] = [_lead("a", mentions=2), _lead("b", mentions=1), _lead("c", mentions=0)]
    pipeline["results"] = {"A": _result("a"), "B": _result("b"), "C": _result("c")}
    run = _Run()
    feeds = await _discover(db_session, run)
    assert [f["url"] for f in feeds] == ["https://a.test/feed"]
    assert pipeline["probed"] == ["A"]
    assert len([e for e in run.events if e["type"] == "progress"]) == 1
