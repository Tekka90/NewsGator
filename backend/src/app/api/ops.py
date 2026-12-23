"""Ops endpoints: health + stats."""

import os
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user
from app.api.schemas import HealthOut
from app.core.db import get_session
from app.models import Article, Feed, Story, User
from app.services.process import queue_depth
from app.version import VERSION

router = APIRouter(tags=["ops"])

# Capabilities clients can probe to tell whether the running server is recent enough.
FEATURES = [
    "story_history",
    "topics",
    "followed_story_view",
    "hidden_story_view",
    "llm_pause",
]
STARTED_AT = datetime.now(UTC).isoformat(timespec="seconds")


SHORT_SHA_LEN = 7


def _head_sha(git_dir: Path) -> str | None:
    """Resolve HEAD of a git directory (loose ref, then packed-refs) without spawning git."""
    head = (git_dir / "HEAD").read_text().strip()
    if not head.startswith("ref: "):
        return head
    ref = head[5:]
    loose = git_dir / ref
    if loose.is_file():
        return loose.read_text().strip()
    packed = git_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text().splitlines():
            sha, _, name = line.partition(" ")
            if name == ref:
                return sha
    return None


def _commit() -> str:
    """Build commit: GIT_COMMIT (containers) else the checkout's HEAD, else "unknown"."""
    if env := os.environ.get("GIT_COMMIT"):
        return env[:12]
    for parent in Path(__file__).resolve().parents:
        if (parent / ".git" / "HEAD").is_file():
            try:
                return (_head_sha(parent / ".git") or "unknown")[:SHORT_SHA_LEN]
            except OSError:
                return "unknown"
    return "unknown"


COMMIT = _commit()


@router.get("/health")
async def health() -> HealthOut:
    return HealthOut(
        status="ok",
        version=VERSION,
        commit=COMMIT,
        started_at=STARTED_AT,
        features=FEATURES,
    )


@router.get("/stats")
async def stats(
    user: User = Depends(current_user), session: AsyncSession = Depends(get_session)
) -> dict[str, int]:
    return {
        "feeds": int(await session.scalar(select(func.count(Feed.id))) or 0),
        "articles": int(await session.scalar(select(func.count(Article.id))) or 0),
        "stories": int(await session.scalar(select(func.count(Story.id))) or 0),
        "llm_queue_depth": queue_depth(),
    }
