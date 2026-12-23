"""Startup auto-migration tests: versioned, legacy (create_all), and empty DBs."""

import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core import db
from app.core.db import Base
from app.main import _ensure_schema_and_seed


@pytest.fixture()
async def engine_url(tmp_path, monkeypatch) -> AsyncIterator[str]:
    url = f"sqlite+aiosqlite:///{tmp_path}/auto.db"
    monkeypatch.setenv("DATABASE_URL", url)
    # Alembic's env.py reads `settings.database_url` (a module-level singleton) —
    # point it at this test's DB so the subprocess migrates the right file.
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", url)
    # conftest globally sets environment="test", which makes _ensure_schema_and_seed
    # skip _migrate_schema(). These tests specifically exercise the migration path,
    # so run them as a non-test environment (restored by monkeypatch afterwards).
    monkeypatch.setattr(settings, "environment", "migration-test")
    yield url
    if db._state.engine is not None:
        await db._state.engine.dispose()


def _version(path: Path) -> str | None:
    conn = sqlite3.connect(path)
    try:
        if not conn.execute(
            "select name from sqlite_master where name='alembic_version'"
        ).fetchone():
            return None
        row = conn.execute("select version_num from alembic_version").fetchone()
        return str(row[0]) if row else None
    finally:
        conn.close()


def _columns(path: Path, table: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("select name from sqlite_master where type='table'")
        return {str(r[0]) for r in rows}
    finally:
        conn.close()


async def test_empty_db_migrated_from_scratch(engine_url: str, tmp_path) -> None:
    db.init_engine(engine_url)
    await _ensure_schema_and_seed()
    path = tmp_path / "auto.db"
    assert _version(path) is not None  # stamped at head by the migrations
    assert "image_url" in _columns(path, "story")
    assert "image_url" in _columns(path, "article")
    assert "source_kind" in _columns(path, "topic_rule")


async def test_legacy_create_all_db_stamped_and_upgraded(engine_url: str, tmp_path) -> None:
    """DB built by create_all (no alembic_version) → stamp 0004, upgrade to head."""
    db.init_engine(engine_url)
    engine = db.get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    # Simulate a pre-0005 legacy DB: drop the columns create_all just added
    sync_conn = sqlite3.connect(tmp_path / "auto.db")
    sync_conn.execute("ALTER TABLE story DROP COLUMN image_url")
    sync_conn.execute("ALTER TABLE article DROP COLUMN image_url")
    sync_conn.execute("ALTER TABLE user DROP COLUMN story_sort")
    sync_conn.execute("ALTER TABLE user DROP COLUMN story_order")
    sync_conn.execute("ALTER TABLE user DROP COLUMN story_filter")
    # 0024 (story presets) added later still
    # 0026 (article video flag) later again
    # 0028 (article translation cache) later still
    # 0029 (listen position) later again, 0030 (validity stamps) with it
    # 0031 (user.ui_language) after that
    # 0032 (Topic Radar tables) after that, 0033 (topic groups) with it
    # 0034 (story_set_aside), then 0035 (persisted Topic Rule origin),
    # then 0036 (article.headline)
    sync_conn.execute("ALTER TABLE topic_rule DROP COLUMN source_kind")
    sync_conn.execute("ALTER TABLE article DROP COLUMN headline")
    for table in (
        "story_set_aside",
        "topic_group",
        "topic_feedback",
        "story_rule_match",
        "topic_rule",
        "story_topic",
        "topic",
    ):
        sync_conn.execute(f"DROP TABLE {table}")
    sync_conn.execute("ALTER TABLE user DROP COLUMN ui_language")
    sync_conn.execute("DROP TABLE listen_position")
    sync_conn.execute("DROP TABLE article_translation")
    sync_conn.execute("DROP INDEX ix_article_media_kind")
    for column in (
        "media_kind",
        "video_url",
        "video_embed_url",
        "video_provider",
        "video_id",
        "video_duration",
    ):
        sync_conn.execute(f"ALTER TABLE article DROP COLUMN {column}")
    sync_conn.execute("ALTER TABLE user DROP COLUMN story_presets")
    sync_conn.execute("ALTER TABLE user DROP COLUMN last_preset_id")
    sync_conn.execute("ALTER TABLE user DROP COLUMN presets_compact")
    sync_conn.execute("ALTER TABLE feed DROP COLUMN backfill_days")
    sync_conn.execute("ALTER TABLE story DROP COLUMN readeck_bookmark_id")
    # llm_usage (0010) and chat_message (0011) were added by later revisions —
    # a real pre-0005 DB never had them
    sync_conn.execute("DROP TABLE llm_usage")
    sync_conn.execute("DROP TABLE chat_message")
    # 0012 (newsletter mail) likewise: table + columns added later
    sync_conn.execute("ALTER TABLE feed DROP COLUMN kind")
    sync_conn.execute("ALTER TABLE feed DROP COLUMN sender_email")
    sync_conn.execute("ALTER TABLE article DROP COLUMN newsletter_intro")
    sync_conn.execute("DROP TABLE mail_account")
    # 0013 (feed.email_count) added later still
    sync_conn.execute("ALTER TABLE feed DROP COLUMN email_count")
    # 0014 (category suggestions) added later still
    sync_conn.execute("DROP TABLE category_suggestion")
    sync_conn.execute("DROP TABLE category_proposal_dismissal")
    # 0015 (reader accounts) added later still
    sync_conn.execute("ALTER TABLE article DROP COLUMN origin_feed_title")
    sync_conn.execute("DROP TABLE reader_account")
    # 0016 (user feeds) added later still
    sync_conn.execute("DROP TABLE user_feed")
    # 0017 (story translations) added later still
    sync_conn.execute("DROP TABLE story_translation")
    # 0018 (story language) added later still
    sync_conn.execute("ALTER TABLE story DROP COLUMN language")
    # 0019 (story_state.saved_at) added later still
    sync_conn.execute("ALTER TABLE story_state DROP COLUMN saved_at")
    sync_conn.commit()
    sync_conn.close()
    db.init_engine(engine_url)  # reconnect after the sync-side ALTER

    await _ensure_schema_and_seed()
    path = tmp_path / "auto.db"
    assert _version(path) is not None
    assert "image_url" in _columns(path, "story")
    assert "language" in _columns(path, "story")
    assert "story_sort" in _columns(path, "user")
    assert "story_filter" in _columns(path, "user")
    assert "backfill_days" in _columns(path, "feed")
    assert "readeck_bookmark_id" in _columns(path, "story")
    assert "estimated" in _columns(path, "llm_usage")
    assert "stories_json" in _columns(path, "chat_message")
    assert "kind" in _columns(path, "feed")
    assert "sender_email" in _columns(path, "feed")
    assert "newsletter_intro" in _columns(path, "article")
    assert "last_uid" in _columns(path, "mail_account")
    assert "email_count" in _columns(path, "feed")
    assert "category_suggestion" in _tables(path)
    assert "category_proposal_dismissal" in _tables(path)
    assert "reader_account" in _tables(path)
    assert "origin_feed_title" in _columns(path, "article")
    assert "user_feed" in _tables(path)
    assert "story_translation" in _tables(path)
    assert "listen_position" in _tables(path)
    assert "saved_at" in _columns(path, "story_state")
    assert {
        "media_kind",
        "video_url",
        "video_embed_url",
        "video_provider",
        "video_id",
        "video_duration",
    } <= set(_columns(path, "article"))
    assert "headline" in _columns(path, "article")


async def test_already_at_head_is_noop(engine_url: str, tmp_path) -> None:
    db.init_engine(engine_url)
    await _ensure_schema_and_seed()
    version = _version(tmp_path / "auto.db")
    # Second run: same version, no error
    await _ensure_schema_and_seed()
    assert _version(tmp_path / "auto.db") == version


async def test_topic_rule_origin_backfill_preserves_provenance(engine_url: str, tmp_path) -> None:
    db.init_engine(engine_url)
    engine = db.get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    path = tmp_path / "auto.db"
    conn = sqlite3.connect(path)
    stamp = datetime.now(UTC).isoformat()
    for rule_id in (1, 2, 3):
        conn.execute(
            """
            INSERT INTO topic_rule
                (id, user_id, mode, label, centroid, embed_model, threshold,
                 source_kind, source_topic_id, source_group_id, until_fade,
                 expires_at, created_at)
            VALUES (?, 1, 'follow', 'rule', X'00', '', 0.5, 'manual',
                    NULL, NULL, 1, NULL, ?)
            """,
            (rule_id, stamp),
        )
    conn.execute(
        """
        INSERT INTO activity_log (ts, level, component, action, detail)
        VALUES (?, 'info', 'topics', 'rule_created',
                '{"rule_id": 1, "topic_id": 42, "manual": false}')
        """,
        (stamp,),
    )
    conn.execute(
        """
        INSERT INTO activity_log (ts, level, component, action, detail)
        VALUES (?, 'info', 'topics', 'rule_created',
                '{"rule_id": 2, "manual": true}')
        """,
        (stamp,),
    )
    conn.execute("ALTER TABLE topic_rule DROP COLUMN source_kind")
    conn.execute("ALTER TABLE article DROP COLUMN headline")  # pre-0036 shape
    conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
    conn.execute("INSERT INTO alembic_version (version_num) VALUES ('0034_story_set_aside')")
    conn.commit()
    conn.close()
    db.init_engine(engine_url)

    await _ensure_schema_and_seed()
    conn = sqlite3.connect(path)
    kinds = dict(conn.execute("SELECT id, source_kind FROM topic_rule"))
    conn.close()
    assert kinds == {1: "topic", 2: "manual", 3: "orphan"}


async def _seed_check(engine_url: str) -> None:
    """Helper: categories seeded on first run."""
    db.init_engine(engine_url)
    await _ensure_schema_and_seed()
    factory = async_sessionmaker(db.get_engine())
    async with factory() as s:
        from sqlalchemy import select

        from app.models import Category

        assert (await s.scalar(select(Category.id).limit(1))) is not None
