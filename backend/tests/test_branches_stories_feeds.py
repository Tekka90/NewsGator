"""Characterization tests for rarely-hit branches of list_stories, story_feed and delete_feed."""

from datetime import UTC, datetime, timedelta
from xml.etree.ElementTree import fromstring

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from tests.conftest import setup_admin

from app.api import feeds as feeds_api
from app.models import Article, Feed, Story, StorySetAside, UserFeed
from app.services import story_presets as sp
from app.services.vectorstore import InMemoryVectorStore


async def _subscribe(db_session, url: str) -> int:
    async with db_session() as s:
        feed = Feed(url=url, title=url)
        s.add(feed)
        await s.flush()
        s.add(UserFeed(user_id=1, feed_id=feed.id))
        await s.commit()
        return feed.id


async def test_hidden_only_preset_forces_ignored_only(client: AsyncClient, db_session) -> None:
    await setup_admin(client)
    feed_id = await _subscribe(db_session, "https://hid.example/rss")
    async with db_session() as s:
        shown = Story(title="Shown", summary="s", version=1)
        hidden = Story(title="Hidden", summary="s", version=1)
        s.add_all([shown, hidden])
        await s.flush()
        for i, st in enumerate((shown, hidden)):
            s.add(Article(feed_id=feed_id, guid=f"h{i}", url=f"https://h/{i}", title="a",
                          story_id=st.id))
        s.add(StorySetAside(user_id=1, story_id=hidden.id))
        await s.commit()
        hidden_id = hidden.id
    presets = sp.default_presets()
    for preset in presets:
        preset["enabled"] = True
    assert (await client.put("/api/me/presets", json={"presets": presets})).status_code == 200
    r = await client.get("/api/stories?preset=hidden&ignored=hide")
    assert [s["id"] for s in r.json()] == [hidden_id]


async def test_feed_primary_link_is_earliest_published(client: AsyncClient, db_session) -> None:
    await setup_admin(client)
    feed_id = await _subscribe(db_session, "https://link.example/rss")
    base = datetime(2026, 1, 1, tzinfo=UTC)
    async with db_session() as s:
        story = Story(title="T", summary="s", version=1)
        s.add(story)
        await s.flush()
        for guid, hours in (("a", 0), ("b", 5), ("c", -5)):
            s.add(Article(feed_id=feed_id, guid=guid, url=f"https://l/{guid}", title=guid,
                          story_id=story.id, published_at=base + timedelta(hours=hours)))
        await s.commit()
    r = await client.get("/api/feed.xml")
    item = fromstring(r.text).find("channel").find("item")
    assert item.findtext("link") == "https://l/c"


async def test_delete_feed_keeps_stories_that_still_have_articles(
    client: AsyncClient, db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = InMemoryVectorStore()
    monkeypatch.setattr(feeds_api, "get_vector_store", lambda session=None: store)
    await setup_admin(client)
    first = await _subscribe(db_session, "https://one.example/rss")
    second = await _subscribe(db_session, "https://two.example/rss")
    async with db_session() as s:
        story = Story(title="Shared", summary="s", version=1)
        s.add(story)
        await s.flush()
        for guid, fid in (("x", first), ("y", second)):
            s.add(Article(feed_id=fid, guid=guid, url=f"https://d/{guid}", title=guid,
                          story_id=story.id))
        await s.commit()
        story_id = story.id
    assert (await client.delete(f"/api/feeds/{first}")).status_code == 204
    async with db_session() as s:
        assert await s.get(Story, story_id) is not None
        guids = (await s.scalars(select(Article.guid))).all()
        assert list(guids) == ["y"]
