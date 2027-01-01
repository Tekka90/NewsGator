"""Story clustering (SPEC §4/§5).

Per article (state 'embedded'):
  1. ANN search over NON-FROZEN story centroids
  2. similarity ≥ τ_attach → attach directly
     τ_gray..τ_attach   → LLM pairwise "same event?" confirmation
     below              → create a new story (+ LLM headline)
  3. Attaching to an existing story runs the novelty flow: version bumps ONLY on
     real content change (invariant 3); otherwise just last_updated_at.

Centroids are recency-weighted running means (24h half-life, SPEC §5), stored in
the vector store; every decision is logged for the threshold-tuning report (§5).
"""

import logging
import time
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Article, ClusterDecision, Story, StoryRevision
from app.services import (
    activity,
    llm_client,
    llmtrace,
    prompts,
    saved_links,
    topics,
    usage,
)
from app.services.vectorstore import cosine_similarity, get_vector_store

logger = logging.getLogger(__name__)

HALF_LIFE_HOURS = 24.0


def _require_summary(article: Article) -> str:
    if article.summary is None:
        raise ValueError(f"article {article.id} has no summary")
    return article.summary


async def cluster_article(session: AsyncSession, article_id: int) -> None:
    """Cluster one embedded article. Idempotent: skips if already clustered."""
    article = await session.get(Article, article_id)
    if (
        article is None
        or article.processing_state != "embedded"
        or article.summary is None
    ):
        return

    embed_text = f"{article.title}\n\n{article.summary}"
    start = time.monotonic()
    with llmtrace.context("cluster_embed", label=article.title, article_id=article.id):
        vec = np.asarray(
            (await llm_client.embed([embed_text]))[0],
            dtype=np.float32,
        )
    usage.record(
        session,
        "cluster_embed",
        endpoint="embed",
        model=settings.embed_model,
        latency_ms=int((time.monotonic() - start) * 1000),
        article=article,
        prompt_chars=len(embed_text),
    )
    # Release any pending writes (the usage row, the loaded Article) BEFORE the
    # centroid search + LLM calls below. The sqlite-vec search does session.execute
    # which autoflushes; if a write were pending it would take SQLite's single
    # writer lock and hold it across the slow gray-zone/novelty/merge LLM calls,
    # starving every other writer. Committing here keeps the lock hold to the
    # quick flush, never across the network. The article row is re-read on demand.
    await session.commit()
    store = get_vector_store(session)

    # Candidates from the store, then exclude frozen stories + exact cosine re-rank
    ranked: list[tuple[Story, float]] = []
    for story_id, _approx in await store.search_story_centroids([float(v) for v in vec], limit=5):
        story = await session.get(Story, story_id)
        if story is None or story.is_frozen:
            continue
        centroid = await store.get_story_centroid(story.id)
        if centroid is None:
            continue
        ranked.append((story, cosine_similarity(vec, np.asarray(centroid))))
    ranked.sort(key=lambda t: t[1], reverse=True)

    decision = "new"
    matched: Story | None = None
    similarity: float | None = None

    if ranked:
        story, similarity = ranked[0]
        if similarity >= settings.tau_attach:
            matched, decision = story, "attach"
        elif similarity >= settings.tau_gray:
            matched, decision = await _gray_zone_check(session, story, article, similarity)

    if matched is not None:
        await _attach_to_story(session, matched, article, vec)
    else:
        matched = await _create_story(session, article, vec)

    first_clustering = article.story_id is None
    article.story_id = matched.id
    article.processing_state = "clustered"
    if first_clustering:  # a re-cluster after reprocessing must not undo an explicit unsave
        await saved_links.flag_shared_article_story(session, article)
    session.add(
        ClusterDecision(
            article_id=article.id,
            story_id=matched.id,
            similarity=similarity,
            decision=decision,
        )
    )
    story_id = matched.id  # read before the commit expires the instance
    await activity.emit(
        session,
        "cluster",
        "cluster_attach" if decision.startswith("attach") else "cluster_new",
        {"article_id": article.id, "story_id": story_id, "similarity": similarity},
    )
    await session.commit()
    await _refresh_topic_state(session, story_id)


async def _refresh_topic_state(session: AsyncSession, story_id: int) -> None:
    """Topic Radar fast path; must never break clustering."""
    try:
        async with session.begin_nested():  # a failure must not roll back the clustering
            await topics.evaluate_story(session, story_id)
        await session.commit()
    except Exception as exc:
        logger.exception("topic evaluation failed for story %s", story_id)
        await activity.emit(
            session, "topics", "evaluate_error", {"story_id": story_id, "error": str(exc)},
            level="error",
        )
        await session.commit()


async def _gray_zone_check(
    session: AsyncSession, story: Story, article: Article, similarity: float
) -> tuple[Story | None, str]:
    """LLM 'same event?' confirmation in the gray zone (SPEC §4)."""
    summary = _require_summary(article)
    try:
        system, user = prompts.pairwise_same_event(story.summary, summary)
        with llmtrace.context("pairwise", label=story.title, article_id=article.id):
            result, latency_ms = await llm_client.chat_json(system, user)
        usage.record(
            session,
            "pairwise",
            endpoint="chat",
            model=settings.llm_model,
            latency_ms=latency_ms,
            article=article,
            story_id=story.id,
            prompt_chars=len(system) + len(user),
        )
        await activity.emit(
            session,
            "cluster",
            "pairwise_check",
            {
                "article_id": article.id,
                "story_id": story.id,
                "similarity": round(similarity, 4),
                "verdict": bool(result.get("same_event")),
                "llm_ms": latency_ms,
            },
        )
        if result.get("same_event"):
            return story, "attach_confirmed"
    except llm_client.LLMError as exc:
        await activity.emit(
            session,
            "cluster",
            "pairwise_error",
            {"article_id": article.id, "error": str(exc)},
            level="error",
        )
    return None, "new"


async def _create_story(
    session: AsyncSession, article: Article, vec: np.ndarray
) -> Story:
    """New story from a single article: version 1, centroid stored.

    The headline comes from the summarize call (article.headline, when
    HEADLINE_IN_SUMMARY is on) — no extra LLM round-trip. Otherwise (flag off, summarized
    before the flag, or the model returned no headline) a dedicated story_headline call
    runs BEFORE any DB write: the flush below acquires SQLite's single writer lock, and an
    LLM call (up to llm_timeout_s) must never run while that lock is held. Headline is
    cosmetic; fall back to the article title on LLM failure.
    """
    summary = _require_summary(article)
    headline: str | None = article.headline or None
    story_lang = article.language if article.language else settings.summary_language
    if headline is None:
        try:
            system, user = prompts.story_headline(
                [summary],
                lang_code=story_lang,
                media_kind=article.media_kind,
            )
            with llmtrace.context("headline", label=article.title, article_id=article.id):
                result, latency_ms = await llm_client.chat_json(system, user)
            headline = str(result.get("headline", "")) or None
            usage.record(
                session,
                "headline",
                endpoint="chat",
                model=settings.llm_model,
                latency_ms=latency_ms,
                article=article,
                prompt_chars=len(system) + len(user),
                completion_chars=len(headline or ""),
            )
        except llm_client.LLMError:
            headline = None

    story = Story(
        category=article.category or "Uncategorized",
        language=story_lang,
    )
    session.add(story)
    await session.flush()
    story.title = headline or article.title
    # Newsletter articles carry the human-written intro from the email: prefer it
    # over the LLM summary for NEW stories (user decision — it is often editorial
    # content). Embeddings/clustering still used the LLM summary (invariant 2),
    # and the first merge with new facts rewrites the summary in SUMMARY_LANGUAGE.
    story.summary = article.newsletter_intro or summary
    story.image_url = article.image_url
    session.add(StoryRevision(story_id=story.id, version=1, summary=story.summary))
    await get_vector_store(session).upsert_story_centroid(story.id, list(vec))
    from app.services.translation import enqueue_story_translation

    enqueue_story_translation(story.id)
    return story


async def _attach_to_story(
    session: AsyncSession, story: Story, article: Article, vec: np.ndarray
) -> None:
    """Attach + novelty flow (SPEC §5): version bump ONLY on new facts."""
    summary = _require_summary(article)

    has_new_facts = True
    try:
        system, user = prompts.novelty_check(story.summary, summary)
        with llmtrace.context("novelty", label=story.title, article_id=article.id):
            result, latency_ms = await llm_client.chat_json(system, user)
        usage.record(
            session,
            "novelty",
            endpoint="chat",
            model=settings.llm_model,
            latency_ms=latency_ms,
            article=article,
            story_id=story.id,
            prompt_chars=len(system) + len(user),
        )
        has_new_facts = bool(result.get("new_facts", True))
    except llm_client.LLMError:
        pass  # on LLM failure assume new facts (safer than losing updates)

    if has_new_facts:
        try:
            story_lang = story.language or settings.summary_language
            system, user = prompts.merge_story_summary(
                story.summary, summary, lang_code=story_lang
            )
            with llmtrace.context("merge", label=story.title, article_id=article.id):
                merged, latency_ms = await llm_client.chat_json(system, user)
            usage.record(
                session,
                "merge",
                endpoint="chat",
                model=settings.llm_model,
                latency_ms=latency_ms,
                article=article,
                story_id=story.id,
                prompt_chars=len(system) + len(user),
            )
            story.summary = str(merged.get("summary") or story.summary)
            # Headline refresh: new facts may shift the story's angle
            story.title = str(merged.get("headline") or story.title)
        except llm_client.LLMError:
            pass  # keep old summary/title; version still bumps (new source with facts)
        story.version += 1
        session.add(
            StoryRevision(
                story_id=story.id, version=story.version, summary=story.summary
            )
        )
        from app.services.translation import enqueue_story_translation

        enqueue_story_translation(story.id)
        await activity.emit(
            session, "cluster", "story_update",
            {"story_id": story.id, "version": story.version},
        )

    story.last_updated_at = datetime.now(UTC)
    if story.image_url is None and article.image_url:
        story.image_url = article.image_url  # backfill lead image
    await _update_centroid(session, story, vec)


async def _update_centroid(
    session: AsyncSession, story: Story, new_vec: np.ndarray
) -> None:
    """Recency-weighted running mean (24h half-life), stored back to the store."""
    store = get_vector_store(session)
    old_raw = await store.get_story_centroid(story.id)
    if old_raw is None:
        centroid = new_vec
    else:
        old = np.asarray(old_raw, dtype=np.float32)
        age_h = max(
            (datetime.now(UTC) - story.last_updated_at).total_seconds() / 3600.0, 0.0
        )
        w_old = 0.5 ** (age_h / HALF_LIFE_HOURS)
        centroid = (w_old * old + new_vec) / (w_old + 1.0)
    await store.upsert_story_centroid(story.id, centroid.astype(np.float32).tolist())


async def freeze_old_stories(session: AsyncSession) -> int:
    """Freeze stories older than FREEZE_AFTER_HOURS (SPEC §5 cluster aging)."""
    cutoff = datetime.now(UTC) - timedelta(hours=settings.freeze_after_hours)
    stories = (
        await session.scalars(
            select(Story).where(Story.is_frozen.is_(False), Story.first_seen_at < cutoff)
        )
    ).all()
    for story in stories:
        story.is_frozen = True
        await activity.emit(session, "cluster", "story_frozen", {"story_id": story.id})
    await session.commit()
    return len(stories)


# --- threshold-tuning feedback data (SPEC §5) — used by the M7 report ---


async def decisions_count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count(ClusterDecision.id))) or 0)
