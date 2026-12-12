"""OpenAI-compatible LLM client wrapper (SPEC §8).

Single point of contact for the external LLM server — timeouts, retries, JSON-mode
validation with one retry. Never call the OpenAI client directly elsewhere.
The server is external (oMLX/Ollama/llama.cpp/LM Studio…); only base URLs/models
are configured here.
"""

import asyncio
import json
import time
from contextvars import ContextVar
from typing import Any

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from app.core.config import settings
from app.services import llmtrace


class LLMError(RuntimeError):
    pass


class LLMPausedError(RuntimeError):
    """Raised instead of contacting the LLM server while processing is paused.

    Deliberately NOT an LLMError: many call sites catch LLMError and degrade
    (fallback clustering, heuristic mail extraction). A pause is not an outage —
    it must propagate so nothing is decided without the model; the work stays
    queued and resumes later (invariant 7).
    """

    def __init__(self) -> None:
        super().__init__("LLM processing is paused by an administrator")


def is_paused() -> bool:
    """True while an admin has paused every request to the external LLM server."""
    return bool(settings.llm_paused)


def ensure_not_paused() -> None:
    if is_paused():
        raise LLMPausedError


async def wait_until_resumed(poll_s: float = 1.0) -> None:
    """Block a background worker while paused (polls: the flag may be flipped by env
    reload, the dedicated endpoint, or the generic settings PATCH)."""
    while is_paused():  # noqa: ASYNC110 - the flag has several writers, so poll
        await asyncio.sleep(poll_s)


# Token usage of the most recent call in the CURRENT async task (None when the
# server omitted `usage` — some local servers do). A ContextVar keeps concurrent
# callers (LLM queue worker vs. GUI-triggered calls) isolated without changing
# the chat_json/embed signatures that tests monkeypatch. Read by services/usage.
last_usage: ContextVar[dict[str, Any] | None] = ContextVar("llm_last_usage", default=None)


def _extract_usage(resp: Any) -> dict[str, Any] | None:
    """Normalize the OpenAI `usage` object to a plain dict (None if absent).

    Standard fields: prompt/completion/total tokens. Newer servers add details
    (cached prompt tokens, reasoning tokens) — collected when present.
    """
    u = getattr(resp, "usage", None)
    if u is None:
        return None
    prompt_details = getattr(u, "prompt_tokens_details", None)
    completion_details = getattr(u, "completion_tokens_details", None)
    return {
        "prompt_tokens": getattr(u, "prompt_tokens", None),
        "completion_tokens": getattr(u, "completion_tokens", None),
        "total_tokens": getattr(u, "total_tokens", None),
        "cached_tokens": getattr(prompt_details, "cached_tokens", None)
        if prompt_details
        else None,
        "reasoning_tokens": getattr(completion_details, "reasoning_tokens", None)
        if completion_details
        else None,
    }


def is_configured() -> bool:
    """Return True if an external LLM server base URL is configured."""
    return bool(settings.llm_base_url)


def _chat_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout_s,
        max_retries=1,
    )


def _embed_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.embed_base_url or settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout_s,
        max_retries=1,
    )


async def chat_json(
    system: str, user: str, *, model: str | None = None
) -> tuple[dict[str, Any], int]:
    """Chat completion expecting a JSON object. Validates + retries once on
    parse failure (SPEC §8). Returns (parsed_json, latency_ms)."""
    ensure_not_paused()
    start = time.monotonic()
    last_usage.set(None)
    trace = llmtrace.begin_chat(model or settings.llm_model, system, user)
    messages: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    last_error: Exception | None = None
    try:
        for attempt in range(2):
            try:
                resp = await _chat_client().chat.completions.create(
                    model=model or settings.llm_model,
                    messages=messages,
                    response_format={"type": "json_object"},
                    temperature=0.2,
                )
                # Usage of the successful attempt (a failed first attempt's tokens
                # are lost — acceptable, retries are rare).
                last_usage.set(_extract_usage(resp))
                content = resp.choices[0].message.content or ""
                parsed = json.loads(content)
                if not isinstance(parsed, dict):
                    raise LLMError(
                        f"LLM returned JSON {type(parsed).__name__}, expected object"
                    )
                latency_ms = int((time.monotonic() - start) * 1000)
                llmtrace.complete(
                    trace,
                    content,
                    latency_ms=latency_ms,
                    usage=last_usage.get(),
                    attempts=attempt + 1,
                )
                return parsed, latency_ms
            except (json.JSONDecodeError, LLMError) as exc:
                last_error = exc
                if attempt == 0:
                    # one retry, explicitly asking for valid JSON
                    messages.append(
                        {"role": "user", "content": "Your previous reply was not valid JSON. "
                         "Reply with ONLY a valid JSON object."}
                    )
                continue
            except Exception as exc:
                raise LLMError(f"LLM request failed: {exc}") from exc
        raise LLMError(f"LLM returned invalid JSON after retry: {last_error}")
    except LLMError as exc:
        llmtrace.fail(
            trace, str(exc), latency_ms=int((time.monotonic() - start) * 1000)
        )
        raise


async def chat_text(
    system: str, user: str, *, model: str | None = None
) -> tuple[str, int]:
    """Chat completion for FREE-FORM text (no JSON mode, no parse retry).

    Used by the newsletter clean pass, whose output is verbatim newsletter
    content. Traced and usage-captured exactly like chat_json so tests keep
    monkeypatching the module seams.
    """
    ensure_not_paused()
    start = time.monotonic()
    last_usage.set(None)
    trace = llmtrace.begin_chat(model or settings.llm_model, system, user)
    messages: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    try:
        resp = await _chat_client().chat.completions.create(
            model=model or settings.llm_model,
            messages=messages,
            temperature=0.2,
        )
        last_usage.set(_extract_usage(resp))
        content = resp.choices[0].message.content or ""
        latency_ms = int((time.monotonic() - start) * 1000)
        llmtrace.complete(
            trace, content, latency_ms=latency_ms, usage=last_usage.get(), attempts=1
        )
        return content, latency_ms
    except Exception as exc:
        llmtrace.fail(
            trace, str(exc), latency_ms=int((time.monotonic() - start) * 1000)
        )
        raise LLMError(f"LLM request failed: {exc}") from exc


async def embed(texts: list[str], *, model: str | None = None) -> list[list[float]]:
    """Embeddings for a batch of texts."""
    ensure_not_paused()
    last_usage.set(None)
    trace = llmtrace.begin_embed(model or settings.embed_model, texts)
    start = time.monotonic()
    try:
        resp = await _embed_client().embeddings.create(
            model=model or settings.embed_model, input=texts
        )
    except Exception as exc:
        llmtrace.fail(
            trace,
            f"Embedding request failed: {exc}",
            latency_ms=int((time.monotonic() - start) * 1000),
        )
        raise LLMError(f"Embedding request failed: {exc}") from exc
    last_usage.set(_extract_usage(resp))
    vectors = [list(d.embedding) for d in resp.data]
    llmtrace.complete(
        trace,
        {
            "vectors": len(vectors),
            "dimensions": len(vectors[0]) if vectors else 0,
        },
        latency_ms=int((time.monotonic() - start) * 1000),
        usage=last_usage.get(),
    )
    return vectors


async def test_connection() -> dict[str, Any]:
    """Admin 'test connection' probe — cheap chat + embeddings ping."""
    result: dict[str, Any] = {"chat": False, "embeddings": False, "errors": []}
    with llmtrace.context("probe", label="settings test connection"):
        try:
            await chat_json(
                "You are a health probe. Reply with JSON.",
                'Respond with exactly: {"ok": true}',
            )
            result["chat"] = True
        except LLMError as exc:
            result["errors"].append(str(exc))
        try:
            await embed(["health probe"])
            result["embeddings"] = True
        except LLMError as exc:
            result["errors"].append(str(exc))
    return result
