"""digest：放映前把整部片子按分钟消化好——每分钟一段「画面」「声音」，外加一张原尺寸关键帧。

    cinema digest "The Post" --cast-file cast.txt            # 片名里的一段或 media id
    cinema digest 7fb5ad14... --cast "Kay Graham=Meryl Streep; Ben Bradlee=Tom Hanks" --to 10
    cinema digest ... --from 30 --to 40 --workers 4

怎么做（跑在 VPS 上，片子顺着隧道从她 Mac 上拉，隧道大约 1.4 MB/s，带宽是瓶颈）：
1. 小样片（proxy）：每 10 分钟一段，转成 480p 的小 mp4（声音留着，双声道），存在消化包的 proxy/ 里，只转一次。
   同一遍里顺手每 2 秒存一张原尺寸的图（临时的），关键帧从里面挑，不用再回去拉片子。
2. 每一分钟交给 Gemini 看（看的是视频本身，连声音），一分钟一次请求，回 JSON
   {beats: [{t, picture, sound?}], key_second}：一个镜头/动作节拍一条，时间精确到秒；声音只在变化时写。
   调模型只在 sense() 这一个函数里：走 Nox-Sensory 的 ask（原生 Gemini，小样片上传一次、按起止时间问）。
3. 关键帧：原尺寸存 keyframes/MMMM.jpg（留着）；偶数分钟另存一张 1280 宽的 push/MMMM.jpg，门铃递给我的是这张。
4. 写进 minutes.jsonl，一分钟一行：{start_ms, end_ms, beats: [{t_ms, picture, sound?}], picture, sound, key_ms, key_full, key_push}
   （beats 的 t_ms 是影片里的绝对时间；picture / sound 是 beats 连起来的旧格式，留给只认旧字段的地方）。
   断了再跑会跳过已经写好的分钟（续跑）；传话筒出错会重试。

提示词定死：只写这一分钟里看得见听得见的；不许用它对这部电影的了解（它认得片子，会剧透、会评论）。

认人（12/7 起，默认开）：消化前 castref 备好演员表、每位演员一张照片、台词词表；每一分钟都连照片一起问，
提示词要它只在确定时写角色名，拿不准写“看不清是谁”。片子没有字幕轨时，transcribe 用 Scribe 带词表听写。
"""
import fcntl
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import castref
import common as C
import transcribe

SENSORY = os.environ.get("NOX_SENSORY_BIN") or os.path.expanduser("~/Nox-Sensory/.venv/bin/cove-sensory-mcp")
MODEL = os.environ.get("NOX_SENSE_MODEL") or "gemini-flash-latest"
CHUNK_MIN = 10          # 小样片一段几分钟
GRID_S = 2              # 原尺寸候选帧每几秒一张
PUSH_EVERY = 2          # 每几分钟给门铃一张 1280 宽的
PUSH_WIDTH = 1280


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


# ---------- 演员表 ----------

def parse_cast(text):
    """'Kay Graham=Meryl Streep; Ben Bradlee=Tom Hanks' 或一行一个 → [(角色, 演员)]。"""
    out = []
    text = "\n".join(x for x in (text or "").splitlines() if not x.strip().startswith("#"))   # 注释行整行不要
    for part in re.split(r"[;\n；]+", text):
        part = part.strip()
        if not part or part.startswith("#"):
            continue
        role, _, actor = part.partition("=")
        out.append((role.strip(), actor.strip()))
    return out


# ---------- 提示词 ----------

PROMPT = """你在帮一位正在看电影的观众逐分钟做记录。你看到的是影片 {a}–{b} 这一分钟。
时间轴：这段视频属于一份小样片，小样片第 0 秒 = 影片 {c0}；这一分钟在小样片里是第 {s0}–{s1} 秒。下面说的“秒”都是小样片时间轴上的秒数（{s0}–{s1} 之间）。

规则（必须遵守）：
1. 只写这一分钟里看得见、听得见的东西。不要使用你对这部电影的任何了解：不提这一分钟以外的剧情，不解释人物动机或事件意义，不评价表演、镜头、配乐好坏。
2. 认人：{who}只在你确定是谁时写演员表里的角色名（不写演员名）；拿不准就写“看不清是谁”，可以加外貌描述（如“看不清是谁，戴眼镜的中年男人”）。不要靠台词、剧情或站位去猜人；两个长得有点像的人，宁可写看不清，也别认反。
3. beats：按时间先后，一个镜头或一个动作节拍写一条——剪切、镜头运动变了、人物进出画、明显的动作，都单起一条（一分钟通常 5–15 条）。每条：
   - t：这一拍开始的秒数，精确到秒；
   - picture：25 个汉字以内，谁、在做什么，带景别或镜头运动（如“推近 Kay 的脸”“切到 Fritz 低头”“全景，众人围桌站着”）；
   - sound：只在声音有变化的那一拍写（配乐进、出、换了，环境声变了，特别的声音设计），20 个汉字以内；没变化就不要这个字段。不复述对白。
4. key_second：这一分钟里人脸或动作最清楚、最有代表性的一个画面在第几秒。
5. 用中文写。拿不准的地方写“不确定”，不要编。

只返回 JSON，不要别的字：{{"beats": [{{"t": 秒, "picture": "…", "sound": "…"}}], "key_second": 秒}}

演员表（角色=演员）：
{cast}
{hints}
这一分钟的字幕（方括号里是秒；只用来帮你认人、对时间，不要复述，不要据此推断后面的剧情）：
{subs}"""


WHO_PHOTOS = "视频前面附了主要演员的参照照片，按五官、脸型、发际线对照着认（照片和片中的年龄、发型、胡子可能不同）。"


def build_prompt(start_ms, end_ms, cast, hints, cues, chunk_t0_ms=None, photos=False):
    if chunk_t0_ms is None:
        chunk_t0_ms = start_ms - start_ms % (CHUNK_MIN * 60000)
    s0 = (start_ms - chunk_t0_ms) // 1000
    rel = [f"[{(c['start_ms'] - chunk_t0_ms) // 1000}s] {c['text']}" for c in cues
           if c["start_ms"] < end_ms and c["end_ms"] > start_ms]
    return PROMPT.format(
        a=C.clock(start_ms), b=C.clock(end_ms), c0=C.clock(chunk_t0_ms), who=WHO_PHOTOS if photos else "",
        s0=s0, s1=s0 + max(1, (end_ms - start_ms) // 1000),
        cast="\n".join(f"- {r}={a}" if a else f"- {r}" for r, a in cast) or "（没有）",
        hints=("字幕里的说话人标注（仅供参考）：" + "、".join(hints[:20]) + "\n") if hints else "",
        subs="\n".join(rel) or "（这一分钟没有字幕）")


def _seconds(v):
    """模型回的时间：数字，或 "m:ss" / "h:mm:ss" 字符串 → 秒。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        v = v.strip().rstrip("s")
        try:
            if ":" in v:
                sec = 0.0
                for part in v.split(":"):
                    sec = sec * 60 + float(part)
                return sec
            return float(v)
        except ValueError:
            pass
    raise ValueError(f"时间看不懂：{v!r}")


def parse_reply(text):
    """→ {"beats": [{"t": 秒, "picture", "sound"?}], "key_second": 秒}（秒都是模型回的原样，还没换算成影片时间）。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        raise ValueError("回的不是 JSON")
    d = json.loads(m.group(0))
    beats = []
    for b in d.get("beats") or []:
        if not isinstance(b, dict) or not isinstance(b.get("picture"), str) or not b["picture"].strip():
            continue
        beat = {"t": _seconds(b.get("t")), "picture": b["picture"].strip()}
        if isinstance(b.get("sound"), str) and b["sound"].strip():
            beat["sound"] = b["sound"].strip()
        beats.append(beat)
    if not beats:
        raise ValueError("JSON 里没有 beats")
    try:
        ks = _seconds(d.get("key_second"))
    except ValueError:
        ks = beats[0]["t"]
    return {"beats": sorted(beats, key=lambda b: b["t"]), "key_second": ks}


def to_film_ms(t, chunk_t0_ms, s0, start_ms, end_ms):
    """模型回的秒 → 影片毫秒。带 videoMetadata 起止时，Gemini 一般按整份小样片的时间轴报；
    偶尔从这一分钟的开头算起（比 s0 小得多），那就补上 s0。最后夹在这一分钟里。"""
    if t < s0 - 2:
        t += s0
    ms = int(round(chunk_t0_ms + t * 1000))
    return max(start_ms, min(ms, end_ms - 1))


def film_beats(reply, chunk_t0_ms, start_ms, end_ms):
    s0 = (start_ms - chunk_t0_ms) / 1000
    beats = []
    for b in reply["beats"]:
        row = {"t_ms": to_film_ms(b["t"], chunk_t0_ms, s0, start_ms, end_ms), "picture": b["picture"]}
        if b.get("sound"):
            row["sound"] = b["sound"]
        beats.append(row)
    beats.sort(key=lambda b: b["t_ms"])
    key_ms = to_film_ms(reply["key_second"], chunk_t0_ms, s0, start_ms, end_ms)
    return beats, key_ms


# ---------- 调模型：只有这一个函数 ----------

_upload_locks = {}
_uploaded = set()
_locks_guard = threading.Lock()


def sense(prompt, clip, tmp_dir, refs_file=None):
    """把一段视频（连声音）和提示词交给会看会听的模型，返回模型回的文字。

    clip = {"proxy": 小样片路径, "start_s": 在小样片里从第几秒开始, "dur_s": 多长}
    走 Nox-Sensory 的 ask（原生 Gemini）：整份小样片只上传一次（缓存在 ~/nox-state/sensory/files.json，
    约 46 小时），每一分钟按 videoMetadata 起止时间问，不再切片、不再整段塞 base64。
    """
    del tmp_dir
    proxy = clip["proxy"]
    clip = {**clip, "refs": refs_file}
    with _locks_guard:
        lock = _upload_locks.setdefault(proxy, threading.Lock())
    if proxy in _uploaded:
        return _ask(prompt, clip)
    with lock:   # 同一份小样片：第一问负责上传，别的分钟等它传完再用缓存，不重复上传
        out = _ask(prompt, clip)
        _uploaded.add(proxy)
        return out


def _ask(prompt, clip):
    r = subprocess.run([SENSORY, "ask", clip["proxy"], "--json",
                        "--start", f"{clip['start_s']:.3f}", "--end", f"{clip['start_s'] + clip['dur_s']:.3f}",
                        "--temperature", "0.2", "--model", MODEL]
                       + (["--refs", clip["refs"]] if clip.get("refs") else []),
                       input=prompt, capture_output=True, text=True, timeout=900,
                       env={**os.environ, "NOX_RELAY_KEY": os.environ.get("NOX_RELAY_KEY") or "nox-relay-placeholder"})
    if r.returncode != 0:
        raise RuntimeError("Nox-Sensory ask 没成：" + r.stderr.strip()[-300:])
    return r.stdout


# ---------- 小样片 ----------

def probe_duration(url):
    r = subprocess.run([C.find_ffmpeg("ffprobe"), "-v", "error", "-rw_timeout", "30000000",
                        "-show_entries", "format=duration", "-of", "csv=p=0", url],
                       capture_output=True, text=True, timeout=120)
    try:
        return round(float(r.stdout.strip()) * 1000)
    except ValueError:
        raise RuntimeError("量不出片长：" + r.stderr.strip()[-300:]) from None


def make_chunk(url, idx, dur_ms, proxy_dir, grid_dir):
    """第 idx 段小样片（CHUNK_MIN 分钟）+ 每 GRID_S 秒一张原尺寸图。已经有小样片就只返回路径（候选图可能没有）。"""
    os.makedirs(proxy_dir, exist_ok=True)
    out = os.path.join(proxy_dir, f"chunk_{idx:03d}.mp4")
    t0 = idx * CHUNK_MIN * 60
    length = min(CHUNK_MIN * 60, dur_ms / 1000 - t0)
    if os.path.exists(out):
        return out
    shutil.rmtree(grid_dir, ignore_errors=True)
    os.makedirs(grid_dir, exist_ok=True)
    part = out + ".part.mp4"
    started = time.time()
    cmd = [C.find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-rw_timeout", "30000000",
           "-ss", f"{t0:.3f}", "-t", f"{length:.3f}", "-i", url,
           "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=-2:480", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "30", "-force_key_frames", "expr:gte(t,n_forced*10)", "-c:a", "aac", "-ac", "2", "-b:a", "96k",
           "-movflags", "+faststart", "-y", part,
           "-map", "0:v:0", "-vf", f"fps=1/{GRID_S}", "-q:v", "2", "-y", os.path.join(grid_dir, "%04d.jpg")]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=int(length * 4) + 300)
    if r.returncode != 0 or not os.path.exists(part):
        raise RuntimeError(f"第 {idx} 段小样片没转出来：" + r.stderr.strip()[-300:])
    os.replace(part, out)
    log(f"小样片 {C.clock(t0 * 1000)}–{C.clock((t0 + length) * 1000)} 好了（{time.time() - started:.0f}s，"
        f"{os.path.getsize(out) / 1e6:.1f} MB）")
    return out


def grab_full(url, at_ms, out):
    """候选图没有时的后路：直接从片子里截一张原尺寸。"""
    r = subprocess.run([C.find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-rw_timeout", "30000000",
                        "-ss", f"{at_ms / 1000:.3f}", "-i", url, "-frames:v", "1", "-q:v", "2", "-y", out],
                       capture_output=True, text=True, timeout=180)
    return r.returncode == 0 and os.path.exists(out)


def shrink(src, out, width=PUSH_WIDTH):
    r = subprocess.run([C.find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", src,
                        "-vf", f"scale='min({width},iw)':-2", "-q:v", "3", "-y", out],
                       capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and os.path.exists(out)


# ---------- 主流程 ----------

def _media_offline(media_key, base):
    """影院没应时：media_key 是已有消化包的 id，就用包里存的 meta（小样片、字幕都已经在包里了）。"""
    try:
        return C.find_media(media_key, base)
    except C.CinemaDown:
        meta_path = os.path.join(C.digest_dir(media_key), "meta.json")
        if not os.path.exists(meta_path):
            raise
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        log("影院没应，用消化包里存的 meta 接着做（关键帧只能沿用旧的）。")
        return {"id": media_key, "title": meta.get("title")}


def run(*args, **kwargs):
    """一次只消化一部：和影院按钮那头（digestd.py）共用 digest.lock，别人在做就等它做完。"""
    os.makedirs(C.STATE_DIR, exist_ok=True)
    with open(os.path.join(C.STATE_DIR, "digest.lock"), "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("另一部正在消化（影院按钮或者另一个 cinema digest），等它做完……")
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return _run(*args, **kwargs)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _run(media_key, cast_text="", cast_file=None, from_min=0, to_min=None, workers=4, cutters=2,
         retries=4, base=None, redo=False, cast_photos=True, scribe="auto", film=None, terms="",
         refresh_cast=False):
    """redo=True：已经做过的分钟也重做（画面、声音、节拍重写），关键帧沿用旧的、不再回去拉片子。

    cast_photos（默认开）：消化前从维基备演员照片，每一分钟都连照片一起给 Gemini（castref.py）。
    scribe：auto = 影院里没有字幕轨就用 Scribe 听写（带词表）；on = 这次涉及的段重新听写；off = 不听写。
    film：维基上找片子用的名字或 Q 号（片名对不上时给）；terms：额外的词表，逗号隔开。
    """
    media = _media_offline(media_key, base)
    mid = media["id"]
    ddir = C.digest_dir(mid)
    os.makedirs(ddir, exist_ok=True)
    url = C.stream_url(mid, base)

    # 演员表：这次给的 > 上次存的
    cast_path = os.path.join(ddir, "cast.txt")
    if cast_file:
        with open(os.path.expanduser(cast_file), encoding="utf-8") as f:
            cast_text = (cast_text + "\n" + f.read()).strip()
    if cast_text:
        with open(cast_path, "w", encoding="utf-8") as f:
            f.write("\n".join(f"{r}={a}" for r, a in parse_cast(cast_text)) + "\n")
    elif os.path.exists(cast_path):
        with open(cast_path, encoding="utf-8") as f:
            cast_text = f.read()
    cast = parse_cast(cast_text)

    meta_path = os.path.join(ddir, "meta.json")
    meta = {}
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    if not meta.get("duration_ms"):
        meta = {"media_id": mid, "title": media.get("title"), "duration_ms": probe_duration(url)}
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
    dur = meta["duration_ms"]

    # 认人的底：演员表（没给就从维基凑）、演员照片、台词词表
    ref = {"cast": [], "keyterms": []}
    try:
        ref = castref.prepare(ddir, meta.get("title") or media_key, cast, film_hint=film,
                              extra_terms=[t.strip() for t in re.split(r"[,，;；]", terms or "") if t.strip()],
                              refresh=refresh_cast, photos=cast_photos, log=log)
    except Exception as e:  # noqa: BLE001 —— 备不出来也照样消化
        log(f"认人的底没备好（{type(e).__name__}: {e}），照旧只用文字演员表。")
    if not cast and ref.get("cast"):
        cast = [(c["role"], c["actor"]) for c in ref["cast"]]
        castref.write_cast(ddir, cast, None if ref.get("sure") else (ref.get("reason") or "拿不准是不是这部"))
        log(f"演员表存进 {cast_path}，词表存进 {os.path.join(ddir, 'terms.txt')}，都可以改。"
            + ("" if ref.get("sure") else f"拿不准片子对不对（{ref.get('reason')}），看一眼。"))
    if not cast:
        log("没有演员表（--cast / --cast-file，维基上也没凑出来），人名只能靠字幕里的说话人标注猜。")
    refs_file = None
    spec = castref.refs_spec(ref) if cast_photos else {"refs": []}
    if spec["refs"]:
        refs_file = os.path.join(ddir, "cast_refs.json")
        with open(refs_file, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=1)
        log(f"演员照片 {len(spec['refs'])} 张，每一分钟都带上。")

    cues = C.load_cues(mid, base, media)
    use_scribe = scribe == "on" or (scribe == "auto" and (meta.get("subs_source") == "scribe" or not cues))
    scr = None
    if use_scribe:
        scr = transcribe.Scribe(ddir, CHUNK_MIN * 60000, keyterms=ref.get("keyterms") or [], redo=scribe == "on",
                                log=log, title=meta.get("title") or "")
        cues = []
        if meta.get("subs_source") != "scribe":
            meta["subs_source"] = "scribe"
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
        log(f"台词用 Scribe 听写（词表 {len(scr.keyterms)} 个：{'、'.join(scr.keyterms[:12])}…）")
    hints = C.speakers(cues)
    total_min = minutes_of(dur)
    last = total_min if to_min is None else min(total_min, int(to_min))
    old_rows = {row["start_ms"]: row for row in C.load_minutes(mid)}
    done = set() if redo else set(old_rows)
    todo = [m for m in range(int(from_min), last) if m * 60000 not in done]
    log(f"《{meta['title']}》{C.clock(dur)}，共 {total_min} 分钟；这次 {from_min}–{last} 分钟，"
        f"已有 {last - int(from_min) - len(todo)}，要做 {len(todo)}。演员表 {len(cast)} 人，字幕 {len(cues)} 条。")
    if not todo:
        return 0

    proxy_dir = os.path.join(ddir, "proxy")
    kf_dir = os.path.join(ddir, "keyframes")
    push_dir = os.path.join(ddir, "push")
    tmp_root = os.path.join(C.CLIPS_DIR, "tmp")
    for d in (kf_dir, push_dir, tmp_root):
        os.makedirs(d, exist_ok=True)
    out_path = os.path.join(ddir, "minutes.jsonl")
    write_lock = threading.Lock()

    chunks = sorted({m // CHUNK_MIN for m in todo})
    pending = {c: sum(1 for m in todo if m // CHUNK_MIN == c) for c in chunks}
    grid_dir = {c: os.path.join(tmp_root, f"{mid[:8]}_grid_{c:03d}") for c in chunks}
    cut_pool = ThreadPoolExecutor(max_workers=max(1, cutters))
    chunk_future = {c: cut_pool.submit(make_chunk, url, c, dur, proxy_dir, grid_dir[c]) for c in chunks}
    stats = {"ok": 0, "fail": 0, "sec": 0.0}
    t_all = time.time()

    def one(m):
        c = m // CHUNK_MIN
        start, end = m * 60000, min((m + 1) * 60000, dur)
        try:
            proxy = chunk_future[c].result()
        except Exception as e:  # noqa: BLE001
            log(f"{C.clock(start)} 跳过：{e}")
            stats["fail"] += 1
            return
        chunk_t0 = c * CHUNK_MIN * 60000
        chunk_cues = cues
        if scr:
            try:
                chunk_cues = scr.cues(c, proxy)
            except Exception as e:  # noqa: BLE001 —— 听写不成，这一分钟就不带台词
                log(f"{C.clock(start)} 台词没听写出来：{str(e)[:200]}")
                chunk_cues = []
        prompt = build_prompt(start, end, cast, hints, chunk_cues, chunk_t0, photos=bool(refs_file))
        clip = {"proxy": proxy, "start_s": (m - c * CHUNK_MIN) * 60, "dur_s": (end - start) / 1000}
        t = time.time()
        reply, err = None, None
        for attempt in range(retries + 1):
            try:
                reply = parse_reply(sense(prompt, clip, tmp_root, refs_file))
                break
            except (OSError, TimeoutError, subprocess.TimeoutExpired) as e:
                err = f"模型没应：{type(e).__name__}"
            except (ValueError, KeyError, RuntimeError) as e:
                err = str(e)[:200]
            if attempt < retries:
                time.sleep(min(60, 5 * 2 ** attempt))
        if reply is None:
            log(f"{C.clock(start)} 失败（{err}），下次续跑再做")
            stats["fail"] += 1
            return
        beats, key_at = film_beats(reply, chunk_t0, start, end)
        ks = max(0, min(int((key_at - start) / 1000), int((end - start) / 1000) - 1))
        # 关键帧：从候选里挑最近的一张；候选没有就回去截
        rel = (m - c * CHUNK_MIN) * 60 + ks
        n = int(round(rel / GRID_S))
        grid = os.path.join(grid_dir[c], f"{n + 1:04d}.jpg")
        key_ms = start + (n * GRID_S - (m - c * CHUNK_MIN) * 60) * 1000 if os.path.exists(grid) else start + ks * 1000
        key_ms = max(start, min(key_ms, end - 1))
        full = os.path.join(kf_dir, f"{m:04d}.jpg")
        ok = False
        push = None
        prev = old_rows.get(start) if redo else None
        if prev and prev.get("key_full") and os.path.exists(prev["key_full"]):
            key_ms, full, ok = prev["key_ms"], prev["key_full"], True   # redo：关键帧沿用旧的
            push = prev.get("key_push")
        elif os.path.exists(grid):
            shutil.copyfile(grid, full)
            ok = True
        else:
            ok = grab_full(url, key_ms, full)
        if ok and push is None and m % PUSH_EVERY == 0:
            p = os.path.join(push_dir, f"{m:04d}.jpg")
            push = p if shrink(full, p) else None
        row = {"start_ms": start, "end_ms": end, "beats": beats,
               "picture": "；".join(b["picture"] for b in beats),
               "sound": "；".join(b["sound"] for b in beats if b.get("sound")),
               "key_ms": key_ms, "key_full": full if ok else None, "key_push": push}
        with write_lock:
            with open(out_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            stats["ok"] += 1
            stats["sec"] += time.time() - t
            pending[c] -= 1
            left = pending[c]
        log(f"[{stats['ok'] + stats['fail']}/{len(todo)}] {C.clock(start)} 好了 {time.time() - t:.1f}s")
        if left == 0:
            shutil.rmtree(grid_dir[c], ignore_errors=True)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(one, todo))
    cut_pool.shutdown()
    for c in chunks:
        shutil.rmtree(grid_dir[c], ignore_errors=True)
    # 按时间重排一遍，去掉重复
    rows = C.load_minutes(mid)
    with open(out_path + ".tmp", "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(out_path + ".tmp", out_path)
    if scr:
        log(f"台词并好了：subs.vtt {scr.write_vtt()} 句")
    took = time.time() - t_all
    log(f"完了：{stats['ok']} 分钟好了，{stats['fail']} 分钟没做成；总共 {took / 60:.1f} 分钟"
        f"（模型平均每分钟 {stats['sec'] / max(1, stats['ok']):.1f}s）。消化包：{ddir}")
    return 0 if stats["fail"] == 0 else 1


def minutes_of(dur_ms):
    """片长几分钟。最后不到 2 秒的零头不算一分钟（10:00.4 的片子不去消化那 0.4 秒，消化不出东西还报失败）。"""
    return max(1, math.ceil((dur_ms - 2000) / 60000))


def status(media_id):
    rows = C.load_minutes(media_id)
    meta_path = os.path.join(C.digest_dir(media_id), "meta.json")
    total = None
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            total = minutes_of(json.load(f)["duration_ms"])
    return len(rows), total
