"""Trending words (no LLM): frequency of unigrams/bigrams in article titles
and LLM headlines. Terms are ranked by growth against the previous window of
equal length, so stable frequent words cancel out. Words are narrowed to
nouns and verbs with a small per-language spaCy POS model when one exists
(trending_pos_enabled); without a model the multilingual stopword list does
the filtering. Deliberately dumb — no stemming, so inflected forms
("Owsiak"/"Owsiaka") count separately."""

import logging
import re
import subprocess
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import pairwise
from typing import Any

import spacy
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from langdetect import detect
from langdetect.lang_detect_exception import LangDetectException
from spacy.language import Language
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user
from app.api.stories import _user_feed_ids
from app.core.config import settings
from app.core.db import get_session
from app.models import Article, User, utcnow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/trending", tags=["trending"], dependencies=[Depends(current_user)])

# Multilingual function-word core — the fallback for articles whose language
# has no spaCy POS model (see _MODEL_BY_LANG / trending_pos_enabled). A term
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
    [
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "if",
        "then",
        "than",
        "that",
        "this",
        "these",
        "those",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "for",
        "with",
        "from",
        "into",
        "over",
        "under",
        "about",
        "after",
        "before",
        "again",
        "once",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "having",
        "do",
        "does",
        "did",
        "doing",
        "would",
        "should",
        "could",
        "will",
        "shall",
        "can",
        "may",
        "might",
        "must",
        "not",
        "no",
        "nor",
        "so",
        "too",
        "very",
        "just",
        "only",
        "also",
        "even",
        "still",
        "yet",
        "here",
        "there",
        "where",
        "when",
        "how",
        "why",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "all",
        "any",
        "both",
        "each",
        "few",
        "more",
        "most",
        "other",
        "some",
        "such",
        "own",
        "same",
        "year",
        "years",
        "day",
        "days",
        "time",
        "times",
        "week",
        "weeks",
        "month",
        "months",
        "today",
        "tomorrow",
        "say",
        "says",
        "said",
        "get",
        "gets",
        "got",
        "make",
        "makes",
        "made",
        "go",
        "goes",
        "went",
        "know",
        "knew",
        "think",
        "thought",
        "see",
        "saw",
        "want",
        "want",
        "need",
        "need",
        "use",
        "used",
        "find",
        "found",
        "tell",
        "told",
        "ask",
        "asked",
        "a",
        "aby",
        "bo",
        "by",
        "czy",
        "gdy",
        "gdyby",
        "gdzie",
        "i",
        "im",
        "inna",
        "inne",
        "inny",
        "innych",
        "ja",
        "ją",
        "je",
        "jeden",
        "jedna",
        "jedno",
        "jej",
        "jemu",
        "jest",
        "są",
        "było",
        "były",
        "był",
        "była",
        "byłem",
        "ile",
        "ku",
        "od",
        "nad",
        "pod",
        "przed",
        "za",
        "po",
        "przy",
        "bez",
        "u",
        "o",
        "ta",
        "te",
        "ten",
        "tej",
        "tych",
        "tym",
        "to",
        "tu",
        "tak",
        "też",
        "także",
        "tam",
        "ale",
        "lecz",
        "jednak",
        "więc",
        "albo",
        "oraz",
        "jak",
        "nie",
        "że",
        "się",
        "w",
        "z",
        "na",
        "do",
        "swój",
        "swoją",
        "swoje",
        "sam",
        "sama",
        "każdy",
        "które",
        "który",
        "roku",
        "zł",
        "złoty",
        "złote",
        "złotych",
        "mln",
        "tys",
        "proc",
        "milion",
        "miliony",
        "miliard",
        "miliardy",
        "der",
        "die",
        "das",
        "und",
        "den",
        "von",
        "zu",
        "dem",
        "ein",
        "eine",
        "einen",
        "einem",
        "eines",
        "ist",
        "sind",
        "war",
        "waren",
        "nicht",
        "ich",
        "er",
        "sie",
        "es",
        "wir",
        "im",
        "am",
        "an",
        "auf",
        "für",
        "mit",
        "aus",
        "bei",
        "nach",
        "wird",
        "wie",
        "noch",
        "nur",
        "auch",
        "aber",
        "oder",
        "wenn",
        "weil",
        "kann",
        "müssen",
        "haben",
        "hat",
        "sehr",
        "mehr",
        "über",
        "unter",
        "vor",
        "durch",
        "um",
        "so",
        "dann",
        "le",
        "la",
        "les",
        "un",
        "une",
        "des",
        "du",
        "de",
        "et",
        "en",
        "au",
        "aux",
        "est",
        "sont",
        "ne",
        "pas",
        "il",
        "elle",
        "on",
        "nous",
        "vous",
        "je",
        "tu",
        "se",
        "sa",
        "son",
        "ses",
        "leur",
        "leurs",
        "y",
        "qui",
        "que",
        "quand",
        "donc",
        "mais",
        "où",
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "unos",
        "unas",
        "de",
        "del",
        "en",
        "y",
        "a",
        "por",
        "para",
        "con",
        "se",
        "no",
        "su",
        "al",
        "lo",
        "como",
        "más",
        "pero",
        "este",
        "entre",
        "sobre",
        "cuando",
        "donde",
        "porque",
        "ese",
        "esa",
        "il",
        "lo",
        "la",
        "i",
        "gli",
        "le",
        "un",
        "una",
        "di",
        "del",
        "della",
        "a",
        "in",
        "con",
        "per",
        "su",
        "se",
        "no",
        "che",
        "chi",
        "come",
        "più",
        "ma",
        "questo",
        "questa",
        "tra",
        "sono",
        "era",
        "stato",
        "o",
        "a",
        "os",
        "as",
        "um",
        "uma",
        "de",
        "do",
        "da",
        "no",
        "na",
        "nos",
        "nas",
        "com",
        "se",
        "não",
        "seu",
        "sua",
        "ao",
        "aos",
        "às",
        "como",
        "mais",
        "mas",
        "este",
        "esta",
        "quando",
        "onde",
        "porque",
    ]
)

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_MIN_WORD_LEN = 2
_MIN_MENTIONS = 2
_LIMIT = 30
_SAMPLE_CHARS = 140
_MAX_SAMPLES = 10
_MIN_ARTICLES_FOR_CAP = 8


def _tokens(text: str) -> list[str]:
    return [
        t
        for t in _WORD_RE.findall(text.lower())
        if len(t) >= _MIN_WORD_LEN and not t.isdigit() and t not in _STOPWORDS
    ]


# POS filtering (trending_pos_enabled): coarse tags kept — nouns (incl.
# proper) and verbs. AUX (copula: "jest", "is") and modal verbs ("może",
# "musi" — VERB-tagged in Polish, AUX in most other languages) are function
# words, not content, so they are excluded by tag and by lemma below.
_KEEP_POS = frozenset({"NOUN", "PROPN", "VERB"})
# Modal verbs by language (dictionary-form lemmas). Best effort: a lemma
# that spaCy reports differently just fails to filter, never mis-filters.
_MODAL_LEMMAS: dict[str, frozenset[str]] = {
    "en": frozenset({"can", "could", "may", "might", "must", "shall", "should", "will", "would"}),
    "pl": frozenset({"móc", "musieć", "powinien"}),
    "de": frozenset({"können", "müssen", "sollen", "dürfen", "mögen", "wollen"}),
    "fr": frozenset({"pouvoir", "devoir", "vouloir", "falloir"}),
    "es": frozenset({"poder", "deber", "querer"}),
    "it": frozenset({"potere", "dovere", "volere"}),
    "pt": frozenset({"poder", "dever", "querer"}),
    "nl": frozenset({"kunnen", "moeten", "willen", "mogen"}),
}
# Bounded cache of tokenised (text, lang) pairs: the rolling window re-sees
# the same articles on every request. Cleared wholesale at capacity rather
# than evicting one-by-one — POS tagging is cheap next to a DB scan.
_TOKEN_CACHE_MAX = 2000
_token_cache: dict[tuple[str, str, bool], list[str]] = {}
_token_lock = threading.Lock()
# langdetect code → spaCy small model with a POS tagger. Languages without an
# official model (ja/ko/zh/…) get no POS filtering — their articles fall back
# to _STOPWORDS. shortcut: failed loads are cached for the process lifetime;
# restart the backend to retry a failed model download.
_MODEL_BY_LANG = {
    "en": "en_core_news_sm",
    "pl": "pl_core_news_sm",
    "de": "de_core_news_sm",
    "fr": "fr_core_news_sm",
    "es": "es_core_news_sm",
    "it": "it_core_news_sm",
    "pt": "pt_core_news_sm",
    "nl": "nl_core_news_sm",
}
_nlp_cache: dict[str, Language | None] = {}
_nlp_lock = threading.Lock()


def _get_nlp(lang: str | None) -> Language | None:
    """Cached spaCy pipeline for an article's language, or None when POS
    filtering is unavailable (disabled, no model for the language, or the
    model could not be loaded). Blocking — call from a worker thread."""
    if lang is None or not settings.trending_pos_enabled:
        return None
    model = _MODEL_BY_LANG.get(lang)
    if model is None:
        return None
    if model in _nlp_cache:
        return _nlp_cache[model]
    # Load (and possibly download) outside the lock: a slow download must not
    # block loads of other languages. Concurrent loads of the same model
    # duplicate work but stay correct — setdefault keeps the first.
    with _nlp_lock:
        return _nlp_cache.setdefault(model, _load_model(model))


def _load_model(model: str) -> Language | None:
    try:
        nlp: Language | None = spacy.load(model)
        return nlp
    except Exception:  # missing (OSError), corrupt, or incompatible model
        # not installed yet — try a one-time download into site-packages
        logger.info("trending: spaCy model %s not loadable, downloading", model, exc_info=True)
    # shortcut: the Docker image bakes every model in, so this only fires in
    # dev environments; bake models into custom images to keep them offline.
    try:
        subprocess.run(  # noqa: S603 - model comes from _MODEL_BY_LANG, never user input
            [sys.executable, "-m", "spacy", "download", model],
            check=True,
            capture_output=True,
            timeout=600,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("trending: could not download spaCy model %s", model, exc_info=True)
        return None
    try:
        nlp = spacy.load(model)
        return nlp
    except Exception:  # corrupt or incompatible model
        logger.warning("trending: spaCy model %s failed to load", model, exc_info=True)
        return None


def _article_tokens(text: str, lang: str) -> list[str]:
    """Content words of one article, cached per (text, lang, POS flag)."""
    key = (text, lang, settings.trending_pos_enabled)
    with _token_lock:
        cached = _token_cache.get(key)
    if cached is not None:
        return cached
    result = _article_tokens_uncached(text, lang)
    with _token_lock:
        if len(_token_cache) >= _TOKEN_CACHE_MAX:
            _token_cache.clear()
        _token_cache[key] = result
    return result


def _article_tokens_uncached(text: str, lang: str) -> list[str]:
    """Content words of one article: nouns and verbs when a POS model is
    available, otherwise the stopword-filtered tokenisation. POS-tagged text
    skips the stopword list on purpose — nouns like "time"/"day" are words
    users want to see, and the background-term cap handles frequent ones.

    `lang` is the language stored at ingest (detected from the full text —
    more reliable than a title); empty on unprocessed or failed rows, which
    fall back to detecting the short title+headline text."""
    if not settings.trending_pos_enabled:
        return _tokens(text)
    lang = lang.lower()[:2]  # "zh-cn" → "zh"
    if not lang:
        try:
            lang = detect(text).lower()[:2]
        except LangDetectException:
            lang = ""
    nlp = _get_nlp(lang)
    if nlp is None:
        return _tokens(text)
    modals = _MODAL_LEMMAS.get(lang, frozenset())
    return [
        t.text.lower()
        for t in nlp(text)
        if t.pos_ in _KEEP_POS
        and len(t.text) >= _MIN_WORD_LEN
        and not t.text.isdigit()
        and not (t.pos_ == "VERB" and t.lemma_.lower() in modals)
    ]


def _tokenize_pairs(pairs: list[tuple[str, str]]) -> list[list[str]]:
    """Tokenise (text, lang) pairs in parallel, deduplicating repeats first.
    spaCy pipelines tolerate concurrent calls; the cache absorbs repeats."""
    unique = list(dict.fromkeys(pairs))
    with ThreadPoolExecutor(max_workers=4) as pool:
        unique_lists = list(
            pool.map(_article_tokens, [text for text, _ in unique], [lang for _, lang in unique])
        )
    by_pair = dict(zip(unique, unique_lists, strict=True))
    return [by_pair[p] for p in pairs]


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
    if not settings.trending_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trending words are disabled")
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
                Article.language,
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
    # tokenising (POS-tagging) up to 5000 articles takes seconds — keep it off
    # the event loop; the pure-Python tallying below stays inline
    pairs = [(f"{title} {headline or ''}", lang) for _, _, _, title, headline, lang in rows]
    token_lists = await run_in_threadpool(_tokenize_pairs, pairs)
    for (story_id, url, published_at, title, headline, _), tokens in zip(
        rows, token_lists, strict=True
    ):
        if published_at is None:  # SQL >= excludes NULLs; keep mypy honest
            continue
        uni = Counter(tokens)  # tokenisation already drops single characters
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
    article_cap = max(2, n_current // 2) if n_current >= _MIN_ARTICLES_FOR_CAP else None

    return {
        "days": days,
        "generated_at": now.isoformat(),
        "unigrams": _rank(cur_uni, prev_uni, cur_uni_articles, uni_samples, article_cap),
        "bigrams": _rank(cur_bi, prev_bi, cur_bi_articles, bi_samples, article_cap),
    }
