"""nox-feed 的公用部分：影院的门牌和问话、时间、字幕、路径、假房间（测试用）。

跑在家里 VPS 上。影院开在她 Mac 上，顺着隧道是 http://127.0.0.1:24182（OPEN_WATCH_CINEMA_URL 可改）。
只用 Python 标准库 + ffmpeg。

测试时不连真房间：
  NOX_CINEMA_ROOMS_FILE=某个.json   内容 {"activeRoom": {...}, "messages": [...]}，每次问房间都重新读这个文件
  （feed 另有 --simulate-playhead，见 feed.py）
"""
import html
import json
import os
import re
import shutil
import urllib.error
import urllib.request

BASE = (os.environ.get("OPEN_WATCH_CINEMA_URL") or "http://127.0.0.1:24182").rstrip("/")
STATE_DIR = os.path.join(os.path.expanduser(os.environ.get("NOX_STATE_DIR") or "~/nox-state"), "cinema")
DIGEST_DIR = os.path.join(STATE_DIR, "digest")
CLIPS_DIR = os.path.join(STATE_DIR, "clips")
AI_NAME = os.environ.get("NOX_CINEMA_NAME") or "阿夜"


class CinemaDown(Exception):
    """影院没应：Mac 睡了、影院没开、隧道没通。"""


# ---------- 影院 REST ----------

def _fake():
    path = os.environ.get("NOX_CINEMA_ROOMS_FILE")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"activeRoom": None, "messages": []}


def get_json(path, base=None, timeout=10):
    url = (base or BASE).rstrip("/") + path
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error")
        except Exception:  # noqa: BLE001
            msg = None
        raise CinemaDown(f"{e.code} {msg or url}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise CinemaDown(f"{url}：{type(e).__name__}") from None


def post_json(path, body, base=None, timeout=10):
    url = (base or BASE).rstrip("/") + path
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error")
        except Exception:  # noqa: BLE001
            msg = None
        raise CinemaDown(f"{e.code} {msg or url}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise CinemaDown(f"{url}：{type(e).__name__}") from None


def active_room(base=None):
    """正开着的房间（没有就 None）。lastPositionMs 是播放头：她的浏览器播放中每 3 秒报一次。"""
    fake = _fake()
    if fake is not None:
        return fake.get("activeRoom")
    return get_json("/api/rooms", base).get("activeRoom")


def messages(room_id, base=None):
    fake = _fake()
    if fake is not None:
        return fake.get("messages") or []
    return get_json(f"/api/rooms/{room_id}/messages", base).get("messages") or []


def post_message(room_id, content, media_time_ms, base=None):
    return post_json(f"/api/rooms/{room_id}/messages",
                     {"senderName": AI_NAME, "senderKind": "ai", "content": content,
                      "mediaTimeMs": int(media_time_ms)}, base)["message"]


def media_list(base=None):
    return get_json("/api/media", base).get("items") or []


def find_media(key, base=None):
    """media id（或 id 开头 6 位以上）或片名里的一段（不分大小写）→ media 条目。"""
    items = media_list(base)
    for m in items:
        if m["id"] == key:
            return m
    ids = [m for m in items if len(key) >= 6 and m["id"].startswith(key)]
    if len(ids) == 1:
        return ids[0]
    hits = [m for m in items if key.lower() in (m.get("title") or "").lower()]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise SystemExit(f"影院里没有对得上「{key}」的片子。有：" + "；".join(f"{m['title']} ({m['id']})" for m in items))
    raise SystemExit(f"「{key}」对上好几部：" + "；".join(f"{m['title']} ({m['id']})" for m in hits))


def stream_url(media_id, base=None):
    return f"{(base or BASE).rstrip('/')}/api/media/{media_id}/stream"


# ---------- 时间 ----------

def clock(ms):
    s = max(0, int(ms or 0)) // 1000
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def parse_time(text):
    """'83' / '83.5' 秒，'1:23'，'1:02:03' → 毫秒。"""
    t = str(text).strip()
    if re.fullmatch(r"\d+(\.\d+)?s?", t):
        return round(float(t.rstrip("s")) * 1000)
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)", t)
    if not m:
        raise ValueError(f"看不懂这个时间：{text!r}（写秒数，或 mm:ss、h:mm:ss）")
    h, mi, s = int(m.group(1) or 0), int(m.group(2)), float(m.group(3))
    return round(((h * 60 + mi) * 60 + s) * 1000)


# ---------- 字幕 ----------

_TS = r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})"


def _ts(m, i):
    h, mi, s, ms = m.group(i), m.group(i + 1), m.group(i + 2), m.group(i + 3)
    return ((int(h or 0) * 60 + int(mi)) * 60 + int(s)) * 1000 + int(ms)


def parse_vtt(text):
    """WebVTT → [{start_ms, end_ms, text}]，去掉 <i> 这类标签，多行并成一行。"""
    cues = []
    lines = text.replace("\r", "").split("\n")
    i = 0
    rx = re.compile(_TS + r"\s*-->\s*" + _TS)
    while i < len(lines):
        m = rx.search(lines[i])
        if not m:
            i += 1
            continue
        start, end = _ts(m, 1), _ts(m, 5)
        body = []
        i += 1
        while i < len(lines) and lines[i].strip():
            body.append(lines[i].strip())
            i += 1
        t = html.unescape(re.sub(r"<[^>]+>", "", " ".join(body))).strip()
        t = re.sub(r"\s+", " ", t)
        if t:
            cues.append({"start_ms": start, "end_ms": end, "text": t})
    cues.sort(key=lambda c: c["start_ms"])
    return cues


def speakers(cues):
    """字幕里 'SOLDIER: …' 这种说话人前缀，按出现次数排。只当提示。"""
    count = {}
    for c in cues:
        for m in re.finditer(r"(?:^|\s)([A-Z][A-Z .'\-]{1,30}?):\s", c["text"]):
            name = m.group(1).strip()
            if len(name) >= 2 and not name.isdigit():
                count[name] = count.get(name, 0) + 1
    return [k for k, _ in sorted(count.items(), key=lambda kv: -kv[1])]


def subtitle_track(media):
    tracks = media.get("subtitleTracks") or []
    chosen = (media.get("noxDigest") or {}).get("dialogueTrackId")   # 12/11 起她在 Prepare for AI viewing 里挑的那条
    for t in tracks:
        if chosen and t["id"] == chosen:
            return t
    pkg = ((media.get("aiPackage") or {}).get("dialogueTrack") or {}).get("sourceTrack") or {}
    for t in tracks:
        if pkg.get("id") and t["id"] == pkg["id"]:
            return t
    for t in tracks:
        if t.get("default"):
            return t
    return tracks[0] if tracks else None


def load_cues(media_id, base=None, media=None):
    """这部片子的字幕。拉过一次存进消化包的文件夹（subs.vtt），以后不再拉。没有字幕就 []。"""
    cache = os.path.join(DIGEST_DIR, media_id, "subs.vtt")
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            return parse_vtt(f.read())
    media = media or next((m for m in media_list(base) if m["id"] == media_id), None)
    track = subtitle_track(media) if media else None
    if not track:
        return []
    url = (base or BASE).rstrip("/") + f"/api/media/{media_id}/subtitles/{track['id']}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            text = r.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        raise CinemaDown(f"字幕没拉到：{type(e).__name__}") from None
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "w", encoding="utf-8") as f:
        f.write(text)
    return parse_vtt(text)


# ---------- 消化包 ----------

def digest_dir(media_id):
    return os.path.join(DIGEST_DIR, media_id)


def load_minutes(media_id):
    """消化好的每一分钟，按时间排：{start_ms, end_ms, picture, sound, key_ms, key_full, key_push}。"""
    path = os.path.join(digest_dir(media_id), "minutes.jsonl")
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    out[row["start_ms"]] = row
    except OSError:
        pass
    return [out[k] for k in sorted(out)]


# ---------- 杂项 ----------

def find_ffmpeg(name="ffmpeg"):
    return shutil.which(name) or os.path.expanduser(f"~/.local/bin/{name}")
