<script lang="ts">
  import { SvelteSet } from 'svelte/reactivity';
  import { api, faviconUrl, type DiscoveryEvent } from '#lib/api';
  import type { DiscoveredFeed } from '#lib/types';
  import { t, fmt, tNow } from '#lib/i18n';
  import { PERCENT } from '#lib/constants';

  const CLOSE_DELAY_MS = 1200;

  let {
    open = $bindable(false),
    onAdded
  }: {
    open: boolean;
    onAdded?: () => void | Promise<void>;
  } = $props();

  // Category ids are the names the server maps to curated feed topics.
  const THEMES = [
    { id: 'General News', icon: '📰', label: 'discovery.category_general_news' },
    { id: 'World', icon: '🌐', label: 'discovery.category_world' },
    { id: 'Politics', icon: '🏛️', label: 'discovery.category_politics' },
    { id: 'Finance', icon: '📈', label: 'discovery.category_finance' },
    { id: 'Technology', icon: '💻', label: 'discovery.category_technology' },
    { id: 'Science', icon: '🔬', label: 'discovery.category_science' },
    { id: 'Health', icon: '🩺', label: 'discovery.category_health' },
    { id: 'Environment', icon: '🌍', label: 'discovery.category_environment' },
    { id: 'Sports', icon: '⚽', label: 'discovery.category_sports' },
    { id: 'Culture', icon: '🎬', label: 'discovery.category_culture' },
    { id: 'Gaming', icon: '🎮', label: 'discovery.category_gaming' },
    { id: 'Food', icon: '🍽️', label: 'discovery.category_food' },
    { id: 'Travel', icon: '✈️', label: 'discovery.category_travel' }
  ];

  // Editions: language drives the result language, country the news edition.
  const LOCALES = [
    'en_US', 'en_GB', 'en_CA', 'en_AU', 'fr_FR', 'fr_CA', 'fr_BE', 'fr_CH', 'de_DE', 'de_AT',
    'de_CH', 'es_ES', 'es_MX', 'es_AR', 'it_IT', 'pt_PT', 'pt_BR', 'nl_NL', 'nl_BE', 'sv_SE',
    'da_DK', 'fi_FI', 'pl_PL', 'ja_JP', 'ko_KR'
  ];
  const LOCALE_OPTIONS = $derived(
    LOCALES.map((l) => {
      const [lang, region] = l.split('_');
      const name = $fmt.regionName(region);
      const shared = LOCALES.filter((x) => x.endsWith('_' + region)).length > 1;
      return { id: l, label: shared ? `${name} (${$fmt.languageName(lang)})` : name };
    }).sort((x, y) => x.label.localeCompare(y.label))
  );
  const browserRegion = (navigator.language.split('-')[1] ?? '').toUpperCase();
  const browserLang = navigator.language.split('-')[0].toLowerCase();

  let locale = $state(
    LOCALES.find((l) => l === `${browserLang}_${browserRegion}`) ??
      LOCALES.find((l) => l.startsWith(browserLang + '_')) ??
      'en_US'
  );
  let selectedThemes = $state<string[]>([]);
  let customQuery = $state('');
  let useAi = $state(false);

  let researching = $state(false);
  let researchStage = $state(tNow('discovery.stage_formulating'));
  let progressCurrent = $state(0);
  let progressTotal = $state(0);
  let error = $state('');
  let results = $state<DiscoveredFeed[] | null>(null);
  let selectedUrls = $state<Set<string>>(new Set());

  let subscribing = $state(false);
  let subscribeStatus = $state('');
  let expandedUrls = $state<Set<string>>(new Set());

  function toggleExpand(url: string) {
    const next = new SvelteSet(expandedUrls);
    if (next.has(url)) {
      next.delete(url);
    } else {
      next.add(url);
    }
    expandedUrls = next;
  }

  function toggleTheme(themeId: string) {
    customQuery = '';
    selectedThemes = selectedThemes.includes(themeId) ? [] : [themeId];
  }

  async function handleResearch(proposeMore = false) {
    error = '';
    subscribeStatus = '';
    researching = true;
    researchStage = tNow('discovery.stage_formulating');

    const excluded = proposeMore && results ? results.map((f) => f.url) : [];
    if (!proposeMore) {
      results = null;
      selectedUrls = new Set();
    }

    progressCurrent = 0;
    progressTotal = 0;
    const known = new SvelteSet(excluded);
    const onEvent = (event: DiscoveryEvent) => {
      if (event.type === 'stage') researchStage = event.stage;
      else if (event.type === 'progress') {
        progressCurrent = event.current;
        progressTotal = event.total;
        researchStage = tNow('discovery.stage_verifying', {
          current: event.current,
          total: event.total,
          target: event.target
        });
      } else if (event.type === 'feed' && !known.has(event.feed.url)) {
        known.add(event.feed.url);
        results = [...(results ?? []), event.feed];
      }
    };

    try {
      const feeds = await api.feeds.discoverStream(
        {
          themes: selectedThemes,
          query: selectedThemes.length ? '' : customQuery.trim(),
          mode: useAi ? 'smart' : 'catalog',
          locale,
          excluded_urls: excluded
        },
        onEvent
      );
      const resp = { feeds };
      researchStage = tNow('discovery.stage_complete');
      progressCurrent = progressTotal;

      if (proposeMore) {
        // Streamed arrivals are provisional: keep what was shown, then add the ranked list's new feeds.
        const shown = new SvelteSet(excluded);
        const current = results ?? [];
        const kept = current.filter((f) => shown.has(f.url));
        const newFeeds = resp.feeds.filter((f) => !shown.has(f.url));
        results = [...kept, ...newFeeds];
        if (newFeeds.length === 0) {
          error = tNow('discovery.no_additional');
        } else {
          subscribeStatus = tNow('discovery.found_additional', { count: newFeeds.length });
        }
      } else {
        results = resp.feeds;
        selectedUrls = new Set();
        if (resp.feeds.length === 0) {
          error = tNow('discovery.no_feeds');
        }
      }
    } catch (err) {
      error = err instanceof Error ? err.message : tNow('discovery.research_failed');
    } finally {
      researching = false;
    }
  }

  function toggleSelection(url: string) {
    const next = new SvelteSet(selectedUrls);
    if (next.has(url)) {
      next.delete(url);
    } else {
      next.add(url);
    }
    selectedUrls = next;
  }

  function selectAll() {
    if (results) {
      selectedUrls = new Set(results.map((f) => f.url));
    }
  }

  function deselectAll() {
    selectedUrls = new Set();
  }

  async function handleSubscribe() {
    if (!results || selectedUrls.size === 0) return;
    subscribing = true;
    subscribeStatus = '';
    const toAdd = results.filter((f) => selectedUrls.has(f.url));
    let addedCount = 0;
    let failedCount = 0;

    for (const feed of toAdd) {
      try {
        await api.feeds.create({
          url: feed.url,
          title: feed.title
        });
        addedCount++;
      } catch (err) {
        // Ignore 409 already subscribed
        if (err instanceof Error && err.message.includes('409')) {
          addedCount++;
        } else {
          failedCount++;
        }
      }
    }

    subscribing = false;
    subscribeStatus =
      failedCount > 0
        ? tNow('discovery.added_with_failed', { count: addedCount, failed: failedCount })
        : tNow('discovery.added', { count: addedCount });

    if (onAdded) {
      await onAdded();
    }

    setTimeout(() => {
      open = false;
      reset();
    }, CLOSE_DELAY_MS);
  }

  function reset() {
    selectedThemes = [];
    customQuery = '';
    useAi = false;
    results = null;
    error = '';
    subscribeStatus = '';
  }

  function close() {
    open = false;
  }

  function onKeydown(e: KeyboardEvent) {
    if (e.key === 'Escape' && open) {
      close();
    }
  }

  function extractHost(feed: DiscoveredFeed): string {
    if (feed.site_url) {
      try {
        return new URL(feed.site_url).hostname;
      } catch {
        /* fall back to the feed URL host */
      }
    }
    try {
      return new URL(feed.url).hostname;
    } catch {
      return '';
    }
  }
</script>

<svelte:window onkeydown={onKeydown} />

{#if open}
  <button class="backdrop" onclick={close} aria-label={$t('discovery.close_dialog')} tabindex="-1"></button>

  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
    <div class="header">
      <h2 id="modal-title">
        <span class="sparkle">✨</span> {$t('discovery.title')}
      </h2>
      <button class="closebtn" onclick={close} aria-label={$t('discovery.close')}>✕</button>
    </div>

    {#if !results}
      <!-- Input Formulation Step -->
      <form class="body" onsubmit={(e) => { e.preventDefault(); handleResearch(); }}>
        <p class="subtitle">
          {$t('discovery.subtitle')}
        </p>

        <div class="field">
          <label for="discovery-locale">
            <strong>{$t('discovery.country')}</strong>
          </label>
          <div class="input-wrap">
            <span class="prefix">📍</span>
            <select id="discovery-locale" bind:value={locale} disabled={researching}>
              {#each LOCALE_OPTIONS as opt (opt.id)}
                <option value={opt.id}>{opt.label}</option>
              {/each}
            </select>
          </div>
        </div>

        <div class="field">
          <span class="label">
            <strong>{$t('discovery.themes')}</strong>
            <span class="hint">{$t('discovery.themes_hint')}</span>
          </span>
          <div class="theme-grid">
            {#each THEMES as theme (theme.id)}
              {@const selected = selectedThemes.includes(theme.id)}
              <button
                type="button"
                class="chip"
                class:selected
                onclick={() => toggleTheme(theme.id)}
                disabled={researching}
              >
                <span class="chip-icon">{theme.icon}</span>
                <span class="chip-text">{$t(theme.label)}</span>
              </button>
            {/each}
          </div>
        </div>

        <div class="field">
          <label for="discovery-custom">
            <strong>{$t('discovery.other')}</strong>
            <span class="hint">{$t('discovery.other_hint')}</span>
          </label>
          <input
            id="discovery-custom"
            type="text"
            placeholder={$t('discovery.other_placeholder')}
            bind:value={customQuery}
            oninput={() => { if (customQuery.trim()) selectedThemes = []; }}
            disabled={researching}
          />
        </div>

        <label class="ai-toggle">
          <input type="checkbox" bind:checked={useAi} disabled={researching} />
          <span>{$t('discovery.ai_toggle')}</span>
        </label>

        {#if error}
          <div class="error-banner">⚠ {error}</div>
        {/if}

        {#if researching}
          <div class="progress-box">
            <div class="progress-labels">
              <span class="stage-text">✨ {researchStage}</span>
            </div>
            <div class="progress-track" class:indeterminate={progressTotal === 0}>
              <div
                class="progress-fill"
                style={progressTotal > 0 ? `width: ${(progressCurrent / progressTotal) * PERCENT}%` : ''}
              ></div>
            </div>
          </div>
        {/if}

        <div class="actions">
          <button type="button" class="btn-secondary" onclick={close} disabled={researching}>
            {$t('discovery.cancel')}
          </button>
          <button type="submit" class="btn-primary" disabled={researching}>
            {#if researching}
              <span class="spinner"></span> {$t('discovery.researching')}
            {:else}
              ✨ {$t('discovery.research')}
            {/if}
          </button>
        </div>
      </form>
    {:else}
      <!-- Results Candidate Step -->
      <div class="body results-view">
        {#if researching}
          <div class="progress-box">
            <div class="progress-labels">
              <span class="stage-text">✨ {researchStage}</span>
            </div>
            <div class="progress-track" class:indeterminate={progressTotal === 0}>
              <div
                class="progress-fill"
                style={progressTotal > 0 ? `width: ${(progressCurrent / progressTotal) * PERCENT}%` : ''}
              ></div>
            </div>
          </div>
        {/if}

        <div class="results-header">
          <div>
            <strong>{$t('discovery.found_candidates', { count: results.length })}</strong>
            <span class="results-sub">{$t('discovery.selected_of', { selected: selectedUrls.size, total: results.length })}</span>
          </div>
          <div class="quick-select">
            <button type="button" class="link-btn" onclick={selectAll}>{$t('discovery.select_all')}</button>
            <span class="sep">·</span>
            <button type="button" class="link-btn" onclick={deselectAll}>{$t('discovery.deselect_all')}</button>
          </div>
        </div>

        <div class="feed-candidates">
          {#each results as feed (feed.url)}
            {@const host = extractHost(feed)}
            {@const isChecked = selectedUrls.has(feed.url)}
            <div
              class="candidate-card"
              class:checked={isChecked}
              onclick={() => toggleSelection(feed.url)}
              role="button"
              tabindex="0"
              onkeydown={(e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); toggleSelection(feed.url); } }}
            >
              <div class="card-check">
                <input
                  type="checkbox"
                  checked={isChecked}
                  onclick={(e) => e.stopPropagation()}
                  onchange={() => toggleSelection(feed.url)}
                />
              </div>

              <div class="card-content">
                <div class="card-top">
                  {#if host}
                    <img
                      class="favicon"
                      src={faviconUrl(host)}
                      alt=""
                      loading="lazy"
                      onerror={(e) => (e.currentTarget as HTMLElement).remove()}
                    />
                  {/if}
                  <h3 class="card-title">{feed.title}</h3>
                </div>

                <div class="card-meta-row">
                  {#if feed.access_level === 'paywalled'}
                    <span class="badge badge-paywall" title={$t('discovery.paywall_title')}>🔒 {$t('discovery.paywall')}</span>
                  {:else if feed.access_level === 'free_full'}
                    <span class="badge badge-free" title={$t('discovery.free_full_title')}>🟢 {$t('discovery.free_full')}</span>
                  {:else}
                    <span class="badge badge-excerpt" title={$t('discovery.free_excerpt_title')}>🟡 {$t('discovery.free_excerpt')}</span>
                  {/if}

                  {#if feed.geographic_scope === 'local'}
                    <span class="badge badge-scope">📍 {$t('discovery.scope_local')}</span>
                  {:else if feed.geographic_scope === 'regional'}
                    <span class="badge badge-scope">🗺️ {$t('discovery.scope_regional')}</span>
                  {:else if feed.geographic_scope === 'national'}
                    <span class="badge badge-scope">🏛️ {$t('discovery.scope_national')}</span>
                  {/if}
                </div>

                {#if feed.description}
                  <p class="card-desc">{feed.description}</p>
                {/if}

                {#if feed.match_reason}
                  <div class="card-reason">
                    <span class="reason-pill">🎯 {feed.match_reason}</span>
                  </div>
                {/if}

                <div class="card-url" title={feed.url}>
                  <code>{feed.url}</code>
                </div>

                {#if feed.sample_articles && feed.sample_articles.length > 0}
                  {@const isExpanded = expandedUrls.has(feed.url)}
                  <div class="card-samples-toggle">
                    <button
                      type="button"
                      class="preview-btn"
                      onclick={(e) => { e.stopPropagation(); toggleExpand(feed.url); }}
                    >
                      <span class="chevron">{isExpanded ? '▼' : '▶'}</span>
                      {isExpanded ? $t('discovery.hide_articles') : $t('discovery.preview_articles', { count: feed.sample_articles.length })}
                    </button>
                  </div>

                  {#if isExpanded}
                    <div class="card-samples-list">
                      {#each feed.sample_articles as article, i (i)}
                        <div class="sample-item">
                          <span class="sample-icon">📄</span>
                          <div class="sample-text">
                            <span class="sample-title">{article.title}</span>
                            {#if article.published_at}
                              <span class="sample-date">{article.published_at}</span>
                            {/if}
                          </div>
                        </div>
                      {/each}
                    </div>
                  {/if}
                {/if}
              </div>
            </div>
          {/each}
        </div>

        {#if subscribeStatus}
          <div class="ok-banner">{subscribeStatus}</div>
        {/if}
        {#if error}
          <div class="error-banner">⚠ {error}</div>
        {/if}

        <div class="actions results-actions">
          <button
            type="button"
            class="btn-secondary"
            onclick={() => { results = null; error = ''; subscribeStatus = ''; }}
            disabled={subscribing || researching}
          >
            ← {$t('discovery.search_again')}
          </button>
          <button
            type="button"
            class="btn-secondary"
            onclick={() => handleResearch(true)}
            disabled={subscribing || researching}
          >
            {#if researching}
              <span class="spinner"></span> {$t('discovery.searching')}
            {:else}
              ✨ {$t('discovery.propose_more')}
            {/if}
          </button>
          <button
            type="button"
            class="btn-primary"
            onclick={handleSubscribe}
            disabled={subscribing || researching || selectedUrls.size === 0}
          >
            {#if subscribing}
              {$t('discovery.subscribing')}
            {:else}
              {$t('discovery.subscribe', { count: selectedUrls.size })}
            {/if}
          </button>
        </div>
      </div>
    {/if}
  </div>
{/if}

<style>
  .backdrop {
    position: fixed;
    inset: 0;
    background: rgba(11, 24, 18, 0.55);
    backdrop-filter: blur(4px);
    z-index: 90;
    border: none;
    cursor: default;
  }

  .modal {
    position: fixed;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    width: 90vw;
    max-width: 680px;
    max-height: 85vh;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-card);
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.25);
    z-index: 100;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 1.2rem 1.4rem;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
  }

  .header h2 {
    margin: 0;
    font-size: 1.25rem;
    font-weight: 700;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .sparkle {
    color: var(--accent-signal);
  }

  .closebtn {
    background: none;
    border: none;
    font-size: 1.2rem;
    cursor: pointer;
    color: var(--muted);
    padding: 0.3rem 0.5rem;
    border-radius: var(--radius-sm);
  }
  .closebtn:hover {
    color: var(--text);
    background: var(--surface-soft);
  }

  .body {
    padding: 1.4rem;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 1.2rem;
  }

  .subtitle {
    margin: 0;
    font-size: 0.92rem;
    color: var(--text-secondary);
  }

  .field {
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
  }

  .field label, .field .label {
    font-size: 0.9rem;
    display: flex;
    align-items: baseline;
    gap: 0.4rem;
  }

  .hint {
    font-size: 0.8rem;
    color: var(--muted);
  }

  .input-wrap {
    display: flex;
    align-items: center;
    background: var(--surface-soft);
    border: 1px solid var(--border-input);
    border-radius: var(--radius-sm);
    padding: 0 0.6rem;
  }

  .input-wrap .prefix {
    font-size: 0.95rem;
    margin-right: 0.4rem;
  }

  .input-wrap select {
    border: none;
    background: transparent;
    padding: 0.6rem 0;
    width: 100%;
    outline: none;
    font-size: 0.95rem;
    color: var(--text);
  }

  .ai-toggle { display: flex; gap: 0.5rem; align-items: center; font-size: 0.9rem; color: var(--text); }

  input[type='text'] {
    background: var(--surface-soft);
    border: 1px solid var(--border-input);
    border-radius: var(--radius-sm);
    padding: 0.6rem 0.75rem;
    font-size: 0.95rem;
    color: var(--text);
    outline: none;
  }

  input[type='text']:focus, .input-wrap:focus-within {
    border-color: var(--accent);
  }

  .theme-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem;
  }

  .chip {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.35rem 0.65rem;
    border-radius: var(--radius-pill);
    background: var(--surface-soft);
    border: 1px solid var(--border);
    font-size: 0.83rem;
    color: var(--text-secondary);
    cursor: pointer;
    transition: all 0.15s ease;
  }

  .chip:hover {
    border-color: var(--border-hover);
    background: var(--chip-bg);
  }

  .chip.selected {
    background: var(--accent);
    color: #ffffff;
    border-color: var(--accent);
    font-weight: 500;
  }

  .chip-icon {
    font-size: 0.9rem;
  }

  .actions {
    display: flex;
    justify-content: flex-end;
    gap: 0.75rem;
    margin-top: 0.5rem;
  }

  .btn-primary {
    background: var(--accent);
    color: #ffffff;
    border: none;
    padding: 0.65rem 1.2rem;
    border-radius: var(--radius-sm);
    font-weight: 600;
    font-size: 0.95rem;
    cursor: pointer;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
  .btn-primary:hover:not(:disabled) {
    filter: brightness(1.1);
  }
  .btn-primary:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .btn-secondary {
    background: var(--surface-soft);
    color: var(--text);
    border: 1px solid var(--border);
    padding: 0.65rem 1rem;
    border-radius: var(--radius-sm);
    font-size: 0.92rem;
    cursor: pointer;
  }
  .btn-secondary:hover:not(:disabled) {
    background: var(--border);
  }

  .progress-box {
    margin-top: 0.5rem;
    padding: 0.75rem 1rem;
    background: var(--surface-raised, rgba(20, 107, 58, 0.08));
    border: 1px solid var(--border);
    border-radius: var(--radius-sm, 8px);
  }

  .progress-labels {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 0.85rem;
    font-weight: 500;
    margin-bottom: 0.5rem;
    color: var(--gator-forest, #146b3a);
  }

  .progress-track {
    position: relative;
    height: 6px;
    background: var(--border, rgba(0, 0, 0, 0.1));
    border-radius: 999px;
    overflow: hidden;
  }

  .progress-track:not(.indeterminate) .progress-fill {
    height: 100%;
    background: var(--gator-forest, #146b3a);
    border-radius: 999px;
    transition: width 0.2s ease;
  }

  .progress-track.indeterminate .progress-fill {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 38%;
    background: var(--gator-forest, #146b3a);
    border-radius: 999px;
    animation: indeterminate-sweep 1.8s cubic-bezier(0.4, 0, 0.2, 1) infinite;
  }

  @keyframes indeterminate-sweep {
    0% {
      left: -38%;
    }
    100% {
      left: 100%;
    }
  }

  .error-banner {
    background: var(--error-bg);
    color: var(--error);
    padding: 0.6rem 0.9rem;
    border-radius: var(--radius-sm);
    font-size: 0.88rem;
  }

  .ok-banner {
    background: var(--ok-bg);
    color: var(--ok);
    padding: 0.6rem 0.9rem;
    border-radius: var(--radius-sm);
    font-size: 0.88rem;
    font-weight: 500;
  }

  .spinner {
    display: inline-block;
    width: 1rem;
    height: 1rem;
    border: 2px solid rgba(255, 255, 255, 0.3);
    border-radius: 50%;
    border-top-color: #ffffff;
    animation: spin 0.8s linear infinite;
  }

  @keyframes spin {
    to { transform: rotate(360deg); }
  }

  /* Results view */
  .results-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid var(--border);
    padding-bottom: 0.6rem;
  }

  .results-sub {
    font-size: 0.82rem;
    color: var(--muted);
    margin-left: 0.5rem;
  }

  .quick-select {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }

  .link-btn {
    background: none;
    border: none;
    padding: 0;
    color: var(--accent);
    font-size: 0.82rem;
    cursor: pointer;
  }
  .link-btn:hover {
    text-decoration: underline;
  }

  .sep {
    color: var(--muted);
    font-size: 0.8rem;
  }

  .feed-candidates {
    display: flex;
    flex-direction: column;
    gap: 0.65rem;
    max-height: 48vh;
    overflow-y: auto;
    padding-right: 0.25rem;
  }

  .candidate-card {
    display: flex;
    gap: 0.8rem;
    padding: 0.8rem 0.9rem;
    background: var(--surface-soft);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    cursor: pointer;
    transition: all 0.15s ease;
  }

  .candidate-card:hover {
    border-color: var(--border-hover);
  }

  .candidate-card.checked {
    border-color: var(--accent);
    background: var(--chip-bg);
  }

  .card-check {
    padding-top: 0.15rem;
  }

  .card-check input {
    cursor: pointer;
    accent-color: var(--accent);
    width: 1.1rem;
    height: 1.1rem;
  }

  .card-content {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }

  .card-top {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .card-meta-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
    align-items: center;
  }

  .badge {
    font-size: 0.72rem;
    font-weight: 600;
    padding: 0.12rem 0.45rem;
    border-radius: var(--radius-pill);
    display: inline-flex;
    align-items: center;
    gap: 0.2rem;
  }

  .badge-free {
    background: rgba(34, 197, 94, 0.12);
    color: #16a34a;
    border: 1px solid rgba(34, 197, 94, 0.3);
  }

  .badge-excerpt {
    background: rgba(234, 179, 8, 0.12);
    color: #ca8a04;
    border: 1px solid rgba(234, 179, 8, 0.3);
  }

  .badge-paywall {
    background: rgba(239, 68, 68, 0.12);
    color: #dc2626;
    border: 1px solid rgba(239, 68, 68, 0.3);
  }

  .badge-scope {
    background: var(--surface);
    color: var(--text-secondary);
    border: 1px solid var(--border);
  }

  .favicon {
    width: 1.1rem;
    height: 1.1rem;
    border-radius: 3px;
    flex-shrink: 0;
  }

  .card-title {
    margin: 0;
    font-size: 0.95rem;
    font-weight: 600;
    color: var(--text);
  }

  .card-desc {
    margin: 0;
    font-size: 0.84rem;
    color: var(--text-secondary);
    line-height: 1.35;
  }

  .card-reason {
    margin-top: 0.15rem;
  }

  .reason-pill {
    font-size: 0.76rem;
    background: var(--ok-bg);
    color: var(--ok);
    padding: 0.15rem 0.55rem;
    border-radius: var(--radius-pill);
    font-weight: 500;
  }

  .card-url {
    font-size: 0.74rem;
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    margin-top: 0.15rem;
  }

  .card-url code {
    font-family: monospace;
    opacity: 0.85;
  }

  .card-samples-toggle {
    margin-top: 0.2rem;
  }

  .preview-btn {
    background: none;
    border: none;
    padding: 0.2rem 0;
    color: var(--gator-forest, #146b3a);
    font-size: 0.78rem;
    font-weight: 500;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
  }
  .preview-btn:hover {
    text-decoration: underline;
  }

  .preview-btn .chevron {
    font-size: 0.65rem;
  }

  .card-samples-list {
    margin-top: 0.35rem;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }

  .sample-item {
    display: flex;
    align-items: flex-start;
    gap: 0.4rem;
    padding: 0.35rem 0.5rem;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm, 6px);
  }

  .sample-icon {
    font-size: 0.75rem;
    margin-top: 0.1rem;
    opacity: 0.7;
  }

  .sample-text {
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
    min-width: 0;
  }

  .sample-title {
    font-size: 0.78rem;
    font-weight: 500;
    color: var(--text);
    line-height: 1.3;
  }

  .sample-date {
    font-size: 0.7rem;
    color: var(--muted);
  }

  .results-actions {
    margin-top: 0.4rem;
  }

  @media (max-width: 600px) {
    .modal {
      width: 95vw;
      max-height: 90vh;
    }
  }
</style>
