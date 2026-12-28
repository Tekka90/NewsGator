"""Admin settings (SPEC §8): runtime-overridable values + LLM test connection.

Precedence: env var (highest — locked in the GUI) → SETTING table row →
code default. Env is read live via os.environ (pydantic-settings parses it once
at import; the API must reflect the launch-time environment accurately).
Only whitelisted keys are settable from the API.
"""

import os

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, TypeAdapter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import admin_user
from app.core.config import settings as env_settings
from app.core.db import get_session
from app.models import Setting
from app.services import llm_client
from app.services.process import queue_depth

router = APIRouter(prefix="/settings", tags=["settings"], dependencies=[Depends(admin_user)])

# Whitelisted runtime-overridable keys (mapped to core.config attributes)
OVERRIDABLE = {
    "llm_base_url": str,
    "llm_model": str,
    "llm_api_key": str,
    "embed_base_url": str,
    "embed_model": str,
    "llm_context_tokens": int,
    "llm_paused": bool,
    "llm_trace_enabled": bool,
    "llm_trace_max_chars": int,
    "summary_language": str,
    "summary_min_sentences": int,
    "summary_max_sentences": int,
    "headline_min_words": int,
    "headline_max_words": int,
    "headline_in_summary": bool,
    "vector_backend": str,
    "qdrant_url": str,
    "qdrant_api_key": str,
    "tau_attach": float,
    "tau_gray": float,
    "freeze_after_hours": int,
    "retention_days": int,
    "feed_disable_after_days": int,
    "poll_interval_min_minutes": int,
    "poll_interval_max_minutes": int,
    "fulltext_min_chars": int,
    "feed_backfill_days": int,
    "backlog_sweep_minutes": int,
    "article_process_timeout_minutes": int,
    "mail_poll_minutes": int,
    "mail_max_messages_per_poll": int,
    "newsletter_llm_extract": bool,
    "newsletter_llm_clean": bool,
    "reader_poll_minutes": int,
    "readeck_base_url": str,
    "readeck_token": str,
    "share_languages": str,
    "chat_enabled": bool,
    "chat_top_k": int,
    "chat_candidates": int,
    "topics_enabled": bool,
    "topic_window_days": int,
    "topic_min_stories": int,
    "topic_match_threshold": float,
    "topic_refresh_minutes": int,
    "topic_fade_days": int,
    "topic_max_visible": int,
    "topic_min_user_share": float,
    "topic_rule_scan_days": int,
    "category_suggestions_enabled": bool,
    "category_suggestion_min_articles": int,
    "category_suggestion_window_days": int,
    "trending_enabled": bool,
}

# key -> (min, max) allowed values
_RANGES = {
    "llm_context_tokens": (2048, 4_000_000),
    "summary_min_sentences": (1, 12),
    "summary_max_sentences": (1, 12),
    "headline_min_words": (0, 40),
    "headline_max_words": (1, 40),
    "topic_window_days": (1, 90),
    "topic_min_stories": (2, 100),
    "topic_match_threshold": (0.2, 0.95),
    "topic_refresh_minutes": (5, 1440),
    "topic_fade_days": (1, 90),
    "topic_max_visible": (1, 30),
    "topic_min_user_share": (0.0, 1.0),
    "topic_rule_scan_days": (1, 365),
}
# (min key, max key): min must not exceed max
_PAIRS = [
    ("summary_min_sentences", "summary_max_sentences"),
    ("headline_min_words", "headline_max_words"),
]

_BOOLEAN = TypeAdapter(bool)
_KEY_HINT_LEN = 4
_HTTP_OK = 200
_STARTUP_VALUES = {key: getattr(env_settings, key) for key in OVERRIDABLE}


def _cast_setting(key: str, value: object) -> object:
    cast = OVERRIDABLE[key]
    # DB/environment values are strings: bool("False") would enable the option.
    return _BOOLEAN.validate_python(value) if cast is bool else cast(value)


def _validate_lengths(stored: dict[str, str], patch: dict[str, object]) -> str | None:
    """Range + min<=max check on the effective values after applying the patch.
    Returns an error message, or None when valid."""
    effective: dict[str, int] = {}
    for key in _RANGES:
        raw: object
        if key in patch:
            raw = patch[key]
            if raw is None or raw == "":
                raw = _STARTUP_VALUES[key]  # reset to the default
        else:
            raw = _env_raw(key) or stored.get(key) or _STARTUP_VALUES[key]
        try:
            effective[key] = int(raw)  # type: ignore[call-overload]
        except (TypeError, ValueError):
            return f"Invalid value for {key}: {raw!r}"
    for key, (low, high) in _RANGES.items():
        if key in patch and not low <= effective[key] <= high:
            return f"{key} must be between {low} and {high}"
    for lo_key, hi_key in _PAIRS:
        if effective[lo_key] > effective[hi_key]:
            return f"{lo_key} must not exceed {hi_key}"
    return None


def _env_raw(key: str) -> str | None:
    """Launch-time env var for this key (UPPER_SNAKE), or None if unset."""
    value = os.environ.get(key.upper())
    return value if value not in (None, "") else None


def get_setting(stored: dict[str, str], key: str) -> object:
    """Effective value: env var wins, then DB override, then the code default."""
    raw = _env_raw(key) or stored.get(key)
    if raw is None:
        return getattr(env_settings, key)
    return _cast_setting(key, raw)


class SettingsOut(BaseModel):
    values: dict[str, object]
    overridden: list[str]  # set via DB (runtime overrides)
    env_locked: list[str]  # set via env var — win over DB, read-only in the GUI
    llm_queue_depth: int


class SettingsPatch(BaseModel):
    values: dict[str, object]


@router.get("")
async def get_settings(session: AsyncSession = Depends(get_session)) -> SettingsOut:
    stored = await _load_overrides(session)
    values = {key: get_setting(stored, key) for key in OVERRIDABLE}
    return SettingsOut(
        values=values,
        overridden=sorted(stored),
        env_locked=sorted(k for k in OVERRIDABLE if _env_raw(k) is not None),
        llm_queue_depth=queue_depth(),
    )


@router.patch("")
async def patch_settings(
    body: SettingsPatch, session: AsyncSession = Depends(get_session)
) -> SettingsOut:
    reset_keys = []
    if any(k in _RANGES for k in body.values):
        error = _validate_lengths(await _load_overrides(session), body.values)
        if error:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, error)
    for key, value in body.values.items():
        if key not in OVERRIDABLE:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown setting: {key}")
        if _env_raw(key) is not None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"{key} is set via environment variable and cannot be overridden at runtime",
            )
        if value is None or value == "":
            await session.execute(delete(Setting).where(Setting.key == key))
            reset_keys.append(key)
            continue
        try:
            _cast_setting(key, value)
        except (TypeError, ValueError):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"Invalid value for {key}: {value!r}"
            ) from None
        row = await session.get(Setting, key)
        if row is None:
            session.add(Setting(key=key, value=str(value)))
        else:
            row.value = str(value)
    await session.commit()
    for key in reset_keys:
        setattr(env_settings, key, _STARTUP_VALUES[key])
    _apply_overrides(await _load_overrides(session))
    return await get_settings(session)


@router.post("/test-llm")
async def test_llm(session: AsyncSession = Depends(get_session)) -> dict[str, object]:
    """Probe the configured LLM endpoints (chat + embeddings)."""
    _apply_overrides(await _load_overrides(session))
    result = await llm_client.test_connection()
    result["llm_base_url"] = env_settings.llm_base_url
    result["llm_model"] = env_settings.llm_model
    result["embed_model"] = env_settings.embed_model
    # Debuggability: report which key is in effect without leaking it
    key = env_settings.llm_api_key
    result["api_key_hint"] = f"…{key[-4:]}" if key and len(key) > _KEY_HINT_LEN else "(short/empty)"
    return result


@router.get("/threshold-report")
async def threshold_report(
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Offline threshold-tuning report (SPEC §5): precision/recall vs candidate τ,
    built from logged decisions + user corrections. Suggestion only — never
    auto-applied."""
    from app.services.feedback import threshold_report as build_report

    return await build_report(session)


@router.post("/test-qdrant")
async def test_qdrant(session: AsyncSession = Depends(get_session)) -> dict[str, object]:
    """Probe the configured Qdrant server: reachable + version."""
    _apply_overrides(await _load_overrides(session))
    if env_settings.vector_backend != "qdrant":
        return {"ok": False, "errors": ["vector_backend is not 'qdrant'"], "url": None}
    if not env_settings.qdrant_url:
        return {"ok": False, "errors": ["QDRANT_URL is not set"], "url": None}
    import httpx

    url = env_settings.qdrant_url.rstrip("/")
    headers = (
        {"api-key": env_settings.qdrant_api_key} if env_settings.qdrant_api_key else {}
    )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{url}/version", headers=headers)
        if resp.status_code != _HTTP_OK:
            return {
                "ok": False,
                "errors": [f"HTTP {resp.status_code}: {resp.text[:120]}"],
                "url": url,
            }
        return {"ok": True, "errors": [], "url": url, "version": resp.json()}
    except httpx.HTTPError as exc:
        return {"ok": False, "errors": [str(exc)], "url": url}


@router.post("/test-readeck")
async def test_readeck(session: AsyncSession = Depends(get_session)) -> dict[str, object]:
    """Probe the configured Readeck instance: token valid + permissions."""
    from app.services import readeck

    _apply_overrides(await _load_overrides(session))
    if not readeck.is_enabled():
        return {
            "ok": False,
            "errors": ["readeck_base_url and/or readeck_token not set"],
            "url": env_settings.readeck_base_url,
        }
    import httpx

    url = (env_settings.readeck_base_url or "").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{url}/api/profile",
                headers={"Authorization": f"Bearer {env_settings.readeck_token}"},
            )
        if resp.status_code != _HTTP_OK:
            return {"ok": False, "errors": [f"HTTP {resp.status_code}"], "url": url}
        profile = resp.json()
        user = profile.get("user", {}).get("username", "?")
        roles = profile.get("provider", {}).get("roles", [])
        can_write = "bookmarks:write" in roles
        errors = [] if can_write else ["token lacks 'bookmarks:write' role"]
        return {
            "ok": can_write,
            "errors": errors,
            "url": url,
            "user": user,
            "roles": roles,
        }
    except httpx.HTTPError as exc:
        return {"ok": False, "errors": [str(exc)], "url": url}


async def _load_overrides(session: AsyncSession) -> dict[str, str]:
    rows = await session.scalars(select(Setting))
    return {r.key: r.value for r in rows if r.key in OVERRIDABLE}


def _apply_overrides(stored: dict[str, str]) -> None:
    """Push stored overrides into the live config object (env-set keys excluded)."""
    for key in OVERRIDABLE:
        if _env_raw(key) is not None:
            continue  # env wins — never let a DB row shadow the launch environment
        raw = stored.get(key)
        if raw is None:
            continue
        try:
            setattr(env_settings, key, _cast_setting(key, raw))
        except (TypeError, ValueError):
            continue


async def apply_overrides_at_startup(session: AsyncSession) -> None:
    _apply_overrides(await _load_overrides(session))
