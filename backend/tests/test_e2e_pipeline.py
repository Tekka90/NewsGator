"""End-to-end pipeline over real HTTP, with nothing in the app patched.

A throwaway local server plays both the news site (RSS) and the OpenAI-compatible model server
(chat + embeddings). The real app polls the feed, the real worker summarizes, embeds and clusters
through the real `llm_client`, and everything is asserted through the public API. It also proves
the maintenance pause: while paused the model server receives no request at all.
"""

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from httpx import AsyncClient
from tests.conftest import setup_admin

from app.core.config import settings
from app.services import process, vectorstore

TOPICS = {"quantum": [1.0, 0.0, 0.0], "volcano": [0.0, 1.0, 0.0]}
OTHER = [0.0, 0.0, 1.0]

ITEMS = {
    "q1": ("Quantum chip breakthrough", "Researchers unveiled a quantum chip that keeps qubits "
           "stable for minutes, a milestone for quantum computing hardware."),
    "q2": ("Quantum chip explained", "A new quantum chip from the lab keeps its qubits coherent "
           "far longer than before, according to the quantum research team."),
    "v1": ("Volcano erupts overnight", "A volcano erupted overnight and sent an ash cloud over "
           "the region, grounding flights while the volcano observatory monitors activity."),
}


def _topic_of(text: str) -> str | None:
    lowered = text.lower()
    return next((name for name in TOPICS if name in lowered), None)


@dataclass
class FakeWorld:
    """Throwaway site + model server; records every request the app sends."""

    base: str
    published: list[str] = field(default_factory=list)
    chat_calls: int = 0
    embed_calls: int = 0


def _chat_reply(body: dict) -> dict:
    text = " ".join(str(m.get("content", "")) for m in body["messages"])
    topic = _topic_of(text) or "misc"
    reply = {
        "summary": f"A neutral digest about {topic}.",
        "category": "Tech",
        "headline": f"{topic.title()} headline",
        "new_facts": False,
        "same_event": True,
    }
    return {
        "id": "fake", "object": "chat.completion", "created": 0, "model": "fake",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": json.dumps(reply)}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _embedding_reply(body: dict) -> dict:
    inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
    return {
        "object": "list", "model": "fake",
        "data": [
            {"object": "embedding", "index": i,
             "embedding": TOPICS.get(_topic_of(str(text)) or "", OTHER)}
            for i, text in enumerate(inputs)
        ],
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }


def _rss(world: FakeWorld) -> str:
    items = "".join(
        f"<item><guid>{key}</guid><title>{escape(ITEMS[key][0])}</title>"
        f"<link>{world.base}/a/{key}</link>"
        f"<description>{escape(ITEMS[key][1])}</description></item>"
        for key in world.published
    )
    return (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Fake news</title>'
        f"<link>{world.base}</link><description>fixture</description>{items}</channel></rss>"
    )


def _handler(world: FakeWorld) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # one request per connection: no keep-alive state

        def _send(self, payload: str, content_type: str) -> None:
            data = payload.encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path == "/rss":
                self._send(_rss(world), "application/rss+xml")
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if self.path.endswith("/chat/completions"):
                world.chat_calls += 1
                self._send(json.dumps(_chat_reply(body)), "application/json")
            elif self.path.endswith("/embeddings"):
                world.embed_calls += 1
                self._send(json.dumps(_embedding_reply(body)), "application/json")
            else:
                self.send_error(404)

        def log_message(self, *args: object) -> None:
            pass

    return Handler


@pytest.fixture()
def world() -> Iterator[FakeWorld]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    fake = FakeWorld(base=f"http://127.0.0.1:{server.server_address[1]}")
    server.RequestHandlerClass = _handler(fake)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture()
async def running_app(world: FakeWorld, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "llm_base_url", f"{world.base}/v1")
    monkeypatch.setattr(settings, "embed_base_url", None)
    monkeypatch.setattr(settings, "llm_paused", False)
    monkeypatch.setattr(vectorstore._holder, "store", vectorstore.InMemoryVectorStore())
    process.start_worker()
    yield world
    await process.stop_worker()


async def _until(predicate, within_s: float = 15.0) -> None:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.2)
    raise AssertionError("condition not reached in time")


async def _stories(client: AsyncClient) -> list[dict]:
    r = await client.get("/api/stories")
    assert r.status_code == 200, r.text
    body = r.json()
    return body["items"] if isinstance(body, dict) else body


async def test_feed_to_clustered_stories_then_pause_and_resume(
    client: AsyncClient, running_app: FakeWorld
) -> None:
    world = running_app
    await setup_admin(client)
    world.published = ["q1", "v1"]
    r = await client.post("/api/feeds", json={
        "url": f"{world.base}/rss", "title": "Fake news",
        "fetch_fulltext": False, "backfill_days": 0,
    })
    assert r.status_code in (200, 201), r.text

    refreshed = (await client.post("/api/feeds/refresh")).json()
    assert refreshed["new_articles"] == 2

    async def processed() -> bool:
        return process.queue_depth() == 0 and len(await _stories(client)) == 2

    await _until(processed)
    assert {s["title"] for s in await _stories(client)} == {"Quantum headline", "Volcano headline"}

    # Pause: new articles are ingested and queued, but no request reaches the model server.
    r = await client.put("/api/activity/llm-pause", json={"paused": True})
    assert r.status_code == 200 and r.json()["paused"] is True
    chat_before, embed_before = world.chat_calls, world.embed_calls
    world.published = ["q1", "v1", "q2"]
    assert (await client.post("/api/feeds/refresh")).json()["new_articles"] == 1
    await asyncio.sleep(2.5)  # longer than the worker's pause poll interval
    assert (world.chat_calls, world.embed_calls) == (chat_before, embed_before)
    assert process.queue_depth() >= 1
    assert (await client.get("/api/activity/llm-pause")).json()["paused"] is True
    # Features that need the model fail fast and visibly instead of hanging.
    r = await client.post("/api/chat", json={"question": "anything"})
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "llm_paused"
    # Everything else keeps working.
    assert len(await _stories(client)) == 2

    # Resume: the queued article is processed and joins the existing quantum story.
    assert (await client.put("/api/activity/llm-pause", json={"paused": False})).status_code == 200

    async def joined() -> bool:
        stories = await _stories(client)
        return process.queue_depth() == 0 and len(stories) == 2 and world.chat_calls > chat_before

    await _until(joined)
    assert world.embed_calls > embed_before
