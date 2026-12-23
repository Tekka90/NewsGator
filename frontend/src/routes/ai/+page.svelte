<script lang="ts">
  import { SvelteMap } from 'svelte/reactivity';
  import { resolve } from '$app/paths';
  import { onMount } from 'svelte';
  import { api } from '#lib/api';
  import { t } from '#lib/i18n';
  import TopicSheet from '#lib/components/TopicSheet.svelte';
  import { removeRuleAsking } from '#lib/ruleRemoval';
  import GroupSheet from '#lib/components/GroupSheet.svelte';
  import type { Topic, TopicGroup, TopicMode } from '#lib/types';
  import {
    GROUP_LIGHT,
    GROUP_SAT,
    declutterLabels,
    distance3,
    facingAngles,
    groupCss,
    hslToRgb,
    hueFromPosition,
    radarStateBadges,
    sortRadar,
    tintHue,
    topNFlags,
    type LabelBox
  } from '#lib/constellation';

  type View = 'mix' | 'volume' | 'unread' | 'recent';
  const VIEWS: View[] = ['mix', 'volume', 'unread', 'recent'];
  const LONG_PRESS_MS = 500;
  const AUTO_ROTATE = 0.07; // rad/s
  const CAMERA = 3; // perspective distance (unit sphere radius = 1)
  const TOP_STARS = 20;
  const NEIGHBOURHOOD = 1.2; // scene units kept bright around the focused star
  const DIM_ALPHA = 0.15;
  const FOCUS_ZOOM = 1.5;
  const DECLUTTER_MS = 200;

  const DOUBLE_TAP_MS = 350;

  // Rendering/interaction tuning of the constellation canvas.
  const BYTE_MASK = 255;
  const RGB_RED_SHIFT = 16;
  const RGB_GREEN_SHIFT = 8;
  const FOREST_HEX = 0x146b3a;
  const FOREST_DARK_HEX = 0x0b3d2a;
  const LEAF_HEX = 0x49a85a;
  const GOLD_HEX = 0xf2b827;
  const PAPER_HEX = 0xf8f7f1;
  const MUTED_CORE_HEX = 0x5a645e;
  const SCORE_WEIGHTS = { volume: 0.4, unread: 0.35, recent: 0.25 };
  const SCORE_EPSILON = 1e-6;
  const FULL_RADIUS = { base: 5, range: 21 };
  const SMALL_RADIUS = 2.5;
  const PHASE_STEP = 1.7;
  const NEVER_MS = -1e9;
  const TOAST_MS = 2600;
  const INITIAL_YAW = 0.6;
  const INITIAL_PITCH = -0.25;
  const MAX_PITCH = 1.3;
  const MIN_ZOOM = 0.5;
  const MAX_ZOOM = 3;
  const BACKDROP = { radius: 0.75, innerMix: 0.18, midStop: 0.55, midDarken: 0.55, outerDarken: 0.88 };
  const STAR_FIELD = {
    count: 140,
    seed: 7,
    lcgMultiplier: 16807,
    lcgModulus: 2147483647,
    minSize: 0.4,
    sizeRange: 1.1,
    phaseRange: 6.3,
    twinkleMs: 1100,
    reducedTwinkle: 0.6,
    twinkleBase: 0.5,
    twinkleAmplitude: 0.5,
    alphaBase: 0.12,
    alphaGain: 0.35,
    parallaxX: 14,
    parallaxY: 10,
    pixelScale: 1.3
  };
  const SCENE = { unitRatio: 0.62, referenceSize: 700, easeRate: 6 };
  const LABEL = {
    minFont: 10,
    maxFont: 18,
    fontRadiusFactor: 0.28,
    minFontScale: 0.85,
    maxFontScale: 1.25,
    minDim: 0.5,
    offsetX: 4,
    radiusOffset: 1.5,
    minDepth: 0.35,
    depthBase: 0.45,
    focusFactor: 0.95,
    muteFade: 0.55,
    minAlpha: 0.03,
    shadowAlpha: 0.7,
    shadowBlur: 4,
    followTint: 0.6
  };
  const NODE = {
    pulseMs: 700,
    pulseAmplitude: 0.05,
    smallDim: 0.55,
    depthAlphaBase: 0.45,
    depthAlphaGain: 0.55,
    glowFull: 1.3,
    glowLit: 0.35,
    glowSmall: 1.2,
    glowInner: 0.9,
    glowAlphaBase: 0.15,
    glowAlphaGain: 0.7,
    glowStrength: 0.45,
    groupSaturation: 0.62,
    groupLightness: 0.52,
    coreWhiteMix: 0.35,
    coreMuteMix: 0.6,
    coreFollowMix: 0.35,
    bodyMix: 0.2,
    highlightOffset: 0.3,
    rimAlphaBase: 0.55,
    rimAlphaGain: 0.45,
    followEpsilon: 0.02
  };
  const MANUAL_RING = {
    dash: 0.28,
    gap: 0.2,
    minDash: 2,
    alpha: 0.85,
    muteFade: 0.5,
    minWidth: 1.2,
    widthRatio: 0.1,
    radius: 1.55,
    followRadius: 1.9
  };
  const FOLLOW_RING = { alpha: 0.9, minWidth: 1.5, widthRatio: 0.14, radius: 1.45 };
  const HIT = { radiusFactor: 1.3, fullMin: 14, smallMin: 10 };
  const GESTURE = {
    dragThreshold: 6,
    rotateSpeed: 0.006,
    inertiaPerSecond: 60,
    wheelSpeed: 0.0015,
    longTapGuardMs: 400
  };
  const FRAME = {
    maxDt: 0.1,
    maxStepMs: 1000,
    focusEase: 5,
    focusEpsilon: 0.002,
    minSpin: 0.01,
    spinDamping: 3,
    idleMs: 1500,
    radiusEpsilon: 0.02,
    stateEpsilon: 0.01,
    labelEpsilon: 0.02
  };

  // A star is a topic, or a topic group (galaxy) dressed as one so both levels share the canvas.
  type Star = Topic & { group?: TopicGroup };
  type Level = 'groups' | 'flat' | 'manual' | number; // flat = server without topic groups

  type RGB = [number, number, number];
  interface Node {
    topic: Star;
    pos: [number, number, number];
    r: number;
    rTarget: number;
    mute: number;
    follow: number;
    phase: number;
    score: number;
    full: boolean;
    hue: number;
    dim: number;
    labelA: number;
    // projection cache (last frame)
    sx: number;
    sy: number;
    sr: number;
    depth: number;
  }
  interface Palette {
    forest: RGB;
    forestDark: RGB;
    leaf: RGB;
    gold: RGB;
    paper: RGB;
  }

  let topics = $state<Star[]>([]);
  let level = $state<Level>('groups');
  let groups = $state<TopicGroup[]>([]);
  let selectedGroup = $state<TopicGroup | null>(null);
  let loading = $state(true);
  let view = $state<View>('mix');
  let ruleFilter = $state<'all' | 'follow' | 'mute'>('all');
  let selected = $state<Topic | null>(null);
  let focused = $state<Star | null>(null);
  let showAll = $state(false);
  let ranked = $state<Star[]>([]);
  let listOpen = $state(false);
  let hiddenCount = $state(0);
  let manualCount = $state(0);
  let toast = $state('');
  let addQuery = $state('');
  let addMode = $state<TopicMode>('follow');
  let addDuration = $state<'7d' | '30d' | 'forever'>('forever');
  let adding = $state(false);
  let addError = $state('');
  const ADD_DURATIONS = ['7d', '30d', 'forever'] as const;
  const ADD_ERRORS = ['invalid_length', 'too_many', 'embedding_failed'];
  const currentGroup = $derived(typeof level === 'number' ? groups.find((g) => g.id === level) : undefined);
  const atGroups = () => level === 'groups';
  let wrap: HTMLDivElement;
  let canvas: HTMLCanvasElement;

  let nodes: Node[] = [];
  let palette: Palette | null = null;
  let reduced = false;
  let toastTimer: ReturnType<typeof setTimeout> | undefined;

  const rgbOf = (n: number): RGB => [
    (n >> RGB_RED_SHIFT) & BYTE_MASK,
    (n >> RGB_GREEN_SHIFT) & BYTE_MASK,
    n & BYTE_MASK
  ];
  const hex = (v: string, fallback: RGB): RGB => {
    const m = /^#?([0-9a-f]{6})$/i.exec(v.trim());
    if (!m) return fallback;
    const n = parseInt(m[1], 16);
    return rgbOf(n);
  };
  const rgba = (c: RGB, a: number) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a))})`;
  const mix = (a: RGB, b: RGB, k: number): RGB => [
    a[0] + (b[0] - a[0]) * k,
    a[1] + (b[1] - a[1]) * k,
    a[2] + (b[2] - a[2]) * k
  ];

  function readPalette() {
    const cs = getComputedStyle(document.documentElement);
    const g = (name: string, fb: RGB) => hex(cs.getPropertyValue(name), fb);
    palette = {
      forest: g('--gator-forest', rgbOf(FOREST_HEX)),
      forestDark: g('--gator-forest-dark', rgbOf(FOREST_DARK_HEX)),
      leaf: g('--gator-leaf', rgbOf(LEAF_HEX)),
      gold: g('--gator-gold', rgbOf(GOLD_HEX)),
      paper: g('--gator-paper', rgbOf(PAPER_HEX))
    };
  }

  // --- scoring ---
  function scores(list: Star[], v: View): number[] {
    if (atGroups()) {
      const top = Math.max(1, ...list.map((x) => x.story_count));
      return list.map((x) => x.story_count / top);
    }
    const max = (f: (x: Topic) => number) => Math.max(1, ...list.map(f));
    const mS = max((x) => x.story_count);
    const mU = max((x) => x.unread_count);
    const mR = max((x) => x.recent_count);
    return list.map((x) => {
      if (v === 'volume') return x.story_count / mS;
      if (v === 'unread') return x.unread_count / mU;
      if (v === 'recent') return x.recent_count / mR;
      return (
        SCORE_WEIGHTS.volume * (x.story_count / mS) +
        SCORE_WEIGHTS.unread * (x.unread_count / mU) +
        SCORE_WEIGHTS.recent * (x.recent_count / mR)
      );
    });
  }

  function applyView() {
    const sc = scores(topics, view);
    const top = Math.max(SCORE_EPSILON, ...sc);
    const flags = topNFlags(sc, TOP_STARS);
    nodes.forEach((n, i) => {
      n.score = sc[i];
      n.full = showAll || atGroups() || flags[i];
      // normalised so the biggest topic of the current view is always the largest
      n.rTarget = n.full ? FULL_RADIUS.base + FULL_RADIUS.range * Math.sqrt(sc[i] / top) : SMALL_RADIUS;
    });
    ranked = sortRadar(nodes.map((n) => n.topic));
    needsDraw = true;
  }

  const groupStar = (g: TopicGroup): Star => ({
    id: g.id,
    label: g.label,
    description: g.description,
    story_count: g.story_count,
    source_count: g.topic_count,
    unread_count: g.unread_count,
    recent_count: g.recent_count ?? 0,
    last_story_at: g.last_story_at ?? null,
    rule: g.rule ? { id: g.rule.id, mode: g.rule.mode } : null,
    position: g.position,
    group: g,
    followed_topic_count: g.followed_topic_count,
    muted_topic_count: g.muted_topic_count
  });

  function hueOf(tp: Star, p: [number, number, number]): number {
    if (tp.group) return tp.group.hue;
    return currentGroup ? tintHue(currentGroup.hue, p) : hueFromPosition(p);
  }

  function syncNodes() {
    const old = new Map(nodes.map((n) => [n.topic.id, n]));
    nodes = topics.map((tp, i) => {
      const prev = old.get(tp.id);
      const p = tp.position ?? [0, 0, 0];
      if (prev) {
        prev.topic = tp;
        prev.pos = p;
        prev.hue = hueOf(tp, p);
        return prev;
      }
      return {
        topic: tp,
        pos: p,
        r: 5,
        rTarget: 5,
        mute: tp.rule?.mode === 'mute' ? 1 : 0,
        follow: tp.rule?.mode === 'follow' ? 1 : 0,
        phase: i * PHASE_STEP,
        score: 0,
        full: true,
        hue: hueOf(tp, p),
        dim: 1,
        labelA: 0,
        sx: 0,
        sy: 0,
        sr: 0,
        depth: 0
      };
    });
    applyView();
  }

  const stateOf = (tp: Star) => (tp.rule?.mode === 'mute' ? 'muted' : tp.rule?.mode === 'follow' ? 'followed' : 'active');
  const stateBadges = (tp: Star) => radarStateBadges(tp);
  const stateText = (tp: Star) => {
    const badges = stateBadges(tp);
    return badges.length
      ? badges.map((mode) => $t(mode === 'follow' ? 'topics.state_followed' : 'topics.state_muted')).join(', ')
      : $t('topics.state_active');
  };

  async function fetchLevel(lv: Level): Promise<{ stars: Star[]; level: Level }> {
    if (lv === 'groups') {
      groups = await api.topicGroups.list().catch(() => []);
      manualCount = (await api.topics.list(true, { manualOnly: true }).catch(() => [])).length;
      if (groups.length) {
        const selected = groups.filter((group) => {
          if (ruleFilter === 'follow') {
            return group.rule?.mode === 'follow' || (group.followed_topic_count ?? 0) > 0;
          }
          if (ruleFilter === 'mute') {
            return group.rule?.mode === 'mute' || (group.muted_topic_count ?? 0) > 0;
          }
          return true;
        });
        return { stars: selected.map(groupStar), level: lv };
      }
      return { stars: await api.topics.list(true), level: 'flat' }; // server without groups
    }
    if (lv === 'manual') return { stars: await api.topics.list(true, { manualOnly: true }), level: lv };
    if (lv === 'flat') return { stars: await api.topics.list(true), level: lv };
    const children = await api.topics.list(true, { group: lv });
    return {
      stars: ruleFilter === 'all'
        ? children
        : children.filter((topic) => topic.rule?.mode === ruleFilter),
      level: lv
    };
  }

  async function load() {
    const asked = level;
    let found: Star[] = [];
    let landed: Level = asked;
    try {
      const r = await fetchLevel(asked);
      found = r.stars.filter((x) => x.position);
      landed = r.level;
    } catch {
      /* keep the empty result */
    }
    if (level !== asked) return; // the user moved on while this was loading
    level = landed;
    topics = sortRadar(found);
    syncNodes();
    if (focused) focused = topics.find((x) => x.id === focused!.id) ?? null;
    loading = false;
  }

  async function loadHidden() {
    try {
      hiddenCount = (await api.stories.counts()).ignored ?? 0;
    } catch {
      hiddenCount = 0;
    }
  }

  function enterLevel(next: Level) {
    level = next;
    focused = null;
    selected = null;
    selectedGroup = null;
    focusAnim = null;
    nodes = [];
    topics = [];
    ranked = [];
    loading = true;
    showAll = false;
    zoom = 1;
    shownLabels = new Set();
    lastDeclutter = NEVER_MS;
    needsDraw = true;
    void load();
  }

  const zoomIntoGroup = (g: TopicGroup) => enterLevel(g.id);
  const openDetails = (s: Star) => {
    if (s.group) selectedGroup = s.group;
    else selected = s;
  };

  async function changed() {
    await Promise.all([load(), loadHidden()]);
  }

  function say(msg: string) {
    toast = msg;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toast = ''), TOAST_MS);
  }

  async function addTopic(e: Event) {
    e.preventDefault();
    const q = addQuery.trim();
    if (!q || adding) return;
    adding = true;
    addError = '';
    try {
      await api.topics.createManual(q, addMode, addDuration);
      addQuery = '';
      await changed();
    } catch (err) {
      const m = err instanceof Error ? err.message : '';
      addError = ADD_ERRORS.includes(m) ? $t('topics.err_' + m) : m || $t('topics.error');
    } finally {
      adding = false;
    }
  }

  async function quickToggle(tp: Star) {
    try {
      if (tp.group) {
        if (tp.rule) {
          if (await removeRuleAsking(tp.rule.id)) say($t('topics.toastReset', { label: tp.label }));
        } else {
          await api.topicGroups.createRule(tp.group.id, 'mute', 'fade');
          say($t('topics.toastMuted', { label: tp.label }));
        }
      } else if (tp.manual && tp.rule) {
        const next: TopicMode = tp.rule.mode === 'mute' ? 'follow' : 'mute';
        await api.topics.updateRule(tp.rule.id, next);
        say($t(next === 'mute' ? 'topics.toastMuted' : 'topics.toastFollowed', { label: tp.label }));
      } else if (tp.rule) {
        if (await removeRuleAsking(tp.rule.id)) say($t('topics.toastReset', { label: tp.label }));
      } else {
        await api.topics.createRule(tp.id, 'mute', 'fade');
        say($t('topics.toastMuted', { label: tp.label }));
      }
      await changed();
    } catch (e) {
      say(e instanceof Error ? e.message : $t('topics.error'));
    }
  }

  // --- view switcher (radiogroup, roving tabindex) ---
  function pickView(v: View) {
    view = v;
    applyView();
  }
  function onSegKey(e: KeyboardEvent) {
    const dir = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
    if (!dir) return;
    e.preventDefault();
    const next = VIEWS[(VIEWS.indexOf(view) + dir + VIEWS.length) % VIEWS.length];
    pickView(next);
    (e.currentTarget as HTMLElement).querySelector<HTMLElement>(`[data-view="${next}"]`)?.focus();
  }

  // --- 3D state ---
  let yaw = INITIAL_YAW;
  let pitch = INITIAL_PITCH;
  let vYaw = 0;
  let zoom = 1;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let lastInteract = 0;
  let needsDraw = true;
  let focusAnim: { yaw: number; pitch: number; zoom: number } | null = null;
  let shownLabels = new Set<number>();
  let lastDeclutter = NEVER_MS;
  let stars: { x: number; y: number; s: number; p: number }[] = [];

  interface Rotation {
    cy: number;
    sy: number;
    cp: number;
    sp: number;
  }

  function project(n: Node, rot: Rotation, unit: number) {
    const [x, y, z] = n.pos;
    const x1 = x * rot.cy + z * rot.sy;
    const z1 = -x * rot.sy + z * rot.cy;
    const y2 = y * rot.cp - z1 * rot.sp;
    const z2 = y * rot.sp + z1 * rot.cp;
    const f = CAMERA / (CAMERA - z2);
    return { sx: width / 2 + x1 * unit * f, sy: height / 2 + y2 * unit * f, f, z: z2 };
  }

  function drawBackdrop(ctx: CanvasRenderingContext2D, p: Palette, now: number) {
    const bg = ctx.createRadialGradient(
      width / 2,
      height / 2,
      0,
      width / 2,
      height / 2,
      Math.max(width, height) * BACKDROP.radius
    );
    bg.addColorStop(0, rgba(mix(p.forestDark, p.forest, BACKDROP.innerMix), 1));
    bg.addColorStop(BACKDROP.midStop, rgba(mix(p.forestDark, [0, 0, 0], BACKDROP.midDarken), 1));
    bg.addColorStop(1, rgba(mix(p.forestDark, [0, 0, 0], BACKDROP.outerDarken), 1));
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, width, height);

    const F = STAR_FIELD;
    for (const s of stars) {
      const tw = reduced
        ? F.reducedTwinkle
        : F.twinkleBase + F.twinkleAmplitude * Math.sin(now / F.twinkleMs + s.p);
      ctx.fillStyle = rgba(p.paper, F.alphaBase + F.alphaGain * tw * s.s);
      const x = (((s.x * width - yaw * F.parallaxX * s.s) % width) + width) % width;
      ctx.fillRect(x, s.y * height - pitch * F.parallaxY * s.s, s.s * F.pixelScale, s.s * F.pixelScale);
    }
  }

  function updateNodes(focusNode: Node | undefined, k: number, rot: Rotation, unit: number, scale: number) {
    for (const n of nodes) {
      const mt = n.topic.rule?.mode === 'mute' ? 1 : 0;
      const ft = n.topic.rule?.mode === 'follow' ? 1 : 0;
      n.r += (n.rTarget - n.r) * k;
      n.mute += (mt - n.mute) * k;
      n.follow += (ft - n.follow) * k;
      const dimT = focusNode && distance3(n.pos, focusNode.pos) > NEIGHBOURHOOD ? DIM_ALPHA : 1;
      n.dim = reduced ? dimT : n.dim + (dimT - n.dim) * k;
      const pr = project(n, rot, unit);
      n.sx = pr.sx;
      n.sy = pr.sy;
      n.depth = (pr.z + 1) / 2; // 0 far .. 1 near
      n.sr = n.r * scale * pr.f * Math.sqrt(zoom);
    }
  }

  const fontOf = (n: Node, scale: number) =>
    Math.round(
      Math.max(LABEL.minFont, Math.min(LABEL.maxFont, LABEL.minFont + (n.r - FULL_RADIUS.base) * LABEL.fontRadiusFactor)) *
        Math.max(LABEL.minFontScale, Math.min(LABEL.maxFontScale, scale))
    );
  const labelFont = (fs: number) => `600 ${fs}px ui-rounded, ui-sans-serif, system-ui, sans-serif`;

  function declutter(ctx: CanvasRenderingContext2D, focusNode: Node | undefined, scale: number) {
    const boxes: LabelBox[] = [];
    for (const n of nodes) {
      if (!n.full) continue;
      const isFocus = n === focusNode;
      if (!isFocus && n.dim < LABEL.minDim) continue;
      const fs = fontOf(n, scale);
      ctx.font = labelFont(fs);
      boxes.push({
        id: n.topic.id,
        score: n.score,
        x: n.sx + n.sr * LABEL.radiusOffset + LABEL.offsetX,
        y: n.sy - fs / 2,
        w: ctx.measureText(n.topic.label).width,
        h: fs,
        force: isFocus || !!n.topic.group
      });
    }
    shownLabels = declutterLabels(boxes);
  }

  interface Frame {
    ctx: CanvasRenderingContext2D;
    p: Palette;
    now: number;
    k: number;
    scale: number;
    focusNode: Node | undefined;
  }

  function drawOrb({ ctx, p }: Frame, n: Node, R: number, lit: number, depthA: number) {
    const glowR = R * (n.full ? NODE.glowFull + NODE.glowLit * lit : NODE.glowSmall);
    const hue = n.topic.group
      ? hslToRgb(n.hue, GROUP_SAT, GROUP_LIGHT)
      : hslToRgb(n.hue, NODE.groupSaturation, NODE.groupLightness);
    const white: RGB = [BYTE_MASK, BYTE_MASK, BYTE_MASK];
    const muted = rgbOf(MUTED_CORE_HEX);
    const core = mix(mix(white, hue, NODE.coreWhiteMix), mix(p.forestDark, muted, NODE.coreMuteMix), n.mute);
    const halo = mix(hue, p.gold, n.follow);
    const coreC = mix(core, mix(p.gold, white, NODE.coreFollowMix), n.follow);
    const glowA = (NODE.glowAlphaBase + NODE.glowAlphaGain * lit) * depthA;

    // short, faint halo first, then a solid disc with a crisp edge
    const g = ctx.createRadialGradient(n.sx, n.sy, R * NODE.glowInner, n.sx, n.sy, glowR);
    g.addColorStop(0, rgba(halo, glowA * NODE.glowStrength));
    g.addColorStop(1, rgba(halo, 0));
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(n.sx, n.sy, glowR, 0, Math.PI * 2);
    ctx.fill();

    const body = mix(halo, coreC, NODE.bodyMix);
    const hl = R * NODE.highlightOffset;
    const d = ctx.createRadialGradient(n.sx - hl, n.sy - hl, 0, n.sx, n.sy, R);
    d.addColorStop(0, rgba(coreC, depthA));
    d.addColorStop(1, rgba(body, depthA * (NODE.rimAlphaBase + NODE.rimAlphaGain * lit)));
    ctx.fillStyle = d;
    ctx.beginPath();
    ctx.arc(n.sx, n.sy, R, 0, Math.PI * 2);
    ctx.fill();
  }

  function drawRings(ctx: CanvasRenderingContext2D, p: Palette, n: Node, R: number, depthA: number) {
    const M = MANUAL_RING;
    if (n.topic.manual) {
      ctx.save();
      ctx.setLineDash([Math.max(M.minDash, R * M.dash), Math.max(M.minDash, R * M.gap)]);
      ctx.strokeStyle = rgba(p.paper, M.alpha * depthA * (1 - M.muteFade * n.mute));
      ctx.lineWidth = Math.max(M.minWidth, R * M.widthRatio);
      ctx.beginPath();
      ctx.arc(n.sx, n.sy, R * (n.follow > NODE.followEpsilon ? M.followRadius : M.radius), 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    if (n.follow > NODE.followEpsilon) {
      const F = FOLLOW_RING;
      ctx.strokeStyle = rgba(p.gold, F.alpha * n.follow * depthA);
      ctx.lineWidth = Math.max(F.minWidth, R * F.widthRatio);
      ctx.beginPath();
      ctx.arc(n.sx, n.sy, R * F.radius, 0, Math.PI * 2);
      ctx.stroke();
    }
  }

  function drawLabel({ ctx, p, k, scale, focusNode }: Frame, n: Node, R: number) {
    const isFocus = n === focusNode;
    const wantLabel = n.full && shownLabels.has(n.topic.id);
    n.labelA += ((wantLabel ? 1 : 0) - n.labelA) * (reduced ? 1 : k);
    const depthFade = Math.max(LABEL.minDepth, Math.min(1, LABEL.depthBase + n.depth)) * LABEL.focusFactor;
    let la = n.labelA * (isFocus ? 1 : depthFade);
    la *= (1 - LABEL.muteFade * n.mute) * (isFocus ? 1 : n.dim);
    if (la > LABEL.minAlpha) {
      ctx.font = labelFont(fontOf(n, scale));
      ctx.textBaseline = 'middle';
      ctx.shadowColor = rgba([0, 0, 0], LABEL.shadowAlpha * la);
      ctx.shadowBlur = LABEL.shadowBlur;
      ctx.fillStyle = rgba(mix(p.paper, p.gold, n.follow * LABEL.followTint), la);
      ctx.fillText(n.topic.label, n.sx + R * LABEL.radiusOffset + LABEL.offsetX, n.sy);
      ctx.shadowBlur = 0;
    }
  }

  function drawNode(frame: Frame, n: Node) {
    const { ctx, p, now } = frame;
    const pulse = reduced ? 1 : 1 + NODE.pulseAmplitude * Math.sin(now / NODE.pulseMs + n.phase) * (1 - n.mute);
    const lit = 1 - n.mute;
    const R = n.sr * pulse;
    const smallF = n.full ? 1 : NODE.smallDim; // unlabelled dots stay dim
    const depthA = (NODE.depthAlphaBase + NODE.depthAlphaGain * n.depth) * n.dim * smallF;
    drawOrb(frame, n, R, lit, depthA);
    drawRings(ctx, p, n, R, depthA);
    drawLabel(frame, n, R);
  }

  function draw(now: number, dt: number) {
    if (!palette || !width) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const p = palette;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    drawBackdrop(ctx, p, now);

    const unit = (Math.min(width, height) / 2) * SCENE.unitRatio * zoom;
    const scale = Math.min(width, height) / SCENE.referenceSize;
    const rot: Rotation = { cy: Math.cos(yaw), sy: Math.sin(yaw), cp: Math.cos(pitch), sp: Math.sin(pitch) };
    const k = 1 - Math.exp(-dt * SCENE.easeRate);
    const focusNode = focused ? nodes.find((x) => x.topic.id === focused!.id) : undefined;

    updateNodes(focusNode, k, rot, unit, scale);
    const order = [...nodes].sort((a, b) => a.depth - b.depth);

    if (now - lastDeclutter > DECLUTTER_MS) {
      lastDeclutter = now;
      declutter(ctx, focusNode, scale);
    }

    const frame: Frame = { ctx, p, now, k, scale, focusNode };
    for (const n of order) drawNode(frame, n);
  }

  function hit(x: number, y: number): Node | null {
    let best: Node | null = null;
    for (const n of nodes) {
      const rad = Math.max(n.sr * HIT.radiusFactor, n.full ? HIT.fullMin : HIT.smallMin);
      if (Math.hypot(n.sx - x, n.sy - y) <= rad && (!best || n.depth > best.depth)) best = n;
    }
    return best;
  }

  function focusTopic(tp: Star) {
    const n = nodes.find((x) => x.topic.id === tp.id);
    focused = tp;
    if (!n) return;
    const a = facingAngles(n.pos, yaw);
    vYaw = 0;
    if (reduced) {
      yaw = a.yaw;
      pitch = a.pitch;
      zoom = FOCUS_ZOOM;
      focusAnim = null;
    } else {
      focusAnim = { ...a, zoom: FOCUS_ZOOM };
    }
    lastInteract = performance.now();
    needsDraw = true;
  }
  function clearFocus() {
    focused = null;
    focusAnim = null;
    lastInteract = performance.now();
    needsDraw = true;
  }

  onMount(() => {
    readPalette();
    const mq = matchMedia('(prefers-reduced-motion: reduce)');
    const onMq = () => {
      reduced = mq.matches;
      needsDraw = true;
    };
    onMq();
    mq.addEventListener('change', onMq);

    let seed = STAR_FIELD.seed;
    const rnd = () =>
      (seed = (seed * STAR_FIELD.lcgMultiplier) % STAR_FIELD.lcgModulus) / STAR_FIELD.lcgModulus;
    stars = Array.from({ length: STAR_FIELD.count }, () => ({
      x: rnd(),
      y: rnd(),
      s: STAR_FIELD.minSize + rnd() * STAR_FIELD.sizeRange,
      p: rnd() * STAR_FIELD.phaseRange
    }));

    const resize = () => {
      const r = wrap.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = r.width;
      height = r.height;
      canvas.width = Math.max(1, Math.round(width * dpr));
      canvas.height = Math.max(1, Math.round(height * dpr));
      needsDraw = true;
    };
    const ro = new ResizeObserver(resize);
    ro.observe(wrap);
    resize();

    // --- pointer handling ---
    const pointers = new SvelteMap<number, { x: number; y: number }>();
    let pinchDist = 0;
    let downNode: Node | null = null;
    let downAt = { x: 0, y: 0 };
    let moved = false;
    let longFired = false;
    let longTimer: ReturnType<typeof setTimeout> | undefined;
    let lastCtx = 0;
    let lastTap = { id: Number.NaN, at: 0 };

    const local = (e: PointerEvent | MouseEvent) => {
      const r = canvas.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const touch = () => {
      lastInteract = performance.now();
      needsDraw = true;
    };

    const onDown = (e: PointerEvent) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      canvas.setPointerCapture(e.pointerId);
      const pt = local(e);
      pointers.set(e.pointerId, pt);
      touch();
      focusAnim = null;
      if (pointers.size === 1) {
        downAt = pt;
        moved = false;
        longFired = false;
        vYaw = 0;
        downNode = hit(pt.x, pt.y);
        clearTimeout(longTimer);
        if (downNode) {
          const target = downNode;
          longTimer = setTimeout(() => {
            if (!moved && pointers.size === 1) {
              longFired = true;
              void quickToggle(target.topic);
            }
          }, LONG_PRESS_MS);
        }
      } else if (pointers.size === 2) {
        clearTimeout(longTimer);
        moved = true;
        const [a, b] = [...pointers.values()];
        pinchDist = Math.hypot(a.x - b.x, a.y - b.y);
      }
    };
    const onMove = (e: PointerEvent) => {
      const prev = pointers.get(e.pointerId);
      if (!prev) return;
      const pt = local(e);
      pointers.set(e.pointerId, pt);
      touch();
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const d = Math.hypot(a.x - b.x, a.y - b.y);
        if (pinchDist > 0) zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, zoom * (d / pinchDist)));
        pinchDist = d;
        return;
      }
      if (!moved && Math.hypot(pt.x - downAt.x, pt.y - downAt.y) > GESTURE.dragThreshold) {
        moved = true;
        clearTimeout(longTimer);
      }
      if (moved) {
        const dx = pt.x - prev.x;
        const dy = pt.y - prev.y;
        yaw += dx * GESTURE.rotateSpeed;
        pitch = Math.max(-MAX_PITCH, Math.min(MAX_PITCH, pitch + dy * GESTURE.rotateSpeed));
        vYaw = dx * GESTURE.rotateSpeed * GESTURE.inertiaPerSecond;
      }
    };
    const onUp = (e: PointerEvent) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.delete(e.pointerId);
      clearTimeout(longTimer);
      touch();
      if (pointers.size === 0) {
        if (!moved && !longFired) {
          const now = performance.now();
          if (!downNode) clearFocus();
          else if (downNode.topic.group && lastTap.id === downNode.topic.id && now - lastTap.at < DOUBLE_TAP_MS) {
            lastTap = { id: Number.NaN, at: 0 };
            zoomIntoGroup(downNode.topic.group);
          } else {
            const tapped = downNode.topic;
            lastTap = { id: tapped.id, at: now };
            if (focused?.id === tapped.id) openDetails(tapped);
            else focusTopic(tapped);
          }
        }
        downNode = null;
      }
      pinchDist = 0;
    };
    const onContext = (e: MouseEvent) => {
      e.preventDefault();
      const now = performance.now();
      if (longFired || now - lastCtx < GESTURE.longTapGuardMs) return; // touch long-press already handled
      lastCtx = now;
      const pt = local(e);
      const n = hit(pt.x, pt.y);
      if (n) void quickToggle(n.topic);
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, zoom * Math.exp(-e.deltaY * GESTURE.wheelSpeed)));
      focusAnim = null;
      touch();
    };

    canvas.addEventListener('pointerdown', onDown);
    canvas.addEventListener('pointermove', onMove);
    canvas.addEventListener('pointerup', onUp);
    canvas.addEventListener('pointercancel', onUp);
    canvas.addEventListener('contextmenu', onContext);
    canvas.addEventListener('wheel', onWheel, { passive: false });

    // --- animation loop ---
    let raf = 0;
    let prevT = performance.now();
    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      const dt = Math.min(FRAME.maxDt, (now - prevT) / FRAME.maxStepMs);
      prevT = now;
      const interacting = pointers.size > 0 || selected !== null || focused !== null;
      let rotating = false;
      if (focusAnim && pointers.size === 0) {
        const f = 1 - Math.exp(-dt * FRAME.focusEase);
        yaw += (focusAnim.yaw - yaw) * f;
        pitch += (focusAnim.pitch - pitch) * f;
        zoom += (focusAnim.zoom - zoom) * f;
        rotating = true;
        if (Math.abs(focusAnim.yaw - yaw) + Math.abs(focusAnim.pitch - pitch) + Math.abs(focusAnim.zoom - zoom) < FRAME.focusEpsilon) {
          focusAnim = null;
        }
      }
      if (!interacting) {
        if (Math.abs(vYaw) > FRAME.minSpin) {
          yaw += vYaw * dt;
          vYaw *= Math.exp(-dt * FRAME.spinDamping);
          rotating = true;
        } else if (!reduced && now - lastInteract > FRAME.idleMs) {
          yaw += AUTO_ROTATE * dt;
          rotating = true;
        }
      }
      const settling = nodes.some(
        (n) =>
          Math.abs(n.r - n.rTarget) > FRAME.radiusEpsilon ||
          Math.abs(n.mute - (n.topic.rule?.mode === 'mute' ? 1 : 0)) > FRAME.stateEpsilon ||
          Math.abs(n.follow - (n.topic.rule?.mode === 'follow' ? 1 : 0)) > FRAME.stateEpsilon ||
          Math.abs(n.labelA - (n.full && shownLabels.has(n.topic.id) ? 1 : 0)) > FRAME.labelEpsilon ||
          Math.abs(n.dim - (focused ? n.dim : 1)) > FRAME.stateEpsilon
      );
      if (!reduced || needsDraw || rotating || settling || interacting) {
        draw(now, dt);
        needsDraw = false;
      }
    };
    raf = requestAnimationFrame(frame);

    // Deep link from a story: /ai?group=<id>&topic=<id> opens that galaxy and the topic's sheet
    const params = new URLSearchParams(location.search);
    const linkGroup = Number(params.get('group'));
    const linkTopic = Number(params.get('topic'));
    if (linkGroup) level = linkGroup;
    void load().then(() => {
      if (!linkTopic) return;
      const hit = topics.find((x) => x.id === linkTopic);
      if (hit) selected = hit;
    });
    void loadHidden();

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      mq.removeEventListener('change', onMq);
      canvas.removeEventListener('pointerdown', onDown);
      canvas.removeEventListener('pointermove', onMove);
      canvas.removeEventListener('pointerup', onUp);
      canvas.removeEventListener('pointercancel', onUp);
      canvas.removeEventListener('contextmenu', onContext);
      canvas.removeEventListener('wheel', onWheel);
      clearTimeout(longTimer);
      clearTimeout(toastTimer);
    };
  });
</script>

<svelte:head><title>{$t('nav.ai')}</title></svelte:head>

<svelte:window onkeydown={(e) => e.key === 'Escape' && !selected && focused && clearFocus()} />

<div class="ai">
<div class="stage" bind:this={wrap}>
  <!-- svelte-ignore a11y_no_interactive_element_to_noninteractive_role -->
  <canvas
    bind:this={canvas}
    role="img"
    aria-label={$t(atGroups() ? 'topics.canvasLabelGroups' : 'topics.canvasLabel', { count: topics.length })}
  ></canvas>

  {#if !loading && topics.length === 0}
    <p class="empty">
      {$t(level === 'manual' ? 'topics.manualEmpty' : typeof level === 'number' ? 'topics.groupEmpty' : 'topics.empty')}
    </p>
  {/if}

  <div class="top">
    {#if level === 'manual' || typeof level === 'number'}
      <nav class="crumbs" aria-label={$t('topics.breadcrumbLabel')}>
        <button type="button" class="pill" onclick={() => enterLevel('groups')}>
          ‹ {$t('topics.breadcrumbRoot')}
        </button>
        <span class="crumb" aria-current="page">
          {#if currentGroup}<span class="swatch" style:background={groupCss(currentGroup.hue)}></span>{/if}
          {level === 'manual' ? $t('topics.myTopics') : (currentGroup?.label ?? '')}
        </span>
      </nav>
    {/if}
    {#if !atGroups()}
    <div class="seg" role="radiogroup" aria-label={$t('topics.viewLabel')} tabindex="-1" onkeydown={onSegKey}>
      {#each VIEWS as v (v)}
        <button
          type="button"
          role="radio"
          data-view={v}
          aria-checked={view === v}
          tabindex={view === v ? 0 : -1}
          class:on={view === v}
          onclick={() => pickView(v)}
        >
          {$t('topics.view_' + v)}
        </button>
      {/each}
    </div>
    {#if level !== 'manual'}
      <button type="button" class="pill" aria-pressed={showAll} class:on={showAll} onclick={() => { showAll = !showAll; applyView(); }}>
        {$t('topics.showAll')}
      </button>
      <div class="rulefilter" role="group" aria-label={$t('topics.ruleFilterLabel')}>
        <button type="button" class:active={ruleFilter === 'all'} onclick={() => { ruleFilter = 'all'; void load(); }}>
          {$t('topics.ruleFilterAll')}
        </button>
        <button type="button" class:active={ruleFilter === 'follow'} onclick={() => { ruleFilter = 'follow'; void load(); }}>
          {$t('topics.ruleFilterFollowed')}
        </button>
        <button type="button" class:active={ruleFilter === 'mute'} onclick={() => { ruleFilter = 'mute'; void load(); }}>
          {$t('topics.ruleFilterMuted')}
        </button>
      </div>
    {/if}
    {:else}
      <div class="rulefilter" role="group" aria-label={$t('topics.ruleFilterLabel')}>
        <button type="button" class:active={ruleFilter === 'all'} onclick={() => { ruleFilter = 'all'; void load(); }}>
          {$t('topics.ruleFilterAll')}
        </button>
        <button type="button" class:active={ruleFilter === 'follow'} onclick={() => { ruleFilter = 'follow'; void load(); }}>
          {$t('topics.ruleFilterFollowed')}
        </button>
        <button type="button" class:active={ruleFilter === 'mute'} onclick={() => { ruleFilter = 'mute'; void load(); }}>
          {$t('topics.ruleFilterMuted')}
        </button>
      </div>
      {#if manualCount > 0}
        <button type="button" class="pill" onclick={() => enterLevel('manual')}>{$t('topics.myTopics')}</button>
      {/if}
    {/if}
    <button type="button" class="pill listtoggle" aria-expanded={listOpen} onclick={() => (listOpen = !listOpen)}>
      {$t(atGroups() ? 'topics.groupsTitle' : 'topics.listTitle')}
    </button>
    {#if hiddenCount > 0}
      <a class="hiddenbtn" href="{resolve('/')}?hidden=1" title={$t('topics.hiddenTitle')}>
        {$t('topics.hiddenButton', { count: hiddenCount })}
      </a>
    {/if}
  </div>

  {#if level === 'manual' || level === 'flat'}
  <form class="add" onsubmit={addTopic}>
    <input
      type="text"
      bind:value={addQuery}
      maxlength="120"
      placeholder={$t('topics.addPlaceholder')}
      aria-label={$t('topics.addLabel')}
      disabled={adding}
    />
    <select bind:value={addMode} aria-label={$t('topics.addMode')}>
      <option value="follow">{$t('topics.follow')}</option>
      <option value="mute">{$t('topics.mute')}</option>
    </select>
    <select bind:value={addDuration} aria-label={$t('topics.addDuration')}>
      {#each ADD_DURATIONS as d (d)}<option value={d}>{$t('topics.duration_' + d)}</option>{/each}
    </select>
    <button type="submit" disabled={adding || !addQuery.trim()}>{$t('topics.addButton')}</button>
    {#if addError}<p class="adderr" role="alert">{addError}</p>{/if}
  </form>
  {/if}

  <ul class="legend" aria-hidden="true">
    <li><span class="dot active"></span>{$t('topics.legendActive')}</li>
    <li><span class="dot muted"></span>{$t('topics.legendMuted')}</li>
    <li><span class="dot followed"></span>{$t('topics.legendFollowed')}</li>
    <li><span class="dot manual"></span>{$t('topics.legendManual')}</li>
  </ul>

  <ul class="sr-only">
    {#each topics as tp (tp.id)}
      <li>
        <button type="button" onclick={() => openDetails(tp)}>
          {$t(tp.group ? 'topics.nodeLabelGroup' : tp.manual ? 'topics.nodeLabelManual' : 'topics.nodeLabel', {
            label: tp.label,
            count: tp.unread_count,
            state: stateText(tp)
          })}
        </button>
      </li>
    {/each}
  </ul>

  {#if focused}
    <div class="focuscard" role="group" aria-label={focused.label}>
      <div class="ftext">
        <strong>{focused.label}</strong>
        {#if focused.group}
          {#if focused.description}<span class="fdesc">{focused.description}</span>{/if}
          <span>
            {$t('topics.topicCount', { count: focused.group.topic_count })} ·
            {$t('topics.storyCount', { count: focused.story_count })} ·
            {$t('topics.unreadCount', { count: focused.unread_count })}
          </span>
        {:else}
          <span>
            {$t('topics.storyCount', { count: focused.story_count })} ·
            {$t('topics.unreadCount', { count: focused.unread_count })}
          </span>
        {/if}
        <span class="statebadges">
          {#each stateBadges(focused) as mode (mode)}
            <b class="statebadge {mode}">
              {$t(mode === 'follow' ? 'topics.state_followed' : 'topics.state_muted')}
            </b>
          {/each}
        </span>
      </div>
      {#if focused.group}
        {@const fg = focused.group}
        <button type="button" class="fdetails" onclick={() => zoomIntoGroup(fg)}>{$t('topics.zoomIn')}</button>
      {/if}
      <button
        type="button"
        class={focused.group ? 'fsecondary' : 'fdetails'}
        onclick={() => openDetails(focused!)}>{$t('topics.details')}</button>
      <button type="button" class="fclose" aria-label={$t('topics.clearFocus')} title={$t('topics.clearFocus')} onclick={clearFocus}>×</button>
    </div>
  {/if}

  {#if toast}<p class="toast" role="status">{toast}</p>{/if}

  <a class="fab" href={resolve('/chat')} aria-label={$t('topics.chatButton')} title={$t('topics.chatButton')}>
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 8.6 8.6 0 0 1-3.6-.8L3 21l1.9-5.4A8.4 8.4 0 1 1 21 11.5z" />
    </svg>
  </a>
</div>

<aside class="panel" class:open={listOpen} aria-label={$t(atGroups() ? 'topics.groupsTitle' : 'topics.listTitle')}>
  <h2>{$t(atGroups() ? 'topics.groupsTitle' : 'topics.listTitle')}</h2>
  <ul>
    {#each ranked as tp (tp.id)}
      {@const st = stateOf(tp)}
      <li class:isfocus={focused?.id === tp.id}>
        <button type="button" class="rowmain" onclick={() => focusTopic(tp)}>
          <span class="sd {st}" aria-hidden="true"></span>
          <span class="rl">
            {tp.label}
            <span class="statebadges">
              {#each stateBadges(tp) as mode (mode)}
                <b class="statebadge {mode}">
                  {$t(mode === 'follow' ? 'topics.state_followed' : 'topics.state_muted')}
                </b>
              {/each}
            </span>
          </span>
          <span class="rc">
            {#if tp.group}{$t('topics.topicCount', { count: tp.group.topic_count })} · {/if}
            {$t('topics.storyCount', { count: tp.story_count })} ·
            {$t('topics.unreadCount', { count: tp.unread_count })}
          </span>
          <span class="sr-only">{stateText(tp)}</span>
        </button>
        <button type="button" class="rowbtn" onclick={() => quickToggle(tp)}>
          {$t(!tp.rule ? 'topics.mute' : tp.manual ? (tp.rule.mode === 'mute' ? 'topics.follow' : 'topics.mute') : tp.rule.mode === 'mute' ? 'topics.unmute' : 'topics.unfollow')}
        </button>
        {#if tp.group}
          {@const g = tp.group}
          <button type="button" class="rowbtn" onclick={() => zoomIntoGroup(g)}>{$t('topics.zoomIn')}</button>
        {/if}
        <button type="button" class="rowbtn" onclick={() => openDetails(tp)}>{$t('topics.details')}</button>
      </li>
    {/each}
  </ul>
</aside>
</div>

{#if selected}
  <TopicSheet topic={selected} onclose={() => (selected = null)} onchange={changed} />
{/if}
{#if selectedGroup}
  {@const sg = selectedGroup}
  <GroupSheet
    group={sg}
    onclose={() => (selectedGroup = null)}
    onchange={changed}
    onzoom={() => zoomIntoGroup(sg)} />
{/if}

<style>
  .ai {
    position: fixed;
    top: var(--nav-h, 3rem);
    left: 0;
    right: 0;
    bottom: 0;
    overflow: hidden;
    background: var(--gator-forest-dark);
    display: flex;
  }
  .stage {
    position: relative;
    flex: 1;
    min-width: 0;
    overflow: hidden;
  }
  .panel {
    display: none;
    flex-direction: column;
    width: 21rem;
    flex: none;
    background: rgba(11, 61, 42, 0.96);
    border-left: 1px solid rgba(248, 247, 241, 0.15);
    color: var(--gator-paper);
    overflow: hidden;
  }
  .panel h2 {
    margin: 0;
    padding: 0.7rem 0.9rem 0.4rem;
    font-size: 0.9rem;
    opacity: 0.85;
  }
  .panel ul {
    list-style: none;
    margin: 0;
    padding: 0 0.4rem 0.6rem;
    overflow-y: auto;
    flex: 1;
  }
  .panel li {
    display: flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0.1rem 0.2rem;
    border-radius: 0.5rem;
  }
  .panel li.isfocus {
    background: rgba(248, 247, 241, 0.12);
  }
  .rowmain {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 0.5rem;
    text-align: left;
    border: none;
    background: transparent;
    color: inherit;
    padding: 0.35rem 0.3rem;
    font-size: 0.85rem;
  }
  .rl {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .rc {
    font-variant-numeric: tabular-nums;
    opacity: 0.75;
    font-size: 0.78rem;
  }
  .sd {
    width: 0.6rem;
    height: 0.6rem;
    border-radius: 50%;
    flex: none;
  }
  .sd.active {
    background: var(--gator-leaf);
  }
  .sd.followed {
    background: var(--gator-gold);
  }
  .sd.muted {
    background: var(--gator-muted);
    opacity: 0.6;
  }
  .rowbtn {
    border: 1px solid rgba(248, 247, 241, 0.3);
    background: transparent;
    color: inherit;
    border-radius: var(--radius-pill);
    font-size: 0.72rem;
    padding: 0.18rem 0.55rem;
    white-space: nowrap;
  }
  .rowbtn:hover,
  .rowmain:hover {
    background: rgba(248, 247, 241, 0.1);
  }
  .rowbtn:focus-visible,
  .rowmain:focus-visible,
  .pill:focus-visible,
  .focuscard button:focus-visible {
    outline: 2px solid var(--gator-gold);
    outline-offset: 2px;
  }
  .pill {
    color: var(--gator-paper);
    font-size: 0.85rem;
    font-weight: 600;
    padding: 0.32rem 0.85rem;
    border-radius: var(--radius-pill);
    border: 1px solid rgba(248, 247, 241, 0.3);
    background: rgba(11, 61, 42, 0.6);
  }
  .pill.on {
    background: var(--gator-forest);
    border-color: var(--gator-gold);
  }
  .rulefilter {
    display: inline-flex;
    padding: 0.2rem;
    gap: 0.15rem;
    border-radius: var(--radius-pill);
    background: rgba(248, 247, 241, 0.12);
  }
  .rulefilter button {
    border: 0;
    border-radius: var(--radius-pill);
    padding: 0.28rem 0.7rem;
    color: var(--gator-paper);
    background: transparent;
    font-weight: 600;
  }
  .rulefilter button.active {
    color: var(--gator-forest-dark);
    background: var(--gator-gold);
  }
  .statebadges {
    display: inline-flex;
    gap: 0.3rem;
    align-items: center;
  }
  .statebadge {
    display: inline-flex;
    border-radius: var(--radius-pill);
    padding: 0.08rem 0.35rem;
    font-size: 0.68rem;
    font-weight: 700;
    line-height: 1.3;
  }
  .statebadge.follow {
    color: var(--gator-forest-dark);
    background: var(--gator-gold);
  }
  .statebadge.mute {
    color: var(--gator-paper);
    background: rgba(248, 247, 241, 0.18);
  }
  .listtoggle {
    display: inline-block;
  }
  .focuscard {
    position: absolute;
    left: 50%;
    bottom: 3.2rem;
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 0.6rem;
    max-width: min(92%, 26rem);
    padding: 0.5rem 0.6rem 0.5rem 0.9rem;
    border-radius: 1rem;
    background: var(--gator-paper);
    color: var(--gator-ink);
    box-shadow: var(--gator-shadow);
  }
  .ftext {
    display: flex;
    flex-direction: column;
    min-width: 0;
    font-size: 0.85rem;
  }
  .ftext strong {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .ftext span {
    opacity: 0.7;
    font-size: 0.78rem;
  }
  .fdetails {
    border: none;
    border-radius: var(--radius-pill);
    background: var(--gator-forest);
    color: var(--gator-paper);
    font-weight: 600;
    font-size: 0.82rem;
    padding: 0.35rem 0.85rem;
  }
  .fsecondary {
    border: 1px solid var(--gator-forest);
    border-radius: var(--radius-pill);
    background: transparent;
    color: var(--gator-forest);
    font-weight: 600;
    font-size: 0.82rem;
    padding: 0.35rem 0.85rem;
  }
  .ftext .fdesc {
    white-space: normal;
    opacity: 0.85;
  }
  .crumbs {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    min-width: 0;
  }
  .crumb {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    color: var(--gator-paper);
    font-weight: 700;
    font-size: 0.9rem;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .swatch {
    width: 0.7rem;
    height: 0.7rem;
    border-radius: 50%;
    flex: none;
  }
  .fclose {
    border: none;
    background: transparent;
    color: inherit;
    font-size: 1.3rem;
    line-height: 1;
    padding: 0.1rem 0.5rem;
  }
  @media (min-width: 900px) {
    .panel {
      display: flex;
    }
    .listtoggle {
      display: none;
    }
  }
  @media (max-width: 899px) {
    .panel.open {
      display: flex;
      position: absolute;
      left: 0;
      right: 0;
      bottom: 0;
      width: auto;
      height: 50%;
      border-left: none;
      border-top: 1px solid rgba(248, 247, 241, 0.2);
      z-index: 30;
    }
  }
  canvas {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    touch-action: none;
    cursor: grab;
    user-select: none;
    -webkit-user-select: none;
    -webkit-touch-callout: none;
  }
  canvas:active {
    cursor: grabbing;
  }
  .top {
    position: absolute;
    top: 0.7rem;
    left: 0.7rem;
    right: 0.7rem;
    display: flex;
    justify-content: center;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.5rem;
    pointer-events: none;
  }
  .top > * {
    pointer-events: auto;
  }
  .seg {
    display: inline-flex;
    padding: 3px;
    gap: 2px;
    border-radius: var(--radius-pill);
    background: rgba(11, 61, 42, 0.6);
    border: 1px solid rgba(248, 247, 241, 0.18);
    backdrop-filter: blur(8px);
    -webkit-backdrop-filter: blur(8px);
  }
  .seg button {
    border: none;
    background: transparent;
    color: var(--gator-paper);
    opacity: 0.75;
    border-radius: var(--radius-pill);
    padding: 0.3rem 0.85rem;
    font-size: 0.85rem;
    font-weight: 600;
  }
  .seg button.on {
    background: var(--gator-forest);
    opacity: 1;
  }
  .seg button:focus-visible,
  .hiddenbtn:focus-visible,
  .fab:focus-visible {
    outline: 2px solid var(--gator-gold);
    outline-offset: 2px;
  }
  .hiddenbtn {
    color: var(--gator-paper);
    text-decoration: none;
    font-size: 0.85rem;
    font-weight: 600;
    padding: 0.32rem 0.85rem;
    border-radius: var(--radius-pill);
    border: 1px dashed rgba(248, 247, 241, 0.4);
    background: rgba(11, 61, 42, 0.6);
  }
  .add {
    position: absolute;
    top: 3.4rem;
    left: 0.7rem;
    right: 0.7rem;
    display: flex;
    justify-content: center;
    flex-wrap: wrap;
    gap: 0.35rem;
    pointer-events: none;
  }
  .add > * {
    pointer-events: auto;
  }
  .add input,
  .add select {
    font-size: 0.85rem;
    padding: 0.3rem 0.7rem;
    border-radius: var(--radius-pill);
    border: 1px solid rgba(248, 247, 241, 0.25);
    background: rgba(11, 61, 42, 0.75);
    color: var(--gator-paper);
    backdrop-filter: blur(8px);
    -webkit-backdrop-filter: blur(8px);
  }
  .add input {
    width: min(15rem, 100%);
  }
  .add input::placeholder {
    color: rgba(248, 247, 241, 0.6);
  }
  .add button {
    font-size: 0.85rem;
    font-weight: 600;
    border: none;
    border-radius: var(--radius-pill);
    padding: 0.3rem 0.9rem;
    background: var(--gator-gold);
    color: var(--gator-forest-dark);
  }
  .add button:disabled {
    opacity: 0.5;
  }
  .add input:focus-visible,
  .add select:focus-visible,
  .add button:focus-visible {
    outline: 2px solid var(--gator-gold);
    outline-offset: 2px;
  }
  .adderr {
    flex-basis: 100%;
    margin: 0;
    text-align: center;
    font-size: 0.8rem;
    font-weight: 600;
    color: var(--gator-paper);
    text-shadow: 0 1px 4px rgba(0, 0, 0, 0.8);
  }
  .dot.manual {
    border: 1.5px dashed var(--gator-paper);
    box-sizing: border-box;
  }
  .legend {
    position: absolute;
    left: 0.9rem;
    bottom: 0.9rem;
    margin: 0;
    padding: 0;
    list-style: none;
    display: flex;
    gap: 0.8rem;
    font-size: 0.75rem;
    color: var(--gator-paper);
    opacity: 0.8;
    pointer-events: none;
  }
  .legend li {
    display: flex;
    align-items: center;
    gap: 0.3rem;
  }
  .dot {
    width: 0.65rem;
    height: 0.65rem;
    border-radius: 50%;
  }
  .dot.active {
    background: linear-gradient(135deg, hsl(140 62% 52%), hsl(195 62% 52%), hsl(270 62% 58%));
    box-shadow: 0 0 8px hsl(195 62% 52% / 0.6);
  }
  .dot.muted {
    background: var(--gator-muted);
    opacity: 0.55;
  }
  .dot.followed {
    background: var(--gator-gold);
    box-shadow: 0 0 0 2px var(--gator-forest-dark), 0 0 0 3.5px var(--gator-gold);
  }
  .empty {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    text-align: center;
    margin: 0;
    padding: 2rem;
    color: var(--gator-paper);
    opacity: 0.85;
    pointer-events: none;
  }
  .toast {
    position: absolute;
    left: 50%;
    bottom: 4.5rem;
    transform: translateX(-50%);
    margin: 0;
    padding: 0.45rem 1rem;
    border-radius: var(--radius-pill);
    background: var(--gator-paper);
    color: var(--gator-ink);
    font-size: 0.85rem;
    font-weight: 600;
    max-width: 90%;
    box-shadow: var(--gator-shadow);
  }
  .fab {
    position: absolute;
    right: 1rem;
    bottom: calc(1rem + env(safe-area-inset-bottom));
    width: 3.2rem;
    height: 3.2rem;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    background: var(--gator-gold);
    color: var(--gator-forest-dark);
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35);
  }
  .fab:hover {
    background: var(--gator-gold-hover);
  }
  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    margin: -1px;
    padding: 0;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
    list-style: none;
  }
</style>
