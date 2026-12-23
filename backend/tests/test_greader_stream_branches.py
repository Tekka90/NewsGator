"""Characterization of GReaderClient.fetch_stream item parsing edge cases."""

import json
from typing import Any

from app.services.readers import greader
from app.services.readers.greader import GReaderClient


async def _fetch(monkeypatch, items: list[dict[str, Any]]):
    async def fake(*_a: Any, **_k: Any) -> tuple[int, bytes, dict[str, str]]:
        return 200, json.dumps({"items": items}).encode(), {}

    monkeypatch.setattr(greader, "_http_request", fake)
    got, _ = await GReaderClient("https://h", auth_token="t").fetch_stream()
    return got


async def test_fetch_stream_malformed_fields(monkeypatch) -> None:
    got = await _fetch(
        monkeypatch,
        [
            {  # junk canonical/alternate entries are skipped, the first valid href wins
                "id": "a",
                "canonical": ["x", {"nohref": 1}],
                "alternate": ["y", {"href": ""}, {"href": "https://alt.example/p"}],
                "published": "bad",
                "crawlTimeMsec": "bad",
                "origin": "notadict",
                "categories": [1, "user/-/state/com.google/read"],
                "content": {"content": ""},
                "summary": {"content": "<p>sum</p>"},
                "enclosure": [
                    "junk",
                    {"href": "https://e.example/a.mp3", "type": "audio/mpeg"},
                    {"type": "image/png"},
                ],
            },
            {  # published OK but crawl time unparsable; enclosure not a list
                "id": "b",
                "published": 1_700_000_000,
                "crawlTimeMsec": "bad",
                "enclosure": {"href": "https://e.example/i.png", "type": "image/png"},
                "content": {"content": '<img src="https://img.example/x.jpg">'},
            },
            {"id": "c", "published": None, "crawlTimeMsec": "1700000000000"},
        ],
    )
    a, b, c = got
    assert a.url == "https://alt.example/p"
    assert a.published_at is None and a.crawled_at is None
    assert a.origin_feed_title is None and a.is_read is True
    assert a.raw_content == "sum" and a.image_url is None
    assert b.published_at is not None and b.published_at.year == 2023
    assert b.crawled_at is None
    assert b.image_url == "https://img.example/x.jpg"
    assert c.published_at == c.crawled_at and c.published_at is not None
