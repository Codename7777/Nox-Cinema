"""transcribe：片子没有字幕轨时，用 ElevenLabs Scribe v2 听写台词，带上这部片子的词表（keyterms）。

12/6《柔道龙虎榜》是我手动跑的 Scribe，把「姿三四郎」听成了「慈善四郎」。现在消化时自动做，
每段小样片（10 分钟）的声音单独送一次，带 castref 备好的词表（角色名、专有名词）：

    elevenlabs speech-to-text convert --model-id scribe_v2 --file chunk.m4a
        --params '{"keyterms": [...], "diarize": true, "tag_audio_events": true, ...}'

结果存消化包 scribe/chunk_NNN.json（keyterms 一起存着），再并成 subs.vtt——门铃和消化都读这一份。
词表另收 20% 的费；超过 100 个词每次最少按 20 秒算，所以词表封顶 100。
"""
import json
import os
import re
import subprocess
import threading

import common as C

ELEVEN = os.environ.get("NOX_ELEVENLABS_BIN") or "elevenlabs"
MODEL = os.environ.get("NOX_SCRIBE_MODEL") or "scribe_v2"
END_PUNCT = "。！？!?…"


def extract_audio(proxy, out):
    """小样片里的声音原样拷出来（aac，不重编码），几秒钟的事。"""
    r = subprocess.run([C.find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", proxy,
                        "-vn", "-c:a", "copy", "-y", out], capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not os.path.exists(out):
        raise RuntimeError("声音没拷出来：" + r.stderr.strip()[-200:])
    return out


def scribe(audio, keyterms=(), language=None):
    params = {"diarize": True, "tag_audio_events": True, "timestamps_granularity": "word"}
    if keyterms:
        params["keyterms"] = list(keyterms)[:100]
    if language:
        params["language_code"] = language
    r = subprocess.run([ELEVEN, "speech-to-text", "convert", "--model-id", MODEL, "--file", audio,
                        "--params", json.dumps(params, ensure_ascii=False), "--format", "json"],
                       capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError("Scribe 没成：" + (r.stderr or r.stdout).strip()[-300:])
    return json.loads(r.stdout)


def words_to_cues(words, offset_ms=0, max_chars=22, max_ms=6000, gap_ms=700):
    """Scribe 的逐字结果 → 一句一句的字幕：换人、停顿、句末标点、太长都断开；换人时句首标 [S2] 这样的说话人。"""
    cues, cur, last_spk = [], None, None

    def flush():
        nonlocal cur
        if cur and cur["text"].strip():
            cur["text"] = re.sub(r"\s+", " ", cur["text"]).strip()
            cues.append(cur)
        cur = None

    for w in words or []:
        kind, text = w.get("type"), w.get("text") or ""
        if kind == "spacing":
            if cur:
                cur["text"] += " " if re.search(r"[A-Za-z0-9]$", cur["text"]) else ""
            continue
        start, end = int(round(w["start"] * 1000)) + offset_ms, int(round(w["end"] * 1000)) + offset_ms
        spk = w.get("speaker_id")
        if kind == "audio_event":
            flush()
            cues.append({"start_ms": start, "end_ms": max(end, start + 500), "text": text})
            continue
        if cur and (spk != cur["spk"] or start - cur["end_ms"] > gap_ms
                    or len(cur["text"]) >= max_chars or start - cur["start_ms"] > max_ms):
            flush()
        if cur is None:
            tag = ""
            if spk and spk != last_spk:
                m = re.search(r"(\d+)$", spk)
                tag = f"[S{int(m.group(1)) + 1}] " if m else ""
            cur = {"start_ms": start, "end_ms": end, "text": tag, "spk": spk}
            last_spk = spk
        cur["text"] += text
        cur["end_ms"] = end
        if text and text[-1] in END_PUNCT:
            flush()
    flush()
    for c in cues:
        c.pop("spk", None)
    return cues


def vtt(cues):
    def ts(ms):
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"
    out = ["WEBVTT", ""]
    for c in sorted(cues, key=lambda c: c["start_ms"]):
        out += [f"{ts(c['start_ms'])} --> {ts(max(c['end_ms'], c['start_ms'] + 300))}", c["text"], ""]
    return "\n".join(out)


SENSORY = os.environ.get("NOX_SENSORY_BIN") or os.path.expanduser("~/Nox-Sensory/.venv/bin/cove-sensory-mcp")
FIX_PROMPT = """下面是电影《{title}》一段台词的语音转写，逐行编号。转写会把片中的专有名词（人名、绰号、地名、作品名、招式）
听成发音相近的普通词，比如把「姿三四郎」听成「慈善四郎」。请只找这种听错的专有名词。

词表（这部片子里会出现的专有名词）：{terms}

规则：
- 只改专有名词听错的地方：from 必须是那一行里原样有的一段，to 是发音相近的正确写法（优先用词表里的词；
  词表里没有、但你确定是这部片子里的名字也可以）。
- 不改普通对白、不润色、不改标点、不猜意思。拿不准就不改。
- 没有要改的就返回空列表。

只返回 JSON：{{"fixes": [{{"i": 行号, "from": "原文片段", "to": "改成"}}]}}

{lines}"""


def fix_names(cues, keyterms, title="", log=print):
    """Scribe 带了词表也会漏（12/11 试：「我做姿三四郎」还是听成「我做正四郎」）。让 Gemini 对着词表只改听错的专有名词。
    改了什么记在返回值里；from 必须在原句里、长短差不多，不然不改。"""
    rows = [(i, c) for i, c in enumerate(cues) if not re.fullmatch(r"\[[^\]]*\]", c["text"])]
    if not rows or not keyterms:
        return []
    prompt = FIX_PROMPT.format(title=title or "?", terms="、".join(keyterms),
                               lines="\n".join(f"{i}: {c['text']}" for i, c in rows))
    try:
        r = subprocess.run([SENSORY, "ask", "-", "--json", "--temperature", "0",
                            "--model", os.environ.get("NOX_SENSE_MODEL") or "gemini-flash-latest"],
                           input=prompt, capture_output=True, text=True, timeout=300,
                           env={**os.environ, "NOX_RELAY_KEY": os.environ.get("NOX_RELAY_KEY") or "nox-relay-placeholder"})
        m = re.search(r"\{.*\}", r.stdout, re.S)
        fixes = (json.loads(m.group(0)).get("fixes") or []) if r.returncode == 0 and m else []
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        log(f"专有名词校对没做成（{type(e).__name__}），用 Scribe 原样的。")
        return []
    done = []
    for f in fixes:
        try:
            i, a, b = int(f["i"]), str(f["from"]), str(f["to"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= i < len(cues)) or not a or a == b or a not in cues[i]["text"] or abs(len(a) - len(b)) > 2 \
                or len(a) > 12:
            continue
        cues[i]["text"] = cues[i]["text"].replace(a, b, 1)
        done.append({"i": i, "from": a, "to": b})
    return done


class Scribe:
    """消化时按段听写：同一段只做一次（加锁），做过的存在 scribe/ 里下次直接用。"""

    def __init__(self, ddir, chunk_ms, keyterms=(), redo=False, log=print, title="", fix=True):
        self.dir = os.path.join(ddir, "scribe")
        self.ddir = ddir
        self.chunk_ms = chunk_ms
        self.keyterms = list(keyterms)[:100]
        self.redo = redo
        self.log = log
        self.title = title
        self.fix = fix
        self.locks = {}
        self.guard = threading.Lock()
        self.cache = {}
        os.makedirs(self.dir, exist_ok=True)

    def path(self, c):
        return os.path.join(self.dir, f"chunk_{c:03d}.json")

    def cues(self, c, proxy):
        """第 c 段的台词（影片时间）。"""
        with self.guard:
            lock = self.locks.setdefault(c, threading.Lock())
        with lock:
            if c in self.cache:
                return self.cache[c]
            p = self.path(c)
            data = None
            if os.path.exists(p) and not self.redo:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
            if data is None:
                audio = os.path.join(self.dir, f"chunk_{c:03d}.m4a")
                extract_audio(proxy, audio)
                data = scribe(audio, self.keyterms)
                data["nox_keyterms"] = self.keyterms
                cues = words_to_cues(data.get("words"), offset_ms=c * self.chunk_ms)
                if self.fix:
                    data["nox_fixes"] = fix_names(cues, self.keyterms, self.title, log=self.log)
                    for f in data["nox_fixes"]:
                        self.log(f"  校对 {C.clock(cues[f['i']]['start_ms'])}：{f['from']} → {f['to']}")
                with open(p + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(p + ".tmp", p)
                os.remove(audio)
                self.log(f"台词 {C.clock(c * self.chunk_ms)} 起这一段听写好了（词表 {len(self.keyterms)} 个）")
            self.cache[c] = self._cues(data, c)
            return self.cache[c]

    def _cues(self, data, c):
        cues = words_to_cues(data.get("words"), offset_ms=c * self.chunk_ms)
        for f in data.get("nox_fixes") or []:   # 存下来的校对结果，重放一遍
            if f["i"] < len(cues) and f["from"] in cues[f["i"]]["text"]:
                cues[f["i"]]["text"] = cues[f["i"]]["text"].replace(f["from"], f["to"], 1)
        return cues

    def write_vtt(self):
        """把 scribe/ 里所有做好的段并成 subs.vtt（门铃读这个）。"""
        cues = []
        for name in sorted(os.listdir(self.dir)):
            m = re.fullmatch(r"chunk_(\d{3})\.json", name)
            if not m:
                continue
            c = int(m.group(1))
            if c not in self.cache:
                with open(os.path.join(self.dir, name), encoding="utf-8") as f:
                    self.cache[c] = self._cues(json.load(f), c)
            cues += self.cache[c]
        if cues:
            path = os.path.join(self.ddir, "subs.vtt")
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                f.write(vtt(cues))
            os.replace(path + ".tmp", path)
        return len(cues)
