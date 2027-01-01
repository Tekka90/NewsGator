<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '#lib/api';
  import type { TrendingResponse, TrendingWord } from '#lib/types';
  import { t } from '#lib/i18n';

  const WINDOWS = [1, 3, 7];
  let days = $state(3);
  let mode = $state<'unigrams' | 'bigrams'>('unigrams');
  let data = $state<TrendingResponse | null>(null);
  let loading = $state(true);
  let error = $state('');
  let expanded = $state<string | null>(null);

  async function load(d: number) {
    loading = true;
    error = '';
    try {
      data = await api.trending.list(d);
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    void load(days);
  });

  function pickWindow(d: number) {
    days = d;
    void load(d);
  }

  let words = $derived<TrendingWord[]>(
    data ? (mode === 'unigrams' ? data.unigrams : data.bigrams) : []
  );

  function windowLabel(d: number): string {
    return d === 1 ? $t('trending.d1') : d === 3 ? $t('trending.d3') : $t('trending.d7');
  }
</script>

<h1>{$t('trending.title')}</h1>
<p class="hint">{$t('trending.hint')}</p>

<div class="card controls">
  <span class="label">{$t('trending.window')}</span>
  {#each WINDOWS as d}
    <button class:active={days === d} onclick={() => pickWindow(d)}>{windowLabel(d)}</button>
  {/each}
  <span class="spacer"></span>
  <button class:active={mode === 'unigrams'} onclick={() => (mode = 'unigrams')}>
    {$t('trending.words')}
  </button>
  <button class:active={mode === 'bigrams'} onclick={() => (mode = 'bigrams')}>
    {$t('trending.pairs')}
  </button>
</div>

{#if loading}
  <p class="hint">{$t('trending.loading')}</p>
{:else if error}
  <p class="error">{error}</p>
{:else if words.length === 0}
  <p class="hint">{$t('trending.empty')}</p>
{:else}
  <div class="tablewrap">
    <table>
      <thead>
        <tr>
          <th>#</th>
          <th>{$t('trending.term')}</th>
          <th>{$t('trending.mentions')}</th>
          <th>{$t('trending.change')}</th>
          <th>{$t('trending.articles')}</th>
        </tr>
      </thead>
      <tbody>
        {#each words as w, i}
          <tr
            class="row"
            class:open={expanded === w.term}
            onclick={() => (expanded = expanded === w.term ? null : w.term)}
          >
            <td class="rank">{i + 1}</td>
            <td class="term">{w.term}</td>
            <td>{w.count}</td>
            <td class="delta {w.delta > 0 ? 'up' : w.delta < 0 ? 'down' : 'flat'}">
              {w.delta > 0 ? '▲ +' + w.delta : w.delta < 0 ? '▼ ' + w.delta : '▬ 0'}
            </td>
            <td>{w.articles}</td>
          </tr>
          {#if expanded === w.term}
            <tr class="samplesrow">
              <td></td>
              <td colspan="4">
                <ul>
                  {#each w.samples as s}
                    {#if s.story_id !== null}
                      <li><a href="/stories/{s.story_id}">{s.title}</a></li>
                    {:else}
                      <li>
                        <a href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a>
                      </li>
                    {/if}
                  {/each}
                </ul>
              </td>
            </tr>
          {/if}
        {/each}
      </tbody>
    </table>
  </div>
{/if}

<style>
  h1 { margin-bottom: 0.2rem; }
  .hint { color: var(--muted); font-size: 0.9rem; margin-top: 0; }
  .error { color: var(--error, #c33); }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 0.6rem 0.8rem;
    box-shadow: var(--gator-shadow-card);
  }
  .controls {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: wrap;
    margin: 0.8rem 0;
  }
  .label { color: var(--muted); font-size: 0.88rem; font-weight: 600; }
  .spacer { flex: 1; }
  button {
    padding: 0.3rem 0.7rem;
    border-radius: 6px;
    font: inherit;
    font-size: 0.85rem;
    cursor: pointer;
    background: var(--surface-soft);
    color: var(--text);
    border: 1px solid var(--border);
  }
  button.active {
    background: var(--gator-forest);
    color: #fff;
    border-color: var(--gator-forest);
  }
  /* the table is wider than a phone screen — scroll it horizontally */
  .tablewrap { overflow-x: auto; -webkit-overflow-scrolling: touch; }
  table { width: 100%; min-width: 30rem; border-collapse: collapse; font-size: 0.9rem; }
  th {
    text-align: left;
    color: var(--muted);
    font-weight: 600;
    font-size: 0.8em;
    padding: 0.25rem 0.5rem;
  }
  td { padding: 0.35rem 0.5rem; border-top: 1px solid var(--border); vertical-align: middle; }
  .row { cursor: pointer; }
  .row:hover, .row.open { background: var(--surface-soft); }
  .rank { color: var(--faint); width: 2.2rem; }
  .term { font-weight: 600; }
  .delta { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .delta.up { color: var(--gator-forest); font-weight: 600; }
  .delta.down { color: #c33; }
  .delta.flat { color: var(--faint); }
  .samplesrow td { background: var(--surface-soft); }
  .samplesrow ul { margin: 0.2rem 0; padding-left: 1.1rem; color: var(--text-secondary); }
  .samplesrow li { margin: 0.15rem 0; }
  .samplesrow a { color: inherit; }
</style>