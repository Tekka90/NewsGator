/** Typed API client — all backend calls go through here. */

import type {
  AuthUser,
  Category,
  CategorySuggestion,
  ChatResponse,
  ChatStory,
  DiscoveredFeed,
  Feed,
  FeedDiscoveryResult,
  FeedOption,
  MailAccount,
  ManagedUser,
  PresetFacets,
  PresetsDoc,
  ReaderAccount,
  SimilarStory,
  StoryDetail,
  StoryListItem,
  StoryPreset,
  Topic,
  TopicDuration,
  TopicGroup,
  TopicMode,
  TopicPreview,
  TopicRule,
  TrendingResponse,
  UsageByFeed,
  UsageDailyRow,
  UsageSummary,
  User
} from './types';
import { HTTP_NO_CONTENT, HTTP_UNAUTHORIZED, USAGE_DAYS } from './constants.ts';
import { storiesQuery, type ListQuery } from './presets';

const BASE = '/api';
const TOKEN_KEY = 'newsgator_token';

// Portable session token: iOS home-screen PWAs do not reliably persist cookies
// across app restarts, so login/setup also return a token we keep in
// localStorage (which does persist) and send as a Bearer header.
export function getToken(): string {
  return typeof localStorage === 'undefined' ? '' : (localStorage.getItem(TOKEN_KEY) ?? '');
}

/** Feeds still publish http:// image links, which browsers block as mixed
 * content on an https page; load them over https instead. */
export function imageSrc(url: string): string {
  return url.replace(/^http:\/\//i, 'https://');
}

/** Favicon proxy URL for a source host. <img> can't send Authorization
 * headers, so the session token goes in the query string when present. */
export function faviconUrl(host: string): string {
  const token = getToken();
  return (
    `/api/favicon?host=${encodeURIComponent(host)}` +
    (token ? `&token=${encodeURIComponent(token)}` : '')
  );
}

/** Host used for a feed's favicon: sender domain for newsletters, feed URL
 * host for RSS. '' when unknown — skip the icon. */
export function feedHost(feed: { url: string; kind: string; sender_email?: string | null }): string {
  if (feed.kind === 'mail') return feed.sender_email?.split('@')[1] ?? '';
  try {
    return new URL(feed.url).hostname;
  } catch {
    return '';
  }
}

/** Bearer header for raw fetch() calls outside req() (e.g. multipart, SSE-adjacent). */
export function authHeaders(): Record<string, string> {
  const token = getToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** EventSource can't set headers — append the token as a query param. */
export function streamUrl(path: string): string {
  const token = getToken();
  return path + (token ? `?token=${encodeURIComponent(token)}` : '');
}

function setToken(token: string) {
  if (typeof localStorage === 'undefined') return;
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

async function req<T>(
  path: string,
  options: { method?: string; body?: unknown } = {}
): Promise<T> {
  const headers: Record<string, string> = { ...authHeaders() };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(BASE + path, {
    method: options.method ?? 'GET',
    credentials: 'include',
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined
  });
  if (res.status === HTTP_UNAUTHORIZED && typeof window !== 'undefined' && !location.pathname.startsWith('/login')) {
    setToken('');
    location.href = '/login';
    throw new Error('unauthorized');
  }
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    const d = detail.detail;
    // preset validation errors are {code, message}
    throw new Error(typeof d === 'object' && d?.message ? d.message : (d ?? `HTTP ${res.status}`));
  }
  if (res.status === HTTP_NO_CONTENT) return undefined as T;
  return res.json();
}

export type DiscoveryEvent =
  | { type: 'stage'; stage: string }
  | { type: 'progress'; current: number; total: number; target: string }
  | { type: 'feed'; feed: DiscoveredFeed }
  | { type: 'done'; feeds: DiscoveredFeed[] }
  | { type: 'ping' }
  | { type: 'error'; message: string };

export const api = {
  setupNeeded: () => req<{ setup_needed: boolean }>('/auth/setup-needed'),
  setup: async (username: string, password: string) => {
    const u = await req<AuthUser>('/auth/setup', { method: 'POST', body: { username, password } });
    setToken(u.token);
    return u;
  },
  login: async (username: string, password: string) => {
    const u = await req<AuthUser>('/auth/login', { method: 'POST', body: { username, password } });
    setToken(u.token);
    return u;
  },
  logout: async () => {
    try {
      await req<void>('/auth/logout', { method: 'POST' });
    } finally {
      setToken('');
    }
  },
  // Fresh portable token for flows that can't use cookies/headers (RSS readers
  // on /feed.xml). Works even when localStorage lost the token — the session
  // cookie authenticates this call.
  sessionToken: () => req<{ token: string }>('/auth/session-token', { method: 'POST' }),
  me: () => req<User>('/auth/me'),
  patchMe: (patch: {
    summary_language?: string;
    ui_language?: string;
    story_sort?: 'updated' | 'published' | 'sources';
    story_order?: 'asc' | 'desc';
    story_filter?: 'all' | 'unread' | 'updated' | 'saved';
    // '' clears; unknown ids are rejected with 422 invalid_last_preset_id
    last_preset_id?: string;
  }) => req<User>('/auth/me', { method: 'PATCH', body: patch }),

  users: {
    list: () => req<ManagedUser[]>('/users'),
    create: (u: { username: string; password: string; is_admin?: boolean }) =>
      req<ManagedUser>('/users', { method: 'POST', body: u }),
    update: (id: number, patch: { password?: string; is_admin?: boolean }) =>
      req<ManagedUser>(`/users/${id}`, { method: 'PATCH', body: patch }),
    remove: (id: number) => req<void>(`/users/${id}`, { method: 'DELETE' })
  },

  feeds: {
    list: () => req<Feed[]>('/feeds'),
    create: (f: { url: string; title?: string; poll_interval_min?: number; backfill_days?: number }) =>
      req<Feed>('/feeds', { method: 'POST', body: f }),
    discover: (params: { themes?: string[]; query?: string; mode?: 'catalog' | 'smart'; locale?: string; excluded_urls?: string[] }) =>
      req<FeedDiscoveryResult>('/feeds/discover', { method: 'POST', body: params }),
    /** Streams a search (NDJSON); resolves with the final ranked feeds. */
    discoverStream: async (
      params: { themes?: string[]; query?: string; mode?: 'catalog' | 'smart'; locale?: string; excluded_urls?: string[] },
      onEvent: (event: DiscoveryEvent) => void
    ): Promise<DiscoveredFeed[]> => {
      const res = await fetch(BASE + '/feeds/discover/stream', {
        method: 'POST',
        credentials: 'include',
        headers: { ...authHeaders(), 'Content-Type': 'application/json' },
        body: JSON.stringify(params)
      });
      if (!res.ok || !res.body) {
        const detail = await res.json().catch(() => ({}));
        throw new Error(detail.detail ?? `HTTP ${res.status}`);
      }
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = '';
      let final: DiscoveredFeed[] | null = null;
      for (;;) {
        const { value, done } = await reader.read();
        if (value) buffer += value;
        const lines = buffer.split('\n');
        buffer = done ? '' : (lines.pop() ?? '');
        for (const line of done ? lines.concat(buffer) : lines) {
          if (!line.trim()) continue;
          const event = JSON.parse(line) as DiscoveryEvent;
          if (event.type === 'error') throw new Error(event.message);
          if (event.type === 'done') final = event.feeds;
          onEvent(event);
        }
        if (done) break;
      }
      if (!final) throw new Error('Discovery ended unexpectedly');
      return final;
    },
    update: (id: number, patch: Partial<Feed>) =>
      req<Feed>(`/feeds/${id}`, { method: 'PATCH', body: patch }),
    remove: (id: number) => req<void>(`/feeds/${id}`, { method: 'DELETE' }),
    refresh: (id: number) =>
      req<{ new_articles: number }>(`/feeds/${id}/refresh`, { method: 'POST' }),
    refreshAll: () =>
      req<{ feeds_polled: number; new_articles: number }>('/feeds/refresh', {
        method: 'POST'
      }),
    importOpml: async (file: File) => {
      const form = new FormData();
      form.append('file', file);
      const res = await fetch('/api/feeds/import-opml', {
        method: 'POST',
        credentials: 'include',
        headers: authHeaders(),
        body: form
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        throw new Error(detail.detail ?? `HTTP ${res.status}`);
      }
      return res.json() as Promise<{
        added: number;
        skipped_existing: number;
        invalid: number;
        feeds: Feed[];
      }>;
    },
    importSubscriptions: async (file: File) => {
      const form = new FormData();
      form.append('file', file);
      const res = await fetch('/api/feeds/import-subscriptions', {
        method: 'POST',
        credentials: 'include',
        headers: authHeaders(),
        body: form
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        throw new Error(detail.detail ?? `HTTP ${res.status}`);
      }
      return res.json() as Promise<{
        added: number;
        skipped: number;
        invalid: number;
        feeds: Feed[];
      }>;
    },
    exportOpml: async () => {
      const res = await fetch('/api/feeds/export-opml', {
        credentials: 'include',
        headers: authHeaders()
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        throw new Error(detail.detail ?? `HTTP ${res.status}`);
      }
      return res.blob();
    }
  },

  categories: {
    list: () => req<Category[]>('/categories'),
    create: (name: string) => req<Category>('/categories', { method: 'POST', body: { name } }),
    rename: (id: number, name: string) =>
      req<Category>(`/categories/${id}`, { method: 'PATCH', body: { name } }),
    remove: (id: number) => req<void>(`/categories/${id}`, { method: 'DELETE' }),
    suggestions: () => req<CategorySuggestion[]>('/categories/suggestions'),
    acceptSuggestion: (s: CategorySuggestion) =>
      req<Category>('/categories/suggestions/accept', {
        method: 'POST',
        body: { normalized_text: s.normalized_text, label: s.label }
      }),
    dismissSuggestion: (s: CategorySuggestion) =>
      req<void>('/categories/suggestions/dismiss', {
        method: 'POST',
        body: { normalized_text: s.normalized_text }
      })
  },

  // Per-user IMAP accounts for newsletter ingestion (password is write-only)
  mailAccounts: {
    list: () => req<MailAccount[]>('/mail-accounts'),
    create: (a: {
      host: string;
      port?: number;
      username: string;
      password: string;
      folder: string;
      use_ssl?: boolean;
    }) => req<MailAccount>('/mail-accounts', { method: 'POST', body: a }),
    update: (id: number, patch: Partial<Omit<MailAccount, 'id' | 'created_at'>> & { password?: string }) =>
      req<MailAccount>(`/mail-accounts/${id}`, { method: 'PATCH', body: patch }),
    remove: (id: number) => req<void>(`/mail-accounts/${id}`, { method: 'DELETE' }),
    test: (id: number) =>
      req<{ ok: boolean; errors: string[]; folder: string | null }>(
        `/mail-accounts/${id}/test`,
        { method: 'POST' }
      ),
    // Returns immediately with the count; processing continues in the background
    poll: (id: number) =>
      req<{ found: number; processing: boolean }>(
        `/mail-accounts/${id}/poll`,
        { method: 'POST' }
      )
  },

  // Per-user third-party RSS reader API accounts (Google Reader API standard)
  readerAccounts: {
    list: () => req<ReaderAccount[]>('/reader-accounts'),
    create: (a: {
      provider: 'greader';
      title?: string;
      api_base_url: string;
      username: string;
      password?: string;
      auth_token?: string;
      is_enabled?: boolean;
      initial_import_count?: number;
      backfill_days?: number | null;
    }) => req<ReaderAccount>('/reader-accounts', { method: 'POST', body: a }),
    update: (id: number, patch: Partial<Omit<ReaderAccount, 'id' | 'user_id' | 'virtual_feed_id' | 'last_checked_at' | 'last_error' | 'created_at'>> & { password?: string; auth_token?: string }) =>
      req<ReaderAccount>(`/reader-accounts/${id}`, { method: 'PATCH', body: patch }),
    remove: (id: number) => req<void>(`/reader-accounts/${id}`, { method: 'DELETE' }),
    test: (id: number) =>
      req<{ ok: boolean; items_accessible: number; error: string | null }>(
        `/reader-accounts/${id}/test`,
        { method: 'POST' }
      ),
    poll: (id: number) =>
      req<{ new_articles: number; read_synced: number }>(
        `/reader-accounts/${id}/poll`,
        { method: 'POST' }
      )
  },

  // Topic Radar: trending topics + per-user mute/follow rules (404 when disabled server-side)
  topics: {
    list: (all = false, opts: { group?: number; manualOnly?: boolean } = {}) => {
      if (!all) return req<Topic[]>('/topics');
      const q = new URLSearchParams({ all: 'true' });
      if (opts.group !== undefined) q.set('group', String(opts.group));
      if (opts.manualOnly) q.set('manual_only', 'true');
      return req<Topic[]>(`/topics?${q}`);
    },
    refresh: () => req<{ scheduled: boolean }>('/topics/refresh', { method: 'POST' }),
    preview: (id: number) => req<TopicPreview>(`/topics/${id}/preview`),
    createRule: (id: number, mode: TopicMode, duration: TopicDuration) =>
      req<TopicRule>(`/topics/${id}/rules`, { method: 'POST', body: { mode, duration } }),
    createManual: (query: string, mode: TopicMode, duration: Exclude<TopicDuration, 'fade'>) =>
      req<TopicRule>('/topic-rules/custom', { method: 'POST', body: { query, mode, duration } }),
    updateRule: (ruleId: number, mode: TopicMode) =>
      req<TopicRule>(`/topic-rules/${ruleId}`, { method: 'PATCH', body: { mode } }),
    rules: () => req<TopicRule[]>('/topic-rules'),
    // keepHidden: a mute rule's stories stay hidden (set aside) instead of coming back
    removeRule: (id: number, keepHidden?: boolean) =>
      keepHidden === undefined
        ? req<void>(`/topic-rules/${id}`, { method: 'DELETE' })
        : req<void>(`/topic-rules/${id}/remove`, { method: 'POST', body: { keep_hidden: keepHidden } }),
    // "this story is not about the topic" — makes the rule stricter
    feedback: (ruleId: number, storyId: number) =>
      req<TopicRule>(`/topic-rules/${ruleId}/feedback`, {
        method: 'POST',
        body: { story_id: storyId }
      })
  },

  // Topic groups ("galaxies"): the top level of the constellation
  topicGroups: {
    list: () => req<TopicGroup[]>('/topic-groups'),
    preview: (id: number) => req<TopicPreview>(`/topic-groups/${id}/preview`),
    createRule: (id: number, mode: TopicMode, duration: TopicDuration) =>
      req<TopicRule>(`/topic-groups/${id}/rules`, { method: 'POST', body: { mode, duration } })
  },

  presets: {
    get: () => req<PresetsDoc>('/me/presets'),
    // replaces the whole list; the server validates, renumbers and returns it
    save: (doc: { presets: StoryPreset[]; last_preset_id: string | null; compact: boolean }) =>
      req<PresetsDoc>('/me/presets', { method: 'PUT', body: doc }),
    reset: (scope: 'builtin' | 'all') =>
      req<PresetsDoc>('/me/presets/reset', { method: 'POST', body: { scope } }),
    // one call for every enabled preset with show_count; manual filters are ignored
    counts: () => req<{ counts: Record<string, number> }>('/stories/preset-counts')
  },

  stories: {
    // story list of a preset; sort/order/category/feed are session overrides on top
    listPreset: (q: ListQuery) => req<StoryListItem[]>(`/stories?${storiesQuery(q)}`),
    // category facet of the editor's category picker (any authenticated user)
    facets: () => req<PresetFacets>('/stories/facets'),
    list: (
      filter: 'all' | 'unread' | 'updated' | 'saved' = 'all',
      category?: string,
      sort: string = 'published',
      order: string = 'asc',
      feedId?: number
    ) => {
      const params = new URLSearchParams({
        filter: filter === 'saved' ? 'all' : filter,
        sort,
        order
      });
      if (filter === 'saved') params.set('saved', 'true');
      if (category) params.set('category', category);
      if (feedId) params.set('feed', String(feedId));
      return req<StoryListItem[]>(`/stories?${params}`);
    },
    // feeds with at least one story — story-list filter options (all users)
    feedOptions: () => req<FeedOption[]>('/stories/feed-options'),
    // filter-pill counts without loading story payloads
    counts: (category?: string, feedId?: number) => {
      const params = new URLSearchParams();
      if (category) params.set('category', category);
      if (feedId) params.set('feed', String(feedId));
      return req<{
        all: number;
        unread: number;
        updated: number;
        saved: number;
        ignored?: number;
        followed?: number;
      }>(
        `/stories/counts?${params}`
      );
    },
    detail: (id: number) => req<StoryDetail>(`/stories/${id}`),
    // proximity-ranked merge candidates (centroid cosine, best-first)
    similar: (id: number) => req<SimilarStory[]>(`/stories/${id}/similar`),
    // proximity-ranked move candidates for a source (article embedding cosine)
    similarForArticle: (articleId: number) =>
      req<SimilarStory[]>(`/stories/articles/${articleId}/similar-stories`),
    read: (id: number) => req<void>(`/stories/${id}/read`, { method: 'POST' }),
    unread: (id: number) => req<void>(`/stories/${id}/unread`, { method: 'POST' }),
    // Topic Radar: show a hidden story again / release every hidden story
    unhide: (id: number) => req<void>(`/stories/${id}/unhide`, { method: 'POST' }),
    unhideAll: () => req<{ released: number }>('/stories/unhide-all', { method: 'POST' }),
    setSaved: (id: number, saved: boolean) =>
      req<{ saved: boolean; saved_at: string | null }>(`/stories/${id}/saved`, {
        method: saved ? 'PUT' : 'DELETE'
      }),
    diff: (id: number, fromVersion: number) =>
      req<{ from_version: number; changes: { version: number; summary: string; at: string }[] }>(
        `/stories/${id}/diff?from=${fromVersion}`
      ),
    merge: (id: number, sourceStoryId: number) =>
      req<void>(`/stories/${id}/merge`, {
        method: 'POST',
        body: { source_story_id: sourceStoryId }
      }),
    moveArticle: (articleId: number, storyId: number) =>
      req<void>(`/stories/articles/${articleId}/move`, {
        method: 'POST',
        body: { story_id: storyId }
      }),
    reprocessArticle: (articleId: number) =>
      req<{
        chars: number;
        path: string;
        content_status: string;
        content_warning: string | null;
        requeued: boolean;
      }>(`/stories/articles/${articleId}/reprocess`, { method: 'POST' }),
    saveToReadeck: (id: number) =>
      req<{ bookmark_id: string; href: string; latency_ms: number }>(
        `/stories/${id}/readeck`,
        { method: 'POST' }
      ),
    shareLanguages: () =>
      req<{ summary_language: string; languages: { code: string; name: string }[] }>(
        '/stories/share-languages'
      ),
    // language = ISO code from shareLanguages(); null = share as-is (no LLM call)
    share: (id: number, language: string | null) =>
      req<{
        title: string;
        text: string;
        url: string;
        language: string;
        translated: boolean;
        latency_ms: number;
      }>(`/stories/${id}/share`, { method: 'POST', body: { language } })
  },

  settings: {
    get: () =>
      req<{
        values: Record<string, string | number>;
        overridden: string[];
        env_locked: string[];
        llm_queue_depth: number;
      }>('/settings'),
    patch: (values: Record<string, string | number>) =>
      req<{
        values: Record<string, string | number>;
        overridden: string[];
        env_locked: string[];
      }>('/settings', {
        method: 'PATCH',
        body: { values }
      }),
    testLlm: () =>
      req<{ chat: boolean; embeddings: boolean; errors: string[]; api_key_hint?: string }>(
        '/settings/test-llm',
        { method: 'POST' }
      ),
    testQdrant: () =>
      req<{ ok: boolean; errors: string[]; url: string | null; version?: { version?: string } }>(
        '/settings/test-qdrant',
        { method: 'POST' }
      ),
    testReadeck: () =>
      req<{ ok: boolean; errors: string[]; url: string | null; user?: string; roles?: string[] }>(
        '/settings/test-readeck',
        { method: 'POST' }
      ),
    thresholdReport: () =>
      req<{
        current: { tau_attach: number; tau_gray: number };
        labeled_pairs: number;
        decisions_logged: number;
        candidates: { tau: number; precision: number; recall: number; f1: number }[];
        suggested_tau_attach: number | null;
      }>('/settings/threshold-report')
  },

  activity: {
    llmPause: () =>
      req<{ paused: boolean; env_locked: boolean; llm_queue_depth: number }>('/activity/llm-pause'),
    setLlmPause: (paused: boolean) =>
      req<{ paused: boolean; env_locked: boolean; llm_queue_depth: number }>('/activity/llm-pause', {
        method: 'PUT',
        body: { paused }
      })
  },

  trending: {
    list: (days: number) => req<TrendingResponse>(`/trending?days=${days}`)
  },

  usage: {
    summary: (period: 'day' | 'month' | 'all') =>
      req<UsageSummary>(`/usage/summary?period=${period}`),
    daily: (days: number = USAGE_DAYS) => req<{ days: number; rows: UsageDailyRow[] }>(`/usage/daily?days=${days}`),
    byFeed: () => req<UsageByFeed>('/usage/by-feed')
  },

  chat: {
    ask: (question: string) =>
      req<ChatResponse>('/chat', { method: 'POST', body: { question } }),
    history: () =>
      req<
        {
          role: string;
          content: string;
          stories: ChatStory[];
          latency_ms: number;
        }[]
      >('/chat/history'),
    clearHistory: () => req<void>('/chat/history', { method: 'DELETE' })
  }
};
