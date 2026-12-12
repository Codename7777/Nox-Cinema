// 12/11：「Prepare for AI viewing」改成走家里的消化（nox-feed 的 cinema digest）。
//
// 消化真正跑在家里 VPS 上（Gemini 一分钟一分钟看、演员照片、Scribe），影院只管排队和显示进度：
//   - 她点按钮 → 这里记一条 queued（一次只消化一部，其余排着）；
//   - VPS 上的 digestd.py 顺着隧道每十几秒来问一次（POST /api/digest/worker/claim），领走排头那部，
//     边做边报进度（POST /api/digest/worker/report）；
//   - 维基上对不准是哪部片子时，它报 confirm，按钮下面出「看一眼演员表」，她改好点确认再排回去。
// 影院照旧只开在 127.0.0.1，隧道那头只有家里 VPS；不另设钥匙。
// 状态存在 local-data/nox-digest.json，影院重开也记得。

import { readFileSync } from 'node:fs';
import { rename, writeFile } from 'node:fs/promises';

const ACTIVE = new Set(['queued', 'preparing', 'confirm', 'digesting']);
const WORKER_STALE_MS = 90 * 1000;

export function createDigestStore(path) {
  let state = { jobs: {}, packages: {}, workerSeenAt: 0 };
  try {
    state = { ...state, ...JSON.parse(readFileSync(path, 'utf8')) };
  } catch {
    // 第一次用，或者文件坏了：从空的开始
  }
  let writing = Promise.resolve();
  const save = () => {
    const text = JSON.stringify(state, null, 1);
    writing = writing.then(async () => {
      await writeFile(`${path}.tmp`, text);
      await rename(`${path}.tmp`, path);
    }).catch((error) => console.error('nox-digest save failed:', error.message));
    return writing;
  };

  const now = () => Date.now();

  function view(mediaId) {
    const job = state.jobs[mediaId] || null;
    const pkg = state.packages[mediaId] || null;
    return {
      ...(job || { state: pkg && pkg.total && pkg.done >= pkg.total ? 'done' : 'idle' }),
      package: pkg,
      queuePosition: job?.state === 'queued' ? queue().indexOf(mediaId) + 1 : 0
    };
  }

  function queue() {
    return Object.values(state.jobs)
      .filter((job) => job.state === 'queued')
      .sort((a, b) => a.queuedAt - b.queuedAt)
      .map((job) => job.mediaId);
  }

  function summary() {
    const ids = new Set([...Object.keys(state.jobs), ...Object.keys(state.packages)]);
    const items = {};
    for (const id of ids) items[id] = view(id);
    return {
      workerOnline: now() - (state.workerSeenAt || 0) < WORKER_STALE_MS,
      workerSeenAt: state.workerSeenAt || null,
      homeBusy: Boolean(state.homeBusy),
      items
    };
  }

  function start(item, { redo = false, dialogueTrackId = null, fromMin = null, toMin = null } = {}) {
    const job = state.jobs[item.id];
    if (job && ACTIVE.has(job.state)) {
      throw Object.assign(new Error('This film is already queued or digesting.'), { statusCode: 409 });
    }
    const already = view(item.id).state === 'done';
    if (already && !redo) {
      throw Object.assign(new Error('Already prepared. Send redo to prepare it again.'), { statusCode: 409 });
    }
    state.jobs[item.id] = {
      mediaId: item.id,
      title: item.title,
      state: 'queued',
      redo: Boolean(redo),
      dialogueTrackId: dialogueTrackId || job?.dialogueTrackId || null,
      fromMin,
      toMin,
      castText: null,
      filmHint: job?.filmHint || null,
      castConfirmed: false,
      relookup: false,
      done: 0,
      total: job?.total || state.packages[item.id]?.total || null,
      reason: null,
      castSummary: job?.castSummary || null,
      film: job?.film || null,
      queuedAt: now(),
      updatedAt: now()
    };
    save();
    return view(item.id);
  }

  function confirm(mediaId, { castText = null, filmHint = null } = {}) {
    const job = state.jobs[mediaId];
    if (!job || job.state !== 'confirm') {
      throw Object.assign(new Error('Nothing is waiting for a cast check.'), { statusCode: 409 });
    }
    if (filmHint) {
      job.filmHint = String(filmHint).slice(0, 200);
      job.relookup = true;
      job.castText = null;
      job.castConfirmed = false;
    } else {
      // 空的也行：维基上没凑出来、她也懒得填，就不带演员表消化
      job.castText = String(castText || '').slice(0, 8000).trim();
      job.relookup = false;
      job.castConfirmed = true;
    }
    job.state = 'queued';
    job.reason = null;
    job.queuedAt = now();
    job.updatedAt = now();
    save();
    return view(mediaId);
  }

  function cancel(mediaId) {
    const job = state.jobs[mediaId];
    if (!job || !['queued', 'confirm'].includes(job.state)) {
      throw Object.assign(new Error('Only a queued or waiting film can be cancelled.'), { statusCode: 409 });
    }
    delete state.jobs[mediaId];
    save();
    return view(mediaId);
  }

  // ---------- 家里那头（digestd.py） ----------

  function claim({ packages, busy = false } = {}) {
    state.workerSeenAt = now();
    state.homeBusy = Boolean(busy);
    if (packages && typeof packages === 'object') {
      const clean = {};
      for (const [id, value] of Object.entries(packages)) {
        if (!/^[a-f0-9]{24}$/.test(id) || !value || typeof value !== 'object') continue;
        clean[id] = {
          done: Number(value.done) || 0,
          total: Number(value.total) || 0,
          cast: typeof value.cast === 'string' ? value.cast.slice(0, 2000) : null
        };
      }
      state.packages = clean;
    }
    if (busy) {          // 我在家里手敲的 cinema digest 正在跑：只报个到，不领活
      save();
      return null;
    }
    // 上回领走、还没报完的（家里那头重启过）先接着做
    const running = Object.values(state.jobs).find((job) => ['preparing', 'digesting'].includes(job.state));
    let job = running || null;
    if (!job) {
      const next = queue()[0];
      if (next) {
        job = state.jobs[next];
        job.state = 'preparing';
        job.updatedAt = now();
      }
    }
    save();
    return job;
  }

  function report(mediaId, body = {}) {
    const job = state.jobs[mediaId];
    if (!job) throw Object.assign(new Error('No such digest job.'), { statusCode: 404 });
    const allowed = ['preparing', 'confirm', 'digesting', 'done', 'failed'];
    if (body.state && allowed.includes(body.state)) job.state = body.state;
    for (const key of ['done', 'total']) {
      if (body[key] !== undefined && body[key] !== null) job[key] = Number(body[key]) || 0;
    }
    for (const key of ['reason', 'castSummary', 'castText', 'film']) {
      if (body[key] !== undefined) job[key] = body[key] === null ? null : String(body[key]).slice(0, 8000);
    }
    if (body.state === 'done' && job.total) {
      state.packages[mediaId] = { ...(state.packages[mediaId] || {}), done: job.done, total: job.total };
    }
    job.updatedAt = now();
    state.workerSeenAt = now();
    save();
    return view(mediaId);
  }

  return { summary, view, start, confirm, cancel, claim, report };
}
