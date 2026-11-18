import assert from 'node:assert/strict';
import test from 'node:test';

import { buildCinemaTick } from '../src/cinema-tick.mjs';
import {
  clock,
  decodeCursor,
  encodeCursor,
  expandStoryboardRef,
  formatFrameMeta,
  formatPostAck,
  formatTickCompact,
  mergeTicks,
  shortStoryboardId
} from '../mcp/tick-compact.mjs';

function fixtureRoom(overrides = {}) {
  return {
    id: '11111111-1111-4111-8111-111111111111',
    mediaId: 'a'.repeat(24),
    mediaTitle: 'Test Film',
    status: 'active',
    lastPositionMs: 20_000,
    playbackState: 'playing',
    playbackVersion: 7,
    updatedAt: '2026-08-06T02:15:00.000Z',
    ...overrides
  };
}

function fixtureTick({ fromMs, toMs, playheadMs = toMs, bootstrap = false, seekDetected = false, ...rest }) {
  return buildCinemaTick({
    room: fixtureRoom(),
    consumerName: 'Elias',
    inputCursors: { messageId: 4, observationSequence: 0 },
    targetRange: { fromMs, toMs, playheadMs, bootstrap, seekDetected },
    window: {
      visualStatus: 'ready',
      dialogueTrack: { status: 'ready', cueCount: 2 },
      aiReadiness: { ready: true, experienceMode: 'complete', blockers: [] },
      revealThroughMs: toMs,
      hasMore: false,
      dialogueHasMore: false,
      dialogue: [],
      observations: [],
      ...(rest.window || {})
    },
    messages: rest.messages || []
  });
}

test('clock prints m:ss and h:mm:ss', () => {
  assert.equal(clock(0), '0:00');
  assert.equal(clock(2_062_291), '34:22');
  assert.equal(clock(3_725_000), '1:02:05');
});

test('cursor round-trips through its short text form', () => {
  const cursors = { mediaMs: 2_122_291, messageId: 43, observationSequence: 0 };
  assert.equal(encodeCursor(cursors), '2122291.43.0');
  assert.deepEqual(decodeCursor('2122291.43.0'), cursors);
  assert.throws(() => decodeCursor('abc'));
});

test('compact tick merges dialogue, messages, and storyboards in time order and drops telemetry', () => {
  const tick = fixtureTick({
    fromMs: 10_000,
    toMs: 20_000,
    bootstrap: true,
    messages: [
      { id: 5, senderName: 'Sylvie', senderKind: 'user', content: 'Did you\nnotice?', mediaTimeMs: 12_345 },
      { id: 6, senderName: 'Elias', senderKind: 'ai', content: 'Self echo.', mediaTimeMs: 13_000 }
    ],
    window: {
      dialogue: [
        { cueId: 'c1', fromMs: 11_000, toMs: 12_000, text: '- He was charming.\n- There you are.' },
        { cueId: 'c2', fromMs: 15_000, toMs: 16_000, text: 'Second line.', speaker: 'Anne' }
      ],
      observations: [{
        fromMs: 11_500,
        toMs: 12_000,
        kind: 'scene_change',
        sceneScore: 0.9,
        motionScore: 0.7,
        metrics: { brightness: 0.4, histogramDistance: 0.8 },
        storyboard: {
          mediaTimeMs: 11_500,
          frameReason: 'scene_change',
          perceptualHash: 'h',
          storyboardRef: 'chunks/chunk-0000/storyboards/chunk-0000-0001-11500.jpg'
        }
      }]
    }
  });
  const ids = new Map();
  const text = formatTickCompact(tick, { showRoom: true, showAvailability: true, storyboardIds: ids });
  assert.equal(text, [
    '《Test Film》',
    'ⓘ 画面 ready · 字幕 ready 2句 · AI complete',
    '▶ 0:10–0:20 播放中 · 开场 · cur 20000.6.0',
    '0:11 - He was charming. / - There you are.',
    '0:11 [画面 scene_change chunk-0000-0001-11500]',
    '0:12 Sylvie：Did you / notice?',
    '0:15 Anne：Second line.'
  ].join('\n'));
  assert.deepEqual(ids.get('chunk-0000-0001-11500'), {
    storyboardRef: 'chunks/chunk-0000/storyboards/chunk-0000-0001-11500.jpg',
    mediaTimeMs: 11_500
  });
  for (const forbidden of ['brightness', 'histogramDistance', 'perceptualHash', 'Self echo', 'cueId', 'null']) {
    assert.equal(text.includes(forbidden), false, forbidden);
  }
});

test('later ticks omit room and unchanged availability lines', () => {
  const tick = fixtureTick({ fromMs: 20_000, toMs: 20_000 });
  assert.equal(formatTickCompact(tick, {}), '▶ 0:20 播放中 · cur 20000.4.0');
});

test('header reports seek, backlog, and paused state', () => {
  const behind = fixtureTick({ fromMs: 5_000, toMs: 15_000, playheadMs: 95_000, seekDetected: true });
  assert.match(formatTickCompact(behind), /^▶ 0:05–0:15 播放中 · 跳转 · 还落后 1:20 · cur 15000\.4\.0$/);
  const paused = buildCinemaTick({
    room: fixtureRoom({ playbackState: 'paused' }),
    targetRange: { fromMs: 20_000, toMs: 20_000, playheadMs: 20_000 },
    window: { revealThroughMs: 20_000, dialogue: [], observations: [] }
  });
  assert.match(formatTickCompact(paused), /^▶ 0:20 暂停 · cur 20000\.0\.0$/);
});

test('mergeTicks spans the catch-up loop without duplicating cues', () => {
  const first = fixtureTick({
    fromMs: 0,
    toMs: 60_000,
    playheadMs: 150_000,
    bootstrap: true,
    window: { dialogue: [{ cueId: 'a', fromMs: 59_000, toMs: 61_000, text: 'Boundary line.' }] }
  });
  const second = fixtureTick({
    fromMs: 60_000,
    toMs: 120_000,
    playheadMs: 150_000,
    window: { dialogue: [{ cueId: 'a', fromMs: 59_000, toMs: 61_000, text: 'Boundary line.' }, { cueId: 'b', fromMs: 90_000, toMs: 91_000, text: 'Middle.' }] }
  });
  const third = fixtureTick({ fromMs: 120_000, toMs: 150_000, playheadMs: 150_000 });
  const merged = mergeTicks([first, second, third]);
  assert.equal(merged.range.fromMs, 0);
  assert.equal(merged.range.toMs, 150_000);
  assert.equal(merged.range.bootstrap, true);
  assert.equal(merged.more.media, false);
  assert.deepEqual(merged.dialogueDelta.map((cue) => cue.cueId), ['a', 'b']);
  assert.equal(formatTickCompact(merged).split('\n')[0], '▶ 0:00–2:30 播放中 · 开场 · cur 150000.4.0');
});

test('storyboard short ids expand back to allowlisted refs', () => {
  const ref = 'chunks/chunk-0007/storyboards/chunk-0007-0044-2275500.jpg';
  assert.equal(shortStoryboardId(ref), 'chunk-0007-0044-2275500');
  assert.deepEqual(expandStoryboardRef('chunk-0007-0044-2275500'), { storyboardRef: ref, mediaTimeMs: 2_275_500 });
  assert.equal(shortStoryboardId('chunks/chunk-0000/storyboards/scene.jpg'), 'chunk-0000/scene');
  assert.deepEqual(expandStoryboardRef('chunk-0000/scene'), {
    storyboardRef: 'chunks/chunk-0000/storyboards/scene.jpg',
    mediaTimeMs: null
  });
  assert.deepEqual(expandStoryboardRef(ref), { storyboardRef: ref, mediaTimeMs: null });
});

test('frame metadata and post acks are one short line', () => {
  assert.equal(
    formatFrameMeta({
      storyboardRef: 'chunks/chunk-0007/storyboards/chunk-0007-0044-2275500.jpg',
      mediaTimeMs: 2_275_500,
      playheadMs: 2_290_284,
      frameReason: 'scene_change'
    }),
    '画面 37:55 scene_change chunk-0007-0044-2275500（播放头 38:10）'
  );
  assert.equal(formatPostAck({ message: { id: 12, mediaTimeMs: 2_062_000 } }), 'ok #12 34:22');
});
