"""Milestone 4 tests: clustering, story versioning, freeze, overrides, stories API."""

import itertools

import numpy as np
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.conftest import setup_admin

from app.api import stories as stories_api
from app.core.config import settings
from app.models import (
    SEED_CATEGORIES,
    Article,
    Category,
    ClusterDecision,
    Feed,
    OverridePair,
    Story,
    StoryRevision,
    StoryState,
    User,
    UserFeed,
)
from app.services import cluster, process, saved_links
from app.services.vectorstore import InMemoryVectorStore

_counter = itertools.count(100)


def unit_vec(i: int, dim: int = 1024) -> list[float]:
    v = np.zeros(dim, dtype=np.float32)
    v[i % dim] = 1.0
    return v.tolist()


def near_vec(i: int, dim: int = 1024) -> list[float]:
    v = np.zeros(dim, dtype=np.float32)
    v[i % dim] = 0.99
    v[(i + 1) % dim] = 0.01
    return v.tolist()


def _vec_with_sim(i: int, similarity: float, dim: int = 1024) -> list[float]:
    """Unit vector with cosine similarity `similarity` to unit_vec(i)."""
    v = np.zeros(dim, dtype=np.float32)
    v[i % dim] = similarity
    v[(i + 1) % dim] = float(np.sqrt(1 - similarity**2))
    return v.tolist()


@pytest.fixture()
def store(monkeypatch: pytest.MonkeyPatch) -> InMemoryVectorStore:
    s = InMemoryVectorStore()
    # Patch everywhere get_vector_store is referenced (module-level imports bind names)
    monkeypatch.setattr(cluster, "get_vector_store", lambda session=None: s)
    monkeypatch.setattr(stories_api, "get_vector_store", lambda session=None: s)
    monkeypatch.setattr(process, "get_vector_store", lambda session=None: s)
    return s


async def _embedded_article(
    factory: async_sessionmaker[AsyncSession],
    summary: str,
    title: str = "An article",
    image_url: str | None = None,
    headline: str | None = None,
) -> Article:
    n = next(_counter)
    async with factory() as s:
        feed = Feed(url=f"https://f{n}.example.com/rss")
        s.add(feed)
        await s.flush()
        article = Article(
            feed_id=feed.id,
            guid=f"g{n}",
            url=f"https://news.example.com/a{n}",
            title=title,
            image_url=image_url,
            summary=summary,
            headline=headline,
            processing_state="embedded",
        )
        s.add(article)
        await s.commit()
        return article


def _mock_llm(
    monkeypatch: pytest.MonkeyPatch,
    *,
    vectors: dict[str, list[float]] | None = None,
    default_vec: list[float] | None = None,
    same_event: bool = True,
    new_facts: bool = True,
    merged_summary: str = "Merged summary.",
    merged_headline: str | None = None,
    headline: str = "A headline",
    record: list[str] | None = None,
) -> None:
    """Mock LLM: embed returns per-text vectors keyed by exact text, else default."""
    vectors = vectors or {}
    default = default_vec or unit_vec(0)

    async def fake_embed(texts: list[str], model: str | None = None):
        return [vectors.get(t, default) for t in texts]

    async def fake_chat_json(system: str, user: str, model: str | None = None):
        if record is not None:
            record.append(user)
        lowered = user.lower()
        if "same specific news event" in lowered:
            return {"same_event": same_event}, 10
        if "new facts" in lowered:
            return {"new_facts": new_facts, "added": "x"}, 10
        if "merge the new information" in lowered:
            result = {"summary": merged_summary}
            if merged_headline is not None:
                result["headline"] = merged_headline
            return result, 10
        if "headline" in lowered:
            return {"headline": headline}, 10
        return {}, 10

    monkeypatch.setattr(cluster.llm_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(cluster.llm_client, "embed", fake_embed)


async def test_new_article_creates_story(db_session, store, monkeypatch) -> None:
    _mock_llm(monkeypatch, default_vec=unit_vec(1))
    article = await _embedded_article(db_session, "Apple launched the iPhone 18.")

    async with db_session() as s:
        await cluster.cluster_article(s, article.id)
        a = await s.get(Article, article.id)
        assert a is not None
        assert a.processing_state == "clustered"
        story = await s.get(Story, a.story_id)
        assert story is not None
        assert story.title == "A headline"
        assert story.version == 1
        rev = await s.scalar(select(StoryRevision).where(StoryRevision.story_id == story.id))
        assert rev is not None and rev.version == 1
        assert story.id in store.centroids
        dec = await s.scalar(select(ClusterDecision))
        assert dec is not None and dec.decision == "new"


async def test_new_article_reuses_stored_headline_without_llm_call(
    db_session, store, monkeypatch
) -> None:
    """Headline from the summarize call is reused; no headline LLM call."""
    record: list[str] = []
    _mock_llm(monkeypatch, default_vec=unit_vec(3), record=record)
    article = await _embedded_article(
        db_session, "Apple launched the iPhone 18.", headline="Stored headline"
    )

    async with db_session() as s:
        await cluster.cluster_article(s, article.id)
        story = await s.scalar(select(Story))
        assert story is not None
        assert story.title == "Stored headline"
    assert record == []  # no chat calls at all for a new story


async def test_similar_article_attaches_and_bumps_version(db_session, store, monkeypatch) -> None:
    vec = unit_vec(2)
    monkeypatch.setattr(settings, "tau_attach", 0.8)
    monkeypatch.setattr(settings, "tau_gray", 0.5)
    _mock_llm(monkeypatch, default_vec=vec, new_facts=True)

    a1 = await _embedded_article(db_session, "iPhone 18 launched today.")
    a2 = await _embedded_article(db_session, "Apple unveiled iPhone 18 with new chip.")

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        await cluster.cluster_article(s, a2.id)
        a2r = await s.get(Article, a2.id)
        assert a2r is not None
        story = await s.get(Story, a2r.story_id)
        assert story is not None
        assert a1.id != a2.id
        assert (await s.get(Article, a1.id)).story_id == story.id  # same story
        assert story.version == 2  # new facts → bump
        assert story.summary == "Merged summary."
        revs = (
            await s.scalars(select(StoryRevision).where(StoryRevision.story_id == story.id))
        ).all()
        assert len(revs) == 2
        decs = (await s.scalars(select(ClusterDecision))).all()
        assert any(d.decision == "attach" for d in decs)


async def test_merge_refreshes_headline(db_session, store, monkeypatch) -> None:
    """New facts → merged summary AND refreshed headline (angle may shift)."""
    monkeypatch.setattr(settings, "tau_attach", 0.8)
    _mock_llm(
        monkeypatch,
        default_vec=unit_vec(20),
        new_facts=True,
        merged_headline="Refreshed headline",
    )

    a1 = await _embedded_article(db_session, "iPhone 18 launched today.")
    a2 = await _embedded_article(db_session, "Apple unveiled iPhone 18 with new chip.")

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        await cluster.cluster_article(s, a2.id)
        story = await s.scalar(select(Story))
        assert story is not None
        assert story.version == 2
        assert story.title == "Refreshed headline"
        assert story.summary == "Merged summary."


async def test_story_image_from_first_article(db_session, store, monkeypatch) -> None:
    """Story lead image comes from the first member article with an RSS image."""
    monkeypatch.setattr(settings, "tau_attach", 0.8)
    _mock_llm(monkeypatch, default_vec=unit_vec(21))

    a1 = await _embedded_article(
        db_session, "First facts.", image_url="https://img.example.com/1.jpg"
    )
    a2 = await _embedded_article(db_session, "More facts.", image_url=None)

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        story = await s.scalar(select(Story))
        assert story is not None
        assert story.image_url == "https://img.example.com/1.jpg"

        # Attach without image → story keeps its image
        await cluster.cluster_article(s, a2.id)
        story = await s.get(Story, story.id)
        assert story is not None
        assert story.image_url == "https://img.example.com/1.jpg"


async def test_attach_backfills_missing_story_image(db_session, store, monkeypatch) -> None:
    monkeypatch.setattr(settings, "tau_attach", 0.8)
    _mock_llm(monkeypatch, default_vec=unit_vec(22))

    a1 = await _embedded_article(db_session, "Facts without image.", image_url=None)
    a2 = await _embedded_article(
        db_session, "More facts, with image.", image_url="https://img.example.com/late.jpg"
    )

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        story = await s.scalar(select(Story))
        assert story is not None and story.image_url is None

        await cluster.cluster_article(s, a2.id)
        story = await s.get(Story, story.id)
        assert story is not None
        assert story.image_url == "https://img.example.com/late.jpg"


async def test_duplicate_info_does_not_bump_version(db_session, store, monkeypatch) -> None:
    monkeypatch.setattr(settings, "tau_attach", 0.8)
    _mock_llm(monkeypatch, default_vec=unit_vec(3), new_facts=False)

    a1 = await _embedded_article(db_session, "Same facts.")
    a2 = await _embedded_article(db_session, "Same facts again.")

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        await cluster.cluster_article(s, a2.id)
        story = await s.scalar(select(Story))
        assert story is not None
        assert story.version == 1  # no new facts → no bump (invariant 3)
        count = await s.scalar(select(StoryRevision).where(StoryRevision.story_id == story.id))
        assert count is not None


async def test_gray_zone_llm_confirmation(db_session, store, monkeypatch) -> None:
    monkeypatch.setattr(settings, "tau_attach", 0.9)
    monkeypatch.setattr(settings, "tau_gray", 0.5)
    # Similarity between these two vectors ≈ 0.75 → inside the gray zone
    _mock_llm(
        monkeypatch,
        vectors={
            "An article\n\nEvent X happened.": unit_vec(10),
            "An article\n\nEvent X confirmed by officials.": _vec_with_sim(10, 0.75),
        },
        same_event=True,
    )

    a1 = await _embedded_article(db_session, "Event X happened.")
    a2 = await _embedded_article(db_session, "Event X confirmed by officials.")

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        await cluster.cluster_article(s, a2.id)
        dec = await s.scalar(
            select(ClusterDecision).where(ClusterDecision.decision == "attach_confirmed")
        )
        assert dec is not None
        assert (await s.get(Article, a2.id)).story_id == (await s.get(Article, a1.id)).story_id


async def test_gray_zone_llm_rejects_creates_new_story(db_session, store, monkeypatch) -> None:
    monkeypatch.setattr(settings, "tau_attach", 0.9)
    monkeypatch.setattr(settings, "tau_gray", 0.5)
    _mock_llm(
        monkeypatch,
        vectors={
            "An article\n\nTopic A.": unit_vec(11),
            "An article\n\nTopic A adjacent.": _vec_with_sim(11, 0.75),
        },
        same_event=False,
    )

    a1 = await _embedded_article(db_session, "Topic A.")
    a2 = await _embedded_article(db_session, "Topic A adjacent.")

    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        await cluster.cluster_article(s, a2.id)
        stories = (await s.scalars(select(Story))).all()
        assert len(stories) == 2  # rejected → separate story


async def test_frozen_story_excluded(db_session, store, monkeypatch) -> None:
    monkeypatch.setattr(settings, "tau_attach", 0.8)
    _mock_llm(monkeypatch, default_vec=unit_vec(6))

    a1 = await _embedded_article(db_session, "Old news.")
    async with db_session() as s:
        await cluster.cluster_article(s, a1.id)
        story = await s.scalar(select(Story))
        assert story is not None
        story.is_frozen = True  # simulate freeze
        await s.commit()

    a2 = await _embedded_article(db_session, "Old news again, days later.")
    async with db_session() as s:
        await cluster.cluster_article(s, a2.id)
        stories = (await s.scalars(select(Story))).all()
        assert len(stories) == 2  # frozen story skipped → new story


async def test_freeze_old_stories(db_session, store, monkeypatch) -> None:
    from datetime import timedelta

    async def fake_embed(texts: list[str], model: str | None = None):
        return [unit_vec(0) for _ in texts]

    async def fake_chat_json(system: str, user: str, model: str | None = None):
        return {"headline": "h"}, 1

    monkeypatch.setattr(cluster.llm_client, "embed", fake_embed)
    monkeypatch.setattr(cluster.llm_client, "chat_json", fake_chat_json)
    article = await _embedded_article(db_session, "Something.")
    async with db_session() as s:
        await cluster.cluster_article(s, article.id)
        story = await s.scalar(select(Story))
        assert story is not None
        assert story.is_frozen is False
        story.first_seen_at = story.first_seen_at - timedelta(hours=settings.freeze_after_hours + 1)
        await s.commit()
        n = await cluster.freeze_old_stories(s)
        assert n == 1
        assert (await s.scalar(select(Story))).is_frozen is True  # type: ignore[union-attr]


# --- stories API ---


async def _setup_story(client: AsyncClient, db_session) -> int:
    await setup_admin(client)
    async with db_session() as s:
        s.add_all([Category(name=n) for n in SEED_CATEGORIES])
        feed = Feed(url="https://api.example.com/rss")
        s.add(feed)
        await s.flush()
        s.add(UserFeed(user_id=1, feed_id=feed.id))
        story = Story(title="Big Story", summary="Summary v1", version=2)
        s.add(story)
        await s.flush()
        s.add(
            Article(
                feed_id=feed.id,
                guid="a1",
                url="https://news.example.com/x",
                title="Article X",
                story_id=story.id,
                processing_state="clustered",
            )
        )
        s.add(StoryRevision(story_id=story.id, version=1, summary="Summary v0"))
        s.add(StoryRevision(story_id=story.id, version=2, summary="Summary v1"))
        await s.commit()
        return story.id


async def test_stories_list_and_read_state(client: AsyncClient, db_session) -> None:
    story_id = await _setup_story(client, db_session)

    r = await client.get("/api/stories")
    assert r.status_code == 200
    item = next(i for i in r.json() if i["id"] == story_id)
    assert item["is_read"] is False
    assert item["source_count"] == 1
    # article URL host surfaced for favicons (www. stripped, deduped)
    assert item["source_hosts"] == ["news.example.com"]

    # mark read at version 2
    assert (await client.post(f"/api/stories/{story_id}/read")).status_code == 204
    item = next(i for i in (await client.get("/api/stories")).json() if i["id"] == story_id)
    assert item["is_read"] is True
    assert item["updated_since_read"] is False

    # bump story version → updated_since_read flips on (invariant 4)
    async with db_session() as s:
        story = await s.get(Story, story_id)
        assert story is not None
        story.version = 3
        await s.commit()
    item = next(i for i in (await client.get("/api/stories")).json() if i["id"] == story_id)
    assert item["updated_since_read"] is True

    # unread filter hides read story; updated filter shows it
    ids = [i["id"] for i in (await client.get("/api/stories?filter=unread")).json()]
    assert story_id not in ids
    ids = [i["id"] for i in (await client.get("/api/stories?filter=updated")).json()]
    assert story_id in ids


async def test_stories_feed_filter_and_options(client: AsyncClient, db_session) -> None:
    """?feed=N keeps only stories with a source from that feed; /feed-options
    lists exactly the feeds that have stories."""
    await setup_admin(client)
    async with db_session() as s:
        s.add_all([Category(name=n) for n in SEED_CATEGORIES])
        f1 = Feed(url="https://one.example.com/rss", title="One")
        f2 = Feed(url="https://two.example.com/rss", title="Two")
        f3 = Feed(url="https://lonely.example.com/rss", title="Lonely")
        s.add_all([f1, f2, f3])
        await s.flush()
        s.add_all(
            [
                UserFeed(user_id=1, feed_id=f1.id),
                UserFeed(user_id=1, feed_id=f2.id),
                UserFeed(user_id=1, feed_id=f3.id),
            ]
        )
        s1 = Story(title="Only feed 1", summary="")
        s2 = Story(title="Feeds 1+2", summary="")
        s.add_all([s1, s2])
        await s.flush()

        def art(feed: Feed, story: Story, guid: str) -> Article:
            return Article(
                feed_id=feed.id,
                guid=guid,
                url=f"https://news.example.com/{guid}",
                title=guid,
                story_id=story.id,
                processing_state="clustered",
            )

        s.add(art(f1, s1, "a1"))
        s.add(art(f1, s2, "a2"))
        s.add(art(f2, s2, "a3"))
        # feed 3 has an article but not in any story → not a filter option
        s.add(
            Article(
                feed_id=f3.id,
                guid="a4",
                url="https://news.example.com/a4",
                title="a4",
                processing_state="fetched",
            )
        )
        await s.commit()
        ids = {}
        for t in ("Only feed 1", "Feeds 1+2"):
            story = await s.scalar(select(Story).where(Story.title == t))
            assert story is not None
            ids[t] = story.id
        feed_ids = {"one": f1.id, "two": f2.id, "lonely": f3.id}

    assert ids["Only feed 1"] != ids["Feeds 1+2"]
    got = [i["id"] for i in (await client.get(f"/api/stories?feed={feed_ids['one']}")).json()]
    assert sorted(got) == sorted([ids["Only feed 1"], ids["Feeds 1+2"]])
    got = [i["id"] for i in (await client.get(f"/api/stories?feed={feed_ids['two']}")).json()]
    assert got == [ids["Feeds 1+2"]]
    got = [i["id"] for i in (await client.get(f"/api/stories?feed={feed_ids['lonely']}")).json()]
    assert got == []

    r = await client.get("/api/stories/feed-options")
    assert r.status_code == 200
    options = {o["id"]: o for o in r.json()}
    assert set(options) == {feed_ids["one"], feed_ids["two"]}  # no lonely feed
    assert options[feed_ids["one"]]["title"] == "One"
    assert options[feed_ids["one"]]["kind"] == "rss"

    # non-admin user can also subscribe to feeds and filter
    r = await client.post("/api/users", json={"username": "reader", "password": "readerpass"})
    assert r.status_code == 201
    await client.post("/api/auth/logout")
    r = await client.post("/api/auth/login", json={"username": "reader", "password": "readerpass"})
    assert r.status_code == 200
    # reader subscribes to feed two
    await client.post("/api/feeds", json={"url": "https://two.example.com/rss"})
    assert (await client.get("/api/stories/feed-options")).status_code == 200
    got = [i["id"] for i in (await client.get(f"/api/stories?feed={feed_ids['two']}")).json()]
    assert got == [ids["Feeds 1+2"]]


async def test_stories_list_sort(client: AsyncClient, db_session) -> None:
    from datetime import UTC, datetime, timedelta

    await setup_admin(client)
    async with db_session() as s:
        s.add_all([Category(name=n) for n in SEED_CATEGORIES])
        feed = Feed(url="https://api.example.com/rss")
        s.add(feed)
        await s.flush()
        s.add(UserFeed(user_id=1, feed_id=feed.id))
        now = datetime.now(UTC)
        # old article, recently processed, 1 source
        s1 = Story(title="S1", summary="", last_updated_at=now)
        # newest article, oldest processing, 2 sources
        s2 = Story(title="S2", summary="", last_updated_at=now - timedelta(days=2))
        # no publication date, middle processing
        s3 = Story(title="S3", summary="", last_updated_at=now - timedelta(days=1))
        s.add_all([s1, s2, s3])
        await s.flush()

        def art(story: Story, guid: str, pub: datetime | None) -> Article:
            return Article(
                feed_id=feed.id,
                guid=guid,
                url=f"https://news.example.com/{guid}",
                title=guid,
                story_id=story.id,
                processing_state="clustered",
                published_at=pub,
            )

        s.add(art(s1, "a1", now - timedelta(days=5)))
        s.add(art(s2, "a2", now - timedelta(hours=1)))
        s.add(art(s2, "a3", now - timedelta(hours=2)))
        s.add(art(s3, "a4", None))
        await s.commit()
        ids = {}
        for t in ("S1", "S2", "S3"):
            story = await s.scalar(select(Story).where(Story.title == t))
            assert story is not None
            ids[t] = story.id

    # Default ordering: publication date (undated: last update), oldest first
    r = await client.get("/api/stories")
    assert [i["id"] for i in r.json()] == [ids["S1"], ids["S3"], ids["S2"]]

    r = await client.get("/api/stories?sort=updated&order=desc")
    assert [i["id"] for i in r.json()] == [ids["S1"], ids["S3"], ids["S2"]]
    r = await client.get("/api/stories?sort=updated&order=asc")
    assert [i["id"] for i in r.json()] == [ids["S2"], ids["S3"], ids["S1"]]

    r = await client.get("/api/stories?sort=published&order=desc")
    assert [i["id"] for i in r.json()] == [ids["S2"], ids["S3"], ids["S1"]]
    r = await client.get("/api/stories?sort=published&order=asc")
    assert [i["id"] for i in r.json()] == [ids["S1"], ids["S3"], ids["S2"]]

    r = await client.get("/api/stories?sort=sources&order=desc")
    assert [i["id"] for i in r.json()] == [ids["S2"], ids["S1"], ids["S3"]]
    r = await client.get("/api/stories?sort=sources&order=asc")
    assert [i["id"] for i in r.json()] == [ids["S3"], ids["S1"], ids["S2"]]

    assert (await client.get("/api/stories?sort=bogus")).status_code == 422
    assert (await client.get("/api/stories?order=sideways")).status_code == 422


async def test_story_detail_and_diff(client: AsyncClient, db_session) -> None:
    story_id = await _setup_story(client, db_session)
    r = await client.get(f"/api/stories/{story_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "Big Story"
    assert len(body["articles"]) == 1
    assert len(body["revisions"]) == 2

    r = await client.get(f"/api/stories/{story_id}/diff?from=1")
    assert r.status_code == 200
    changes = r.json()["changes"]
    assert len(changes) == 1 and changes[0]["version"] == 2


async def test_merge_logs_override_pairs(client: AsyncClient, db_session, store) -> None:
    story_id = await _setup_story(client, db_session)
    async with db_session() as s:
        other = Story(title="Other", summary="Other summary")
        s.add(other)
        await s.flush()
        feed = await s.scalar(select(Feed))
        s.add(
            Article(
                feed_id=feed.id,
                guid="a2",
                url="https://news.example.com/y",
                title="Y",
                story_id=other.id,
                processing_state="clustered",
            )
        )
        await s.commit()
        other_id = other.id

    r = await client.post(f"/api/stories/{story_id}/merge", json={"source_story_id": other_id})
    assert r.status_code == 204

    async with db_session() as s:
        assert await s.get(Story, other_id) is None
        pairs = (await s.scalars(select(OverridePair))).all()
        assert any(p.label == "same" and p.story_id == story_id for p in pairs)


async def test_move_article_logs_different_label(client: AsyncClient, db_session) -> None:
    story_id = await _setup_story(client, db_session)
    async with db_session() as s:
        target = Story(title="Target", summary="t")
        s.add(target)
        await s.commit()
        target_id = target.id
        article_id = await s.scalar(select(Article.id))  # the one from setup

    r = await client.post(f"/api/stories/articles/{article_id}/move", json={"story_id": target_id})
    assert r.status_code == 204
    async with db_session() as s:
        labels = {(p.story_id, p.label) for p in (await s.scalars(select(OverridePair))).all()}
        assert (story_id, "different") in labels
        assert (target_id, "same") in labels


# --- shared links are also saved (story flagged saved for the sharing user only) ----------


async def _shared_article(factory: async_sessionmaker[AsyncSession], user_id: int, n: int) -> int:
    async with factory() as s:
        feed = await s.scalar(select(Feed).where(Feed.url == f"saved:{user_id}"))
        if feed is None:
            feed = Feed(url=f"saved:{user_id}", kind="saved", title="Shared")
            s.add(feed)
            await s.flush()
            s.add(UserFeed(user_id=user_id, feed_id=feed.id))
        article = Article(
            feed_id=feed.id,
            guid=f"sh{n}",
            url=f"https://news.example.com/sh{n}",
            title="Shared",
            summary="Shared summary.",
            processing_state="embedded",
        )
        s.add(article)
        await s.commit()
        return article.id


async def _saved_users(factory: async_sessionmaker[AsyncSession], story_id: int) -> dict[int, bool]:
    async with factory() as s:
        rows = (await s.scalars(select(StoryState).where(StoryState.story_id == story_id))).all()
        return {r.user_id: r.saved_at is not None for r in rows}


async def test_shared_link_story_is_saved_for_sharer_only(
    client: AsyncClient, db_session, store, monkeypatch
) -> None:
    await setup_admin(client)
    async with db_session() as s:
        s.add(User(username="bob", password_hash="x"))
        await s.commit()
    _mock_llm(monkeypatch, default_vec=unit_vec(7))

    # a regular RSS article forms the story first; bob's shared link then attaches to it
    rss = await _embedded_article(db_session, "Event summary.")
    async with db_session() as s:
        await cluster.cluster_article(s, rss.id)
        story_id = (await s.get(Article, rss.id)).story_id  # type: ignore[union-attr]
    assert await _saved_users(db_session, story_id) == {}

    shared = await _shared_article(db_session, 2, 1)
    async with db_session() as s:
        await cluster.cluster_article(s, shared)
        assert (await s.get(Article, shared)).story_id == story_id  # type: ignore[union-attr]
    assert await _saved_users(db_session, story_id) == {2: True}

    # admin shares too (second article, same story); clustering again is idempotent
    mine = await _shared_article(db_session, 1, 2)
    async with db_session() as s:
        await cluster.cluster_article(s, mine)
        await saved_links.flag_story_saved(s, 1, story_id)
        await saved_links.flag_story_saved(s, 1, story_id)
        await s.commit()
    assert await _saved_users(db_session, story_id) == {1: True, 2: True}
    async with db_session() as s:
        state = await s.get(StoryState, (1, story_id))
        assert state is not None
        assert (state.is_read, state.read_at_version) == (False, 0)


async def test_shared_link_new_story_saved_and_still_unread(
    client: AsyncClient, db_session, store, monkeypatch
) -> None:
    await setup_admin(client)
    _mock_llm(monkeypatch, default_vec=unit_vec(9))
    shared = await _shared_article(db_session, 1, 3)
    async with db_session() as s:
        await cluster.cluster_article(s, shared)
        story_id = (await s.get(Article, shared)).story_id  # type: ignore[union-attr]
    assert await _saved_users(db_session, story_id) == {1: True}
    listed = await client.get("/api/stories?filter=unread&saved=true")
    assert [x["id"] for x in listed.json()] == [story_id]
    assert listed.json()[0]["saved"] is True


async def test_sharing_a_known_link_saves_its_existing_story(
    client: AsyncClient, db_session, store, monkeypatch
) -> None:
    await setup_admin(client)
    _mock_llm(monkeypatch, default_vec=unit_vec(11))
    rss = await _embedded_article(db_session, "Known via RSS.")
    async with db_session() as s:
        feed_id = (await s.get(Article, rss.id)).feed_id  # type: ignore[union-attr]
        s.add(UserFeed(user_id=1, feed_id=feed_id))
        await s.commit()
        await cluster.cluster_article(s, rss.id)
        story_id = (await s.get(Article, rss.id)).story_id  # type: ignore[union-attr]
    for _ in range(2):
        r = await client.post("/api/stories/import-url", json={"url": rss.url})
        assert r.status_code == 201 and r.json()["already_known"] is True
    assert await _saved_users(db_session, story_id) == {1: True}


async def test_retention_keeps_shared_link_stories(
    client: AsyncClient, db_session, store, monkeypatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.services.retention import purge_old_data

    await setup_admin(client)
    _mock_llm(monkeypatch, default_vec=unit_vec(13))
    shared = await _shared_article(db_session, 1, 4)
    async with db_session() as s:
        await cluster.cluster_article(s, shared)
        article = await s.get(Article, shared)
        assert article is not None
        story = await s.get(Story, article.story_id)
        assert story is not None
        old = datetime.now(UTC) - timedelta(days=settings.retention_days + 30)
        article.fetched_at = old
        story.last_updated_at = old
        await s.commit()
        report = await purge_old_data(s)
    assert report["articles"] == 0 and report["stories"] == 0
