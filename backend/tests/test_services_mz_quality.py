"""Behaviour pinned while removing quality-gate findings from services m-z."""

import logging

import pytest

from app.services import mailnews, usage, vectorstore, video_detect
from app.services.vectorstore import EMBED_DIM, SqliteVecStore


def _vec(*head: float) -> list[float]:
    return [*head] + [0.0] * (EMBED_DIM - len(head))


async def test_story_centroids_batch_read_uses_chunks(db_session) -> None:
    async with db_session() as s:
        store = SqliteVecStore(s)
        await store.ensure_tables()
        await store.upsert_story_centroid(10, _vec(1.0))
        await store.upsert_story_centroid(11, _vec(0.0, 5.0))
        got = await store.get_story_centroids([10, 11, 404])
        assert set(got) == {10, 11}
        assert got[10][0] == 1.0 and got[11][1] == 5.0
        assert await store.get_story_centroids([]) == {}


async def test_story_centroids_fall_back_to_point_lookups(db_session, caplog) -> None:
    async with db_session() as s:
        store = SqliteVecStore(s)
        await store.ensure_tables()
        await store.upsert_story_centroid(10, _vec(2.0))

        async def broken(_ids: list[int]) -> dict[int, list[float]]:
            raise ValueError("layout")

        monkeypatch_target = store
        monkeypatch_target.__dict__["_centroids_from_chunks"] = broken
        with caplog.at_level(logging.DEBUG, logger=vectorstore.logger.name):
            got = await store.get_story_centroids([10, 404])
        assert list(got) == [10] and got[10][0] == 2.0
        assert any(r.exc_info for r in caplog.records)


def test_usage_record_never_raises_and_logs(caplog) -> None:
    class _BadSession:
        def add(self, _row: object) -> None:
            raise RuntimeError("db down")

    with caplog.at_level(logging.DEBUG, logger=usage.logger.name):
        usage.record(_BadSession(), "chat", endpoint="e", model="m", latency_ms=1)
    assert any(r.exc_info for r in caplog.records)


def test_unusable_message_parses_to_none() -> None:
    assert mailnews.parse_message(1, b"") is None


def test_detect_video_swallows_internal_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise ValueError("bad html")

    monkeypatch.setattr(video_detect, "find_video", boom)
    assert video_detect.detect_video("<html></html>") is None


def test_untrusted_xml_with_entity_expansion_is_rejected() -> None:
    import pytest
    from defusedxml.common import DefusedXmlException

    from app.services.ingest import parse_opml
    from app.services.youtube import parse_caption_xml

    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        b'<opml><body><outline text="&b;" xmlUrl="https://e.example/f"/></body></opml>'
    )
    with pytest.raises(DefusedXmlException):
        parse_opml(bomb)
    with pytest.raises(Exception, match="caption XML"):
        parse_caption_xml(bomb.decode())
