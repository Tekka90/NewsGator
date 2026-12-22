/** Shared API types — mirror backend schemas (backend/src/app/api/schemas.py). */

export interface User {
  id: number;
  username: string;
  is_admin: boolean;
  summary_language: string;
  // web UI language; '' = follow the browser
  ui_language: '' | 'en' | 'fr' | 'de' | 'es' | 'it' | 'pt' | 'ja' | 'ko' | 'zh-Hans' | 'zh-Hant';
  // '' = follow the server default (published, oldest first)
  story_sort: '' | 'updated' | 'published' | 'sources';
  story_order: '' | 'asc' | 'desc';
  // '' = follow the server default (unread)
  story_filter: '' | 'all' | 'unread' | 'updated' | 'saved';
  last_preset_id?: string | null;
}

export interface AuthUser extends User {
  token: string;
}

/** Admin user-management view (GET /api/users). */
export interface ManagedUser {
  id: number;
  username: string;
  is_admin: boolean;
  summary_language: string;
  created_at: string;
}

// --- LLM usage metrics (admin Usage page) ---

export interface UsageTotals {
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  estimated_calls: number;
}

export interface UsageGroup extends UsageTotals {
  endpoint: 'chat' | 'embed';
  latency_ms: number;
  tokens_per_s: number | null;
}

export interface UsageSummary {
  period: 'day' | 'month' | 'all';
  totals: UsageTotals;
  by_kind: (UsageGroup & { kind: string })[];
  by_model: (UsageGroup & { model: string })[];
}

export interface UsageDailyRow {
  day: string;
  kind: string;
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  latency_ms: number;
}

export interface UsageByFeed {
  feeds: {
    feed_id: number | null;
    title: string;
    url: string | null;
    calls: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    estimated_calls: number;
  }[];
}

export interface PipelineRow {
  id: number;
  title: string;
  feed_title: string;
  processing_state: string;
  fetched_at: string;
  content_status: string;
  story_id: number | null;
}

// Live LLM interaction trace (in-memory on the backend; SSE 'llm_interaction').
export interface LLMInteraction {
  id: number;
  ts: string;
  kind: string;
  label: string | null;
  article_id: number | null;
  endpoint: 'chat' | 'embed';
  model: string;
  status: 'running' | 'done' | 'error';
  request: {
    system?: string;
    user?: string;
    system_chars?: number;
    user_chars?: number;
    truncated?: boolean;
    texts?: number;
    chars?: number;
    sample?: string;
  };
  response: string | null;
  response_chars?: number;
  error: string | null;
  latency_ms: number | null;
  usage: { total_tokens?: number | null } | null;
  attempts: number;
}

export interface Feed {
  id: number;
  url: string;
  // 'rss', 'mail' (newsletter ingestion; never RSS-polled), or 'reader_api'
  kind: 'rss' | 'mail' | 'reader_api';
  sender_email: string | null;
  title: string;
  is_enabled: boolean;
  poll_interval_min: number;
  backfill_days: number | null;
  last_fetched_at: string | null;
  last_error: string | null;
  consecutive_failures: number;
  fetch_fulltext: boolean;
  // populated by GET /feeds (unread is per requesting user) — 0 elsewhere
  story_count: number;
  unread_story_count: number;
  // mail feeds only: newsletter emails processed for this sender (0 for RSS)
  email_count: number;
}

export interface DiscoveredSampleArticle {
  title: string;
  url: string;
  published_at?: string;
}

export interface DiscoveredFeed {
  title: string;
  url: string;
  site_url: string | null;
  description: string;
  match_reason: string;
  icon_url: string | null;
  access_level: 'free_full' | 'free_excerpt' | 'paywalled';
  geographic_scope: 'local' | 'regional' | 'national' | 'global';
  sample_articles?: DiscoveredSampleArticle[];
}

export interface FeedDiscoveryResult {
  feeds: DiscoveredFeed[];
}

/** Story-list feed filter option (GET /api/stories/feed-options) — a feed
 * that has at least one article in a story. Available to all users. */
export interface FeedOption {
  id: number;
  title: string;
  kind: 'rss' | 'mail' | 'reader_api';
  url: string;
  sender_email: string | null;
}

/** Per-user third-party RSS reader API account (GET /api/reader-accounts).
 * Password is write-only and never returned. */
export interface ReaderAccount {
  id: number;
  user_id: number;
  provider: 'greader';
  title: string | null;
  api_base_url: string;
  username: string;
  is_enabled: boolean;
  /** Newest articles fetched per sync (10-500). */
  initial_import_count: number;
  /** Import window in days; null follows the server default, 0 imports everything. */
  backfill_days: number | null;
  virtual_feed_id: number | null;
  last_checked_at: string | null;
  last_error: string | null;
  created_at: string;
}

/** Per-user IMAP account for newsletter ingestion (GET /api/mail-accounts).
 * The password is write-only and never returned. */
export interface MailAccount {
  id: number;
  host: string;
  port: number;
  username: string;
  folder: string;
  use_ssl: boolean;
  is_enabled: boolean;
  last_uid: number;
  last_checked_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface Category {
  id: number;
  name: string;
}

export interface CategorySuggestion {
  normalized_text: string;
  label: string;
  article_count: number;
  first_seen: string;
  last_seen: string;
  example_titles: string[];
}

export interface StoryListItem {
  id: number;
  title: string;
  summary: string;
  category: string;
  image_url: string | null;
  version: number;
  is_frozen: boolean;
  source_count: number;
  source_hosts: string[];
  published_at: string | null;
  last_updated_at: string;
  is_read: boolean;
  updated_since_read: boolean;
  saved: boolean;
  saved_at: string | null;
  readeck_bookmark_id: string | null;
  video_id: string | null;
  media_kind: 'video' | null;
  video_url: string | null;
  video_embed_url: string | null;
  video_provider: VideoProvider | null;
  video_duration: number | null;
  /** Topic Radar: hidden by a mute rule / matches a follow rule (absent on old servers). */
  ignored?: boolean;
  followed?: boolean;
  topic_rule_id?: number | null;
}

/** Merge/move candidate from the proximity-ranked endpoints
 * (GET /stories/{id}/similar, GET /stories/articles/{id}/similar-stories).
 * similarity = exact cosine, null = unscored recency fallback. */
export interface SimilarStory {
  id: number;
  title: string;
  similarity: number | null;
}

// --- Chatbot (POST /api/chat) ---

export interface ChatStory {
  id: number;
  title: string;
  category: string;
  image_url: string | null;
  last_updated_at: string;
  source_hosts: string[];
  similarity: number | null;
  cited: boolean;
}

export interface ChatResponse {
  answer: string;
  stories: ChatStory[];
  latency_ms: number;
}

export interface StoryArticle {
  id: number;
  title: string;
  url: string;
  image_url: string | null;
  language: string;
  summary: string | null;
  content_status: string;
  content_warning: string | null;
  published_at: string | null;
  origin_feed_title: string | null;
  feed_id: number;
  feed_title: string;
  feed_url: string;
  video_id: string | null;
  media_kind: 'video' | null;
  video_url: string | null;
  video_embed_url: string | null;
  video_provider: VideoProvider | null;
  video_duration: number | null;
}

export interface StoryRevision {
  version: number;
  summary: string;
  created_at: string;
}

export interface RadarRef {
  id: number;
  label: string;
  score: number | null;
}

export interface StoryDetail extends StoryListItem {
  radar?: { topic: RadarRef; group: RadarRef | null } | null;
  first_seen_at: string;
  articles: StoryArticle[];
  revisions: StoryRevision[];
}

// --- Story presets / "Smart Views" (GET/PUT /api/me/presets) ---

export type PresetStatus = 'any' | 'unread' | 'updated' | 'saved';
export type PresetSort = 'published' | 'updated' | 'sources' | 'saved_at';
export type PresetOrder = 'asc' | 'desc';
export type PresetDisplay = 'icon+label' | 'icon' | 'label';
export type VideoProvider = 'youtube' | 'file' | 'embed';
export type PresetSourceKind = 'rss' | 'mail' | 'video' | 'saved' | 'reader_api';

export interface PresetCriteria {
  status: PresetStatus;
  feed_ids: number[];
  category_ids: string[];
  source_kinds: PresetSourceKind[];
  query: string | null;
  max_age_days: number | null;
  followed_only: boolean;
  hidden_only: boolean;
}

export interface StoryPreset {
  id: string;
  kind: 'builtin' | 'custom';
  // null/empty on built-ins = the client's localized default name
  label: string | null;
  icon: string;
  display: PresetDisplay;
  enabled: boolean;
  position: number;
  sort: PresetSort;
  order: PresetOrder;
  show_count: boolean;
  criteria: PresetCriteria;
}

export interface PresetsDoc {
  presets: StoryPreset[];
  last_preset_id: string | null;
  compact: boolean;
}

export interface PresetFacets {
  categories: { key: string; count: number }[];
}

// --- Topic Radar (GET /api/topics, /api/topic-rules) ---

export type TopicMode = 'mute' | 'follow';
export type TopicDuration = 'fade' | '7d' | '30d' | 'forever';

export interface Topic {
  id: number;
  label: string;
  description: string;
  story_count: number;
  source_count: number;
  unread_count: number;
  covered_story_count?: number;
  covered_unread_count?: number;
  recent_count: number;
  last_story_at: string | null;
  /** topic group (galaxy) it belongs to; null for typed topics (absent on old servers) */
  group_id?: number | null;
  rule: { id: number; mode: TopicMode } | null;
  followed_topic_count?: number;
  muted_topic_count?: number;
  /** user-typed topic (negated rule id as `id`; remove it via its rule) */
  manual?: boolean;
  /** 3D constellation coordinates in [-1, 1] (only with `?all=true`). */
  position?: [number, number, number] | null;
}

export interface TopicPreview {
  would_hide_unread: number;
  samples: { id: number; title: string }[];
}

export interface TopicRule {
  id: number;
  mode: TopicMode;
  label: string;
  topic_id: number | null;
  /** set for a rule on a whole topic group */
  group_id?: number | null;
  until_fade: boolean;
  expires_at: string | null;
  created_at: string;
  matched_stories: number;
  hidden_unread: number;
  /** stories this (mute) rule currently hides; absent on older servers */
  hidden_count?: number;
}

/** GET /api/topic-groups: one "galaxy" of related topics. */
export interface TopicGroup {
  id: number;
  label: string;
  description: string;
  topic_count: number;
  story_count: number;
  unread_count: number;
  /** Additive activity data used for Radar ordering; absent on older servers. */
  recent_count?: number;
  /** Last story update in the group; absent on older servers. */
  last_story_at?: string | null;
  /** 0-359, (id * 137) % 360 */
  hue: number;
  position: [number, number, number];
  rule: { id: number; mode: TopicMode; until_fade: boolean; expires_at: string | null } | null;
  followed_topic_count?: number;
  muted_topic_count?: number;
}

/** GET /api/trending: one ranked term with current vs previous window counts. */
export interface TrendingWord {
  term: string;
  count: number;
  delta: number;
  articles: number;
  /** Links to /stories/{story_id}; unclustered articles fall back to url. */
  samples: { story_id: number | null; url: string; title: string }[];
}

export interface TrendingResponse {
  days: number;
  generated_at: string;
  unigrams: TrendingWord[];
  bigrams: TrendingWord[];
}
