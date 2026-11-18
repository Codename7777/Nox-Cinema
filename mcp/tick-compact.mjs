// Compact, token-light rendering of spoiler-gated cinema ticks for the MCP adapter.
// Pure functions only: server.mjs owns I/O, cursor state, and the catch-up loop.
// Everything rendered here was already gated by the cinema server; nothing is inferred.

const STANDARD_REF = /^chunks\/(chunk-\d{4})\/storyboards\/([A-Za-z0-9][A-Za-z0-9._-]*)\.(jpe?g|png|webp)$/i;
const STANDARD_SHORT_ID = /^(chunk-\d{4})-\d+-(\d+)$/;
const CHUNK_SHORT_ID = /^(chunk-\d{4})\/([A-Za-z0-9][A-Za-z0-9._-]*)$/;

function safeInteger(value, fallback = 0) {
  return Number.isSafeInteger(value) && value >= 0 ? value : fallback;
}

export function clock(ms) {
  const total = Math.floor(safeInteger(ms) / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60).padStart(2, '0');
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}`
    : `${minutes}:${seconds}`;
}

function oneLine(value) {
  return String(value ?? '').replace(/\s*\r?\n\s*/g, ' / ').trim();
}

export function encodeCursor(cursors = {}) {
  return [
    safeInteger(cursors.mediaMs),
    safeInteger(cursors.messageId),
    safeInteger(cursors.observationSequence)
  ].join('.');
}

export function decodeCursor(value) {
  if (typeof value !== 'string' || !/^\d+\.\d+\.\d+$/.test(value.trim())) {
    throw new TypeError('cursor must look like "mediaMs.messageId.observationSequence", e.g. "2122291.43.0".');
  }
  const [mediaMs, messageId, observationSequence] = value.trim().split('.').map(Number);
  for (const part of [mediaMs, messageId, observationSequence]) {
    if (!Number.isSafeInteger(part)) throw new TypeError('cursor parts must be safe integers.');
  }
  return { mediaMs, messageId, observationSequence };
}

// A storyboard ref the tick delivered → the short id printed in compact output.
export function shortStoryboardId(ref) {
  const match = STANDARD_REF.exec(String(ref || ''));
  if (!match) return String(ref || '');
  const [, chunk, name] = match;
  return name.startsWith(`${chunk}-`) ? name : `${chunk}/${name}`;
}

// A short id (or a full ref) → { storyboardRef, mediaTimeMs|null }.
// Only shapes the request; /ai-frame on the cinema server still enforces the spoiler gate.
export function expandStoryboardRef(ref) {
  const value = String(ref || '').trim();
  if (value.startsWith('chunks/')) return { storyboardRef: value, mediaTimeMs: null };
  const standard = STANDARD_SHORT_ID.exec(value);
  if (standard) {
    return {
      storyboardRef: `chunks/${standard[1]}/storyboards/${value}.jpg`,
      mediaTimeMs: Number(standard[2])
    };
  }
  const chunked = CHUNK_SHORT_ID.exec(value);
  if (chunked) {
    return { storyboardRef: `chunks/${chunked[1]}/storyboards/${chunked[2]}.jpg`, mediaTimeMs: null };
  }
  return { storyboardRef: value, mediaTimeMs: null };
}

// Merge consecutive ticks fetched by one catch-up loop into one logical increment.
export function mergeTicks(ticks) {
  const list = ticks.filter(Boolean);
  if (list.length === 0) throw new TypeError('mergeTicks needs at least one tick.');
  if (list.length === 1) return list[0];
  const first = list[0];
  const last = list.at(-1);
  const seenCues = new Set();
  const dialogueDelta = [];
  for (const tick of list) {
    for (const cue of tick.dialogueDelta || []) {
      const key = cue.cueId || `${cue.fromMs}:${cue.text}`;
      if (seenCues.has(key)) continue;
      seenCues.add(key);
      dialogueDelta.push(cue);
    }
  }
  return {
    ...last,
    range: {
      ...last.range,
      fromMs: first.range?.fromMs ?? last.range?.fromMs,
      seekDetected: list.some((tick) => tick.range?.seekDetected),
      bootstrap: Boolean(first.range?.bootstrap)
    },
    newMessages: list.flatMap((tick) => tick.newMessages || []),
    dialogueDelta,
    storyboards: list.flatMap((tick) => tick.storyboards || []),
    motionEvents: list.flatMap((tick) => tick.motionEvents || [])
  };
}

export function availabilityKey(tick) {
  return JSON.stringify(tick?.availability ?? null);
}

function describeAvailability(availability) {
  if (!availability) return null;
  const parts = [];
  const visual = availability.visualStatus;
  if (visual) parts.push(`画面 ${typeof visual === 'string' ? visual : JSON.stringify(visual)}`);
  const track = availability.dialogueTrack;
  if (track) {
    const label = [track.status, track.language || track.sourceTrack?.label, track.label || track.title, track.cueCount ? `${track.cueCount}句` : null]
      .filter(Boolean)
      .join(' ');
    parts.push(`字幕 ${label || JSON.stringify(track)}`);
  }
  const readiness = availability.aiReadiness;
  if (readiness) {
    const blockers = Array.isArray(readiness.blockers) && readiness.blockers.length
      ? ` 缺:${readiness.blockers.join(',')}`
      : '';
    parts.push(`AI ${readiness.experienceMode || readiness.status || (readiness.ready ? 'ready' : 'not ready')}${blockers}`);
  }
  return parts.length ? parts.join(' · ') : null;
}

const STATE_LABELS = { playing: '播放中', paused: '暂停' };

/**
 * Render one (possibly merged) tick as compact text.
 * options.showRoom: print the film title line (first tick of a session).
 * options.showAvailability: print the availability line (first tick or when it changed).
 * options.storyboardIds: optional Map to record short id → { storyboardRef, mediaTimeMs }.
 */
export function formatTickCompact(tick, options = {}) {
  const range = tick.range || {};
  const playback = tick.playback || {};
  const more = tick.more || {};
  const lines = [];

  if (options.showRoom && tick.room?.mediaTitle) lines.push(`《${tick.room.mediaTitle}》`);
  if (options.showAvailability) {
    const availability = describeAvailability(tick.availability);
    if (availability) lines.push(`ⓘ ${availability}`);
  }

  const fromMs = safeInteger(range.fromMs);
  const toMs = safeInteger(range.toMs, fromMs);
  const span = fromMs === toMs ? clock(toMs) : `${clock(fromMs)}–${clock(toMs)}`;
  const header = [`▶ ${span} ${STATE_LABELS[playback.state] || playback.state || '?'}`];
  if (range.bootstrap) header.push('开场');
  if (range.seekDetected) header.push('跳转');
  const playheadMs = safeInteger(playback.playheadMs, toMs);
  if (more.media && playheadMs > toMs) header.push(`还落后 ${clock(playheadMs - toMs)}`);
  else if (more.media) header.push('还有');
  if (more.messages) header.push('消息没取完');
  header.push(`cur ${encodeCursor(tick.cursors)}`);
  lines.push(header.join(' · '));

  const items = [];
  for (const cue of tick.dialogueDelta || []) {
    const speaker = cue.speaker ? `${oneLine(cue.speaker)}：` : '';
    items.push({ at: safeInteger(cue.fromMs), order: 0, text: `${clock(cue.fromMs)} ${speaker}${oneLine(cue.text)}` });
  }
  for (const message of tick.newMessages || []) {
    items.push({
      at: safeInteger(message.mediaTimeMs),
      order: 1,
      text: `${clock(message.mediaTimeMs)} ${oneLine(message.senderName)}：${oneLine(message.content)}`
    });
  }
  for (const storyboard of tick.storyboards || []) {
    const id = shortStoryboardId(storyboard.storyboardRef);
    options.storyboardIds?.set(id, {
      storyboardRef: storyboard.storyboardRef,
      mediaTimeMs: safeInteger(storyboard.mediaTimeMs, safeInteger(storyboard.fromMs))
    });
    const reason = storyboard.frameReason || storyboard.kind || 'frame';
    items.push({
      at: safeInteger(storyboard.mediaTimeMs, safeInteger(storyboard.fromMs)),
      order: 2,
      text: `${clock(storyboard.mediaTimeMs ?? storyboard.fromMs)} [画面 ${reason} ${id}]`
    });
  }
  items.sort((left, right) => left.at - right.at || left.order - right.order);
  for (const item of items) lines.push(item.text);
  return lines.join('\n');
}

export function formatFrameMeta(metadata, fallback = {}) {
  const meta = metadata || fallback;
  const at = meta.mediaTimeMs ?? fallback.mediaTimeMs;
  const reason = meta.frameReason || meta.kind || 'frame';
  const id = shortStoryboardId(meta.storyboardRef || fallback.storyboardRef);
  const playhead = Number.isSafeInteger(meta.playheadMs) ? `（播放头 ${clock(meta.playheadMs)}）` : '';
  return `画面 ${clock(at)} ${reason} ${id}${playhead}`;
}

export function formatPostAck(payload) {
  const message = payload?.message || payload || {};
  return `ok #${message.id ?? '?'} ${clock(message.mediaTimeMs)}`;
}
