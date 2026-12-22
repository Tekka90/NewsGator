"""Trending words (no LLM): frequency of unigrams/bigrams in article titles
and LLM headlines. Terms are ranked by growth against the previous window of
equal length, so stable frequent words cancel out. Deliberately dumb — no
stemming, so inflected forms ("Owsiak"/"Owsiaka") count separately."""

import re
from collections import Counter
from datetime import timedelta
from itertools import pairwise
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user
from app.api.stories import _user_feed_ids
from app.core.db import get_session
from app.models import Article, User, utcnow

router = APIRouter(prefix="/trending", tags=["trending"], dependencies=[Depends(current_user)])

# Multilingual function-word core for the feed languages the UI covers. A term
# in over half the window's articles is dropped on top of this (see article_cap):
# that cap is the language-agnostic safety net for feeds we have no list for.
# shortcut: no word segmentation — CJK text tokenizes as whole-sentence runs and
# would need a segmenter (e.g. jieba) before this endpoint is useful for those.
# Safety cap on the trending query: a 60-day window can hold tens of thousands
# of articles and tokenising all of them per request is unbounded. Newest-first,
# so a capped window degrades gracefully — the oldest tail (and with it part of
# the previous window's baseline) drops out instead of the request dying.
_MAX_WINDOW_ARTICLES = 5000

_STOPWORDS = frozenset(
    """
    the a an and or but if then than that this these those of to in on at by for
    with from into over under about after before again once is are was were be
    been being have has had having do does did doing would should could will
    shall can may might must not no nor so too very just only also even still
    yet here there where when how why what which who whom whose all any both
    each few more most other some such own same year years day days time times
    week weeks month months today tomorrow say says said get gets got make
    makes made go goes went know knew think thought see saw want want need need
    use used find found tell told ask asked
    a aby bo by czy gdy gdyby gdzie i im inna inne inny innych ja ją je jeden
    jedna jedno jej jemu jest są było były był była byłem ile ku od nad pod
    przed za po przy bez u o ta te ten tej tych tym to tu tak też także tam ale
    lecz jednak więc albo oraz jak nie że się w z na do swój swoją swoje sam
    sama każdy które który roku zł złoty złote złotych mln tys proc milion
    miliony miliard miliardy
    der die das und den von zu dem ein eine einen einem eines ist sind war
    waren nicht ich er sie es wir im am an auf für mit aus bei nach wird wie
    noch nur auch aber oder wenn weil kann müssen haben hat sehr mehr über
    unter vor durch um so dann
    le la les un une des du de et en au aux est sont ne pas il elle on nous
    vous je tu se sa son ses leur leurs y qui que quand donc mais où
    el la los las un una unos unas de del en y a por para con se no su al lo
    como más pero este entre sobre cuando donde porque ese esa
    il lo la i gli le un una di del della a in con per su se no che chi come
    più ma questo questa tra sono era stato
    o a os as um uma de do da no na nos nas com se não seu sua ao aos às como
    mais mas este esta quando onde porque
    """.split()
)

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_MIN_MENTIONS = 2
_LIMIT = 30
_SAMPLE_CHARS = 140
_MAX_SAMPLES = 3


def _tokens(text: str) -> list[str]:
    return [
        t
        for t in _WORD_RE.findall(text.lower())
        if len(t) >= 2 and not t.isdigit() and t not in _STOPWORDS
    ]


def _rank(
    current: Counter[str],
    previous: Counter[str],
    articles: Counter[str],
    samples: dict[str, list[dict[str, Any]]],
    article_cap: int | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = [
        {
            "term": term,
            "count": count,
            "delta": count - previous.get(term, 0),
            "articles": articles.get(term, 0),
            "samples": samples.get(term, []),
        }
        for term, count in current.items()
        if count >= _MIN_MENTIONS and (article_cap is None or articles.get(term, 0) <= article_cap)
    ]
    items.sort(key=lambda i: (-i["delta"], -i["count"], i["term"]))
    return items[:_LIMIT]


@router.get("")
async def list_trending(
    days: int = Query(3, ge=1, le=30),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    now = utcnow()
    window_start = now - timedelta(days=days)
    # Multi-user safety: trending must only see the user's own feed subscriptions,
    # otherwise it leaks titles/URLs from other users' feeds (same filter as stories.py).
    feed_ids = await _user_feed_ids(session, user)
    if not feed_ids:
        return {"days": days, "generated_at": now.isoformat(), "unigrams": [], "bigrams": []}
    rows = (
        await session.execute(
            select(
                Article.story_id,
                Article.url,
                Article.published_at,
                Article.title,
                Article.headline,
            )
            .where(
                Article.feed_id.in_(feed_ids),
                Article.published_at >= now - timedelta(days=2 * days),
            )
            # newest first: the sample lists stay recent and the LIMIT keeps the
            # freshest articles when the window is capped
            .order_by(Article.published_at.desc())
            .limit(_MAX_WINDOW_ARTICLES)
        )
    ).all()

    cur_uni: Counter[str] = Counter()
    prev_uni: Counter[str] = Counter()
    cur_bi: Counter[str] = Counter()
    prev_bi: Counter[str] = Counter()
    cur_uni_articles: Counter[str] = Counter()
    cur_bi_articles: Counter[str] = Counter()
    uni_samples: dict[str, list[dict[str, Any]]] = {}
    bi_samples: dict[str, list[dict[str, Any]]] = {}
    n_current = 0

    for story_id, url, published_at, title, headline in rows:
        if published_at is None:  # SQL >= excludes NULLs; keep mypy honest
            continue
        tokens = _tokens(f"{title} {headline or ''}")
        # single words need more than 3 characters; bigrams keep short parts ("AI")
        uni = Counter(t for t in tokens if len(t) > 3)
        bi = Counter(" ".join(pair) for pair in pairwise(tokens))
        if published_at < window_start:
            prev_uni.update(uni)
            prev_bi.update(bi)
            continue
        n_current += 1
        cur_uni.update(uni)
        cur_bi.update(bi)
        cur_uni_articles.update(set(uni))
        cur_bi_articles.update(set(bi))
        sample = {
            "story_id": story_id,
            "url": url,
            "title": (headline or title)[:_SAMPLE_CHARS],
        }
        for term in uni:
            bucket = uni_samples.setdefault(term, [])
            if len(bucket) < _MAX_SAMPLES:
                bucket.append(sample)
        for term in bi:
            bucket = bi_samples.setdefault(term, [])
            if len(bucket) < _MAX_SAMPLES:
                bucket.append(sample)

    # Safety net for languages without a stopword list: a term in over half the
    # window's articles is background, not a buzz. Skipped for tiny windows
    # where the per-article share is too noisy to judge.
    article_cap = max(2, n_current // 2) if n_current >= 8 else None

    return {
        "days": days,
        "generated_at": now.isoformat(),
        "unigrams": _rank(cur_uni, prev_uni, cur_uni_articles, uni_samples, article_cap),
        "bigrams": _rank(cur_bi, prev_bi, cur_bi_articles, bi_samples, article_cap),
    }
