import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  compareRadar,
  declutterLabels,
  facingAngles,
  groupCss,
  hslToRgb,
  hueFromPosition,
  radarStateBadges,
  sortRadar,
  tintHue,
  topNFlags,
  HUE_MAX,
  HUE_MIN
} from './constellation.ts';

const radar = (id: number, values: Record<string, unknown> = {}) => ({
  id,
  label: `Topic ${id}`,
  story_count: 1,
  unread_count: 0,
  recent_count: 0,
  last_story_at: '2026-01-01T00:00:00+00:00',
  ...values
});

test('hue follows azimuth and stays in the green→violet range', () => {
  const back = hueFromPosition([0, 0, -1]);
  const front = hueFromPosition([0, 0, 1]);
  assert.ok(Math.abs(front - (HUE_MIN + HUE_MAX) / 2) < 1e-9);
  assert.ok(back >= HUE_MIN && back <= HUE_MAX);
  assert.ok(Math.abs(hueFromPosition([0.5, 0.9, 1]) - hueFromPosition([0.51, -0.9, 1])) < 2);
  assert.ok(hueFromPosition([1, 0, 0]) > front);
});

test('hsl conversion', () => {
  assert.deepEqual(hslToRgb(0, 1, 0.5).map(Math.round), [255, 0, 0]);
  assert.deepEqual(hslToRgb(120, 1, 0.5).map(Math.round), [0, 255, 0]);
  assert.deepEqual(hslToRgb(240, 1, 0.5).map(Math.round), [0, 0, 255]);
  assert.deepEqual(hslToRgb(60, 1, 0.5).map(Math.round), [255, 255, 0]);
  assert.deepEqual(hslToRgb(180, 1, 0.5).map(Math.round), [0, 255, 255]);
  assert.deepEqual(hslToRgb(300, 1, 0.5).map(Math.round), [255, 0, 255]);
  assert.deepEqual(hslToRgb(-60, 1, 0.5).map(Math.round), [255, 0, 255]);
});

test('topNFlags keeps the biggest scores, ties by order', () => {
  assert.deepEqual(topNFlags([0.1, 0.9, 0.5, 0.5], 2), [false, true, true, false]);
  assert.deepEqual(topNFlags([1, 2], 5), [true, true]);
  assert.deepEqual(topNFlags([1, 2], 0), [false, false]);
});

test('declutter drops overlapping smaller labels, forced always shown', () => {
  const box = (id: number, score: number, x: number, force = false) => ({ id, score, x, y: 0, w: 50, h: 10, force });
  const shown = declutterLabels([box(1, 0.2, 0), box(2, 0.9, 30), box(3, 0.5, 200)]);
  assert.deepEqual([...shown].sort(), [2, 3]);
  const forced = declutterLabels([box(1, 0.2, 0, true), box(2, 0.9, 30)]);
  assert.deepEqual([...forced].sort(), [1]);
  assert.deepEqual([...declutterLabels([box(1, 0.9, 0, true), box(2, 0.1, 10, true)])].sort(), [1, 2]);
});

test('facingAngles centres the point on the view axis', () => {
  const pos: [number, number, number] = [0.6, 0.4, -0.5];
  const { yaw, pitch } = facingAngles(pos, 10);
  const [x, y, z] = pos;
  const x1 = x * Math.cos(yaw) + z * Math.sin(yaw);
  const z1 = -x * Math.sin(yaw) + z * Math.cos(yaw);
  const y2 = y * Math.cos(pitch) - z1 * Math.sin(pitch);
  assert.ok(Math.abs(x1) < 1e-9 && Math.abs(y2) < 1e-9 && z1 > 0);
  assert.ok(Math.abs(yaw - 10) <= Math.PI);
});

test('group colours and in-group tint stay near the group hue', () => {
  assert.equal(groupCss(137), 'hsl(137, 65%, 55%)');
  assert.equal(groupCss(-10), 'hsl(350, 65%, 55%)');
  const positions: [number, number, number][] = [[0, 0, 1], [1, 0, 0], [0, 0, -1], [-1, 0, 0]];
  for (const pos of positions) {
    const h = tintHue(200, pos);
    assert.ok(Math.abs(h - 200) <= 18 + 1e-9, String(h));
  }
  assert.ok(tintHue(5, [1, 0, 0]) >= 0 && tintHue(355, [-1, 0, -0.1]) < 360);
});

test('Radar priority is unread, recent activity, volume, last update, label, then id', () => {
  const items = [
    radar(6, { label: 'Zulu', unread_count: 1, recent_count: 10, story_count: 20 }),
    radar(5, { label: 'Alpha', unread_count: 2 }),
    radar(4, { label: 'Beta', unread_count: 1, recent_count: 11, story_count: 30 }),
    radar(3, { label: 'beta', unread_count: 1, recent_count: 11, story_count: 30 }),
    radar(2, { label: 'beta', unread_count: 1, recent_count: 11, story_count: 30 }),
    radar(1, { label: 'Older', unread_count: 1, recent_count: 11, story_count: 30,
      last_story_at: '2025-01-01T00:00:00+00:00' })
  ];

  assert.deepEqual(sortRadar(items).map(({ id }) => id), [5, 2, 3, 4, 1, 6]);
  assert.ok(compareRadar(items[3], items[2]) < 0);
});

test('Radar badges stay separate and zero-rule state has no badge or counter fallback', () => {
  assert.deepEqual(radarStateBadges({}), []);
  assert.deepEqual(radarStateBadges({ rule: { mode: 'follow' } }), ['follow']);
  assert.deepEqual(
    radarStateBadges({ followed_topic_count: 3, muted_topic_count: 2 }),
    ['follow', 'mute']
  );
});

test('primary Radar surfaces use labelled counts and no primary/covered metrics', () => {
  const files = [
    '../routes/ai/+page.svelte',
    './components/TopicSheet.svelte',
    './components/GroupSheet.svelte'
  ].map((path) => readFileSync(new URL(path, import.meta.url), 'utf8'));
  const source = files.join('\n');

  assert.ok(source.includes("topics.storyCount"));
  assert.ok(source.includes("topics.unreadCount"));
  assert.ok(!source.includes('topics.primaryCount'));
  assert.ok(!source.includes('topics.coveredCount'));
  assert.ok(!source.includes('covered_unread_count'));
  assert.ok(!source.includes('followedTopics'));
  assert.ok(!source.includes('mutedTopics'));
});
