"""digest：放映前把整部片子按分钟消化好——每分钟一段「画面」「声音」，外加一张原尺寸关键帧。

    cinema digest "The Post" --cast-file cast.txt            # 片名里的一段或 media id
    cinema digest 7fb5ad14... --cast "Kay Graham=Meryl Streep; Ben Bradlee=Tom Hanks" --to 10
    cinema digest ... --from 30 --to 40 --workers 4

怎么做（跑在 VPS 上，片子顺着隧道从她 Mac 上拉，隧道大约 1.4 MB/s，带宽是瓶颈）：
1. 小样片（proxy）：每 10 分钟一段，转成 480p 的小 mp4（声音留着，双声道），存在消化包的 proxy/ 里，只转一次。
   同一遍里顺手每 2 秒存一张原尺寸的图（临时的），关键帧从里面挑，不用再回去拉片子。
2. 每一分钟交给 Gemini 看（看的是视频本身，连声音），回 JSON {picture, sound, key_second}。
   调模型只在 sense() 这一个函数里：现在走家里的传话筒（127.0.0.1:8901/sensory，OpenAI 格式，视频按 data URI 塞进去）；
   以后 Nox-Sensory 有了看视频的命令（上传一次 + 按起止时间问），只改 sense()。
3. 关键帧：原尺寸存 keyframes/MMMM.jpg（留着）；偶数分钟另存一张 1280 宽的 push/MMMM.jpg，门铃递给我的是这张。
4. 写进 minutes.jsonl，一分钟一行：{start_ms, end_ms, picture, sound, key_ms, key_full, key_push}。
   断了再跑会跳过已经写好的分钟（续跑）；传话筒出错会重试。

提示词定死：只写这一分钟里看得见听得见的；不许用它对这部电影的了解（它认得片子，会剧透、会评论）。
"""
import base64
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import common as C

RELAY = os.environ.get("NOX_SENSE_URL") or "http://127.0.0.1:8901/sensory/chat/completions"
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
    for part in re.split(r"[;\n；]+", text or ""):
        part = part.strip()
        if not part or part.startswith("#"):
            continue
        role, _, actor = part.partition("=")
        out.append((role.strip(), actor.strip()))
    return out


# ---------- 提示词 ----------

PROMPT = """你在帮一位正在看电影的观众逐分钟做记录。这段视频是影片 {a}–{b} 这一分钟（视频第 0 秒 = 影片 {a}）。

规则（必须遵守）：
1. 只写这一分钟里看得见、听得见的东西。不要使用你对这部电影的任何了解：不提这一分钟以外的剧情，不解释人物动机或事件意义，不评价表演、镜头、配乐好坏。
2. 认人：用下面演员表里的角色名（不写演员名）。拿不准就写“不确定”，或用外貌描述（如“戴眼镜的中年男人”）。
3. picture（画面，150 个汉字以内）：谁、在哪、在做什么；景别（远景/全景/中景/近景/特写）和镜头运动（推、拉、摇、移、跟、手持、固定）；剪切多就按先后写。
4. sound（声音，80 个汉字以内）：配乐什么时候进、什么时候出、什么乐器什么样；环境声有几层；特别的声音设计。不复述对白。
5. key_second：这一分钟里人脸或动作最清楚、最有代表性的一个画面在视频第几秒（0–{last} 的整数）。
6. 用中文写。拿不准的地方写“不确定”，不要编。

只返回 JSON，不要别的字：{{"picture": "…", "sound": "…", "key_second": 整数}}

演员表（角色=演员）：
{cast}
{hints}
这一分钟的字幕（只用来帮你认人，不要复述，不要据此推断后面的剧情）：
{subs}"""


def build_prompt(start_ms, end_ms, cast, hints, cues):
    rel = [f"[{(c['start_ms'] - start_ms) // 1000}s] {c['text']}" for c in cues
           if c["start_ms"] < end_ms and c["end_ms"] > start_ms]
    return PROMPT.format(
        a=C.clock(start_ms), b=C.clock(end_ms), last=max(0, (end_ms - start_ms) // 1000 - 1),
        cast="\n".join(f"- {r}={a}" if a else f"- {r}" for r, a in cast) or "（没有）",
        hints=("字幕里的说话人标注（仅供参考）：" + "、".join(hints[:20]) + "\n") if hints else "",
        subs="\n".join(rel) or "（这一分钟没有字幕）")


def parse_reply(text):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        raise ValueError("回的不是 JSON")
    d = json.loads(m.group(0))
    if not isinstance(d.get("picture"), str) or not isinstance(d.get("sound"), str):
        raise ValueError("JSON 里缺 picture / sound")
    try:
        ks = int(float(d.get("key_second") or 0))
    except (TypeError, ValueError):
        ks = 0
    return {"picture": d["picture"].strip(), "sound": d["sound"].strip(), "key_second": ks}


# ---------- 调模型：只有这一个函数 ----------

def sense(prompt, clip, tmp_dir):
    """把一段视频（连声音）和提示词交给会看会听的模型，返回模型回的文字。

    clip = {"proxy": 小样片路径, "start_s": 在小样片里从第几秒开始, "dur_s": 多长}
    现在：用 ffmpeg 从小样片里不重编码地切出这一分钟（关键帧每 10 秒一个，所以切得准），
    整段塞进 OpenAI 格式的 image_url（data:video/mp4;base64,…）递给传话筒；Gemini 原生看视频、听声音。
    以后换成 Nox-Sensory：把 proxy 上传一次，按 start_s / dur_s 的起止时间问——只改这里。
    """
    os.makedirs(tmp_dir, exist_ok=True)
    piece = os.path.join(tmp_dir, f"m_{int(clip['start_s']):05d}_{threading.get_ident()}.mp4")
    r = subprocess.run([C.find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-ss", f"{clip['start_s']:.3f}", "-i", clip["proxy"], "-t", f"{clip['dur_s']:.3f}",
                        "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", "-y", piece],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError("切这一分钟没切出来：" + r.stderr.strip()[-300:])
    try:
        with open(piece, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
    finally:
        try:
            os.remove(piece)
        except OSError:
            pass
    body = {"model": MODEL, "temperature": 0.2,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:video/mp4;base64," + b64}}]}]}
    req = urllib.request.Request(RELAY, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=240) as resp:
        d = json.load(resp)
    return d["choices"][0]["message"]["content"]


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

def run(media_key, cast_text="", cast_file=None, from_min=0, to_min=None, workers=4, cutters=2,
        retries=4, base=None):
    media = C.find_media(media_key, base)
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
    if not cast:
        log("没给演员表（--cast / --cast-file），人名只能靠字幕里的说话人标注猜。")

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

    cues = C.load_cues(mid, base, media)
    hints = C.speakers(cues)
    total_min = math.ceil(dur / 60000)
    last = total_min if to_min is None else min(total_min, int(to_min))
    done = {row["start_ms"] for row in C.load_minutes(mid)}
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
        prompt = build_prompt(start, end, cast, hints, cues)
        clip = {"proxy": proxy, "start_s": (m - c * CHUNK_MIN) * 60, "dur_s": (end - start) / 1000}
        t = time.time()
        reply, err = None, None
        for attempt in range(retries + 1):
            try:
                reply = parse_reply(sense(prompt, clip, tmp_root))
                break
            except urllib.error.HTTPError as e:
                err = f"传话筒 {e.code}"
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                err = f"传话筒没应：{type(e).__name__}"
            except (ValueError, KeyError, RuntimeError) as e:
                err = str(e)[:200]
            if attempt < retries:
                time.sleep(min(60, 5 * 2 ** attempt))
        if reply is None:
            log(f"{C.clock(start)} 失败（{err}），下次续跑再做")
            stats["fail"] += 1
            return
        ks = max(0, min(reply["key_second"], int((end - start) / 1000) - 1))
        # 关键帧：从候选里挑最近的一张；候选没有就回去截
        rel = (m - c * CHUNK_MIN) * 60 + ks
        n = int(round(rel / GRID_S))
        grid = os.path.join(grid_dir[c], f"{n + 1:04d}.jpg")
        key_ms = start + (n * GRID_S - (m - c * CHUNK_MIN) * 60) * 1000 if os.path.exists(grid) else start + ks * 1000
        key_ms = max(start, min(key_ms, end - 1))
        full = os.path.join(kf_dir, f"{m:04d}.jpg")
        ok = False
        if os.path.exists(grid):
            shutil.copyfile(grid, full)
            ok = True
        else:
            ok = grab_full(url, key_ms, full)
        push = None
        if ok and m % PUSH_EVERY == 0:
            p = os.path.join(push_dir, f"{m:04d}.jpg")
            push = p if shrink(full, p) else None
        row = {"start_ms": start, "end_ms": end, "picture": reply["picture"], "sound": reply["sound"],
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
    took = time.time() - t_all
    log(f"完了：{stats['ok']} 分钟好了，{stats['fail']} 分钟没做成；总共 {took / 60:.1f} 分钟"
        f"（模型平均每分钟 {stats['sec'] / max(1, stats['ok']):.1f}s）。消化包：{ddir}")
    return 0 if stats["fail"] == 0 else 1


def status(media_id):
    rows = C.load_minutes(media_id)
    meta_path = os.path.join(C.digest_dir(media_id), "meta.json")
    total = None
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            total = math.ceil(json.load(f)["duration_ms"] / 60000)
    return len(rows), total
