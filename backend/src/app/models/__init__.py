"""SQLAlchemy models. Schema normative reference: SPEC.md §3."""

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """DateTime that always returns tz-aware UTC datetimes.

    SQLite stores datetimes without tzinfo, so plain DateTime(timezone=True)
    columns come back naive and crash when compared to datetime.now(UTC).
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(UTC)
        return value

    def process_result_value(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # Per-user override; empty string = follow global SUMMARY_LANGUAGE
    summary_language: Mapped[str] = mapped_column(String(8), default="")
    # Web UI language (interface chrome only, not content); empty = follow the browser
    ui_language: Mapped[str] = mapped_column(String(8), default="", server_default="")
    # Per-user story-list ordering prefs; empty = server default (published asc)
    story_sort: Mapped[str] = mapped_column(String(16), default="")
    story_order: Mapped[str] = mapped_column(String(8), default="")
    # Per-user story-list filter pref; empty = server default (unread)
    story_filter: Mapped[str] = mapped_column(String(16), default="")
    # Story presets ("Smart Views") as one JSON document; NULL = built-in defaults
    story_presets: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_preset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    presets_compact: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Feed(Base):
    __tablename__ = "feed"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(String(1024), unique=True)
    # 'rss' (polled over HTTP) or 'mail' (populated by newsletter ingestion from
    # an IMAP mailbox — never RSS-polled; SPEC §9). Mail feeds use the pseudo-URL
    # `newsletter:{sender_email}` to satisfy the unique constraint on url.
    kind: Mapped[str] = mapped_column(String(16), default="rss")
    # Sender address for mail feeds (From: header of the newsletter); None for RSS
    sender_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    poll_interval_min: Mapped[int] = mapped_column(Integer, default=30)
    etag: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_fetched_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    first_failure_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    # Adaptive polling: consecutive polls that produced zero new articles (SPEC §9)
    empty_polls: Mapped[int] = mapped_column(Integer, default=0)
    # Optional per-feed credentials for the user's own subscriptions (SPEC §9)
    auth_cookies: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetch_fulltext: Mapped[bool] = mapped_column(Boolean, default=True)
    # First-poll backfill window in days; NULL = follow settings.feed_backfill_days,
    # 0 = import everything (SPEC §9)
    backfill_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Mail feeds only: count of newsletter emails processed for this sender
    # (incremented once per message in _process_message, regardless of how many
    # links it yielded) — lets admins spot a stalled/broken newsletter feed.
    email_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    articles: Mapped[list["Article"]] = relationship(back_populates="feed")


class Category(Base):
    """Customizable taxonomy (SPEC §8) — admins can add/rename/remove in the GUI."""

    __tablename__ = "category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class CategorySuggestion(Base):
    """One LLM-proposed new category, logged per-article (never auto-applied).

    Written from services/process.py::summarize_article when the model feels
    none of the current taxonomy categories fit well (services/prompts.py).
    No FK to article — append-only audit log, same pattern as LLMUsage/
    ChatMessage, so a suggestion survives article retention. Aggregated by
    services/category_suggestions.py into admin-facing proposals.
    """

    __tablename__ = "category_suggestion"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(Integer)
    raw_text: Mapped[str] = mapped_column(String(128))
    # Lowercased/punctuation-stripped raw_text — groups exact-ish duplicates
    # ("Apple", "apple.", " Apple ") without semantic (embedding) clustering.
    normalized_text: Mapped[str] = mapped_column(String(128), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class CategoryProposalDismissal(Base):
    """An admin-dismissed suggestion cluster — suppressed from future proposals."""

    __tablename__ = "category_proposal_dismissal"

    normalized_text: Mapped[str] = mapped_column(String(128), primary_key=True)
    dismissed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


# Seeded at first migration; fully editable afterwards.
SEED_CATEGORIES = [
    "Tech",
    "World",
    "Science",
    "Business",
    "Sports",
    "Culture",
    "Politics",
    "Health",
    "Uncategorized",
]


class Setting(Base):
    """Runtime-overridable settings (admin GUI). Key/value; values JSON-encoded."""

    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


# --- Milestone 2+ tables (declared now so Alembic owns the full schema) ---


class Story(Base):
    __tablename__ = "story"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(128), default="Uncategorized")
    language: Mapped[str] = mapped_column(String(8), default="")
    # Lead image: first member article that carried an RSS image (SPEC §3)
    image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_frozen: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    # Readeck bookmark UID once the story has been pushed (None = not saved)
    readeck_bookmark_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    articles: Mapped[list["Article"]] = relationship(back_populates="story")


class Article(Base):
    __tablename__ = "article"
    # story_id sits after the large text columns, so unindexed lookups read through them
    __table_args__ = (
        Index("ix_article_feed_story", "feed_id", "story_id"),
        # covering index for per-story count / date aggregates
        Index("ix_article_story_dates", "story_id", "published_at", "fetched_at"),
        # single-column index for time-window queries (trending words): without it
        # every "articles since X" scan reads the whole table
        Index("ix_article_published_at", "published_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    feed_id: Mapped[int] = mapped_column(ForeignKey("feed.id"), index=True)
    guid: Mapped[str] = mapped_column(String(1024))  # dedupe: (feed_id, guid)
    url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(1024), default="")
    # Image from the RSS entry (media:content / media:thumbnail / image enclosure)
    image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    raw_content: Mapped[str] = mapped_column(Text, default="")
    full_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(String(8), default="")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Generated together with the summary in one LLM call (prompts.summarize_article);
    # reused as the story title by cluster._create_story when no headline LLM call is needed.
    headline: Mapped[str | None] = mapped_column(String(512), nullable=True)
    category: Mapped[str | None] = mapped_column(String(128), nullable=True)
    story_id: Mapped[int | None] = mapped_column(
        ForeignKey("story.id"), nullable=True, index=True
    )
    # Human-written intro extracted from the source newsletter (mail feeds only).
    # The LLM summary still drives embeddings/clustering (invariant 2), but a NEW
    # story created from this article shows this text instead (SPEC §4).
    newsletter_intro: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Original subscription title from third-party reader API (reader_api feeds only)
    origin_feed_title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # fetched → fulltext → summarized → embedded → clustered (SPEC §8)
    processing_state: Mapped[str] = mapped_column(String(32), default="fetched", index=True)
    content_status: Mapped[str] = mapped_column(String(16), default="full")
    content_warning: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Video flag (VIDEO_ARTICLES_PLAN D2): "video" or NULL, one persisted notion for native
    # YouTube items and article pages whose main content is a video.
    media_kind: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    video_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    video_embed_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    video_provider: Mapped[str | None] = mapped_column(String(16), nullable=True)
    video_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # YouTube only
    video_duration: Mapped[int | None] = mapped_column(Integer, nullable=True)  # seconds
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    feed: Mapped[Feed] = relationship(back_populates="articles")
    story: Mapped[Story | None] = relationship(back_populates="articles")


class UserFeed(Base):
    """Per-user feed subscription (SPEC §3, invariant 4)."""

    __tablename__ = "user_feed"

    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    feed_id: Mapped[int] = mapped_column(ForeignKey("feed.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class StoryState(Base):
    """Per-user read state (SPEC §3, invariant 4)."""

    __tablename__ = "story_state"

    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("story.id"), primary_key=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at_version: Mapped[int] = mapped_column(Integer, default=0)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    saved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class ListenPosition(Base):
    """Per-user Listen resume point for a story (last write wins).

    `article_id` is a plain integer (no FK): it is only meaningful while `step == "article"`
    and a stale value is harmless (clients fall back to the start of the step).
    """

    __tablename__ = "listen_position"

    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("story.id"), primary_key=True)
    step: Mapped[str] = mapped_column(String(16))
    article_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk: Mapped[int] = mapped_column(Integer, default=0)
    elapsed_seconds: Mapped[int] = mapped_column(Integer, default=0)
    # validity stamps: the row is stale once the story version or article text changes
    story_version: Mapped[int] = mapped_column(Integer, default=0)
    text_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class StoryRevision(Base):
    __tablename__ = "story_revision"

    id: Mapped[int] = mapped_column(primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("story.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class StoryTranslation(Base):
    """Cached translations of story title and summary into non-default user languages."""

    __tablename__ = "story_translation"

    story_id: Mapped[int] = mapped_column(ForeignKey("story.id"), primary_key=True)
    language: Mapped[str] = mapped_column(String(8), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(512))
    summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ArticleTranslation(Base):
    """Cached translation of an article's cleaned full text (Listen), per target language.

    `source_hash` fingerprints the cleaned source text: a changed full_text invalidates it.
    """

    __tablename__ = "article_translation"

    article_id: Mapped[int] = mapped_column(ForeignKey("article.id"), primary_key=True)
    language: Mapped[str] = mapped_column(String(8), primary_key=True)
    source_hash: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ActivityEvent(Base):
    __tablename__ = "activity_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(8), default="info")
    component: Mapped[str] = mapped_column(String(32), index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    detail: Mapped[str] = mapped_column(Text, default="{}")  # JSON


class ClusterDecision(Base):
    """Every clustering decision, for the threshold-tuning report (SPEC §5)."""

    __tablename__ = "cluster_decision"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("article.id"), index=True)
    story_id: Mapped[int | None] = mapped_column(ForeignKey("story.id"), nullable=True)
    similarity: Mapped[float | None] = mapped_column(nullable=True)
    decision: Mapped[str] = mapped_column(String(24))  # new|attach|attach_confirmed
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class OverridePair(Base):
    """Manual merge/split/move corrections as labeled pairs (SPEC invariant 9).

    label: 'same' (user merged) or 'different' (user split/moved out).
    """

    __tablename__ = "override_pair"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("article.id"), index=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("story.id"))
    label: Mapped[str] = mapped_column(String(16))  # same|different
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class MailAccount(Base):
    """Per-user IMAP inbox polled for newsletters (SPEC §9 mail ingestion).

    Each account points at one mandatory folder; the scheduler fetches messages
    with UID > last_uid (watermark advances per processed message — resumability,
    invariant 7). Messages are never flagged \\Seen (read-only SELECT + PEEK).
    Sender addresses discovered in the folder become mail Feeds.
    """

    __tablename__ = "mail_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    host: Mapped[str] = mapped_column(String(256))
    port: Mapped[int] = mapped_column(Integer, default=993)
    username: Mapped[str] = mapped_column(String(256))
    # Stored in clear like every other secret in this self-hosted app (the
    # settings table holds API keys the same way); never returned by the API.
    password: Mapped[str] = mapped_column(String(512))
    folder: Mapped[str] = mapped_column(String(256))  # mandatory (SPEC §9)
    use_ssl: Mapped[bool] = mapped_column(Boolean, default=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # IMAP UID watermark — only messages with UID > last_uid are processed
    last_uid: Mapped[int] = mapped_column(Integer, default=0)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ReaderAccount(Base):
    """Per-user third-party RSS reader API account (SPEC §9 reader ingestion).

    Compatible with Google Reader API (/reader/api/0) providers:
    Inoreader, FreshRSS, Miniflux, The Old Reader, BazQux, etc.
    All items pulled from this account are grouped under a single virtual Feed
    (feed.kind == 'reader_api').
    """

    __tablename__ = "reader_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32), default="greader")
    title: Mapped[str] = mapped_column(String(256), default="")
    api_base_url: Mapped[str] = mapped_column(String(1024))
    username: Mapped[str] = mapped_column(String(256), default="")
    password: Mapped[str] = mapped_column(String(512), default="")
    auth_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    virtual_feed_id: Mapped[int | None] = mapped_column(ForeignKey("feed.id"), nullable=True)
    sync_cursor: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Unread articles to import on the first sync (later syncs are unbounded)
    initial_import_count: Mapped[int] = mapped_column(Integer, default=200, server_default="200")
    # Epoch seconds of the newest item ingested by the service; NULL until the first sync
    sync_checkpoint: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Import window in days; NULL = follow settings.feed_backfill_days, 0 = everything
    backfill_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class LLMUsage(Base):
    """One row per external LLM call, for usage/cost/performance metrics.

    Append-only; never purged by retention (rows are tiny and full history is
    the point). article_id/story_id/feed_id are plain ints WITHOUT foreign keys:
    retention and feed deletion remove articles/feeds, and the metrics history
    must survive them (feed_id is denormalized at insert time for per-source
    stats). Token fields come from the OpenAI `usage` object and are nullable —
    some local servers omit it; those rows carry estimated=True with a
    chars-per-token heuristic instead.
    """

    __tablename__ = "llm_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    # summarize|embed|cluster_embed|pairwise|novelty|headline|merge|share_translate|backfill_embed
    # |chat_embed|chat_answer|newsletter_clean|newsletter_extract
    kind: Mapped[str] = mapped_column(String(32), index=True)
    endpoint: Mapped[str] = mapped_column(String(8), default="chat")  # chat|embed
    model: Mapped[str] = mapped_column(String(128), default="")
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # True when the server returned no `usage` and tokens were estimated
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    article_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    story_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feed_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class ChatMessage(Base):
    """One chat turn (user question or assistant answer), per user (SPEC §10).

    Server-side so history follows the user across devices (the localStorage
    copy was per-device only). The assistant row carries its citation cards in
    `stories_json`. story_id FKs are intentionally absent — chat history must
    survive story retention/deletion (denormalized, like llm_usage).
    """

    __tablename__ = "chat_message"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user|assistant|error
    content: Mapped[str] = mapped_column(Text, default="")
    # assistant citation cards: [{id,title,category,image_url,last_updated_at,
    #   source_hosts,similarity,cited}] — empty for user/error rows
    stories_json: Mapped[str] = mapped_column(Text, default="[]")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)


# --- Topic Radar (services/topics.py) ---


class Topic(Base):
    """Cluster of story centroids over a rolling window (global, like stories)."""

    __tablename__ = "topic"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(256), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    # Language the label/description were written in (SUMMARY_LANGUAGE at creation)
    label_language: Mapped[str] = mapped_column(String(8), default="")
    # float32 little-endian vector; topics are few, matching is brute-force numpy
    centroid: Mapped[bytes] = mapped_column(LargeBinary)
    story_count: Mapped[int] = mapped_column(Integer, default=0)
    source_count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_story_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)  # active|faded
    # semantic group ("galaxy") of related topics; no FK, groups are recomputed each sweep
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class TopicGroup(Base):
    """Named group of semantically close topics (the top level of the constellation)."""

    __tablename__ = "topic_group"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(256), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    label_language: Mapped[str] = mapped_column(String(8), default="")
    centroid: Mapped[bytes] = mapped_column(LargeBinary)
    topic_count: Mapped[int] = mapped_column(Integer, default=0)
    story_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class StoryTopic(Base):
    __tablename__ = "story_topic"

    story_id: Mapped[int] = mapped_column(
        ForeignKey("story.id", ondelete="CASCADE"), primary_key=True
    )
    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topic.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    similarity: Mapped[float] = mapped_column(Float, default=0.0)


class TopicRule(Base):
    """Per-user mute/follow rule. Keeps its own centroid so it outlives the topic."""

    __tablename__ = "topic_rule"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    mode: Mapped[str] = mapped_column(String(8))  # mute|follow
    label: Mapped[str] = mapped_column(String(256), default="")
    centroid: Mapped[bytes] = mapped_column(LargeBinary)
    embed_model: Mapped[str] = mapped_column(String(128), default="")
    threshold: Mapped[float] = mapped_column(Float)
    # Persisted origin; null source ids alone cannot distinguish a typed topic
    # from a detected rule whose source reference is no longer available.
    source_kind: Mapped[str] = mapped_column(String(8))  # manual|topic|group|orphan
    source_topic_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # group rule: matches against the live member-topic centroids of this group
    source_group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Rule ends when the source topic fades (the default for mutes)
    until_fade: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class StoryRuleMatch(Base):
    """Materialized (rule, story) matches — keeps story-list filtering a cheap SQL join."""

    __tablename__ = "story_rule_match"

    rule_id: Mapped[int] = mapped_column(
        ForeignKey("topic_rule.id", ondelete="CASCADE"), primary_key=True
    )
    story_id: Mapped[int] = mapped_column(
        ForeignKey("story.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    mode: Mapped[str] = mapped_column(String(8))


class StorySetAside(Base):
    """Stories that stay hidden for a user after their mute rule ended (no "burst" of
    suddenly unread stories). Released explicitly through ``/stories/*/unhide``."""

    __tablename__ = "story_set_aside"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    story_id: Mapped[int] = mapped_column(
        ForeignKey("story.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    set_aside_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TopicFeedback(Base):
    """"This story is not about the topic" — labeled pairs (invariant 9). No FKs."""

    __tablename__ = "topic_feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    story_id: Mapped[int] = mapped_column(Integer)
    rule_id: Mapped[int] = mapped_column(Integer)
    similarity: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
