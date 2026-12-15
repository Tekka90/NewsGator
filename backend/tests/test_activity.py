"""Activity API tests (Milestone 6)."""

from httpx import AsyncClient
from tests.conftest import setup_admin

from app.models import ActivityEvent
from app.services import activity


async def test_recent_requires_auth(client: AsyncClient) -> None:
    assert (await client.get("/api/activity/recent")).status_code == 401


async def test_pipeline_snapshot(client: AsyncClient, db_session) -> None:
    from app.models import Article, Feed

    await setup_admin(client)
    async with db_session() as s:
        feed = Feed(url="https://x.example.com/rss", title="X Feed")
        s.add(feed)
        await s.flush()
        s.add_all([
            Article(feed_id=feed.id, guid="a", url="https://x.example.com/1",
                    title="In flight", processing_state="fulltext"),
            Article(feed_id=feed.id, guid="b", url="https://x.example.com/2",
                    title="Done", processing_state="clustered"),
        ])
        await s.commit()

    r = await client.get("/api/activity/pipeline")
    assert r.status_code == 200
    body = r.json()
    assert body["states"] == ["fetched", "fulltext", "summarized", "embedded", "clustered"]
    titles = {row["title"] for row in body["rows"]}
    assert {"In flight", "Done"} <= titles
    assert body["in_flight"] == 1
    assert body["truncated"] is False
    row = next(r for r in body["rows"] if r["title"] == "In flight")
    assert row["feed_title"] == "X Feed"
    assert row["processing_state"] == "fulltext"


async def test_pipeline_shows_all_in_flight_and_caps_finished(
    client: AsyncClient, db_session
) -> None:
    from app.models import Article, Feed

    await setup_admin(client)
    async with db_session() as s:
        feed = Feed(url="https://x.example.com/rss", title="X Feed")
        s.add(feed)
        await s.flush()
        # an old in-flight article whose id is lower than all finished ones
        s.add(Article(feed_id=feed.id, guid="old", url="https://x.example.com/old",
                      title="Old in flight", processing_state="embedded"))
        for i in range(30):
            s.add(Article(feed_id=feed.id, guid=f"d{i}", url=f"https://x.example.com/d{i}",
                          title=f"Done {i}", processing_state="clustered"))
        await s.commit()

    r = await client.get("/api/activity/pipeline")
    assert r.status_code == 200
    body = r.json()
    assert body["in_flight"] == 1
    assert body["rows"][0]["title"] == "Old in flight"  # in-flight first
    finished = [row for row in body["rows"] if row["processing_state"] == "clustered"]
    assert len(finished) == 20  # capped, most recent first
    assert finished[0]["title"] == "Done 29"


async def test_recent_returns_events_and_queue_depth(client: AsyncClient, db_session) -> None:
    await setup_admin(client)
    async with db_session() as s:
        await activity.emit(s, "ingest", "feed_poll_done", {"feed": "X", "new_articles": 3})
        await activity.emit(s, "llm", "summarize_done", {"article_id": 1}, level="info")
        await s.commit()

    r = await client.get("/api/activity/recent")
    assert r.status_code == 200
    body = r.json()
    assert "llm_queue_depth" in body
    actions = [e["action"] for e in body["events"]]
    assert "feed_poll_done" in actions and "summarize_done" in actions
    ev = next(e for e in body["events"] if e["action"] == "feed_poll_done")
    assert ev["detail"]["new_articles"] == 3


async def test_recent_component_filter(client: AsyncClient, db_session) -> None:
    await setup_admin(client)
    async with db_session() as s:
        await activity.emit(s, "ingest", "feed_poll_done", {})
        await activity.emit(s, "cluster", "cluster_new", {})
        await s.commit()

    r = await client.get("/api/activity/recent?component=cluster")
    actions = [e["action"] for e in r.json()["events"]]
    assert actions == ["cluster_new"]


async def test_sse_broadcast_reaches_subscriber(db_session) -> None:
    """The SSE endpoint reads from activity.subscribe(); test the broadcast seam."""
    import asyncio

    q = activity.subscribe()
    try:
        async with db_session() as s:
            await activity.emit(s, "cluster", "cluster_new", {"story_id": 7})
            await s.commit()
        payload = await asyncio.wait_for(q.get(), timeout=1)
        assert payload["action"] == "cluster_new"
        assert payload["detail"]["story_id"] == 7
    finally:
        activity.unsubscribe(q)


async def test_prune_ring_buffer(db_session) -> None:
    async with db_session() as s:
        for i in range(10):
            await activity.emit(s, "ingest", "feed_poll_done", {"i": i})
        await s.commit()
        monkeymax = activity.RING_BUFFER_MAX
        activity.RING_BUFFER_MAX = 5
        try:
            await activity.prune(s)
            await s.commit()
        finally:
            activity.RING_BUFFER_MAX = monkeymax
        from sqlalchemy import func, select

        count = await s.scalar(select(func.count(ActivityEvent.id)))
        assert count is not None and count <= 5


async def test_llm_pause_toggle_and_gate(client: AsyncClient) -> None:
    import pytest

    from app.core.config import settings
    from app.services import llm_client

    await setup_admin(client)
    try:
        r = await client.get("/api/activity/llm-pause")
        assert r.json()["paused"] is False

        r = await client.put("/api/activity/llm-pause", json={"paused": True})
        assert r.status_code == 200 and r.json()["paused"] is True
        assert (await client.get("/api/activity/recent")).json()["llm_paused"] is True

        with pytest.raises(llm_client.LLMPausedError):
            await llm_client.embed(["x"])
        # user-facing LLM endpoints answer 503 with a machine-readable code
        r = await client.post("/api/chat", json={"question": "hi"})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "llm_paused"

        r = await client.put("/api/activity/llm-pause", json={"paused": False})
        assert r.json()["paused"] is False
    finally:
        settings.llm_paused = False


async def test_llm_pause_requires_admin_and_env_lock(
    client: AsyncClient, monkeypatch
) -> None:
    assert (await client.put("/api/activity/llm-pause", json={"paused": True})).status_code == 401
    await setup_admin(client)
    monkeypatch.setenv("LLM_PAUSED", "true")
    r = await client.put("/api/activity/llm-pause", json={"paused": False})
    assert r.status_code == 409
