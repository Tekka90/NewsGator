# Copilot Instructions — NewsGator

> **Maintenance rule (mandatory):** whenever a change alters architecture, stack,
> conventions, data model, API surface, pipeline behavior, or any rule stated in this
> file, **update this file in the same change**. Stale instructions are worse than none.
> Also keep [SPEC.md](../SPEC.md) (normative spec) in sync.

## What this project is

Self-hosted, multi-user news reader. RSS feeds are ingested, full-text is fetched,
articles are summarized/categorized/embedded via an **external OpenAI-compatible LLM
server**, and articles covering the same event are **clustered into Stories** with a
merged summary. The GUI shows stories, not article lists. See [SPEC.md](../SPEC.md) for
the full normative spec — **read it before non-trivial changes**.

## Stack (do not deviate without updating SPEC.md §2)

- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2.0 + Alembic, SQLite (default),
  APScheduler, feedparser, trafilatura (+ readability fallback).
- **Frontend**: SvelteKit SPA (TypeScript) talking to the REST API only.
- **LLM**: external OpenAI-compatible server via `LLM_BASE_URL` / `EMBED_BASE_URL`.
  Never add model-serving code to this repo; never hardcode a provider (works with
  oMLX, Ollama, llama.cpp, LM Studio…).
- **Vectors**: `sqlite-vec` by default; external Qdrant as an alternative behind the
  `VectorStore` abstraction. Never couple pipeline code to one backend.
- **Deployment**: Docker / docker-compose. No Qdrant service in compose.

## Invariants — never break these

0. **NEVER HARDCODE OR TAKE SHORTCUTS (RULE NUMBER ONE)**: Never introduce
   hardcoded values, specific cities/regions (e.g. 'Lyon', 'Paris'), language-specific
   keywords or query terms (e.g. 'presse', 'quotidien', 'zeitung', 'prensa'), publication
   names (e.g. 'Le Progrès'), regional aliases, or ad-hoc heuristics to 'help' solve a
   particular problem or patch a feature. If you are not sure or think code needs manual
   assistance, **NEVER assume or shortcut — ASK THE USER**. All discovery, ranking,
   querying, and pipeline processing must be completely generic, domain-agnostic,
   and driven by structured LLM prompts, standard protocols, or user settings.
   *User-approved exception:* the fixed list of 13 discovery categories mapped to the
   feed directory's topic identifiers (`CATEGORY_TOPICS` in `services/feed_directory.py`,
   mirrored in the Apple app and web modal) and the web modal's region/language list are
   API identifiers, not heuristics. Free text is never mapped; it is passed through as-is.
1. **Language**: all summaries are written in the configured `SUMMARY_LANGUAGE`
   (default English, per-user override). Never hardcode English. The web GUI chrome is
   localized separately (per-user `ui_language`, see "GUI strings and localization").
2. **Embeddings consistency**: embeddings are computed from `SUMMARY_LANGUAGE` text
   with the configured `EMBED_MODEL`. All embeddings must be produced the same way.
   Changing language or embedding model requires the full reprocessing job.
3. **Story versioning**: `story.version` bumps **only** on real content change
   (new facts). A source-only attachment updates `last_updated_at` but not `version`.
4. **Read state and feed subscriptions are per-user**: `STORY_STATE(user_id, story_id, read_at_version)`
   and `USER_FEED(user_id, feed_id)`. Feeds and articles are deduplicated and clustered
   into Stories globally once; each user's story list is scoped to stories that contain
   at least one source article from their subscribed feeds. `updated_since_read = is_read AND story.version > read_at_version`.
   Never surface a read story as unread again — badge it "updated".
5. **Configurability**: thresholds, freeze window, retention days, poll intervals,
   failure policy, categories — all live in settings/env, never hardcoded. Categories
   are a customizable taxonomy stored in the DB; the LLM prompt is built from the
   current taxonomy at call time. Settings precedence: **env var > DB override >
   code default** — env-set keys are `env_locked` in the settings API, shown
   read-only in the GUI, and immune to DB overrides.
6. **Activity events**: every pipeline stage transition (feed poll, full-text fetch
   path used, LLM start/done + latency, clustering decision + similarity, story update,
   feed disabled) emits a structured event to `ACTIVITY_LOG` and the SSE stream
   (`/activity/stream`). When adding a pipeline step, emit an event.
7. **Resumability**: articles carry `processing_state`
   (`fetched → fulltext → summarized → embedded → clustered`). Every LLM result is
   persisted immediately; pipeline steps must be safe to re-run after a crash.
8. **No paywall circumvention**: full-text fallback chain is direct → archive.is →
   per-feed user credentials → RSS excerpt flagged `partial` with a visible
   "requires credentials" warning. Do not add anything beyond this.
9. **Manual overrides**: merge/split/move corrections are stored as labeled pairs —
   they feed the threshold-tuning report. Never silently discard them.

## Conventions

- **Backend layout** (created in Milestone 1): `backend/app/` with `api/` (routers),
  `core/` (config, security), `models/`, `services/` (ingest, llm, cluster, activity),
  `workers/` (scheduler jobs). Business logic in services, not routers.
- **LLM calls**: go through the single client wrapper (timeouts, retries, JSON-mode
  validation with one retry). Prompts live in one prompts module; always request
  structured JSON. Annotate each call site with `llmtrace.context(kind, label=…,
  article_id=…)` so the Activity-page live trace shows what is being asked.
- **Async**: FastAPI handlers and LLM/HTTP I/O are async; blocking work (feedparser,
  trafilatura) runs via `anyio.to_thread`.
- **Tests**: pytest + httpx AsyncClient; mock the LLM client in tests. Run `pytest`
  before declaring a milestone done.
- **Lint/typing**: ruff + mypy; keep them clean.
- **Migrations**: every schema change = one Alembic revision, committed with the code.
- **API changes**: update the endpoint table in SPEC.md §6.
- **Config keys**: every new setting in `core/config.py` must also be added to
  `docker/.env.example` (commented out, with a one-line doc) in the same change.

## GUI strings and localization

The **web GUI is localized in 10 languages** (`en fr de es it pt ja ko zh-Hans zh-Hant`). Never hardcode
user-visible text in Svelte: add a key to `frontend/src/lib/i18n/messages/en/<area>.json` (area = page or
component; id `<area>.<key>`) and the **same key to all 9 other locale folders**, then use `{$t('area.key')}`
(`{name}` placeholders; plurals are `{one, other}` objects selected by `count`). Dates/numbers go through
`$fmt` so they follow the interface language. Run `npm run i18n:check` in `frontend/` (it must print
`translations OK`). Runtime: `src/lib/i18n/index.ts` (reactive; English fallback). Language choice:
per-user `user.ui_language` (`""` = browser language), saved via `PATCH /auth/me`, picked in Settings; it is
separate from `summary_language` (content). Server-provided data (story text, category/preset names, backend
error details) is never translated by the GUI layer. Every GUI feature that also appears in
the native apps is **localized there in all 10 languages** (`de es fr it ja ko pt zh-Hans zh-Hant`) in the Shared
**and** NewsGatorMac/NewsGatorIOS `Localizable.xcstrings`; see the "Localization" checklist in
`Newsgator-Apple/.github/copilot-instructions.md` and run `Newsgator-Apple/scripts/check-localizations.py`.
Never finish a GUI change without doing this.

## In-app help (Apple apps only)

App help (Chat → "App help") is an Apple-app feature: the knowledge bundle lives in
`Newsgator-Apple/NewsGatorCore/Sources/NewsGatorCore/Resources/Knowledge/` and is answered
on-device. The server has **no** docs mode. When a server change alters something the native apps
expose to users, update that bundle (see `Newsgator-Apple/.github/copilot-instructions.md`).
**This is mandatory, not optional:** a server change (API field, setting, default, pipeline rule, source
kind, import/export, sharing behaviour) that is visible in the apps is not finished until the matching
Knowledge files + `log.md` are updated and `swift test --filter AppHelp` passes in `Newsgator-Apple/NewsGatorCore`.
State the bundle files touched in your completion summary, and pass this rule to every subagent you launch.

## Quality gate (mandatory before declaring any task done)

Run `scripts/quality.py` (`--fast` skips tests; `-v` shows findings). It runs ruff (complexity,
magic values, security), mypy, vulture, semgrep (hardcoded URLs/models/languages), jscpd
(duplication), ESLint, svelte-check, gitleaks, suppression counting and both test/coverage gates.
Counts are ratcheted against `quality-baseline.json`: **no check may get worse**, and secrets,
type errors and test/coverage failures must be zero. Rules:

- Fix the code. Never loosen `pyproject.toml` / `eslint.config.js` / `scripts/quality/semgrep-rules.yml`,
  never raise the baseline, and never add `# noqa`, `# type: ignore`, `eslint-disable`, `nosemgrep`
  to silence a finding unless the user explicitly approves it. Suppressions are counted.
- New code must add zero findings; when you touch a file, leave it with fewer findings than before.
- After improving a count, run `scripts/quality.py --update-baseline` (it only ever lowers).
- Report the gate output (before/after counts) in your final answer.

## Current status

**All 8 milestones done** (2026-08-24): backend (FastAPI, SQLAlchemy async, Alembic
0001–0004), full pipeline (ingest → fulltext chain → summarize → embed → cluster →
story versioning → freeze → retention), stories API with per-user read state, SSE
activity stream, SvelteKit GUI (stories/feeds/activity/settings with admin editors +
threshold report), external Qdrant backend option, Dockerfile + compose. 116 pytest
tests green, ruff + mypy + svelte-check clean. Post-release additions: OPML feed
import (`POST /api/feeds/import-opml` + Feeds-page upload), LLM key handling fixes
(GUI only persists changed fields; test-llm shows key hint), story images
(`article.image_url` from RSS media/enclosures, else the first real `<img>` in
the entry HTML — pixels/emoji **and lazy-load placeholder srcs**
(`placeholder.svg` & co., e.g. PlayStation Blog; feedparser's sanitizer strips
the `data-src` holding the real URL, so the entry counts as image-less) — else
the page's `og:image` recovered
during the direct full-text fetch via trafilatura metadata; both always on, no
setting) → `story.image_url` lead image, backfilled on attach/merge; Alembic
0005; `image_recovered` flag in the `fulltext_fetch` event (plus
`date_recovered` for mail feeds — newsletter articles start with the email's
`Date:` header as `published_at`, and the direct full-text fetch replaces it
with the linked page's publication date from EXPLICIT metadata only
(`_explicit_page_date` in fulltext.py: og/article meta + JSON-LD; trafilatura's
own metadata date GUESSES from URL paths and copyright years — measured:
anthropic.com/research → 2023-11-03, bfl.ai → Jan 1st — so it is not used for
dates; in any doubt the email date stays). RSS entries keep the feedparser
date), headline refresh (the merge LLM call
also returns a new `headline` when new facts bump `story.version`), immediate
first poll (adding a feed or OPML-importing kicks `poll_feeds_background` in
`ingest.py` right away — skipped when `ENVIRONMENT=test`, like the scheduler).
PWA support (2026-08-25): web manifest + iOS meta (`apple-mobile-web-app-*`,
safe-area insets) in `frontend/src/app.html` + `static/manifest.webmanifest`;
auth works without cookies — login/setup return the signed session token in the
response body, the GUI keeps it in localStorage and sends `Authorization:
Bearer` (iOS standalone PWAs drop cookies); `current_user` in `api/deps.py`
accepts cookie → Bearer → `?token=` (for SSE, which can't set headers).
Story-list ordering defaults to article publication date, oldest first, the
default filter is **Unread**, and the user's filter/sort/order choices are
persisted server-side (`user.story_filter`; `story_sort` / `story_order` are deprecated and ignored, the story views own the order;
Alembic 0006/0007, `PATCH /auth/me`) so every device follows. On touch-first
devices the Stories page renders a swipeable card deck instead of the
list: swipe left = mark read + next, swipe right = previous. Swiping left
past the last story lands on an end-of-deck "all caught up" card with a
time-of-day-aware message picked locally (`pickDoneMessage` in
`routes/+page.svelte`) — deliberately no LLM call, so it's instant and
works offline in the PWA; swipe right (or the back button) returns to the
last story. The deck is chosen
by input capability, not width: `matchMedia('(pointer: coarse)')` — touch-first
devices (iPhone, iPad, Android) get it even on large screens, since iPadOS
reports as macOS to UA sniffing. A committed swipe flies the card fully
off-screen (viewport width, not a fixed px — wide iPads need more than the
centered 960px column): `.deckviewport` must NOT clip overflow, or the card
disappears under the grey page gutters beside the column instead of sliding
over them; horizontal page overflow is clipped once at the html level
(`overflow-x: clip` in `+layout.svelte` — on html, never body, so
position:sticky keeps working).
Dark mode follows the OS via
`prefers-color-scheme`: all design tokens and colors are centralized in
`src/lib/theme.css` ("Editorial Gator" concept: Forest green `--gator-forest` `#146B3A`,
deep contrast `--gator-forest-dark` `#0B3D2A`, Gator Gold `--gator-gold` `#F2B827`
for freshness/unread signal dots, warm Paper `--gator-paper` `#F8F7F1` with dark forest
night palette in dark mode, `--radius-card` 19px, segmented pill filters). Imported in
`+layout.svelte`; never hardcode hex colors in component styles;
`app.html` carries `color-scheme` + media-scoped `theme-color` metas (`#F8F7F1` light / `#121815` dark).
Mobile layout rule: nothing may overflow the viewport horizontally (it
side-scrolls the whole PWA, nav included) — the single enforcement point is
`overflow-x: hidden; overflow-x: clip` on `:global(html)` in
`+layout.svelte`, component-level clipping only when content must be cut
visually (never on `.deckviewport`, see above). Wide tables sit in an
`overflow-x: auto` wrapper (`.tablewrap` pattern: Activity, Usage, Settings
report), global inputs are `max-width: 100%; box-sizing: border-box`, flex
rows that hold inputs use `flex-wrap: wrap` + `min-width: 0`, and the mobile
nav links use `flex: 1 1 0; min-width: 0` so they shrink instead of pushing
the log-out icon off-screen. The nav log-out control is an icon-only SVG
button (the full "Log out" text crowded the iOS nav), **hidden on mobile** —
it was too easy to fat-finger next to the nav links, so on touch layouts
logout only lives in the "Session" card on the Settings page. On the Stories
page the title + filter bar are
sticky (`position: sticky; top: var(--nav-h)` — the layout measures the nav
height into the `--nav-h` CSS var via a ResizeObserver, z-index 20: above
cards, below the ShareButton menu/sheet and the nav). A story-count chip sits
next to the "Stories" title inside the sticky header so it never scrolls away
(on touch devices it doubles as the deck position `n / N`, replacing the old
deckmeta counter), and marking a story read
in the desktop list smooth-scrolls down (`scrollPastStory`, desktop only) so
the dimmed card slides out behind the header and the next story lands right
under it. Source logos in card meta rows: `GET /api/stories` (optional `limit`/`offset` paging; hosts and translations are computed only for the returned page) returns `source_hosts` (distinct article
hosts per story, ≤5) and the GUI renders them via a cached, auth-protected
favicon proxy `GET /api/favicon?host=` (`api/favicons.py`; `_fetch_favicon`
is the monkeypatch seam; `FAVICON_CACHE_HOURS`, failures cached 1h) — never a
third-party favicon service (the story detail page uses it too; `faviconUrl`
in `lib/api.ts` appends the session token since `<img>` can't send headers).
Feed deletion (`DELETE /feeds/{id}`) cascades by hand — the `Feed.articles`
relationship has no delete cascade and `session.delete(feed)` lazy-loads under
AsyncSession (fails at flush): bulk-delete vectors/`ClusterDecision`/
`OverridePair`/`Article`, purge now-empty stories (+ revisions/states/centroids),
then delete the feed (event `feed_deleted`). First-poll backfill window (Alembic
0008): `feed.backfill_days` (NULL = follow `FEED_BACKFILL_DAYS`, default 7; 0 =
everything) skips entries older than the window on the **first poll only**
(`last_fetched_at IS NULL`); undated entries are always kept, later polls rely on
dedupe. Skips emit a `backfill_skipped` event. Settable in the add-feed GUI
select; OPML imports use the server default. `FEED_BACKFILL_DAYS` is
GUI-overridable via settings. Readeck integration (2026-08-26, optional):
`POST /api/stories/{id}/readeck` pushes a story to a self-hosted Readeck
instance as a permanent bookmark — the content is a generated self-contained
HTML doc (headline + merged summary + lead image + all source links) uploaded
via multipart `POST /api/bookmarks` (fields `url`/`title`/`labels`/`created` +
`html` file), so it survives NewsGator's retention window; the bookmark's
canonical `url` is the primary source article (earliest published). Enabled
only when BOTH `READECK_BASE_URL` and `READECK_TOKEN` are set (env or settings
override; whitelisted keys, env-locked like the rest — empty-string env = unset
via the config validator). Service `services/readeck.py`: `is_enabled()`,
`render_story_html()`, `save_story()`; HTTP seam `_post_bookmark` is
module-level for monkeypatching; emits `save_start`/`save_done`/`save_failed`
activity events. GUI: "Save to Readeck" button on the story detail page, a
per-story icon in the list, and the same icon on the mobile swipe-deck card —
all probe `GET /api/settings` (admin-only) to hide when unconfigured; settings
page has the two fields (token is a secret input). On success the bookmark UID
is stored on `story.readeck_bookmark_id` (Alembic 0009, nullable) and returned
by `GET /api/stories` + `GET /api/stories/{id}`; the GUI greys the button when
set (still re-clickable to re-save). The legacy-DB stamp table in `main.py`
(`_LEGACY_STAMPS`) must get a new top entry whenever a revision adds a column.
Settings page is organized in grouped sections (LLM server / Vector
store / Readeck / Clustering / Ingestion), each external service with its own
"Test connection" button backed by a `POST /api/settings/test-{service}`
probe endpoint (test-llm, test-qdrant, test-readeck) — probes return `ok` +
errors, never leak secrets (only hints like a key suffix).
Story sharing (2026-08-27, always available — no external service): a
`ShareButton.svelte` component sits next to the Readeck button in all three
places (story detail, list row icon, swipe-deck card icon). Clicking opens a
language picker: "As is" calls `POST /api/stories/{id}/share` with no
language (never touches the LLM); any other language (from
`GET /api/stories/share-languages`, driven by the `SHARE_LANGUAGES` config —
comma-separated ISO codes filtered to `prompts.LANGUAGE_NAMES`, whitelisted
in settings + GUI "Sharing" group) translates headline + summary on demand
via `prompts.translate_story_text` / `llm_client.chat_json`. The endpoint
returns `{title, text, url, translated, latency_ms}`; the component then shows
a preview sheet with explicit **Share…** (Web Share API) / **Copy** buttons —
the share/clipboard call must happen on a fresh click because the translation
round-trip consumes the original gesture's transient user activation (both
`navigator.share` and `navigator.clipboard` require it, and both are
secure-context-only → legacy `execCommand('copy')` fallback for plain-HTTP
LAN access). The primary link is folded into the shared **text**, not the
separate `url` field: some share targets (Messages…) drop `text` when `url`
is set. Service `services/share.py`: `available_languages()`,
`render_share_text()`, `prepare_share()`; LLM seam `_translate` is
module-level for monkeypatching; emits `share` events
`prepare_start`/`prepare_done`/`prepare_failed`. The `/share-languages` GET
route is declared **before** `/{story_id}` so the literal path wins.
LLM usage metrics (2026-08-27): every external LLM call appends one row to
`llm_usage` (Alembic 0010; append-only, never purged, ids are plain ints
without FKs so history survives retention/feed deletion — `feed_id` is
denormalized at insert for per-source stats). Capture: `llm_client` extracts
the OpenAI `usage` object into a **task-local ContextVar `last_usage`**
(signatures unchanged so test monkeypatching still works); call sites pass it
to `services/usage.py::record()` (kinds: summarize/embed/cluster_embed/
pairwise/novelty/headline/merge/share_translate/backfill_embed — probes
deliberately excluded), which stores prompt/completion/total/cached/reasoning
tokens + latency; when the server omits `usage`, a chars÷4 heuristic fills in
and the row is flagged `estimated` (GUI shows a warning banner). API (admin):
`GET /api/usage/summary?period=day|month|all` (totals + by-kind/by-model with
tok/s — completion tok/s for chat, prompt tok/s for embeddings),
`GET /api/usage/daily?days=`, `GET /api/usage/by-feed`. GUI: `/usage` page
(nav link admin-only) with Today/Month/All-time cards, per-day CSS bar chart,
stage/model/feed tables, and a **client-side price playground** ($/1M tokens
in localStorage, cost computed in the page — deliberately NOT a server
setting, so providers/models can be compared live). `_LEGACY_STAMPS` got a
0010 top entry keyed on `("llm_usage", "estimated")`.
User management (2026-08-27): `/auth/setup` still only creates the initial
admin — all other accounts come from the admin-only `/api/users` router
(`api/users.py`, router-level `Depends(admin_user)`): `GET` list,
`POST` create (409 on duplicate username), `PATCH /{id}` reset password
and/or toggle admin, `DELETE /{id}`. Guards: the last admin can be neither
demoted nor deleted (400), self-delete is refused, and deletion bulk-removes
the user's `StoryState` rows by hand (no cascade). Emits `user_created` /
`user_deleted` activity events. No schema change — the `User` model already
had everything. GUI: "Users (admin)" card on the Settings page (create form,
reset password via prompt, make/revoke admin, delete) backed by
`api.users.*` in `lib/api.ts` + `ManagedUser` type.
Proximity-ranked story pickers (2026-09-01): the story detail page's merge and
per-source move dropdowns are `StoryPicker.svelte` comboboxes (type to filter
by title, ↑/↓/Enter/Esc keyboard nav, pick only *selects* — the Move/Merge
button still executes). Candidates come from two read-only endpoints —
`GET /api/stories/{id}/similar` (centroid-vs-centroid) and
`GET /api/stories/articles/{id}/similar-stories` (article embedding vs
centroids) — ANN then **exact cosine re-rank** (same pattern as cluster.py;
sqlite-vec's raw score is a `1/(1+L2)` proxy, so never display it as-is),
`[{id, title, similarity}]` best-first with self/current story excluded,
unscored recency fallback (`similarity: null`) when no vector exists, cap
`SIMILAR_LIMIT = 50`. The `VectorStore` protocol gained
`get_article_vector` (all three backends; Qdrant via a shared
`_retrieve_vector` helper). Picker candidates load lazily on first open so a
many-source story costs no requests until a picker is used; the score renders
as a rounded % chip. No schema change, no activity events (read-only probes).
Story chatbot (2026-09-01): `POST /api/chat` answers questions over the story
archive via RAG — the question is embedded with `EMBED_MODEL` (invariant 2),
matched against story centroids (ANN + exact cosine re-rank, never the raw
sqlite-vec proxy), and the top-`CHAT_TOP_K` story summaries (already in
`SUMMARY_LANGUAGE` — invariant 1) ground the answer. Service
`services/chat.py::ask` with module-level LLM seams `_embed_query`/`_answer`
for monkeypatching; prompt `prompts.chat_answer` returns
`{"answer", "story_ids"}` (JSON mode, citations by id). Returns
`{answer, stories[], latency_ms}`; each story carries
`id/title/category/image_url/last_updated_at/source_hosts/similarity/cited` so
the GUI renders clickable citation cards. Chat history is **server-side**
(Alembic 0011 `chat_message`: per-user rows, role `user|assistant|error`,
assistant rows carry citation cards denormalized into `stories_json` — no story
FKs, so history survives story retention/deletion like `llm_usage`). Each
`ask()` appends the question + answer; the GUI loads `GET /api/chat/history`
on mount and Clear → `DELETE /api/chat/history`. History follows the user
across devices (the earlier per-device localStorage copy was replaced).
Records usage kinds `chat_embed`/`chat_answer` and emits
`chat_query` activity events (start/done/failed). Config `CHAT_ENABLED`
(404 when off), `CHAT_TOP_K`, `CHAT_CANDIDATES` — all whitelisted in settings.
GUI: `/chat` page (`routes/chat/+page.svelte`, message list + citation cards +
`api.chat.ask`/`history`/`clearHistory`), a "Chat" nav link, and a "Chatbot"
group on the Settings page. The chat wrap height is `100dvh - var(--nav-h) -
margins` (NOT a flex-fill on a `min-height:100dvh` main, which breaks desktop);
the composer gets `safe-area-inset-bottom` padding, and the textarea is
`font-size: 1rem` with auto-grow (1 row → ~9rem).
Story RSS feed (2026-09-01): `GET /api/feed.xml` (`api/feed.py`) exposes the
story archive as RSS 2.0 — each item is one story (headline, merged summary,
lead image as `media:content`, primary source article = earliest published as
link). guid is the stable `story:{id}`; `pubDate` is the original article
publication date and `atom:updated` the latest revision date, so a version
bump marks the item updated without re-notifying it, and source-only attaches
change neither (invariant 3). Auth reuses `current_user`, so readers pass
`?token=`; optional `category` / `unread=1` / `limit` filters. Read-only — no
LLM, no activity events, no schema change. The Settings page has a per-user
"Story RSS feed" card (visible to all users, not just admins) that builds the
ready-to-paste URL from `window.location.origin` + the localStorage session
token, with a category dropdown (options derived from `api.stories.list()` —
the `/categories` taxonomy endpoint is admin-only) and an Unread-only toggle;
the Copy button uses `navigator.clipboard` with an `execCommand('copy')`
fallback for plain-HTTP LAN access (same pattern as ShareButton). The token is
fetched fresh from `POST /auth/session-token` on mount (falling back to
localStorage) — that endpoint issues a portable token for the authenticated
user and exists because localStorage may be empty mid-session even with a
valid cookie (observed on iOS standalone PWA, where the URL rendered with an
empty `token=`).
Newsletter ingestion (2026-09-06): per-user IMAP accounts (Alembic 0012
`mail_account`: host/port/username/password/folder — folder mandatory,
password write-only in the API — plus `feed.kind` `rss|mail`,
`feed.sender_email`, `article.newsletter_intro`). Router `api/mail.py`
(`/mail-accounts`, current_user-scoped, 404 across users; `POST /{id}/test`
probes login+folder, `POST /{id}/poll` polls now). Service
`services/mailnews.py`: the scheduler's `mail_poll_sweep` (every
`MAIL_POLL_MINUTES`, default 15) polls each enabled account READ-ONLY
(`SELECT readonly` + `BODY.PEEK[]` — never flags \Seen) with a per-message
persisted UID watermark (`last_uid`), capped at `MAIL_MAX_MESSAGES_PER_POLL`
(default 20), first-sync skips messages older than `FEED_BACKFILL_DAYS` (0 =
all). IMAP hardening (2026-09-07): every connection uses a 30s socket timeout
(`_TimeoutIMAP4`/`_TimeoutIMAP4SSL` in mailnews.py — imaplib otherwise
inherits the infinite global socket timeout and a stalled server wedges the
GUI "Poll now" request forever), and polling is split search/fetch:
`POST /mail-accounts/{id}/poll` runs only the fast SEARCH synchronously
(answers 202 with the count), then a background task downloads bodies
(`fetch_messages_by_uid`) and processes them — body-download failures land on
`mail_fetch_error` events + `account.last_error`. The scheduler's
`poll_account` still uses the combined `fetch_new_messages` (search+fetch).
IMAP seam `_imap_connect` is module-level for monkeypatching.
One poll at a time per account (`_polling_accounts` dict in mailnews.py,
`try_begin_poll`/`end_poll` with a 30-min auto-expiry `POLL_LOCK_TIMEOUT_S = 1800`
and `asyncio.timeout` guard): the poll-now endpoint holds it from the search
phase until the background task finishes (released in a `finally`, 409 while
busy) and the scheduler's `poll_account` silently skips a busy account — the
UID watermark only advances per processed message, so a concurrent poll would
redo the same messages and double every LLM call. The two LLM passes use
distinct llmtrace labels (`clean:` / `extract:` prefixes) so the Activity
page's LLM-interactions card doesn't show two identical-looking lines for the
same email.
sender (From:) becomes a mail Feed (title = display name, pseudo-URL
`newsletter:{email}` — keeps url unique; event `newsletter_feed_created`;
icon = sender domain via the favicon proxy). Link extraction is CODE-FIRST
(`extract_links`: lxml anchors, junk/share/tracking/empty-anchor filters,
canonicalized dedupe) then refined by TWO LLM passes per message. Pass 1
(`prompts.newsletter_clean`, config `NEWSLETTER_LLM_CLEAN`, default on, usage
kind `newsletter_clean`, events `newsletter_clean_start/done/error`) shows the
model the FULL email rendered as text with placeholder link tokens
(`render_with_placeholders`: `[anchor](«L42»)` — the real URLs stay in a
code-side map, halving prompt tokens vs. full URLs) and lets it DELETE the
non-news chrome (intro, socials/footer, sponsors, platform self-links);
`_llm_clean_filter` resolves surviving placeholders and intersects with the
code candidates (hallucination impossible by construction), None on
off/failure = keep all (disabling pass 1 means NO LLM filtering happens).
Deletion-only filtering is far more reliable for small
models than one-pass triage — measured on Tech Café: 0 junk / 0 lost vs. 17
junk kept one-pass. Pass 2 (`prompts.newsletter_extract`, config
`NEWSLETTER_LLM_EXTRACT`, usage kind `newsletter_extract`) is pure text
mapping — NO triage (a stale `keep:false` field is ignored): candidates are
sliced in chunks of `EXTRACT_BATCH_SIZE = 12` so prompts stay small and failures
in one chunk don't forfeit the others; each SURVIVING link gets a composed title
(never just the anchor's domain name) + the human-written intro —
validated against the code-extracted URL set (hallucinated URLs dropped),
heuristic block-text fallback (`_fallback_intro`). Pass 1 uses
`llm_client.chat_text` (free-form, no JSON mode/retry — same trace/usage
capture as chat_json; tests stub `chat_text`, the autouse fixture returns the
prompt unchanged). Each link becomes an
Article on the mail feed (`newsletter_intro` set, intro also as `raw_content`
fallback) and follows the standard fulltext → summarize → embed → cluster
pipeline (same writer-lock discipline: LLM call before any article flush,
full-text after the batch commit). In `cluster._create_story`, a NEW story's
summary is `article.newsletter_intro or article.summary` — human editorial
text preferred; embeddings/clustering still use the LLM summary (invariant
2), and the next merge rewrites in SUMMARY_LANGUAGE. Mail feeds are excluded
from `poll_due_feeds`/`refresh_all` and `POST /feeds/{id}/refresh` 400s on
them; deleting a mail account keeps its feeds/articles. GUI: "Newsletter
inboxes (IMAP)" card on Settings (all users) with Test/Poll-now; Feeds page
shows a ✉ newsletter badge + sender favicon and hides RSS-only controls.
Legacy stamps: 0012 top entry keyed on `("mail_account", "last_uid")`.
LLM interaction trace (2026-09-07): every external LLM call (chat_json/embed in
llm_client) is recorded in an in-memory ring (`services/llmtrace.py`, last 100,
deliberately never in the DB — prompts carry full article text) and broadcast over
the activity SSE stream as `llm_interaction` payloads (status running → done|error,
with truncated system/user prompts or embedding input stats, the raw reply, latency,
token usage from `last_usage`, and the attempt count). Call sites annotate the
task-local `llmtrace.context(kind, label=…, article_id=…)` ContextVar — same
pattern as `llm_client.last_usage`, so chat_json/embed signatures are unchanged and
test monkeypatching still works. Kinds reuse the usage.py vocabulary +
probe/other. Snapshot endpoint `GET /api/activity/llm` (any authenticated user);
GUI: "LLM interactions" card on the Activity page (live status dots, expandable
prompt/reply, auto-open while running). Config `LLM_TRACE_ENABLED` (default on) /
`LLM_TRACE_MAX_CHARS` (default 8000, per-field clamp) — both whitelisted in
settings and in the Settings GUI "LLM server" group. No schema change, no new
activity-log events (the trace rides the SSE stream directly).
Feed filter + feed counts + feed favicons (2026-09-07): `GET /api/stories`
gains `feed={id}` (only stories with ≥1 source article from that feed) and a
`GET /api/stories/feed-options` endpoint (declared before `/{story_id}`) lists
feeds having stories — any authenticated user, since feeds CRUD is admin-only
but everyone can filter. The Stories page toolbar has a feed dropdown
(transient — NOT a persisted per-user pref like filter/sort/order; the Feeds
page count badge links to `/?feed=N` which the page reads on mount). On touch
devices (`pointer: coarse`, same gate as the deck) the toolbar keeps only the
All/Unread/Updated pills plus a "Filters" funnel button with an active-count
badge — the feed/category/sort selects and the order toggle live in an
iOS-style bottom sheet (`filterSheetOpen`, full-width selects at `font-size:
1rem` so iOS doesn't auto-zoom on focus, safe-area bottom padding, backdrop +
z-40/41 pattern copied from ShareButton) — the inline `.tools` row only
renders on desktop, since the feed select's long titles overflowed a phone
toolbar and side-scrolled the PWA.
`GET /api/feeds` now reports `story_count`/`unread_story_count` per feed
(unread is per the requesting user; `FeedOut` defaults them to 0 so
single-feed endpoints stay valid — the GUI re-lists after every mutation).
Favicon proxy hardening: `_fetch_favicon` (still the monkeypatch seam) walks a
chain per host — `/favicon.ico`, then the homepage's `<link rel=…icon…>`
(`_icon_links` regex parser), then parent domains down to two labels
(`mail.example.com` → `example.com`). All fetches send a desktop-Chrome
User-Agent (`_HEADERS`): bot protection (Cloudflare & co.) 403s the default
`python-httpx` UA even on `/favicon.ico` (arstechnica, phoronix, …), so
without it most icons 404. Some hosts still legitimately 404 (hard-blocked
sites like theinformation.com, bare CDN asset hosts) — failures are cached
1h (`_FAILURE_TTL_S`) so they're only re-probed hourly and after restarts.
The Feeds page shows a favicon for
every feed (RSS URL host / newsletter sender domain via `feedHost()` in
`lib/api.ts`) with an onerror removal fallback.
Pipeline snapshot completeness (2026-09-07): `GET /api/activity/pipeline` now
returns **every** in-flight article (`processing_state != 'clustered'`, id
desc, hard cap `_IN_FLIGHT_CAP = 500` with a `truncated` flag) followed by the
20 most recent finished ones (`_FINISHED_ROWS`) — no more "60 newest articles"
window that hid old re-queued items. The response adds `in_flight` and
`truncated`; the Activity page header shows the in-flight count.
OPML export (2026-09-14): `GET /feeds/export-opml` (admin) mirrors the
existing OPML import — `services/ingest.py::render_opml()` emits OPML 2.0
from all RSS-kind feeds (mail feeds excluded, their pseudo-URL isn't a real
feed URL); Feeds page has an "Export OPML" button next to the importer.
`feed.email_count` (2026-09-14, Alembic 0013): mail feeds only, incremented
once per newsletter message processed in `mailnews._process_message()`
(regardless of how many links it yielded) so admins can spot a
stalled/broken newsletter feed; surfaced in `GET /feeds` and the Feeds page
next to the newsletter badge.
Category suggestions (2026-09-14, Alembic 0014): the summarize LLM call
(`prompts.summarize_article`) may return an optional `suggested_category`
when none of the current taxonomy fits well (explicitly prompted to only do
so for a genuinely uncovered recurring topic, not a loose fit) — logged
per-article by `services/process.py::summarize_article` via
`services/category_suggestions.py::record_suggestion` into the
`category_suggestion` table (no FK, append-only audit log like
`llm_usage`/`chat_message` — survives article retention), **never
auto-applied**. Grouping is exact-ish, not semantic: `normalize()` lowercases
+ strips punctuation/whitespace so "Apple"/"apple."/" Apple " collapse but NOT
"Apple" vs "Apple Inc." (a follow-up could cluster via `EMBED_MODEL` cosine
similarity — not implemented). `GET /categories/suggestions` (admin)
aggregates recurring proposals (`>= CATEGORY_SUGGESTION_MIN_ARTICLES` distinct
articles within `CATEGORY_SUGGESTION_WINDOW_DAYS`, dismissed clusters
excluded via `category_proposal_dismissal`) into
`[{normalized_text, label, article_count, first_seen, last_seen,
example_titles}]`, most-suggested first. Settings page shows them under the
Categories card: **Add as category** (`POST /suggestions/accept` — creates
the `Category`, then purges that cluster's suggestion log; no
reclassification of past articles) or **Dismiss**
(`POST /suggestions/dismiss` — suppresses the cluster going forward). Toggle
`CATEGORY_SUGGESTIONS_ENABLED`; all three settings whitelisted like the rest.
Third-party reader API ingestion (2026-09-23, Alembic 0015): per-user reader
accounts (`reader_account` table: user_id/provider/api_base_url/username/password/
auth_token/is_enabled/virtual_feed_id/sync_cursor), `feed.kind` `reader_api`
(virtual feed e.g. "Inoreader" with pseudo-URL `reader:{provider}:{account_id}`),
and `article.origin_feed_title` capturing the original subscription title
from the reader service. Router `api/reader_accounts.py` (`/reader-accounts`,
current_user-scoped; test/poll endpoints). Service `services/readers/`:
Google Reader API client (`greader.py`, covering Inoreader, FreshRSS, Miniflux,
The Old Reader, BazQux) and sync engine (`sync.py`). Entries are resolved to
their canonical publisher URLs, articles processed through the standard pipeline.
Bidirectional read-state: marking a story read/unread in `api/stories.py` pushes
read/unread to the reader API for member reader articles via `edit-tag`; inbound
sync marks single-source stories read or multi-source stories "Updated"
(`read_at_version = story.version - 1`). Scheduler `reader_poll_sweep` (every
`READER_POLL_MINUTES`, default 15). Legacy stamps: 0015 top entry keyed on
`("reader_account", "sync_cursor")`.
User-scoped feed subscriptions (2026-09-23, Alembic 0016): `user_feed` join table
(user_id PK FK, feed_id PK FK, created_at). Feeds, articles, summaries, embeddings,
and clustering remain global (computed once). Feeds CRUD (`/api/feeds`) and OPML
import/export now open to all authenticated users (`current_user`). `GET /feeds` returns
feeds subscribed by the current user; adding an existing feed URL subscribes the user;
deleting unsubscribes the user, pruning the feed only when zero subscribers remain across
all users. `GET /api/stories` and `GET /api/stories/feed-options` are scoped to stories
having >= 1 source article from the user's subscribed feeds (`GET /api/stories/{id}`
404s if the user is not subscribed to any member feeds). Legacy stamps: 0016 top entry
keyed on `("user_feed", "user_id")`.
Multi-language story summary translations (2026-09-23, Alembic 0017 & 0018):
per-user summary language translations (`story_translation` table:
story_id/language/version/title/summary/created_at; `story.language` column tracks
canonical source language). Canonical story headlines and summaries are generated
in the source article's detected language, avoiding translation drift. When users
view stories or RSS feeds in a different language, `GET /api/stories`, `GET /api/feed.xml`,
and `GET /api/stories/{id}` serve cached translations. Missing or outdated translations
are pre-warmed via a background translation worker (`services/translation.py`, triggered
on story creation, version bumps in clustering, manual merge, and when users update
`summary_language`), or translated JIT on story detail fetch. Legacy stamps: 0018 top
entry keyed on `("story", "language")`.
Per-user saved stories (2026-09-30, Alembic 0019): `story_state.saved_at`
stores a save/unsave flag orthogonal to read state. `PUT /api/stories/{id}/saved`
and `DELETE /api/stories/{id}/saved` are idempotent, return `{saved, saved_at}`,
and never change `read_at_version`; a saved-only `StoryState` row must still read
as unread (`is_read = false`). `GET /api/stories?saved=true` composes with the
existing list filters, and story list/detail payloads include `saved` + `saved_at`.
Saved stories are exempt from retention purging (including member
articles/revisions/vectors). Web GUI: a gold star toggle in story rows/detail, a
Saved filter pill, and swipe-down save on the mobile deck. Legacy stamps: 0019 top
entry keyed on `("story_state", "saved_at")`.
Shared links are also saved (2026-10-22, Alembic 0025 data-only backfill, no
schema change): `saved_links.flag_shared_article_story` flags the sharer's
story when `cluster_article` first clusters a saved-feed article, on known-URL
re-share and on move/merge; never changes `read_at_version`. Preset source kind
`video` = an article flagged `media_kind="video"` in one of the user's feeds (kinds are not
disjoint; the former `youtube` kind was migrated to `video` by Alembic `0027`; `story_presets.article_is_video`).

Video articles: `services/video_detect.py` (pure detector, no I/O) sets `article.media_kind/video_*` at ingest
(`youtube_video_fields` for native YouTube links) and at fulltext (embedded/page videos: blurb + transcript). Main
content rule: page-level video, body < 1500 chars, or precedes the first ≥80-char paragraph. Shared parity vectors:
`tests/fixtures/video_detect_vectors.json` + `video_pages/`; Swift twin `NewsGatorCore/VideoDetector.swift`.

Story-list payload diet (2026-10-07): the web Stories page used to fetch the full
`GET /api/stories` list twice (once filtered, once `filter=all`) just to compute the
filter-pill counts. It now calls `GET /api/stories/counts` (`{all, unread, updated,
saved}`, optional `category`/`feed`; selects only `Story.id/version`, no summaries) —
one list request instead of two. No schema change.

Story-list SQL push-down (2026-10-20, Alembic 0023): `GET /api/stories`, `/counts`, `/facets`
and `/widget-snapshot` no longer load every `Story` row / article `story_id` into Python.
Visibility (user's feeds), read/updated/saved flags, category, `since`, ordering
(published / sources / updated) and `limit`/`offset` are all done in SQL
(`_filtered_stories` in `api/stories.py`; keep `_flag_conditions` in sync with `_flags`);
only the returned page is hydrated (`_page_items`). New covering index
`ix_article_story_dates (story_id, published_at, fetched_at)`. Measured on 8k stories:
prod 1.3–4.6s per call → ~20–250ms.

Story presets / "Smart Views" (2026-10-21, Alembic 0024): per-user JSON document
`user.story_presets` (NULL = defaults) + `last_preset_id` + `presets_compact`; API
`GET/PUT /api/me/presets`, `POST /api/me/presets/reset`, `GET /api/stories/preset-counts`,
`GET /api/stories?preset=&feed_ids=` and `sort=saved_at` (`api/presets.py`, `api/stories.py`
`_criteria_conditions`). **Invariants**: semantics live in `services/story_presets.py` and
are mirrored (not shared) by the Apple standalone pipeline — both must pass
`backend/tests/fixtures/story_presets_vectors.json`; the icon catalog (48 keys) has one list
there and one key→glyph map per platform; criteria are AND across types / OR within a list;
keyword match is accent- and case-insensitive on stored `title + summary` (SQLite UDF
`ng_norm`, registered in `core/db.py`); validation errors are `422 {detail:{code,message}}`;
default Unread = oldest first, Updated = most sources first, Saved = most recently saved.
Keep `_criteria_conditions` (SQL) in sync with `story_matches` (pure reference).
Deck history (2026-10-23): `GET /stories` accepts `include_read=true` (unread status → all, other criteria kept) and `before|after=<story_id>` + `limit` (cursor paging over the final ordering, via `_filtered_stories` ids; empty when the cursor is not in the list). The mobile deck (web `routes/+page.svelte`, Apple compact deck) prepends 10 read stories before the first unread one for date-sorted views whose status is `unread`, pages older ones near the start and offers "Back to unread"; counts are unchanged.
Web side (Phase 2): `routes/+page.svelte` uses `PresetBar` + `api.presets.*`; manual sort/feed/category
are session overrides (never persisted into a preset); settings editor `StoryViewsSettings.svelte`; pure logic
`lib/presets.ts` and the single icon catalog `lib/presetIcons.ts` are tested with `npm test` (Node's built-in
`node --test` running `.ts` directly — no extra framework) against the shared vectors; the test file carries
`// @ts-nocheck` because the project has no `@types/node`.

LLM pause / maintenance mode (v1.8.1): `llm_paused` setting (env `LLM_PAUSED` locks it), toggled by
`PUT /api/activity/llm-pause` (admin; `GET` for any user). `llm_client` raises `LLMPausedError` — deliberately
**not** an `LLMError` so fallback paths never decide without the model — before any request; workers wait
(`wait_until_resumed`), mail/topic/backlog sweeps skip, a global handler maps it to `503 {code: llm_paused}`.
New LLM call sites need no extra code, but new background loops that call the LLM must wait/skip while paused.
Web: `llmPaused` store (SSE `hello` + `llm_paused`/`llm_resumed` events), banner in `+layout.svelte`, toggle on the Activity page.

Notes on the current code:
- Backend lives in `backend/src/app/` (`api/`, `core/`, `models/`, `services/`,
  `workers/`); routers depend on `get_session` and `current_user`/`admin_user` deps.
- Services: `ingest.py`, `fulltext.py`, `activity.py` (emit + SSE broadcast + ring
  buffer), `llm_client.py` (mock `chat_json`/`embed` in tests), `prompts.py`,
  `process.py` (queue + `process_article`), `cluster.py`, `vectorstore.py`
  (+ `qdrant_store.py`), `retention.py`, `feedback.py`, `readeck.py` (optional
  Readeck push; seam `_post_bookmark`), `usage.py` (LLM token metrics;
  `record()` reads the `llm_client.last_usage` ContextVar). HTTP seams `_http_get` /
  `_fetch_page` / `_extract_text` are module-level for monkeypatching in tests; the
  vector store is patched via `get_vector_store` on each importing module.
- Scheduler (`workers/scheduler.py`): 1-min feed tick, hourly freeze + activity prune,
  nightly retention (03:17), and a backlog sweep every `BACKLOG_SWEEP_MINUTES`
  (default 30) requeuing articles stuck in any unclustered state (`fetched`, `fulltext`,
  `summarized`, `embedded`). `process_article` is guarded by
  `ARTICLE_PROCESS_TIMEOUT_MINUTES` (default 15; logs `process_timeout` activity event
  on expiration) and progressively resumes from whichever stage the article reached
  (invariant 7). Articles are handed to the LLM queue only **after** the ingest
  commit — the worker reads through a fresh session, so enqueuing pre-commit
  silently drops them. Lifespan starts the LLM worker + backlog requeue + scheduler
  (skipped when `ENVIRONMENT=test`). `queue_depth()` in `process.py` counts queued
  articles **plus the in-flight one** (`_in_flight`) — otherwise the indicator
  drops to 0 while the LLM is actually busy.
- Lifespan migrates the schema to Alembic head at startup (`alembic upgrade head`
  via subprocess; legacy create_all DBs without `alembic_version` are stamped at
  the matching revision first), then `create_all` stays as a no-op safety net +
  category seeding. After settings overrides are applied, the vector backend is
  initialized via `init_vector_store(session)` — Qdrant collections are created
  there (regression: they used to never be created, so Qdrant silently failed);
  an unreachable Qdrant degrades to the in-memory store with a logged warning.
  The Docker entrypoint no longer runs Alembic itself.
- The venv is Python 3.14 (user machine); `requires-python` stays `>=3.12` per spec.
- Frontend: SvelteKit 5 runes + adapter-node; dev proxy `/api → :8000` in
  `frontend/vite.config.ts`, production proxy in `frontend/src/hooks.server.ts`
  (`BACKEND_URL`).
- Project site (2026-09-24 redesign): `docs/index.html` is a self-contained GitHub
  Pages landing page (serve `main` /`docs`), rewritten to the light "Editorial
  Gator" palette (`--forest #146B3A`, `--gold #F2B827`, `--paper #F8F7F1` — same
  tokens as `frontend/src/lib/theme.css`, hand-copied since this is a standalone
  static file with no build step) with a Newsreader serif display font + Inter
  body, replacing the old dark neon-green "hacker" theme. `docs/assets/logo.png`
  is the real app icon (`Alligator.png`, copied byte-for-byte from
  `Newsgator-Apple/NewsGatorShared/Sources/NewsGatorShared/Resources/Alligator.png`
  — never redraw it, never edit it). The four core value props are their own
  `#highlights` section (each with a real screenshot, alternating left/right):
  01 merge duplicate coverage into one Story, 02 the honest 60-second summary,
  03 "Read Original Source" always sends readers to the real publisher page
  (ads intact — no paywall circumvention, invariant 8), 04 the standalone
  Apple Intelligence engine needs no server. A `#modes` section contrasts
  the self-hosted server vs. the `Newsgator-Apple` standalone mode, plus a
  narrative block explaining that one Apple-Intelligence-capable device per
  household is enough (iCloud sync, no coordinator device — see
  `Newsgator-Apple/.github/copilot-instructions.md`). Product screenshots
  (`#usage`) are split by platform: the web-app subsection currently uses
  dashed placeholder frames (`.shot .placeholder`, no image — the previous
  dark-navbar shots in `docs/assets/shots/` no longer match the current GUI
  and are kept on disk but unreferenced; replace the placeholders once new
  light-theme web app screenshots are captured, see the demo-seeding
  instructions below) and the native-app subsection uses real English
  light-mode screenshots copied from `Newsgator-Apple/docs/screenshots/en/`
  into `docs/assets/apple/` (downscaled with `sips --resampleWidth` to keep
  the page light — Mac shots at 1400px, iPhone shots at 700px; `mac-chat.png`
  is additionally cropped to drop empty conversation whitespace below the
  single exchange). CTAs link to both `github.com/Tekka90/NewsGator` (server)
  and `github.com/Tekka90/Newsgator-Apple` (native app) throughout. The English page has a
  `#story` "Why NewsGator exists" founder section right after the hero (other languages pending).
  Screenshots in `docs/assets/shots/` are captured against a seeded demo DB,
  never the production instance. Regenerate:
  `backend/src/app/scripts/seed_demo.py` writes fake feeds/stories/activity/usage
  (login `admin`/`demo1234`) + SVG lead images under `backend/demo_assets/`
  (gitignored; serve via `python -m http.server 8899 --directory demo_assets`),
  run the backend with `DATABASE_URL=sqlite+aiosqlite:///<abs path>/demo.db`
  (absolute — the DB lands in the process cwd otherwise) and `ENVIRONMENT=test`.

YouTube + context budgeting (backend done): `services/youtube.py` is the only YouTube-aware
module (URL rules, innertube player, captions → paragraphs, filtering, oEmbed, channel
resolution, Takeout CSV). `services/llm_budget.py` + `services/condense.py` replace the old
`text[:8000]` truncation with map-reduce condensation sized by `LLM_CONTEXT_TOKENS`.
`POST /feeds/import-subscriptions` imports Takeout CSV or OPML. Shared vectors for the Swift
side: `backend/tests/fixtures/youtube_vectors.json`. Tests: `tests/test_youtube.py`.

Topic Radar (2026-11-21, Alembic 0032): users mute/follow whole *topics* (clusters of story centroids,
`services/topics.py`) via per-user rules that snapshot the topic centroid; "ignored" stories are derived
(mute rule match, no follow match, not saved), hidden from lists/counts by default (`ignored=` param),
never marked read and never pushed to reader APIs. Topic discovery is generic (embeddings + one LLM
label per topic, rule 0 — no keyword lists); the `topic_refresh_sweep` job + `evaluate_story` hook in
`cluster_article` maintain it. Promotion requires at least `TOPIC_MIN_STORIES`; distinct source
hosts are metadata only and never an eligibility condition. Tunables are `TOPIC_*` settings.
Semantics are shared with the Apple
standalone pipeline through `tests/fixtures/topic_vectors.json`. Typed topics (`/topic-rules/custom`, `manual` stars with negative id), PATCH rule mode and `stories?followed=true` are documented in SPEC.md. Topic groups (Alembic 0033, `topic_group` table, `Topic.group_id`, `TopicRule.source_group_id`, `TOPIC_GROUP_*` settings): the sweep regroups topics into ~6–12 "galaxies" at the 0.60 average-linkage threshold (`group_topics`). After labels are available, equal normalized names (case/diacritics/space/punctuation ignored) merge transitively regardless of cosine; the oldest matching ID survives, rules redirect to it, and members/centroid/counts are recomputed. Group rules match live against member-topic centroids, `/topic-groups*` endpoints and `/topics?group=|manual_only=` serve the two-level `/ai` constellation; the `_LEGACY_STAMPS` entry in `main.py` covers `topic_rule.source_group_id`. Rule expiry never releases muted stories in a burst: they go to `story_set_aside` (Alembic 0034, own `_LEGACY_STAMPS` entry, purged by retention) and stay ignored until `/stories/{id}/unhide` / `/stories/unhide-all`; `DELETE /topic-rules/{id}?keep_hidden=` and `POST /topic-rules/{id}/remove` choose per removal. See SPEC.md "Topic Radar" and
`docs/TOPIC_RADAR_PLAN.md`. `topic_rule.source_kind` is the persisted manual/topic/group/orphan
origin; never classify a rule as "My topics" from null source IDs alone.

