const SUBTITLE_TIMESTAMP_PATTERN = /^(?:(\d{1,}):)?(\d{2}):(\d{2})\.(\d{3})$/;

function parseSubtitleTimestamp(value) {
  const match = SUBTITLE_TIMESTAMP_PATTERN.exec(String(value || '').trim());
  if (!match) return null;
  const hours = Number(match[1] || 0);
  const minutes = Number(match[2]);
  const seconds = Number(match[3]);
  const milliseconds = Number(match[4]);
  return (((hours * 60) + minutes) * 60 + seconds) * 1000 + milliseconds;
}

function formatSubtitleTimestamp(milliseconds) {
  const safe = Math.max(0, Math.round(milliseconds));
  const hours = Math.floor(safe / 3_600_000);
  const minutes = Math.floor((safe % 3_600_000) / 60_000);
  const seconds = Math.floor((safe % 60_000) / 1000);
  const millis = safe % 1000;
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${String(millis).padStart(3, '0')}`;
}

function flattenSubtitleCueText(text) {
  return String(text || '')
    .replace(/\n+/g, ' ')
    .replace(/[\t ]+/g, ' ')
    .trim();
}

function escapeSubtitleCueText(text) {
  return String(text || '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;');
}

function parseWebVtt(text) {
  const normalized = String(text || '')
    .replace(/^\uFEFF/, '')
    .replace(/\r\n?/g, '\n')
    .trim();
  const cues = [];

  for (const block of normalized.split(/\n{2,}/)) {
    const lines = block.split('\n');
    const timingIndex = lines.findIndex((line) => line.includes('-->'));
    if (timingIndex < 0) continue;
    const match = /^(\S+)\s+-->\s+(\S+)(?:\s+.*)?$/.exec(lines[timingIndex].trim());
    if (!match) continue;
    const fromMs = parseSubtitleTimestamp(match[1]);
    const toMs = parseSubtitleTimestamp(match[2]);
    const cueText = lines.slice(timingIndex + 1).join('\n').trim();
    if (fromMs === null || toMs === null || toMs <= fromMs || !cueText) continue;
    cues.push({ fromMs, toMs, text: cueText });
  }
  return cues;
}

function subtitleCueSettings() {
  return 'line:96%,end position:50%,center size:96% align:center';
}

function buildWebVtt(cues, { bilingual = false } = {}) {
  const blocks = cues.map((cue) => {
    const text = bilingual ? cue.text : flattenSubtitleCueText(cue.text);
    return `${formatSubtitleTimestamp(cue.fromMs)} --> ${formatSubtitleTimestamp(cue.toMs)} ${subtitleCueSettings()}\n${text}`;
  });
  return `WEBVTT\n\n${blocks.join('\n\n')}\n`;
}

function styleWebVttForPlayback(text) {
  return buildWebVtt(parseWebVtt(text));
}

function activeSubtitleText(cues, startIndex, fromMs, toMs) {
  let index = startIndex;
  while (index < cues.length && cues[index].toMs <= fromMs) index += 1;
  const pieces = [];
  let cursor = index;
  while (cursor < cues.length && cues[cursor].fromMs < toMs) {
    if (cues[cursor].toMs > fromMs) {
      const text = flattenSubtitleCueText(cues[cursor].text);
      if (text && pieces.at(-1) !== text) pieces.push(text);
    }
    cursor += 1;
  }
  return { index, text: pieces.join(' ') };
}

function mergeBilingualWebVtt(chineseText, englishText) {
  const chineseCues = parseWebVtt(chineseText);
  const englishCues = parseWebVtt(englishText);
  const boundaries = [...new Set([
    ...chineseCues.flatMap((cue) => [cue.fromMs, cue.toMs]),
    ...englishCues.flatMap((cue) => [cue.fromMs, cue.toMs])
  ])].sort((a, b) => a - b);

  const intervals = [];
  let chineseIndex = 0;
  let englishIndex = 0;
  for (let index = 0; index < boundaries.length - 1; index += 1) {
    const fromMs = boundaries[index];
    const toMs = boundaries[index + 1];
    if (toMs - fromMs < 40) continue;
    const chinese = activeSubtitleText(chineseCues, chineseIndex, fromMs, toMs);
    const english = activeSubtitleText(englishCues, englishIndex, fromMs, toMs);
    chineseIndex = chinese.index;
    englishIndex = english.index;
    if (!chinese.text && !english.text) continue;

    const lines = [];
    if (chinese.text) lines.push(`<c.zh>${escapeSubtitleCueText(chinese.text)}</c>`);
    if (english.text) lines.push(`<c.en>${escapeSubtitleCueText(english.text)}</c>`);
    const text = lines.join('\n');
    const previous = intervals.at(-1);
    if (previous && previous.toMs === fromMs && previous.text === text) {
      previous.toMs = toMs;
    } else {
      intervals.push({ fromMs, toMs, text });
    }
  }

  return buildWebVtt(intervals, { bilingual: true });
}

const mediaGrid = document.querySelector('#mediaGrid');
const emptyState = document.querySelector('#emptyState');
const mediaCount = document.querySelector('#mediaCount');
const librarySection = document.querySelector('#librarySection');
const libraryBody = document.querySelector('#libraryBody');
const libraryToggle = document.querySelector('#libraryToggle');
const librarySearch = document.querySelector('#librarySearch');
const searchEmpty = document.querySelector('#searchEmpty');
const rescanButton = document.querySelector('#rescanButton');
const serverStatus = document.querySelector('#serverStatus');
const cinemaWorkspace = document.querySelector('#cinemaWorkspace');
const playerShell = document.querySelector('#playerShell');
const playerStage = document.querySelector('#playerStage');
const screenFrame = document.querySelector('#screenFrame');
const screenActions = document.querySelector('#screenActions');
const videoPlayer = document.querySelector('#videoPlayer');
const nowPlayingTitle = document.querySelector('#nowPlayingTitle');
const playerMessage = document.querySelector('#playerMessage');
const fullscreenButton = document.querySelector('#fullscreenButton');
const danmakuLayer = document.querySelector('#danmakuLayer');
const danmakuToggle = document.querySelector('#danmakuToggle');
const danmakuSizeButton = document.querySelector('#danmakuSizeButton');
const danmakuStack = document.querySelector('#danmakuStack');
const subtitleOverlay = document.querySelector('#subtitleOverlay');
const subtitleSelect = document.querySelector('#subtitleSelect');
const addSubtitleButton = document.querySelector('#addSubtitleButton');
const subtitleFileInput = document.querySelector('#subtitleFileInput');
const playbackRepairDialog = document.querySelector('#playbackRepairDialog');
const playbackRepairDialogTitle = document.querySelector('#playbackRepairDialogTitle');
const playbackRepairOptions = document.querySelector('#playbackRepairOptions');
const playbackRepairConfirm = document.querySelector('#playbackRepairConfirm');
const aiSubtitleDialog = document.querySelector('#aiSubtitleDialog');
const aiSubtitleDialogTitle = document.querySelector('#aiSubtitleDialogTitle');
const castCheckDialog = document.querySelector('#castCheckDialog');
const castCheckHelp = document.querySelector('#castCheckHelp');
const castCheckFilm = document.querySelector('#castCheckFilm');
const castCheckText = document.querySelector('#castCheckText');
const aiSubtitleOptions = document.querySelector('#aiSubtitleOptions');
const quickComposer = document.querySelector('#quickComposer');
const quickMessageInput = document.querySelector('#quickMessageInput');
const dockNote = document.querySelector('#dockNote');
const roomState = document.querySelector('#roomState');
const openRoomButton = document.querySelector('#openRoomButton');
const endRoomButton = document.querySelector('#endRoomButton');
const sidebarHandle = document.querySelector('#sidebarHandle');
const closeSidebarButton = document.querySelector('#closeSidebarButton');
const unreadBadge = document.querySelector('#unreadBadge');
const sidebarTitle = document.querySelector('#sidebarTitle');
const messagesTab = document.querySelector('#messagesTab');
const sessionsTab = document.querySelector('#sessionsTab');
const messagesPanel = document.querySelector('#messagesPanel');
const sessionsPanel = document.querySelector('#sessionsPanel');
const roomSummary = document.querySelector('#roomSummary');
const messageList = document.querySelector('#messageList');
const sidebarComposer = document.querySelector('#sidebarComposer');
const identitySettings = document.querySelector('#identitySettings');
const currentNameLabel = document.querySelector('#currentNameLabel');
const senderNameInput = document.querySelector('#senderNameInput');
const sidebarMessageInput = document.querySelector('#sidebarMessageInput');
const sessionList = document.querySelector('#sessionList');
const danmakuDock = document.querySelector('#danmakuDock');
const playerControls = document.querySelector('#playerControls');
const playButton = document.querySelector('#playButton');
const muteButton = document.querySelector('#muteButton');
const volumeSlider = document.querySelector('#volumeSlider');
const volumeFill = document.querySelector('#volumeFill');
const timeCurrent = document.querySelector('#timeCurrent');
const timeDuration = document.querySelector('#timeDuration');
const seekBar = document.querySelector('#seekBar');
const seekPlayed = document.querySelector('#seekPlayed');
const seekBuffered = document.querySelector('#seekBuffered');
const seekHover = document.querySelector('#seekHover');
const seekThumb = document.querySelector('#seekThumb');
const seekTip = document.querySelector('#seekTip');
const ccButton = document.querySelector('#ccButton');
const ccMenu = document.querySelector('#ccMenu');
const sizeMenu = document.querySelector('#sizeMenu');
const composerSlot = document.querySelector('#composerSlot');
const screenOsd = document.querySelector('#screenOsd');

const STORAGE = {
  danmaku: 'owc-danmaku-enabled',
  // 12/7 换了一套大小（旧的 S 成了现在的 L），换个钥匙，旧的选择不带过来，从 M 开始
  danmakuSize: 'owc-danmaku-size-v2',
  volume: 'owc-volume',
  muted: 'owc-muted',
  senderName: 'owc-sender-name',
  playbackProgress: 'owc-playback-progress-v1',
  subtitleChoices: 'owc-subtitle-choices-v1',
  lastMedia: 'owc-last-media-id',
  libraryCollapsed: 'owc-library-collapsed',
  directPlayReady: 'owc-direct-play-ready-v3'
};

let activeMediaId = null;
let activeMediaPlayable = false;
const subtitleDiscoveryPromises = new Map();
let currentItems = [];
let activeRoom = null;
let selectedRoom = null;
let rooms = [];
let messages = [];
let sidebarOpen = false;
let unreadCount = 0;
let messagePollToken = 0;
let pendingSeekMs = null;
let timelineShown = new Set();
let lastTimelineMs = -1;
// 屏幕上的话怎么出现——改这一行就换：
//   'stack'  左边偏下一列，像直播间的评论：新的从底下冒出来把旧的往上推，按字数停一会儿再慢慢淡掉（12/6 她选的）
//   'scroll' 从右往左飘的老式弹幕
const DANMAKU_DISPLAY_MODE = 'stack';
// 一条短弹幕横穿整个屏幕的秒数。速度 = 屏宽 / 这个数，所以同一屏上每条一样快、不会追尾；
// 长的多走自己那段长度，自然多停一会儿。
const DANMAKU_CROSS_SECONDS = 9;
// 侧边那列的字号，按画面宽度（cqw）走，窗口、全屏一个比例。12/7 她说太大、全屏盖住三分之一的画面：
// 旧的 S 成了新的 L；新的 S 跟名字（阿夜/阿柒那两个小字）一样大；M 在中间。floor 是小窗口里的下限。
const DANMAKU_SIZES = {
  s: { label: 'Small', cqw: 0.68, floor: 12 },
  m: { label: 'Medium', cqw: 0.875, floor: 13 },
  l: { label: 'Large', cqw: 1.07, floor: 15 }
};
const danmakuLaneTails = [];
const danmakuAnimations = new Set();
// 侧边一列：最多几条同时在屏上；每条停 4 秒 + 每字 0.2 秒（最多 45 秒，长的要读得完），只在片子播着时倒数。
const STACK_MAX_VISIBLE = 5;
const STACK_GAP_PX = 10;
const STACK_FADE_MS = 1400;
const stackEntries = [];
let danmakuSize = DANMAKU_SIZES[localStorage.getItem(STORAGE.danmakuSize)] ? localStorage.getItem(STORAGE.danmakuSize) : 'm';
let playbackSyncTimer = null;
let controlsHideTimer = null;
let openMenu = null;
let seekDragging = false;
let volumeDragging = false;
let osdTimer = null;
let lastProgressWriteAt = 0;
let danmakuEnabled = localStorage.getItem(STORAGE.danmaku) !== 'false';
let playbackProgress = readStoredObject(STORAGE.playbackProgress);
let subtitleChoices = readStoredObject(STORAGE.subtitleChoices);
let directPlayReady = readStoredObject(STORAGE.directPlayReady);
let activeSubtitleObjectUrls = [];
let subtitleLoadToken = 0;

const storedName = localStorage.getItem(STORAGE.senderName) || 'Viewer';
senderNameInput.value = storedName;
currentNameLabel.textContent = storedName;

function readStoredObject(key) {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || '{}');
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function writeStoredObject(key, value) {
  localStorage.setItem(key, JSON.stringify(value));
}

function mediaPlaybackFingerprint(item) {
  return `${item?.size || 0}:${item?.modifiedAt || ''}`;
}

function browserDirectPlayReady(item) {
  return Boolean(item && directPlayReady[item.id] === mediaPlaybackFingerprint(item));
}

function markBrowserDirectPlayReady(item) {
  if (!item) return;
  directPlayReady[item.id] = mediaPlaybackFingerprint(item);
  writeStoredObject(STORAGE.directPlayReady, directPlayReady);
}

function clearBrowserDirectPlayReady(item) {
  if (!item || !(item.id in directPlayReady)) return;
  delete directPlayReady[item.id];
  writeStoredObject(STORAGE.directPlayReady, directPlayReady);
}

function playbackReadyForCurrentBrowser(item) {
  return Boolean(item && (item.compatibilityStatus === 'ready' || browserDirectPlayReady(item)));
}

function canConfirmDirectPlay(item) {
  return Boolean(
    item
    && item.id === activeMediaId
    && activeMediaPlayable
    && item.compatibilityStatus !== 'ready'
    && !browserDirectPlayReady(item)
  );
}

function confirmDirectPlayReady(item) {
  if (!canConfirmDirectPlay(item)) return;
  markBrowserDirectPlayReady(item);
  renderMedia(currentItems);
  renderRoomState();
  setPlayerNotice('Marked Ready for this browser. Picture and sound were confirmed by the viewer.');
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return 'Unknown size';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(unitIndex === 0 ? 0 : 1)} ${units[unitIndex]}`;
}

function formatFilmTime(milliseconds) {
  const totalSeconds = Math.max(0, Math.floor(Number(milliseconds || 0) / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
    : `${minutes}:${String(seconds).padStart(2, '0')}`;
}

function formatSessionDate(value) {
  if (!value) return 'Unknown time';
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  }).format(new Date(value));
}

function delay(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, {
    cache: 'no-store',
    ...options,
    headers: {
      ...(options.body ? { 'content-type': 'application/json' } : {}),
      ...(options.headers || {})
    }
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `Request failed with ${response.status}`);
  return payload;
}

function currentMedia() {
  return currentItems.find((item) => item.id === activeMediaId) || null;
}

function removeSubtitleTracks({ revokeObjects = true } = {}) {
  // 12/6：换片子以后屏幕上还挂着上一部（The Post）的字幕。光拔掉 <track>，Safari 里那条 TextTrack
  // 还是 showing，旧的字照样画。拔之前先把所有字幕轨关掉。
  Array.from(videoPlayer.textTracks || []).forEach((t) => { try { t.mode = 'disabled'; } catch {} });
  videoPlayer.querySelectorAll('track[data-owc-subtitle]').forEach((track) => track.remove());
  renderSubtitleOverlay();
  if (revokeObjects) {
    activeSubtitleObjectUrls.forEach((url) => URL.revokeObjectURL(url));
    activeSubtitleObjectUrls = [];
  }
}

function createSubtitleObjectUrl(webVtt) {
  const url = URL.createObjectURL(new Blob([webVtt], { type: 'text/vtt' }));
  activeSubtitleObjectUrls.push(url);
  return url;
}

async function fetchSubtitleText(track) {
  const response = await fetch(track.url, { cache: 'no-store' });
  if (!response.ok) throw new Error(`Subtitle request failed with ${response.status}.`);
  return response.text();
}

function bilingualPair(item) {
  const tracks = item?.subtitleTracks || [];
  const chinese = tracks.find((track) => (
    /^(chi|zho|zh)(-|$)/i.test(track.language || '')
    && /simplified|简体/i.test(`${track.title || ''} ${track.label || ''}`)
  )) || tracks.find((track) => /^(chi|zho|zh)(-|$)/i.test(track.language || '') && track.default)
    || tracks.find((track) => /^(chi|zho|zh)(-|$)/i.test(track.language || ''));
  const english = tracks.find((track) => /^(eng|en)(-|$)/i.test(track.language || ''));
  return chinese && english ? { chinese, english } : null;
}

function bilingualChoiceValue(item) {
  const pair = bilingualPair(item);
  return pair ? `bilingual:${pair.chinese.id}+${pair.english.id}` : null;
}

function srtToWebVtt(text) {
  const normalized = String(text || '').replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n').trim();
  if (/^WEBVTT(?:\s|$)/i.test(normalized)) return `${normalized}\n`;
  if (!/\d{2}:\d{2}:\d{2},\d{3}\s+-->\s+\d{2}:\d{2}:\d{2},\d{3}/.test(normalized)) {
    throw new Error('This subtitle is not a recognizable SRT or WebVTT file.');
  }
  return `WEBVTT\n\n${normalized.replace(/(\d{2}:\d{2}:\d{2}),(\d{3})/g, '$1.$2')}\n`;
}

function subtitleOptionLabel(track) {
  const language = track.language && track.language !== 'und' ? track.language.toUpperCase() : '';
  const label = track.title || track.label || 'Subtitle';
  return [label, language].filter(Boolean).join(' · ');
}

function preferredAiDialogueTrackId(item) {
  const tracks = item?.subtitleTracks || [];
  const stored = String(subtitleChoices[item?.id] || '');
  if (stored.startsWith('server:')) {
    const trackId = stored.slice('server:'.length);
    if (tracks.some((track) => track.id === trackId)) return trackId;
  }
  if (stored.startsWith('bilingual:')) {
    const chineseTrackId = bilingualPair(item)?.chinese?.id;
    if (chineseTrackId && tracks.some((track) => track.id === chineseTrackId)) return chineseTrackId;
  }
  return tracks.find((track) => track.default)?.id || tracks[0]?.id || null;
}

function choosePlaybackRepair(item) {
  playbackRepairDialogTitle.textContent = `Repair playback for ${item.title}`;
  const inputs = [...playbackRepairOptions.querySelectorAll('input[name="playbackRepair"]')];
  for (const input of inputs) input.checked = false;
  playbackRepairConfirm.disabled = true;

  return new Promise((resolve) => {
    const handleChange = () => {
      playbackRepairConfirm.disabled = !playbackRepairOptions.querySelector('input[name="playbackRepair"]:checked');
    };
    const handleCancel = (event) => {
      event.preventDefault();
      playbackRepairDialog.close('cancel');
    };
    const handleClose = () => {
      playbackRepairDialog.removeEventListener('cancel', handleCancel);
      playbackRepairOptions.removeEventListener('change', handleChange);
      const selected = playbackRepairOptions.querySelector('input[name="playbackRepair"]:checked');
      resolve(playbackRepairDialog.returnValue === 'confirm' ? selected?.value || undefined : undefined);
    };
    playbackRepairOptions.addEventListener('change', handleChange);
    playbackRepairDialog.addEventListener('cancel', handleCancel, { once: true });
    playbackRepairDialog.addEventListener('close', handleClose, { once: true });
    playbackRepairDialog.showModal();
  });
}

function chooseAiDialogueTrack(item) {
  const tracks = item?.subtitleTracks || [];
  if (tracks.length === 0) return Promise.resolve(null);

  aiSubtitleDialogTitle.textContent = `Choose subtitles for ${item.title}`;
  aiSubtitleOptions.replaceChildren();
  const preferredTrackId = preferredAiDialogueTrackId(item);

  for (const track of tracks) {
    const option = document.createElement('label');
    option.className = 'ai-subtitle-option';

    const input = document.createElement('input');
    input.type = 'radio';
    input.name = 'aiDialogueTrack';
    input.value = track.id;
    input.checked = track.id === preferredTrackId;

    const label = document.createElement('span');
    const notes = [track.default ? 'default' : null, track.forced ? 'forced' : null].filter(Boolean);
    label.textContent = `${subtitleOptionLabel(track)}${notes.length ? ` · ${notes.join(', ')}` : ''}`;
    option.append(input, label);
    aiSubtitleOptions.append(option);
  }

  return new Promise((resolve) => {
    const handleCancel = (event) => {
      event.preventDefault();
      aiSubtitleDialog.close('cancel');
    };
    const handleClose = () => {
      aiSubtitleDialog.removeEventListener('cancel', handleCancel);
      const selected = aiSubtitleOptions.querySelector('input[name="aiDialogueTrack"]:checked');
      resolve(aiSubtitleDialog.returnValue === 'confirm' ? selected?.value || null : undefined);
    };
    aiSubtitleDialog.addEventListener('cancel', handleCancel, { once: true });
    aiSubtitleDialog.addEventListener('close', handleClose, { once: true });
    aiSubtitleDialog.showModal();
  });
}

function appendSubtitleTrack({ src, label, language = 'und' }) {
  const element = document.createElement('track');
  element.dataset.owcSubtitle = 'true';
  element.kind = 'subtitles';
  element.label = label;
  element.srclang = language;
  element.src = src;
  element.default = true;
  // 字幕不让浏览器自己画（::cue 在 Safari 里调不了大小，还会被进度条压住），
  // 轨道设成 hidden，cuechange 时画到 #subtitleOverlay 上，位置大小都归我们管。
  element.track.addEventListener('cuechange', renderSubtitleOverlay);
  element.addEventListener('load', () => {
    element.track.mode = 'hidden';
    renderSubtitleOverlay();
  }, { once: true });
  element.addEventListener('error', () => {
    setPlayerNotice('The subtitle track could not be loaded.', true);
  }, { once: true });
  videoPlayer.append(element);
  queueMicrotask(() => {
    try {
      element.track.mode = 'hidden';
    } catch {
      // The load listener will enable it when the browser finishes parsing WebVTT.
    }
  });
}

function ownSubtitleTrack() {
  const element = videoPlayer.querySelector('track[data-owc-subtitle]');
  return element?.track || null;
}

function renderSubtitleOverlay() {
  const track = ownSubtitleTrack();
  const cues = track && track.mode !== 'disabled' ? Array.from(track.activeCues || []) : [];
  subtitleOverlay.replaceChildren();
  for (const cue of cues) {
    const line = document.createElement('div');
    line.className = 'subtitle-cue';
    if (typeof cue.getCueAsHTML === 'function') line.append(cue.getCueAsHTML());
    else line.textContent = cue.text || '';
    subtitleOverlay.append(line);
  }
  // 字幕超过两行时，侧边那列往上让（读一次高度，只在换句时发生）。
  const extra = cues.length ? Math.max(0, subtitleOverlay.offsetHeight - subtitleReserveHeight()) : 0;
  screenFrame.style.setProperty('--subtitle-extra', `${Math.round(extra)}px`);
}

function subtitleReserveHeight() {
  // 和 styles.css 里 --subtitle-reserve 一致：两行字幕的高度 = 字号 × 2.9。
  const fontSize = parseFloat(getComputedStyle(subtitleOverlay).fontSize);
  return Number.isFinite(fontSize) ? fontSize * 2.9 : 0;
}

function renderSubtitleOptions(item, { localLabel = null, selectedValue = 'off' } = {}) {
  subtitleSelect.replaceChildren();
  const off = document.createElement('option');
  off.value = 'off';
  off.textContent = 'Subtitles off';
  subtitleSelect.append(off);

  const bilingualValue = bilingualChoiceValue(item);
  if (bilingualValue) {
    const option = document.createElement('option');
    option.value = bilingualValue;
    option.textContent = '双语 · 简中 + English';
    subtitleSelect.append(option);
  }

  for (const track of item?.subtitleTracks || []) {
    const option = document.createElement('option');
    option.value = `server:${track.id}`;
    option.textContent = subtitleOptionLabel(track);
    subtitleSelect.append(option);
  }

  if (localLabel) {
    const option = document.createElement('option');
    option.value = 'local';
    option.textContent = `${localLabel} · local`;
    subtitleSelect.append(option);
  }

  subtitleSelect.disabled = !item;
  subtitleSelect.value = [...subtitleSelect.options].some((option) => option.value === selectedValue)
    ? selectedValue
    : 'off';
  addSubtitleButton.disabled = !item;
  syncCcControl();
}

function preferredSubtitleChoice(item) {
  const stored = String(subtitleChoices[item.id] || '');
  if (stored === 'off') return 'off';
  if (stored.startsWith('bilingual:') && stored === bilingualChoiceValue(item)) return stored;
  if (stored.startsWith('server:')) {
    const id = stored.slice('server:'.length);
    if ((item.subtitleTracks || []).some((track) => track.id === id)) return stored;
  }
  const defaultTrack = (item.subtitleTracks || []).find((track) => track.default)
    || (item.subtitleTracks || [])[0];
  return defaultTrack ? `server:${defaultTrack.id}` : 'off';
}

async function applySubtitleChoice(choice, { persist = true } = {}) {
  const item = currentMedia();
  const mediaId = item?.id || null;
  const token = ++subtitleLoadToken;
  removeSubtitleTracks();
  if (!item) {
    renderSubtitleOptions(null);
    return;
  }

  renderSubtitleOptions(item, { selectedValue: choice });
  try {
    if (choice.startsWith('bilingual:')) {
      const pair = bilingualPair(item);
      if (!pair || choice !== bilingualChoiceValue(item)) throw new Error('The bilingual subtitle pair is unavailable.');
      const [chineseText, englishText] = await Promise.all([
        fetchSubtitleText(pair.chinese),
        fetchSubtitleText(pair.english)
      ]);
      if (token !== subtitleLoadToken || currentMedia()?.id !== mediaId) return;
      const src = createSubtitleObjectUrl(mergeBilingualWebVtt(chineseText, englishText));
      appendSubtitleTrack({ src, label: '简中 + English', language: 'mul' });
    } else if (choice.startsWith('server:')) {
      const id = choice.slice('server:'.length);
      const track = (item.subtitleTracks || []).find((candidate) => candidate.id === id);
      if (!track) throw new Error('The selected subtitle track is unavailable.');
      const text = await fetchSubtitleText(track);
      if (token !== subtitleLoadToken || currentMedia()?.id !== mediaId) return;
      const src = createSubtitleObjectUrl(styleWebVttForPlayback(text));
      appendSubtitleTrack({
        src,
        label: track.label || track.title || track.language || 'Subtitle',
        language: track.language || 'und'
      });
    }

    if (persist) {
      subtitleChoices[item.id] = choice;
      writeStoredObject(STORAGE.subtitleChoices, subtitleChoices);
    }
  } catch (error) {
    if (token !== subtitleLoadToken) return;
    removeSubtitleTracks();
    renderSubtitleOptions(item, { selectedValue: 'off' });
    setPlayerNotice(error.message, true);
  }
}

function setupSubtitles(item) {
  subtitleLoadToken += 1;
  removeSubtitleTracks();
  if (!item) {
    renderSubtitleOptions(null);
    return;
  }
  const choice = preferredSubtitleChoice(item);
  renderSubtitleOptions(item, { selectedValue: choice });
  void applySubtitleChoice(choice, { persist: false });
}

async function discoverEmbeddedSubtitles(item) {
  if (!item || (item.subtitleTracks || []).length > 0) return item;
  const existing = subtitleDiscoveryPromises.get(item.id);
  if (existing) return existing;

  const discovery = (async () => {
    try {
      const payload = await fetchJson(`/api/media/${item.id}/subtitles/prepare`, { method: 'POST' });
      if (payload.media) {
        Object.assign(item, payload.media);
        if (activeMediaId === item.id) setupSubtitles(item);
      }
      return item;
    } catch (error) {
      subtitleDiscoveryPromises.delete(item.id);
      console.warn('Embedded subtitle discovery failed:', error);
      return item;
    }
  })();

  subtitleDiscoveryPromises.set(item.id, discovery);
  return discovery;
}

async function addLocalSubtitle(file) {
  const item = currentMedia();
  if (!item || !file) return;
  const extension = file.name.toLocaleLowerCase().split('.').at(-1);
  if (!['srt', 'vtt'].includes(extension)) {
    throw new Error('Choose an SRT or VTT subtitle file.');
  }

  const webVtt = styleWebVttForPlayback(srtToWebVtt(await file.text()));
  subtitleLoadToken += 1;
  removeSubtitleTracks();
  const src = createSubtitleObjectUrl(webVtt);
  renderSubtitleOptions(item, { localLabel: file.name, selectedValue: 'local' });
  appendSubtitleTrack({
    src,
    label: file.name,
    language: 'und'
  });
  subtitleSelect.value = 'local';
  syncCcControl();
}

function roomIsWritable() {
  return Boolean(selectedRoom && activeRoom && selectedRoom.id === activeRoom.id && selectedRoom.status === 'active');
}

function setPlayerNotice(text, isError = false) {
  playerMessage.textContent = text;
  playerMessage.classList.toggle('error', isError);
}

function normalizeSearch(value) {
  return String(value || '').normalize('NFKC').toLocaleLowerCase().trim();
}

function updateCount(total, visible = total) {
  const filtered = Boolean(normalizeSearch(librarySearch.value));
  if (filtered) {
    mediaCount.textContent = `${visible} of ${total} films`;
    return;
  }
  mediaCount.textContent = `${total} ${total === 1 ? 'film' : 'films'}`;
}

function setLibraryCollapsed(collapsed, { persist = true } = {}) {
  librarySection.classList.toggle('collapsed', collapsed);
  libraryToggle.setAttribute('aria-expanded', String(!collapsed));
  libraryToggle.setAttribute('title', collapsed ? 'Expand film strip' : 'Collapse film strip');
  libraryToggle.querySelector('i[aria-hidden="true"]').textContent = collapsed ? '⌄' : '⌃';
  libraryBody.setAttribute('aria-hidden', String(collapsed));
  libraryBody.inert = collapsed;
  if (persist) localStorage.setItem(STORAGE.libraryCollapsed, String(collapsed));
}

function syncLibraryBrowseHeight() {
  const height = Math.round(cinemaWorkspace.getBoundingClientRect().height);
  if (height > 0) librarySection.style.setProperty('--cinema-workspace-height', `${height}px`);
}

function applyMediaFilter() {
  const query = normalizeSearch(librarySearch.value);
  let visible = 0;

  document.querySelectorAll('.media-card').forEach((card) => {
    const matches = !query || card.dataset.searchText.includes(query);
    card.hidden = !matches;
    if (matches) visible += 1;
  });

  emptyState.hidden = currentItems.length !== 0;
  searchEmpty.hidden = currentItems.length === 0 || visible !== 0;
  updateCount(currentItems.length, visible);
}

function compatibilityLabel(item) {
  if (playbackReadyForCurrentBrowser(item)) return 'Ready';
  switch (item.compatibilityStatus) {
    case 'checking': return 'Checking codecs';
    case 'processing': return 'Preparing file';
    case 'prepared': return 'Retest playback';
    case 'error': return 'Preparation failed';
    default: return 'Not confirmed';
  }
}

function compatibilityBadgeStatus(item) {
  return playbackReadyForCurrentBrowser(item)
    ? 'ready'
    : item.compatibilityStatus || 'unchecked';
}

// 12/11：「Prepare for AI viewing」走家里的消化（cinema digest，见 src/nox-digest.mjs、nox-feed/digestd.py）。
// 旧的 AI package（给 MCP 用的观察包）没人用了，按钮不再做它。
function digestOf(item) {
  return item?.noxDigest || { state: 'idle' };
}

function digestMinutes(digest) {
  const done = Number(digest.done) || 0;
  const total = Number(digest.total) || 0;
  return total ? `${Math.min(done, total)}/${total} min` : `${done} min`;
}

function digestButtonLabel(item) {
  const digest = digestOf(item);
  switch (digest.state) {
    case 'queued': return digest.queuePosition > 1 ? `Queued · #${digest.queuePosition}` : 'Queued';
    case 'preparing': return 'Finding the cast…';
    case 'confirm': return 'Check the cast';
    case 'digesting': return `AI preparing · ${digestMinutes(digest)}`;
    case 'done': return 'AI ready · prepare again';
    case 'failed': return 'Try AI preparation again';
    default: return 'Prepare for AI viewing';
  }
}

function digestNote(item) {
  const digest = digestOf(item);
  const pkg = digest.package;
  const home = digestHomeOnline ? '' : ' Home is not connected right now; it starts as soon as it is.';
  switch (digest.state) {
    case 'queued':
      return (digest.queuePosition > 1 || digestHomeBusy
        ? 'Waiting for the film ahead of it. Only one is prepared at a time.'
        : 'Queued. Home picks it up within a minute.') + home;
    case 'preparing':
      return digest.reason || 'Looking up the cast on Wikipedia.';
    case 'confirm':
      return `Not sure this is the right film (${digest.reason || 'several matches'}). Tap the button to check the cast.`;
    case 'digesting':
      return `Watching minute by minute: ${digestMinutes(digest)}. About 20–25 minutes for a whole film; keep this Mac awake and the cinema open.`;
    case 'done':
      return digest.castSummary ? `Ready. Cast: ${digest.castSummary}` : `Ready${pkg?.total ? ` · ${pkg.done}/${pkg.total} min` : ''}.`;
    case 'failed':
      return `Failed: ${digest.reason || 'unknown reason'}`;
    default:
      return pkg?.done ? `Partly prepared · ${pkg.done}/${pkg.total || '?'} min. Press to continue.` : 'Not prepared for AI viewing yet.';
  }
}

function aiExperienceWarning(item) {
  const digest = digestOf(item);
  if (digest.state === 'done') return null;
  if (digest.state === 'digesting' || digest.state === 'queued' || digest.state === 'preparing') {
    return 'AI preparation is still running. The room can still open, but AI will only see the minutes prepared so far.';
  }
  return 'This film has not been prepared for AI viewing. The room can still open, but AI will be watching without notes.';
}

function confirmAiExperience(item) {
  const warning = aiExperienceWarning(item);
  if (!warning) return true;
  return window.confirm(`${warning}\n\nOpen the room anyway?`);
}

function saveViewerName({ collapse = false } = {}) {
  const name = senderNameInput.value.trim() || 'Viewer';
  senderNameInput.value = name;
  currentNameLabel.textContent = name;
  localStorage.setItem(STORAGE.senderName, name);
  if (collapse) identitySettings.open = false;
  return name;
}

function savedProgressFor(mediaId) {
  const value = Number(playbackProgress[mediaId]);
  return Number.isFinite(value) && value >= 0 ? value : null;
}

function savePlaybackProgress({ force = false } = {}) {
  if (!activeMediaId || !Number.isFinite(videoPlayer.currentTime)) return;
  const now = Date.now();
  if (!force && now - lastProgressWriteAt < 1500) return;
  playbackProgress[activeMediaId] = Math.max(0, Math.round(videoPlayer.currentTime * 1000));
  writeStoredObject(STORAGE.playbackProgress, playbackProgress);
  localStorage.setItem(STORAGE.lastMedia, activeMediaId);
  lastProgressWriteAt = now;
}

// 控制条和右边的小把手一起出现、一起藏：鼠标一动就出来，停 2.4 秒藏起来。
// 暂停着、菜单开着、正在拖进度条、焦点在控制条或输入框里，都不藏。
const CONTROLS_IDLE_MS = 2400;

function controlsPinned() {
  return screenActions.matches(':focus-within')
    || playerControls.matches(':focus-within')
    || playerControls.matches(':hover')
    || Boolean(openMenu)
    || seekDragging
    || volumeDragging
    || (videoPlayer.paused && playerShell.classList.contains('has-media'));
}

function hideControlsIfIdle() {
  if (controlsPinned()) {
    controlsHideTimer = setTimeout(hideControlsIfIdle, CONTROLS_IDLE_MS);
    return;
  }
  playerShell.classList.remove('controls-visible');
}

function showScreenActions({ linger = true } = {}) {
  playerShell.classList.add('controls-visible');
  clearTimeout(controlsHideTimer);
  if (!linger) return;
  controlsHideTimer = setTimeout(hideControlsIfIdle, CONTROLS_IDLE_MS);
}

function hideScreenActionsSoon() {
  clearTimeout(controlsHideTimer);
  controlsHideTimer = setTimeout(hideControlsIfIdle, 260);
}

function setSidebarOpen(open) {
  sidebarOpen = open;
  cinemaWorkspace.classList.toggle('sidebar-open', open);
  sidebarHandle.setAttribute('aria-expanded', String(open));
  sidebarHandle.setAttribute('title', open ? 'Close room sidebar' : 'Open room sidebar');
  sidebarHandle.querySelector('span[aria-hidden="true"]').textContent = open ? '▶' : '◀';
  if (open) {
    unreadCount = 0;
    renderUnread();
  }
  showScreenActions();
}

function setSidebarView(view) {
  const showMessages = view === 'messages';
  messagesPanel.hidden = !showMessages;
  sessionsPanel.hidden = showMessages;
  messagesTab.classList.toggle('active', showMessages);
  sessionsTab.classList.toggle('active', !showMessages);
  messagesTab.setAttribute('aria-selected', String(showMessages));
  sessionsTab.setAttribute('aria-selected', String(!showMessages));
  sidebarTitle.textContent = showMessages ? 'Room messages' : 'Past sessions';
}

function renderUnread() {
  unreadBadge.hidden = unreadCount === 0;
  unreadBadge.textContent = String(Math.min(unreadCount, 99));
}

function clearDanmaku() {
  danmakuAnimations.forEach((animation) => animation.cancel());
  danmakuAnimations.clear();
  danmakuLaneTails.length = 0;
  danmakuLayer.replaceChildren();
  stackEntries.forEach((entry) => clearTimeout(entry.timer));
  stackEntries.length = 0;
  danmakuStack.replaceChildren();
}

function danmakuModeFor() {
  return DANMAKU_DISPLAY_MODE === 'scroll' ? 'scroll' : 'stack';
}

function buildDanmakuText(node, message) {
  const sender = document.createElement('b');
  sender.textContent = message.senderName;
  const content = document.createElement('span');
  content.textContent = message.content;
  node.append(sender, content);
}

function spawnDanmaku(message) {
  if (!danmakuEnabled || !selectedRoom) return;
  if (danmakuModeFor(message) === 'stack') pushStackMessage(message);
  else spawnScrollingDanmaku(message);
}

// 12/6 她说全屏看弹幕“像动态模糊、帧率低、看不清”。以前是 CSS keyframes 走 100vw+自身宽，
// 8–15 秒走完：大屏上每秒三四百像素，再加 5px 的发光阴影，字一动就糊；轨道按 %5 轮流排，会叠。
// 现在：Web Animations 只动 translate3d（合成器线程，不碰布局），速度按屏宽定（屏宽 / 9 秒），
// 每条一样快不追尾；轨道按真实字高排，空出来才放下一条。
function spawnScrollingDanmaku(message) {
  const node = document.createElement('div');
  node.className = `danmaku-item sender-${message.senderKind || 'user'}`;
  buildDanmakuText(node, message);
  const layerWidth = danmakuLayer.clientWidth;
  node.style.transform = `translate3d(${layerWidth}px, 0, 0)`;
  danmakuLayer.append(node);

  // 唯一一次读尺寸：刚放进去的这条有多宽多高。
  const itemWidth = node.offsetWidth;
  const laneHeight = node.offsetHeight * 1.12;
  const laneCount = Math.max(1, Math.floor(danmakuLayer.clientHeight / laneHeight));
  const speed = Math.max(1, layerWidth) / DANMAKU_CROSS_SECONDS; // px / s
  const gap = Math.max(24, laneHeight);

  let lane = 0;
  let bestWait = Infinity;
  for (let index = 0; index < laneCount; index += 1) {
    const tail = danmakuLaneTails[index];
    // 这条轨上一条的尾巴还要多久离开右边缘（按动画自己的时钟算，暂停也准）。
    const wait = tail && tail.animation.playState !== 'finished' && tail.animation.playState !== 'idle'
      ? tail.clearMs - (tail.animation.currentTime || 0)
      : -Infinity;
    if (wait <= 0) { lane = index; bestWait = wait; break; }
    if (wait < bestWait) { lane = index; bestWait = wait; }
  }

  const y = Math.round(lane * laneHeight);
  const durationMs = ((layerWidth + itemWidth) / speed) * 1000;
  const animation = node.animate([
    { transform: `translate3d(${layerWidth}px, ${y}px, 0)` },
    { transform: `translate3d(${-itemWidth}px, ${y}px, 0)` }
  ], { duration: durationMs, easing: 'linear', fill: 'forwards' });
  node.style.transform = `translate3d(${layerWidth}px, ${y}px, 0)`;
  danmakuLaneTails[lane] = { animation, clearMs: ((itemWidth + gap) / speed) * 1000 };
  danmakuAnimations.add(animation);
  animation.addEventListener('finish', () => {
    danmakuAnimations.delete(animation);
    node.remove();
  }, { once: true });
}

function stackLifetimeMs(text) {
  return Math.min(45, 4 + 0.2 * Array.from(String(text || '')).length) * 1000;
}

// 侧边一列的排版：每条是一个绝对定位的槽，只改它的 translate3d（CSS transition 走合成器），
// 新的在最底下，旧的按高度往上叠。高度只在放进来、换字号、换窗口大小时量一次。
// 12/7：以前一条长话自己就比这一列高，会把自己算成“顶出去了”当场淡掉——最新的那条反而看不见。
// 现在最新的一条永远留着；放不下时走的只是上面老的。最新的一条比整列还高，就顶着列的上沿往下排。
function layoutStack({ measure = false } = {}) {
  const limit = danmakuStack.clientHeight;
  const newest = stackEntries.findLast((entry) => !entry.leaving);
  let offset = 0;
  let kept = 0;
  for (let index = stackEntries.length - 1; index >= 0; index -= 1) {
    const entry = stackEntries[index];
    if (measure || !entry.height) entry.height = entry.slot.offsetHeight;
    const y = entry === newest && entry.height > limit ? entry.height - limit : -offset;
    entry.slot.style.transform = `translate3d(0, ${Math.round(y)}px, 0)`;
    offset += entry.height + STACK_GAP_PX;
    if (entry.leaving) continue;
    kept += 1;
    if (entry === newest) continue;
    const overflow = offset - STACK_GAP_PX > limit || kept > STACK_MAX_VISIBLE;
    if (overflow) fadeStackEntry(entry, { quick: true });
  }
}

function pushStackMessage(message) {
  const slot = document.createElement('div');
  slot.className = 'stack-slot';
  const item = document.createElement('div');
  item.className = `stack-item sender-${message.senderKind || 'user'}`;
  buildDanmakuText(item, message);
  slot.append(item);
  slot.style.transform = 'translate3d(0, 0, 0)';
  danmakuStack.append(slot);

  // 新的比上面那条晚走：最老的总是先淡掉，中间不会空出洞。
  const older = stackEntries.findLast((entry) => !entry.leaving);
  const entry = {
    slot,
    item,
    height: 0,
    leaving: false,
    timer: null,
    remainingMs: Math.max(stackLifetimeMs(message.content), (older ? stackRemainingMs(older) : 0) + 300),
    startedAt: 0
  };
  stackEntries.push(entry);
  layoutStack();
  item.animate([
    { opacity: 0, transform: 'translate3d(0, 14px, 0) scale(0.98)' },
    { opacity: 1, transform: 'translate3d(0, 0, 0) scale(1)' }
  ], { duration: 360, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' });
  if (!videoPlayer.paused) startStackTimer(entry);
}

function stackRemainingMs(entry) {
  return entry.timer ? Math.max(0, entry.remainingMs - (performance.now() - entry.startedAt)) : entry.remainingMs;
}

function startStackTimer(entry) {
  if (entry.leaving || entry.timer) return;
  entry.startedAt = performance.now();
  entry.timer = setTimeout(() => fadeStackEntry(entry), entry.remainingMs);
}

function holdStackTimer(entry) {
  if (!entry.timer) return;
  clearTimeout(entry.timer);
  entry.timer = null;
  entry.remainingMs = Math.max(0, entry.remainingMs - (performance.now() - entry.startedAt));
}

function fadeStackEntry(entry, { quick = false } = {}) {
  if (entry.leaving) return;
  entry.leaving = true;
  clearTimeout(entry.timer);
  entry.timer = null;
  // 到点的慢慢淡掉；被新话挤出去的（超条数、超高度）快一点走，别在上面挂着。
  const animation = entry.item.animate(quick ? [
    { opacity: 1, transform: 'translate3d(0, 0, 0)' },
    { opacity: 0, transform: 'translate3d(0, -12px, 0)' }
  ] : [
    { opacity: 1 },
    { opacity: 0 }
  ], { duration: quick ? 520 : STACK_FADE_MS, easing: quick ? 'ease-out' : 'ease-in', fill: 'forwards' });
  animation.addEventListener('finish', () => {
    const index = stackEntries.indexOf(entry);
    if (index >= 0) stackEntries.splice(index, 1);
    entry.slot.remove();
    layoutStack();
  }, { once: true });
}

function setOverlayMotion(playing) {
  for (const animation of danmakuAnimations) {
    if (playing && animation.playState === 'paused') animation.play();
    else if (!playing && animation.playState === 'running') animation.pause();
  }
  // 侧边那列：暂停时都停住不走，她可以慢慢读；接着播再倒数。
  for (const entry of stackEntries) {
    if (playing) startStackTimer(entry);
    else holdStackTimer(entry);
  }
}

function applyDanmakuSize() {
  const size = DANMAKU_SIZES[danmakuSize];
  screenFrame.style.setProperty('--danmaku-font', `max(${size.floor}px, ${size.cqw}cqw)`);
  screenFrame.dataset.msgSize = danmakuSize;
  danmakuSizeButton.title = `Message size · ${size.label}`;
  // 字号变了，侧边那列每条的高度都重算。
  layoutStack({ measure: true });
}

function updateDanmakuControls() {
  danmakuToggle.setAttribute('aria-pressed', String(danmakuEnabled));
  danmakuToggle.setAttribute('aria-label', danmakuEnabled ? 'Hide messages on screen' : 'Show messages on screen');
  danmakuToggle.title = danmakuEnabled ? 'Messages on screen · on' : 'Messages on screen · off';
  danmakuToggle.classList.toggle('off', !danmakuEnabled);
  quickComposer.hidden = !(danmakuEnabled && roomIsWritable());

  if (!selectedRoom) {
    dockNote.textContent = 'Open the room when the story asks for company.';
  } else if (selectedRoom.status === 'ended') {
    dockNote.textContent = danmakuEnabled ? 'Old words return with their frames.' : 'The room remembers quietly.';
  } else if (!danmakuEnabled) {
    dockNote.textContent = 'The room is speaking off-screen.';
  } else {
    dockNote.textContent = 'Words drift with the frame.';
  }

  if (!danmakuEnabled) clearDanmaku();
}

function resetTimeline(positionMs = 0) {
  lastTimelineMs = Math.max(-1, positionMs - 1);
  timelineShown = new Set(
    messages
      .filter((message) => message.mediaTimeMs < positionMs)
      .map((message) => message.id)
  );
  clearDanmaku();
}

function processTimeline() {
  if (!selectedRoom || !danmakuEnabled || !Number.isFinite(videoPlayer.currentTime)) return;
  const currentMs = Math.round(videoPlayer.currentTime * 1000);

  if (lastTimelineMs < 0) lastTimelineMs = Math.max(-1, currentMs - 500);
  if (currentMs + 800 < lastTimelineMs || currentMs - lastTimelineMs > 4000) {
    resetTimeline(currentMs);
    return;
  }

  const due = [...messages]
    .sort((a, b) => a.mediaTimeMs - b.mediaTimeMs || a.id - b.id)
    .filter((message) => (
      !timelineShown.has(message.id)
      && message.mediaTimeMs > lastTimelineMs
      && message.mediaTimeMs <= currentMs + 300
    ));

  for (const message of due) {
    timelineShown.add(message.id);
    spawnDanmaku(message);
  }
  lastTimelineMs = currentMs;
}

function renderMessages() {
  messageList.replaceChildren();

  if (!selectedRoom) {
    const empty = document.createElement('p');
    empty.className = 'sidebar-empty';
    empty.textContent = 'Open a room, or return to one that has already ended.';
    messageList.append(empty);
    return;
  }

  if (messages.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'sidebar-empty';
    empty.textContent = selectedRoom.status === 'active'
      ? 'The room is open. Say the first thing.'
      : 'This room ended in silence.';
    messageList.append(empty);
    return;
  }

  for (const message of messages) {
    const item = document.createElement('article');
    item.className = `message-item sender-${message.senderKind || 'user'}`;

    const header = document.createElement('div');
    const sender = document.createElement('strong');
    sender.textContent = message.senderName;
    const timeButton = document.createElement('button');
    timeButton.type = 'button';
    timeButton.textContent = formatFilmTime(message.mediaTimeMs);
    timeButton.title = 'Jump to this frame';
    timeButton.addEventListener('click', () => {
      videoPlayer.currentTime = message.mediaTimeMs / 1000;
      resetTimeline(message.mediaTimeMs);
    });
    header.append(sender, timeButton);

    const content = document.createElement('p');
    content.textContent = message.content;
    item.append(header, content);
    messageList.append(item);
  }
  messageList.scrollTop = messageList.scrollHeight;
}

function renderRoomState() {
  const item = currentMedia();
  const playbackReady = Boolean(item && activeMediaPlayable && playbackReadyForCurrentBrowser(item));
  openRoomButton.disabled = !playbackReady || Boolean(activeRoom);
  openRoomButton.hidden = Boolean(activeRoom);
  endRoomButton.hidden = !activeRoom;
  sidebarComposer.hidden = !roomIsWritable();

  if (!selectedRoom) {
    roomState.textContent = 'Solo viewing';
    roomState.className = 'room-state';
    roomSummary.innerHTML = '<strong>No room is open.</strong><p>The screen is yours alone.</p>';
  } else if (selectedRoom.status === 'active') {
    roomState.textContent = 'Room open';
    roomState.className = 'room-state active';
    roomSummary.innerHTML = `<strong>Live room · ${escapeHtml(selectedRoom.mediaTitle)}</strong><p>Every word is held beside this frame.</p>`;
  } else {
    roomState.textContent = 'Archive replay';
    roomState.className = 'room-state archived';
    roomSummary.innerHTML = `<strong>Read-only · ${escapeHtml(selectedRoom.mediaTitle)}</strong><p>Closed ${escapeHtml(formatSessionDate(selectedRoom.endedAt))}. The room still knows the way back.</p>`;
  }

  updateDanmakuControls();
  renderMessages();
}

function escapeHtml(value) {
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#039;');
}

function chooseMedia(item, { force = false, seekMs = null, preserveRoom = false } = {}) {
  if (['checking', 'processing'].includes(item.compatibilityStatus)) {
    setPlayerNotice('This film is being prepared. Wait for the preparation to finish.', true);
    return;
  }
  if (!force && activeRoom && activeRoom.mediaId !== item.id) {
    setPlayerNotice('End the open room before changing the film.', true);
    return;
  }

  savePlaybackProgress({ force: true });

  if (!preserveRoom && !activeRoom) {
    selectedRoom = null;
    messages = [];
  }

  activeMediaId = item.id;
  activeMediaPlayable = false;
  const storedSeekMs = !Number.isFinite(seekMs) && !preserveRoom && !activeRoom
    ? savedProgressFor(item.id)
    : null;
  pendingSeekMs = Number.isFinite(seekMs) ? seekMs : storedSeekMs;
  localStorage.setItem(STORAGE.lastMedia, item.id);

  videoPlayer.pause();
  videoPlayer.src = item.streamUrl;
  setupSubtitles(item);
  videoPlayer.load();
  playerShell.classList.add('has-media');
  nowPlayingTitle.textContent = item.title;
  const codecs = [item.videoCodec, item.audioCodec].filter(Boolean).join(' + ').toUpperCase();
  setPlayerNotice(`${formatBytes(item.size)}${codecs ? ` · ${codecs}` : ''}`);

  document.querySelectorAll('.media-card').forEach((card) => {
    card.classList.toggle('active', card.dataset.mediaId === item.id);
  });
  renderRoomState();
}

async function pollPreparation(jobId, button, statusText) {
  while (true) {
    const { job } = await fetchJson(`/api/jobs/${jobId}`);

    if (job.status === 'checking') {
      button.textContent = 'Planning repair…';
    } else if (job.status === 'processing') {
      button.textContent = `${job.stage || 'Repairing'} ${Math.round(job.progress || 0)}%`;
    } else if (job.status === 'done') {
      button.textContent = 'Retest playback';
      statusText.hidden = false;
      statusText.classList.remove('error');
      statusText.textContent = job.message || 'Playback repair finished. Test picture and sound, then Mark Ready if both are good.';
      await refreshLibrary();
      const replacement = currentItems.find((item) => item.id === (job.replacementMediaId || job.mediaId));
      if (replacement) chooseMedia(replacement, { force: true });
      return;
    } else if (job.status === 'error') {
      throw new Error(job.error || 'Playback repair failed.');
    }

    await delay(900);
  }
}

async function prepareMedia(item, button, statusText) {
  const repairMode = await choosePlaybackRepair(item);
  if (repairMode === undefined) return;

  button.disabled = true;
  button.textContent = 'Starting repair…';
  statusText.hidden = false;
  statusText.classList.remove('error');
  statusText.textContent = repairMode === 'audio'
    ? 'Keeping the picture and converting only audio.'
    : repairMode === 'video'
      ? 'Keeping the audio and converting only video.'
      : repairMode === 'remux'
        ? 'Rewrapping the existing streams into MP4 without re-encoding.'
        : 'Using the safest fallback while copying any stream that already matches it.';

  try {
    const payload = await fetchJson(`/api/media/${item.id}/prepare`, {
      method: 'POST',
      body: JSON.stringify({ repairMode })
    });
    await pollPreparation(payload.job.id, button, statusText);
  } catch (error) {
    console.error(error);
    button.disabled = false;
    button.textContent = 'Try playback repair again';
    statusText.textContent = error.message;
    statusText.hidden = false;
    statusText.classList.add('error');
  }
}

async function pollAiPreparation(jobId, button, statusText) {
  while (true) {
    const { job } = await fetchJson(`/api/jobs/${jobId}`);
    if (job.status === 'queued') {
      button.textContent = 'Queuing AI package…';
    } else if (job.status === 'processing') {
      button.textContent = `Preparing AI ${Math.round(job.progress || 0)}%`;
      statusText.hidden = false;
      statusText.textContent = job.stage || 'Analyzing visual and dialogue tracks…';
    } else if (job.status === 'done') {
      button.textContent = job.experienceMode === 'visual_only' ? 'AI ready · visual only' : 'AI package ready';
      statusText.hidden = false;
      statusText.textContent = job.message || 'AI package ready.';
      await refreshLibrary();
      return;
    } else if (job.status === 'error') {
      throw new Error(job.error || 'AI preparation failed.');
    }
    await delay(900);
  }
}

function checkCast(item) {
  const digest = digestOf(item);
  castCheckHelp.textContent = `${item.title}: ${digest.reason || 'not sure which film this is'}. `
    + 'Fix the film name (add the year) and look up again, or correct the cast below and use it.';
  castCheckFilm.value = digest.film || item.title;
  castCheckText.value = digest.castText || '';
  return new Promise((resolve) => {
    castCheckDialog.addEventListener('close', () => resolve(castCheckDialog.returnValue), { once: true });
    castCheckDialog.showModal();
  });
}

async function prepareAiMedia(item, button, statusText) {
  const digest = digestOf(item);
  const showError = (error) => {
    console.error(error);
    statusText.textContent = error.message;
    statusText.hidden = false;
    statusText.classList.add('error');
  };
  if (digest.state === 'confirm') {
    const choice = await checkCast(item);
    if (choice !== 'confirm' && choice !== 'relookup') return;
    try {
      await fetchJson(`/api/digest/${item.id}/confirm`, {
        method: 'POST',
        body: JSON.stringify(choice === 'relookup'
          ? { filmHint: castCheckFilm.value.trim() || item.title }
          : { castText: castCheckText.value })
      });
    } catch (error) {
      showError(error);
    }
    await refreshDigest();
    return;
  }
  if (digest.state === 'queued') {
    if (!window.confirm(`Take “${item.title}” out of the queue?`)) return;
    try {
      await fetchJson(`/api/digest/${item.id}/cancel`, { method: 'POST' });
    } catch (error) {
      showError(error);
    }
    await refreshDigest();
    return;
  }
  if (['preparing', 'digesting'].includes(digest.state)) return;
  const redo = digest.state === 'done';
  if (redo && !window.confirm(`“${item.title}” is already prepared. Prepare it again from the start? (About 20–25 minutes.)`)) return;

  await discoverEmbeddedSubtitles(item);
  const dialogueTrackId = await chooseAiDialogueTrack(item);
  if (dialogueTrackId === undefined) return;

  button.disabled = true;
  statusText.hidden = true;
  statusText.classList.remove('error');
  try {
    await fetchJson(`/api/digest/${item.id}/start`, {
      method: 'POST',
      body: JSON.stringify({ redo, ...(dialogueTrackId ? { dialogueTrackId } : {}) })
    });
  } catch (error) {
    showError(error);
  }
  await refreshDigest();
}

let digestHomeOnline = true;
let digestHomeBusy = false;
let digestTimer = null;

function paintDigest(card, item) {
  const parts = card?._digest;
  if (!parts) return;
  const digest = digestOf(item);
  parts.button.textContent = digestButtonLabel(item);
  parts.button.disabled = ['preparing', 'digesting'].includes(digest.state);
  parts.button.classList.toggle('digest-confirm', digest.state === 'confirm');
  parts.button.title = digest.state === 'queued' ? 'Click to take it out of the queue.' : '';
  const note = digestNote(item);
  parts.note.textContent = note;
  parts.note.classList.toggle('warning', ['confirm', 'failed'].includes(digest.state));
}

async function refreshDigest() {
  clearTimeout(digestTimer);
  let busy = false;
  try {
    const summary = await fetchJson('/api/digest');
    digestHomeOnline = Boolean(summary.workerOnline);
    digestHomeBusy = Boolean(summary.homeBusy);
    for (const item of currentItems) {
      item.noxDigest = summary.items?.[item.id] || { state: 'idle' };
      busy ||= ['queued', 'preparing', 'digesting'].includes(item.noxDigest.state);
      paintDigest(mediaGrid.querySelector(`[data-media-id="${item.id}"]`), item);
    }
  } catch (error) {
    console.error(error);
  }
  digestTimer = setTimeout(refreshDigest, busy ? 4000 : 20000);
}

function resetDeletedMediaState(mediaId) {
  delete playbackProgress[mediaId];
  delete subtitleChoices[mediaId];
  delete directPlayReady[mediaId];
  writeStoredObject(STORAGE.playbackProgress, playbackProgress);
  writeStoredObject(STORAGE.subtitleChoices, subtitleChoices);
  writeStoredObject(STORAGE.directPlayReady, directPlayReady);
  if (localStorage.getItem(STORAGE.lastMedia) === mediaId) {
    localStorage.removeItem(STORAGE.lastMedia);
  }
  if (activeMediaId === mediaId) {
    activeMediaId = null;
    activeMediaPlayable = false;
    videoPlayer.pause();
    videoPlayer.removeAttribute('src');
    setupSubtitles(null);
    videoPlayer.load();
    playerShell.classList.remove('has-media');
    nowPlayingTitle.textContent = 'Nothing selected';
    setPlayerNotice('The curtain is waiting.');
  }
}

function deletePreviewText(item, preview) {
  const lines = [
    `Delete “${item.title}” and every linked local asset?`,
    '',
    `Film file: ${preview.mediaFile.exists ? formatBytes(preview.mediaFile.bytes) : 'already missing'}`,
    `Subtitle bundle: ${preview.subtitleBundle.exists ? 'delete' : 'none'}`,
    `AI package: ${preview.aiPackage.exists ? 'delete' : 'none'}`,
    `Watch rooms: ${preview.records.sessionCount}`,
    `Messages: ${preview.records.messageCount}`,
    '',
    'This cannot be undone.'
  ];
  return lines.join('\n');
}

async function deleteMedia(item, button) {
  button.disabled = true;
  try {
    const { preview } = await fetchJson(`/api/media/${item.id}/delete-preview`);
    if (!window.confirm(deletePreviewText(item, preview))) return;
    await fetchJson(`/api/media/${item.id}`, {
      method: 'DELETE',
      body: JSON.stringify({
        cascade: true,
        confirmMediaId: item.id
      })
    });
    resetDeletedMediaState(item.id);
    await Promise.all([
      refreshLibrary({ rescan: true }),
      refreshRooms({ restoreActive: false })
    ]);
  } catch (error) {
    setPlayerNotice(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function renderMedia(items) {
  currentItems = items;
  mediaGrid.replaceChildren();
  updateCount(items.length);
  emptyState.hidden = items.length !== 0;

  items.forEach((item, index) => {
    const card = document.createElement('article');
    card.className = 'media-card';
    card.dataset.mediaId = item.id;
    card.dataset.searchText = normalizeSearch([
      item.title,
      item.relativePath,
      item.extension,
      item.videoCodec,
      item.audioCodec
    ].filter(Boolean).join(' '));
    card.classList.toggle('active', item.id === activeMediaId);

    const playButton = document.createElement('button');
    playButton.type = 'button';
    playButton.className = 'media-play';
    const lockedByRoom = Boolean(activeRoom && activeRoom.mediaId !== item.id);
    const preparationActive = ['checking', 'processing'].includes(item.compatibilityStatus);
    playButton.disabled = lockedByRoom || preparationActive;
    playButton.title = lockedByRoom
      ? 'End the open room before changing films.'
      : preparationActive
        ? 'Wait for playback preparation to finish.'
        : 'Try this film directly in the current browser.';

    const number = document.createElement('span');
    number.className = 'card-index';
    number.textContent = String(index + 1).padStart(2, '0');

    const title = document.createElement('strong');
    title.textContent = item.title;

    const details = document.createElement('small');
    const codecs = [item.videoCodec, item.audioCodec].filter(Boolean).join(' + ');
    details.textContent = `${item.extension.replace('.', '').toUpperCase()} · ${formatBytes(item.size)}${codecs ? ` · ${codecs.toUpperCase()}` : ''}`;

    const badge = document.createElement('span');
    badge.className = `compatibility-badge status-${compatibilityBadgeStatus(item)}`;
    badge.textContent = compatibilityLabel(item);

    playButton.append(number, title, details, badge);
    playButton.addEventListener('click', () => chooseMedia(item));

    const deleteButton = document.createElement('button');
    deleteButton.type = 'button';
    deleteButton.className = 'media-delete-button';
    deleteButton.setAttribute('aria-label', `Delete ${item.title} and linked assets`);
    deleteButton.title = 'Delete film and linked local assets';
    deleteButton.textContent = '⌫';
    deleteButton.disabled = Boolean(activeRoom?.mediaId === item.id);
    deleteButton.addEventListener('click', () => deleteMedia(item, deleteButton));

    card.append(playButton, deleteButton);

    const actionArea = document.createElement('div');
    actionArea.className = 'media-actions';
    const actionButtons = document.createElement('div');
    actionButtons.className = 'media-action-buttons';

    const statusText = document.createElement('p');
    statusText.className = 'compatibility-note';
    statusText.hidden = !item.compatibilityError;
    statusText.textContent = item.compatibilityError || '';

    if (!playbackReadyForCurrentBrowser(item)) {
      const readyButton = document.createElement('button');
      readyButton.type = 'button';
      readyButton.className = 'prepare-button ready-confirm-button';
      readyButton.textContent = 'Mark Ready';
      readyButton.disabled = !canConfirmDirectPlay(item);
      readyButton.title = canConfirmDirectPlay(item)
        ? 'Confirm that picture and sound both work in this browser.'
        : 'Select this film and test picture and sound first.';
      readyButton.addEventListener('click', () => confirmDirectPlayReady(item));

      const prepareButton = document.createElement('button');
      prepareButton.type = 'button';
      prepareButton.className = 'prepare-button';
      prepareButton.textContent = item.compatibilityStatus === 'error'
        ? 'Try playback repair again'
        : item.compatibilityStatus === 'prepared'
          ? 'Adjust playback repair'
          : 'Check & prepare playback';
      prepareButton.disabled = ['checking', 'processing'].includes(item.compatibilityStatus);
      prepareButton.addEventListener('click', () => prepareMedia(item, prepareButton, statusText));
      actionButtons.append(readyButton, prepareButton);
    }

    const aiButton = document.createElement('button');
    aiButton.type = 'button';
    aiButton.className = 'prepare-button ai-prepare-button';
    aiButton.addEventListener('click', () => prepareAiMedia(currentItems.find((x) => x.id === item.id) || item, aiButton, statusText));
    actionButtons.append(aiButton);

    const aiStatus = document.createElement('p');
    aiStatus.className = 'ai-package-note';
    card._digest = { button: aiButton, note: aiStatus };
    paintDigest(card, item);

    actionArea.append(actionButtons, aiStatus, statusText);
    card.append(actionArea);

    mediaGrid.append(card);
  });

  applyMediaFilter();

  if (activeMediaId && !items.some((item) => item.id === activeMediaId)) {
    activeMediaId = null;
    activeMediaPlayable = false;
    videoPlayer.removeAttribute('src');
    setupSubtitles(null);
    videoPlayer.load();
    playerShell.classList.remove('has-media');
    nowPlayingTitle.textContent = 'Nothing selected';
    setPlayerNotice('The curtain is waiting.');
  }
  renderRoomState();
}

async function fetchMedia() {
  const payload = await fetchJson('/api/media');
  return payload.items || [];
}

async function refreshLibrary({ rescan = false } = {}) {
  rescanButton.disabled = true;
  rescanButton.textContent = rescan ? 'Scanning…' : 'Loading…';

  try {
    let items;
    if (rescan) {
      const payload = await fetchJson('/api/media/rescan', { method: 'POST' });
      items = payload.items || [];
    } else {
      items = await fetchMedia();
    }
    renderMedia(items);
    serverStatus.textContent = 'Projector ready';
    serverStatus.classList.add('online');
  } catch (error) {
    console.error(error);
    serverStatus.textContent = 'Projector offline';
    serverStatus.classList.remove('online');
    setPlayerNotice('The projector could not find the reel.', true);
  } finally {
    rescanButton.disabled = false;
    rescanButton.innerHTML = '<span aria-hidden="true">↻</span> Rescan';
  }
}

function renderSessions() {
  sessionList.replaceChildren();
  const pastRooms = rooms.filter((room) => room.status === 'ended');
  if (pastRooms.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'sidebar-empty';
    empty.textContent = 'No curtain calls yet.';
    sessionList.append(empty);
    return;
  }

  for (const room of pastRooms) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'session-card';
    button.classList.toggle('active', selectedRoom?.id === room.id);

    const title = document.createElement('strong');
    title.textContent = room.mediaTitle;
    const meta = document.createElement('span');
    meta.textContent = `${formatSessionDate(room.openedAt)} · ${room.messageCount} messages`;
    const state = document.createElement('small');
    state.textContent = 'Read-only replay';
    button.append(title, meta, state);
    button.addEventListener('click', () => loadArchivedRoom(room.id));
    sessionList.append(button);
  }
}

async function refreshRooms({ restoreActive = true } = {}) {
  try {
    const payload = await fetchJson('/api/rooms');
    activeRoom = payload.activeRoom || null;
    rooms = payload.rooms || [];
    renderSessions();

    if (restoreActive && activeRoom) {
      selectedRoom = activeRoom;
      const item = currentItems.find((candidate) => candidate.id === activeRoom.mediaId);
      if (item) chooseMedia(item, { force: true, seekMs: activeRoom.lastPositionMs, preserveRoom: true });
      await loadRoomMessages(activeRoom.id, { beginPolling: true, quiet: true });
      return;
    }

    if (!activeMediaId) {
      const lastMediaId = localStorage.getItem(STORAGE.lastMedia);
      const remembered = currentItems.find((item) => (
        item.id === lastMediaId && !['checking', 'processing'].includes(item.compatibilityStatus)
      ));
      if (remembered) chooseMedia(remembered);
      else renderRoomState();
    } else {
      renderRoomState();
    }
  } catch (error) {
    console.error(error);
    setPlayerNotice(error.message, true);
  }
}

async function openRoom() {
  const item = currentMedia();
  if (!item || !confirmAiExperience(item)) return;
  openRoomButton.disabled = true;
  try {
    const payload = await fetchJson('/api/rooms/open', {
      method: 'POST',
      body: JSON.stringify({ mediaId: item.id })
    });
    activeRoom = payload.room;
    selectedRoom = payload.room;
    messages = [];
    resetTimeline(Math.round(videoPlayer.currentTime * 1000));
    setSidebarView('messages');
    setSidebarOpen(true);
    renderRoomState();
    await refreshRooms({ restoreActive: false });
    startMessagePolling();
  } catch (error) {
    setPlayerNotice(error.message, true);
  } finally {
    renderRoomState();
  }
}

async function endRoom() {
  if (!activeRoom) return;
  endRoomButton.disabled = true;
  try {
    const payload = await fetchJson(`/api/rooms/${activeRoom.id}/end`, {
      method: 'POST',
      body: JSON.stringify({ mediaTimeMs: Math.round(videoPlayer.currentTime * 1000) })
    });
    messagePollToken += 1;
    activeRoom = null;
    selectedRoom = payload.room;
    renderRoomState();
    await refreshRooms({ restoreActive: false });
  } catch (error) {
    setPlayerNotice(error.message, true);
  } finally {
    endRoomButton.disabled = false;
  }
}

async function loadRoomMessages(roomId, { beginPolling = false, quiet = false } = {}) {
  try {
    const payload = await fetchJson(`/api/rooms/${roomId}/messages`);
    selectedRoom = payload.room;
    messages = payload.messages || [];
    resetTimeline(Math.round(videoPlayer.currentTime * 1000));
    renderRoomState();
    if (beginPolling && selectedRoom.status === 'active') startMessagePolling();
  } catch (error) {
    if (!quiet) setPlayerNotice(error.message, true);
  }
}

async function loadArchivedRoom(roomId) {
  if (activeRoom) {
    setPlayerNotice('End the live room before opening a past session.', true);
    return;
  }
  try {
    const payload = await fetchJson(`/api/rooms/${roomId}`);
    selectedRoom = payload.room;
    messages = payload.messages || [];
    const item = currentItems.find((candidate) => candidate.id === selectedRoom.mediaId);
    if (!item) throw new Error('This film is no longer on the reel.');
    chooseMedia(item, { force: true, seekMs: 0, preserveRoom: true });
    resetTimeline(0);
    setSidebarView('messages');
    setSidebarOpen(true);
    renderSessions();
    renderRoomState();
  } catch (error) {
    setPlayerNotice(error.message, true);
  }
}

function startMessagePolling() {
  const token = ++messagePollToken;

  void (async function poll() {
    while (token === messagePollToken && activeRoom) {
      try {
        const payload = await fetchJson(`/api/rooms/${activeRoom.id}/messages`);
        const existingIds = new Set(messages.map((message) => message.id));
        const incoming = (payload.messages || []).filter((message) => !existingIds.has(message.id));
        // 以前每秒都把整个房间面板和消息列表重建一遍（再长的房间也一样），主线程每秒一次布局；
        // 现在只有真有新话、或房间状态变了才重画。
        const roomChanged = !selectedRoom
          || selectedRoom.id !== payload.room.id
          || selectedRoom.status !== payload.room.status
          || selectedRoom.endedAt !== payload.room.endedAt;
        const countChanged = (payload.messages || []).length !== messages.length;
        messages = payload.messages || [];
        selectedRoom = payload.room;
        activeRoom = payload.room.status === 'active' ? payload.room : null;
        if (incoming.length || roomChanged || countChanged) renderRoomState();

        for (const message of incoming) {
          timelineShown.add(message.id);
          if (danmakuEnabled) spawnDanmaku(message);
        }
        if (incoming.length && !sidebarOpen) {
          unreadCount += incoming.length;
          renderUnread();
        }
      } catch (error) {
        console.error(error);
      }
      await delay(1000);
    }
  })();
}

async function sendRoomMessage(content) {
  const cleanContent = String(content || '').trim();
  if (!roomIsWritable() || !cleanContent) return;
  const senderName = saveViewerName({ collapse: true });

  try {
    const payload = await fetchJson(`/api/rooms/${activeRoom.id}/messages`, {
      method: 'POST',
      body: JSON.stringify({
        senderName,
        senderKind: 'user',
        content: cleanContent,
        mediaTimeMs: Math.round(videoPlayer.currentTime * 1000)
      })
    });
    if (!messages.some((message) => message.id === payload.message.id)) {
      messages.push(payload.message);
      renderMessages();
      timelineShown.add(payload.message.id);
      if (danmakuEnabled) spawnDanmaku(payload.message);
    }
  } catch (error) {
    setPlayerNotice(error.message, true);
  }
}

function schedulePlaybackSync() {
  if (!activeRoom) return;
  clearTimeout(playbackSyncTimer);
  playbackSyncTimer = setTimeout(async () => {
    if (!activeRoom) return;
    try {
      const payload = await fetchJson(`/api/rooms/${activeRoom.id}/playback`, {
        method: 'POST',
        body: JSON.stringify({
          mediaTimeMs: Math.round(videoPlayer.currentTime * 1000),
          playbackState: videoPlayer.paused ? 'paused' : 'playing'
        })
      });
      activeRoom = payload.room;
      selectedRoom = payload.room;
    } catch (error) {
      console.error(error);
    }
  }, 250);
}

// ---- 12/7 自己的控制条 ----
// 浏览器自带的那条（<video controls>）全屏只放大光秃秃的画面，侧边的话、字幕、输入框都不跟着走；
// 换成自己画的：全屏的是整个放映间（cinemaWorkspace），屏上的东西都还在。

function clamp01(value) {
  return Math.min(1, Math.max(0, value));
}

function mediaDuration() {
  const duration = videoPlayer.duration;
  return Number.isFinite(duration) && duration > 0 ? duration : 0;
}

function hasPlayableMedia() {
  return playerShell.classList.contains('has-media') && mediaDuration() > 0;
}

function renderPlayState() {
  const paused = videoPlayer.paused;
  playerShell.classList.toggle('is-paused', paused);
  playButton.setAttribute('aria-label', paused ? 'Play' : 'Pause');
  playButton.title = paused ? 'Play (Space)' : 'Pause (Space)';
  // 停着的时候控制条一直在（她暂停多半是要读字、要找时间点）
  if (paused && playerShell.classList.contains('has-media')) showScreenActions();
}

function renderTime({ previewSeconds = null } = {}) {
  const duration = mediaDuration();
  const current = previewSeconds ?? (Number.isFinite(videoPlayer.currentTime) ? videoPlayer.currentTime : 0);
  timeCurrent.textContent = formatFilmTime(current * 1000);
  timeDuration.textContent = formatFilmTime(duration * 1000);
  const fraction = duration ? clamp01(current / duration) : 0;
  seekPlayed.style.transform = `scaleX(${fraction})`;
  seekThumb.style.left = `${fraction * 100}%`;
  seekBar.setAttribute('aria-valuemax', String(Math.round(duration)));
  seekBar.setAttribute('aria-valuenow', String(Math.round(current)));
  seekBar.setAttribute('aria-valuetext', `${formatFilmTime(current * 1000)} of ${formatFilmTime(duration * 1000)}`);
}

function renderBuffered() {
  const duration = mediaDuration();
  const ranges = videoPlayer.buffered;
  let end = 0;
  if (duration && ranges) {
    for (let index = 0; index < ranges.length; index += 1) {
      if (ranges.start(index) <= videoPlayer.currentTime + 0.5) end = Math.max(end, ranges.end(index));
    }
  }
  seekBuffered.style.transform = `scaleX(${duration ? clamp01(end / duration) : 0})`;
}

async function togglePlay() {
  if (!hasPlayableMedia()) return;
  if (videoPlayer.paused || videoPlayer.ended) {
    try {
      await videoPlayer.play();
    } catch (error) {
      if (error?.name !== 'AbortError') setPlayerNotice(`The film could not start: ${error.message}`, true);
    }
  } else {
    videoPlayer.pause();
  }
}

function seekTo(seconds) {
  const duration = mediaDuration();
  if (!duration) return;
  videoPlayer.currentTime = Math.min(Math.max(0, seconds), Math.max(0, duration - 0.05));
  renderTime();
}

function seekBy(seconds) {
  if (!hasPlayableMedia()) return;
  seekTo(videoPlayer.currentTime + seconds);
  const sign = seconds < 0 ? '−' : '+';
  showOsd({
    main: `${sign} ${Math.abs(seconds)} s`,
    sub: `${formatFilmTime(videoPlayer.currentTime * 1000)} / ${formatFilmTime(mediaDuration() * 1000)}`
  });
}

function seekFractionFor(event) {
  const rect = seekBar.getBoundingClientRect();
  return rect.width ? clamp01((event.clientX - rect.left) / rect.width) : 0;
}

function renderSeekHover(fraction) {
  const duration = mediaDuration();
  if (!duration) return;
  seekHover.style.transform = `scaleX(${fraction})`;
  seekTip.textContent = formatFilmTime(fraction * duration * 1000);
  // 提示框别探出画面两边
  const width = seekBar.clientWidth;
  const tipHalf = seekTip.offsetWidth / 2;
  const x = Math.min(Math.max(fraction * width, tipHalf + 4), width - tipHalf - 4);
  seekTip.style.left = `${x}px`;
  seekBar.classList.add('hovering');
}

seekBar.addEventListener('pointerdown', (event) => {
  if (!hasPlayableMedia() || event.button !== 0) return;
  event.preventDefault();
  seekDragging = true;
  seekBar.setPointerCapture(event.pointerId);
  seekBar.classList.add('dragging');
  const fraction = seekFractionFor(event);
  renderSeekHover(fraction);
  renderTime({ previewSeconds: fraction * mediaDuration() });
});

seekBar.addEventListener('pointermove', (event) => {
  if (!hasPlayableMedia()) return;
  const fraction = seekFractionFor(event);
  renderSeekHover(fraction);
  if (seekDragging) renderTime({ previewSeconds: fraction * mediaDuration() });
});

function finishSeekDrag(event, commit) {
  if (!seekDragging) return;
  seekDragging = false;
  seekBar.classList.remove('dragging');
  if (seekBar.hasPointerCapture?.(event.pointerId)) seekBar.releasePointerCapture(event.pointerId);
  if (commit) seekTo(seekFractionFor(event) * mediaDuration());
  else renderTime();
}

seekBar.addEventListener('pointerup', (event) => finishSeekDrag(event, true));
seekBar.addEventListener('pointercancel', (event) => finishSeekDrag(event, false));
seekBar.addEventListener('pointerleave', () => {
  if (!seekDragging) seekBar.classList.remove('hovering');
});

// 音量：记在这台电脑上；拖条、点小喇叭、↑↓ 都走这里。
function renderVolume() {
  const level = videoPlayer.muted ? 0 : videoPlayer.volume;
  volumeFill.style.transform = `scaleX(${level})`;
  muteButton.classList.toggle('muted', level === 0);
  muteButton.classList.toggle('quiet', level > 0 && level < 0.5);
  muteButton.setAttribute('aria-label', level === 0 ? 'Unmute' : 'Mute');
  muteButton.title = level === 0 ? 'Unmute (M)' : 'Mute (M)';
  volumeSlider.setAttribute('aria-valuenow', String(Math.round(level * 100)));
}

function setVolume(level, { osd = false } = {}) {
  const value = Math.round(clamp01(level) * 100) / 100;
  videoPlayer.volume = value;
  videoPlayer.muted = value === 0;
  localStorage.setItem(STORAGE.volume, String(value));
  localStorage.setItem(STORAGE.muted, String(videoPlayer.muted));
  if (osd) showVolumeOsd();
}

function toggleMute() {
  if (videoPlayer.muted || videoPlayer.volume === 0) {
    if (videoPlayer.volume === 0) videoPlayer.volume = 0.5;
    videoPlayer.muted = false;
  } else {
    videoPlayer.muted = true;
  }
  localStorage.setItem(STORAGE.volume, String(videoPlayer.volume));
  localStorage.setItem(STORAGE.muted, String(videoPlayer.muted));
  showVolumeOsd();
}

function showVolumeOsd() {
  const level = videoPlayer.muted ? 0 : videoPlayer.volume;
  showOsd({ main: level === 0 ? 'Muted' : `${Math.round(level * 100)}`, meter: level, label: 'Volume' });
}

function volumeFractionFor(event) {
  const rect = volumeSlider.getBoundingClientRect();
  return rect.width ? clamp01((event.clientX - rect.left) / rect.width) : 0;
}

volumeSlider.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  event.preventDefault();
  volumeDragging = true;
  volumeSlider.setPointerCapture(event.pointerId);
  setVolume(volumeFractionFor(event));
});
volumeSlider.addEventListener('pointermove', (event) => {
  if (volumeDragging) setVolume(volumeFractionFor(event));
});
['pointerup', 'pointercancel'].forEach((type) => volumeSlider.addEventListener(type, (event) => {
  volumeDragging = false;
  if (volumeSlider.hasPointerCapture?.(event.pointerId)) volumeSlider.releasePointerCapture(event.pointerId);
}));
volumeSlider.addEventListener('wheel', (event) => {
  event.preventDefault();
  setVolume((videoPlayer.muted ? 0 : videoPlayer.volume) + (event.deltaY < 0 ? 0.05 : -0.05), { osd: true });
}, { passive: false });

muteButton.addEventListener('click', () => {
  muteButton.blur();
  toggleMute();
});
playButton.addEventListener('click', () => {
  playButton.blur();
  void togglePlay();
});

// 屏中间偏上的一小块提示：快进快退、音量。不说话，一秒就走。
function showOsd({ main, sub = '', label = '', meter = null }) {
  screenOsd.replaceChildren();
  if (label) {
    const labelNode = document.createElement('small');
    labelNode.textContent = label;
    screenOsd.append(labelNode);
  }
  const mainNode = document.createElement('strong');
  mainNode.textContent = main;
  screenOsd.append(mainNode);
  if (meter !== null) {
    const bar = document.createElement('span');
    bar.className = 'osd-meter';
    const fill = document.createElement('i');
    fill.style.transform = `scaleX(${clamp01(meter)})`;
    bar.append(fill);
    screenOsd.append(bar);
  }
  if (sub) {
    const subNode = document.createElement('span');
    subNode.className = 'osd-sub';
    subNode.textContent = sub;
    screenOsd.append(subNode);
  }
  screenOsd.classList.add('visible');
  clearTimeout(osdTimer);
  osdTimer = setTimeout(() => screenOsd.classList.remove('visible'), 950);
}

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await cinemaWorkspace.requestFullscreen();
  } catch (error) {
    setPlayerNotice(`Full screen could not open: ${error.message}`, true);
  }
}

// 两个小菜单：CC（字幕轨）和 Aa（侧边那列的字号）。真正的字幕选择还是那个隐藏的 <select>，菜单只是它的脸。
function closeMenus() {
  if (!openMenu) return;
  openMenu.menu.hidden = true;
  openMenu.button.setAttribute('aria-expanded', 'false');
  openMenu.button.classList.remove('open');
  openMenu = null;
}

function toggleMenu(button, menu, render) {
  const wasOpen = openMenu?.menu === menu;
  closeMenus();
  if (wasOpen) return;
  render();
  menu.hidden = false;
  button.setAttribute('aria-expanded', 'true');
  button.classList.add('open');
  openMenu = { button, menu };
  showScreenActions();
}

function menuHeading(text) {
  const heading = document.createElement('p');
  heading.className = 'ctl-menu-heading';
  heading.textContent = text;
  return heading;
}

function menuItem(text, { checked = false, disabled = false, onSelect, extraClass = '' }) {
  const item = document.createElement('button');
  item.type = 'button';
  item.className = `ctl-menu-item ${extraClass}`.trim();
  item.setAttribute('role', 'menuitemradio');
  item.setAttribute('aria-checked', String(checked));
  item.disabled = disabled;
  const label = document.createElement('span');
  label.textContent = text;
  item.append(label);
  item.addEventListener('click', () => {
    closeMenus();
    onSelect();
  });
  return item;
}

function renderCcMenu() {
  ccMenu.replaceChildren(menuHeading('Subtitles'));
  for (const option of subtitleSelect.options) {
    ccMenu.append(menuItem(option.textContent, {
      checked: option.value === subtitleSelect.value,
      disabled: subtitleSelect.disabled,
      onSelect: () => {
        if (subtitleSelect.value === option.value) return;
        subtitleSelect.value = option.value;
        subtitleSelect.dispatchEvent(new Event('change'));
        syncCcControl();
      }
    }));
  }
  const rule = document.createElement('hr');
  ccMenu.append(rule, menuItem('Load a local SRT / VTT…', {
    disabled: addSubtitleButton.disabled,
    extraClass: 'quiet',
    onSelect: () => addSubtitleButton.click()
  }));
}

function syncCcControl() {
  const on = subtitleSelect.value !== 'off';
  ccButton.classList.toggle('active', on);
  ccButton.title = on
    ? `Subtitles · ${subtitleSelect.selectedOptions[0]?.textContent || 'on'}`
    : 'Subtitles · off';
  if (openMenu?.menu === ccMenu) renderCcMenu();
}

function renderSizeMenu() {
  sizeMenu.replaceChildren(menuHeading('Message size'));
  for (const [key, size] of Object.entries(DANMAKU_SIZES)) {
    sizeMenu.append(menuItem(size.label, {
      checked: key === danmakuSize,
      extraClass: `size-${key}`,
      onSelect: () => {
        danmakuSize = key;
        localStorage.setItem(STORAGE.danmakuSize, danmakuSize);
        applyDanmakuSize();
      }
    }));
  }
}

ccButton.addEventListener('click', () => toggleMenu(ccButton, ccMenu, renderCcMenu));
danmakuSizeButton.addEventListener('click', () => toggleMenu(danmakuSizeButton, sizeMenu, renderSizeMenu));
document.addEventListener('pointerdown', (event) => {
  if (openMenu && !openMenu.menu.contains(event.target) && !openMenu.button.contains(event.target)) closeMenus();
});

// 点画面：播放/暂停；双击：全屏。
videoPlayer.addEventListener('click', () => {
  closeMenus();
  void togglePlay();
});
videoPlayer.addEventListener('dblclick', (event) => {
  event.preventDefault();
  void toggleFullscreen();
});

// 键盘。正在输入框里打字时全都不管（除了 Esc 退出输入框）。
function isTypingTarget(target) {
  return target instanceof HTMLElement
    && (target.isContentEditable || Boolean(target.closest('input, textarea, select')));
}

function focusComposer() {
  if (quickComposer.hidden) {
    if (roomIsWritable()) {
      setSidebarOpen(true);
      sidebarMessageInput.focus();
    } else {
      showOsd({ main: 'No room is open', sub: 'Open a room to say something here' });
    }
    return;
  }
  showScreenActions();
  quickMessageInput.focus();
}

document.addEventListener('keydown', (event) => {
  if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
  if (isTypingTarget(event.target)) {
    if (event.key === 'Escape' && event.target === quickMessageInput) quickMessageInput.blur();
    return;
  }
  if (document.querySelector('dialog[open]')) return;
  if (event.key === 'Escape' && openMenu) {
    closeMenus();
    return;
  }
  const onButton = event.target instanceof HTMLElement && Boolean(event.target.closest('button, summary, a'));
  if (event.key === 'Enter' && onButton) return;
  if (!activeMediaId) return;

  const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
  switch (key) {
    case ' ':
      if (onButton) event.target.blur();
      void togglePlay();
      break;
    case 'ArrowLeft':
      seekBy(event.shiftKey ? -30 : -5);
      break;
    case 'ArrowRight':
      seekBy(event.shiftKey ? 30 : 5);
      break;
    case 'ArrowUp':
      setVolume((videoPlayer.muted ? 0 : videoPlayer.volume) + 0.05, { osd: true });
      break;
    case 'ArrowDown':
      setVolume((videoPlayer.muted ? 0 : videoPlayer.volume) - 0.05, { osd: true });
      break;
    case 'f':
      void toggleFullscreen();
      break;
    case 'm':
      toggleMute();
      break;
    case 'Enter':
      focusComposer();
      break;
    default:
      return;
  }
  event.preventDefault();
});

quickMessageInput.addEventListener('focus', () => showScreenActions());
quickMessageInput.addEventListener('blur', () => showScreenActions());

videoPlayer.addEventListener('volumechange', renderVolume);
videoPlayer.addEventListener('durationchange', () => renderTime());
videoPlayer.addEventListener('progress', renderBuffered);
videoPlayer.addEventListener('emptied', () => {
  renderTime();
  renderBuffered();
  renderPlayState();
});

{
  const storedVolume = Number(localStorage.getItem(STORAGE.volume));
  videoPlayer.volume = Number.isFinite(storedVolume) && localStorage.getItem(STORAGE.volume) !== null ? clamp01(storedVolume) : 1;
  videoPlayer.muted = localStorage.getItem(STORAGE.muted) === 'true';
  renderVolume();
  renderPlayState();
  renderTime();
}

rescanButton.addEventListener('click', () => refreshLibrary({ rescan: true }));
libraryToggle.addEventListener('click', () => {
  setLibraryCollapsed(!librarySection.classList.contains('collapsed'));
});
librarySearch.addEventListener('input', () => {
  if (normalizeSearch(librarySearch.value)) setLibraryCollapsed(false);
  applyMediaFilter();
});
openRoomButton.addEventListener('click', openRoom);
endRoomButton.addEventListener('click', endRoom);
sidebarHandle.addEventListener('click', (event) => {
  setSidebarOpen(!sidebarOpen);
  event.currentTarget.blur();
});
closeSidebarButton.addEventListener('click', () => setSidebarOpen(false));
messagesTab.addEventListener('click', () => setSidebarView('messages'));
sessionsTab.addEventListener('click', () => setSidebarView('sessions'));

senderNameInput.addEventListener('input', () => {
  currentNameLabel.textContent = senderNameInput.value.trim() || 'Viewer';
});
senderNameInput.addEventListener('change', () => saveViewerName());
senderNameInput.addEventListener('blur', () => saveViewerName());
senderNameInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    event.preventDefault();
    saveViewerName({ collapse: true });
    senderNameInput.blur();
  }
});

videoPlayer.textTracks?.addEventListener?.('change', () => {
  // Safari 自带的 CC 菜单会把轨道切回 showing；切回 hidden，照样由我们来画。
  const track = ownSubtitleTrack();
  if (track && track.mode === 'showing') track.mode = 'hidden';
  renderSubtitleOverlay();
});

danmakuToggle.addEventListener('click', () => {
  danmakuEnabled = !danmakuEnabled;
  localStorage.setItem(STORAGE.danmaku, String(danmakuEnabled));
  updateDanmakuControls();
});

subtitleSelect.addEventListener('change', () => {
  if (subtitleSelect.value === 'local') return;
  void applySubtitleChoice(subtitleSelect.value);
});

addSubtitleButton.addEventListener('click', () => {
  if (currentMedia()) subtitleFileInput.click();
});

subtitleFileInput.addEventListener('change', async () => {
  const [file] = subtitleFileInput.files || [];
  subtitleFileInput.value = '';
  if (!file) return;
  try {
    await addLocalSubtitle(file);
    setPlayerNotice(`Local subtitle added · ${file.name}`);
  } catch (error) {
    setPlayerNotice(error.message, true);
  }
});

quickComposer.addEventListener('submit', async (event) => {
  event.preventDefault();
  const content = quickMessageInput.value;
  quickMessageInput.value = '';
  // 回车发出去就回到片子上（再按回车又能说）；空着按回车也一样退出来。
  quickMessageInput.blur();
  await sendRoomMessage(content);
});

sidebarComposer.addEventListener('submit', async (event) => {
  event.preventDefault();
  const content = sidebarMessageInput.value;
  sidebarMessageInput.value = '';
  await sendRoomMessage(content);
});

fullscreenButton.addEventListener('click', () => {
  fullscreenButton.blur();
  void toggleFullscreen();
});

document.addEventListener('fullscreenchange', () => {
  const active = document.fullscreenElement === cinemaWorkspace;
  cinemaWorkspace.classList.toggle('is-fullscreen', active);
  fullscreenButton.setAttribute('title', active ? 'Exit full screen (F)' : 'Full screen (F)');
  fullscreenButton.setAttribute('aria-label', active ? 'Exit full screen' : 'Cinema full screen');
  // 全屏里没有下面那条 dock，输入框搬进控制条中间，鼠标一动或按回车就在；退出全屏再搬回去。
  if (active) composerSlot.append(quickComposer);
  else danmakuDock.prepend(quickComposer);
  closeMenus();
  showScreenActions();
});

screenFrame.addEventListener('pointerenter', () => showScreenActions());
screenFrame.addEventListener('pointermove', () => showScreenActions());
screenFrame.addEventListener('pointerleave', hideScreenActionsSoon);
screenFrame.addEventListener('focusin', () => showScreenActions());
screenFrame.addEventListener('focusout', hideScreenActionsSoon);

videoPlayer.addEventListener('error', () => {
  const mediaError = videoPlayer.error;
  if (!mediaError) return;
  activeMediaPlayable = false;
  const item = currentMedia();
  if (item?.compatibilityStatus !== 'ready') clearBrowserDirectPlayReady(item);
  renderMedia(currentItems);
  renderRoomState();
  const canFallback = item && item.compatibilityStatus !== 'ready';
  setPlayerNotice(
    canFallback
      ? 'This browser could not play the original file. Use Check & prepare playback below.'
      : 'This reel could not be projected.',
    true
  );
});

videoPlayer.addEventListener('loadedmetadata', () => {
  renderTime();
  renderPlayState();
  if (!activeMediaId) return;
  activeMediaPlayable = true;
  const activeItem = currentMedia();
  renderMedia(currentItems);
  renderRoomState();
  if (pendingSeekMs !== null) {
    const durationMs = Number.isFinite(videoPlayer.duration) ? videoPlayer.duration * 1000 : Infinity;
    const safeSeekMs = Math.max(0, Math.min(durationMs, pendingSeekMs));
    if (!activeRoom && Number.isFinite(durationMs) && safeSeekMs > durationMs - 12000) {
      videoPlayer.currentTime = 0;
      resetTimeline(0);
    } else {
      videoPlayer.currentTime = safeSeekMs / 1000;
      resetTimeline(safeSeekMs);
    }
    pendingSeekMs = null;
  } else {
    resetTimeline(Math.round(videoPlayer.currentTime * 1000));
  }
  const duration = Number.isFinite(videoPlayer.duration)
    ? `${Math.floor(videoPlayer.duration / 60)}m ${Math.round(videoPlayer.duration % 60)}s`
    : 'A timeless reel';
  const codecs = [activeItem?.videoCodec, activeItem?.audioCodec].filter(Boolean).join(' + ').toUpperCase();
  const baseNotice = `${duration}${codecs ? ` · ${codecs}` : ''}`;
  const needsSubtitleDiscovery = Boolean(activeItem && (activeItem.subtitleTracks || []).length === 0);
  const needsViewerConfirmation = Boolean(activeItem && !playbackReadyForCurrentBrowser(activeItem));
  const initialNotes = [
    baseNotice,
    needsViewerConfirmation ? 'test picture & sound, then Mark Ready' : null,
    needsSubtitleDiscovery ? 'extracting embedded subtitles…' : null
  ].filter(Boolean);
  setPlayerNotice(initialNotes.join(' · '));

  if (needsSubtitleDiscovery) {
    void discoverEmbeddedSubtitles(activeItem).then((updatedItem) => {
      if (!updatedItem || currentMedia()?.id !== updatedItem.id) return;
      const subtitleCount = (updatedItem.subtitleTracks || []).length;
      const subtitleNote = subtitleCount
        ? `${subtitleCount} subtitle tracks ready`
        : 'no extractable subtitle tracks found';
      const confirmationNote = playbackReadyForCurrentBrowser(updatedItem)
        ? null
        : 'test picture & sound, then Mark Ready';
      setPlayerNotice([baseNotice, confirmationNote, subtitleNote].filter(Boolean).join(' · '));
    });
  }
});

videoPlayer.addEventListener('timeupdate', () => {
  if (!seekDragging) renderTime();
  renderBuffered();
  processTimeline();
  savePlaybackProgress();
});
videoPlayer.addEventListener('play', () => {
  renderPlayState();
  showScreenActions();
  setOverlayMotion(true);
  schedulePlaybackSync();
});
videoPlayer.addEventListener('pause', () => {
  renderPlayState();
  showScreenActions();
  setOverlayMotion(false);
  savePlaybackProgress({ force: true });
  schedulePlaybackSync();
});
videoPlayer.addEventListener('ended', () => savePlaybackProgress({ force: true }));
videoPlayer.addEventListener('seeked', () => {
  resetTimeline(Math.round(videoPlayer.currentTime * 1000));
  savePlaybackProgress({ force: true });
  schedulePlaybackSync();
});

window.addEventListener('pagehide', () => savePlaybackProgress({ force: true }));
window.addEventListener('beforeunload', () => savePlaybackProgress({ force: true }));

setInterval(() => {
  if (activeRoom && !videoPlayer.paused) schedulePlaybackSync();
}, 3000);

if ('ResizeObserver' in window) {
  let lastFrameSize = '';
  new ResizeObserver(() => {
    const size = `${screenFrame.clientWidth}x${screenFrame.clientHeight}`;
    if (size === lastFrameSize) return;
    lastFrameSize = size;
    renderSubtitleOverlay();
    layoutStack({ measure: true });
  }).observe(screenFrame);
}

updateDanmakuControls();
applyDanmakuSize();
setSidebarView('messages');
setLibraryCollapsed(localStorage.getItem(STORAGE.libraryCollapsed) === 'true', { persist: false });
window.addEventListener('resize', syncLibraryBrowseHeight);
if ('ResizeObserver' in window) {
  const libraryHeightObserver = new ResizeObserver(syncLibraryBrowseHeight);
  libraryHeightObserver.observe(cinemaWorkspace);
}
syncLibraryBrowseHeight();
await refreshLibrary();
await refreshRooms();
void refreshDigest();
