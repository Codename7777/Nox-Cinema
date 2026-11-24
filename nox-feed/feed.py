"""feed：放映时把她已经看过的那几分钟消化好，直接用门铃（daemon 通道，X-From: cinema）递给我。不用 MCP、不用我伸手。

    cinema feed start [--every 180] [--idle-stop 600]   # 用户级 systemd 临时单元 nox-cinema-feed，重复 start 不会开两个
    cinema feed stop
    cinema feed status
    cinema feed run ...                                  # 前台跑（start 里面跑的就是它）

每 --poll 秒（默认 10）看一眼影院的 /api/rooms：
  - 播放中：每 --every 秒（默认 180）递一次，内容是 (上次递到的位置, 播放头]：
      台词（带时间）、消化包里已经整分钟放完的「画面」「声音」、这段里的关键帧路径（我 Read 它）、她新发的弹幕；
  - 她发了弹幕：马上递一次（不等）；
  - 刚暂停：递一次，之后安静；
  - 往回拖：马上递一小段「倒回 m:ss」＋新位置前一分钟的台词；重看的部分不再重复递，直到回到原来看到的地方；
  - 往前拖：下一次递的时候说一句「跳到 m:ss」，跳过的不补；
  - 房间没了／影院不应，连着 --idle-stop 秒：递最后一句「散场了」，自己停。
剧透门：播放头后面的东西一个字都不递——台词按开始时间 ≤ 播放头，画面/声音要整分钟都 ≤ 播放头。
门铃：http://127.0.0.1:8788（NOX_DAEMON_PORT）。测试时 NOX_CINEMA_DOORBELL 指到别处：http://… 或者一个文件路径（追加写进去）。
一次递的字数超过 --max-chars（默认 6000）就拆成几声。

测试不连真房间：
  NOX_CINEMA_ROOMS_FILE=fake.json（{"activeRoom": {...}, "messages": [...]}，每次重读，可以边跑边改来演暂停、拖动、发弹幕）
  或 --simulate-playhead 0 --simulate-media <id> [--simulate-speed 10]：假装从 0 开始在放，播放头按 speed 倍速往前走。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

import common as C

UNIT = "nox-cinema-feed"
STATE = os.path.join(C.STATE_DIR, "feed.json")


def doorbell_target():
    t = os.environ.get("NOX_CINEMA_DOORBELL")
    if t:
        return t
    port = os.environ.get("NOX_DAEMON_PORT")
    if not port:
        try:
            sys.path.insert(0, os.path.expanduser("~/.config/nox"))
            import noxenv  # noqa: E402
            port = noxenv.load().get("NOX_DAEMON_PORT")
        except Exception:  # noqa: BLE001
            port = None
    return f"http://127.0.0.1:{port or 8788}"


def log(*a):
    print(datetime.now().strftime("%F %T"), *a, flush=True)


def ring(text, target):
    if not target.startswith("http"):
        path = target[7:] if target.startswith("file://") else target
        with open(os.path.expanduser(path), "a", encoding="utf-8") as f:
            f.write(text + "\n\n=====\n\n")
        return True
    req = urllib.request.Request(target, data=text.encode("utf-8"),
                                 headers={"X-From": "cinema", "Content-Type": "text/plain; charset=utf-8"},
                                 method="POST")
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:  # noqa: BLE001
        log("门铃没响：", type(e).__name__)
        return False


def split(text, limit):
    """太长就按行拆成几声，每声都带第一行（抬头）。"""
    if len(text) <= limit:
        return [text]
    head, *lines = text.split("\n")
    parts, cur = [], []
    size = len(head) + 10
    for ln in lines:
        if len(ln) > limit - len(head) - 20:
            ln = ln[:limit - len(head) - 21] + "…"
        if cur and size + len(ln) + 1 > limit:
            parts.append(cur)
            cur, size = [], len(head) + 10
        cur.append(ln)
        size += len(ln) + 1
    if cur:
        parts.append(cur)
    n = len(parts)
    return [f"{head}（{i + 1}/{n}）\n" + "\n".join(p) for i, p in enumerate(parts)]


def merge_cues(cues, gap=1500, width=160):
    """一句话被字幕拆成好几条的（上一条没说完、紧挨着下一条）并成一行，省掉一串时间戳。"""
    out = []
    prev_end = None
    for c in cues:
        t = c["text"]
        if out and t == out[-1][1]:
            continue
        joinable = (out and prev_end is not None and c["start_ms"] - prev_end <= gap
                    and (out[-1][1].endswith("...") or not out[-1][1].rstrip().endswith((".", "?", "!", '"', ")", "。", "？", "！", "♪")))
                    and len(out[-1][1]) + len(t) < width)
        if joinable:
            out[-1] = (out[-1][0], out[-1][1] + " " + t)
        else:
            out.append((c["start_ms"], t))
        prev_end = c["end_ms"]
    return out


class Feeder:
    """一次 step() = 看一眼房间，决定递不递、递什么、停不停。不碰网络（字幕和消化包由 loader 给），好测。"""

    def __init__(self, every=180, idle_stop=600, loader=None, now=None, saved=None):
        self.every, self.idle_stop = every, idle_stop
        self.loader = loader or (lambda mid: ([], []))
        t = now if now is not None else time.time()
        self.last_seen_room = t
        self.rang_ever = False
        self.room_id = None
        self.saved = saved or {}
        self._reset(None)

    def _reset(self, room):
        self.room_id = room.get("id") if room else None
        self.media_id = room.get("mediaId") if room else None
        self.title = (room or {}).get("mediaTitle") or ""
        self.cues, self.minutes = self.loader(self.media_id) if self.media_id else ([], [])
        self.last_ms = 0          # 递到哪儿了（下一次从这里往后）
        self.seen_ms = 0          # 看到过的最远处（重看的部分不重复递）
        self.pushed = set()       # 递过的消化分钟（start_ms）
        self.last_msg_id = 0
        self.msg_count = None
        self.state = None
        self.last_pos = None
        self.last_pos_t = None
        self.last_push_t = None
        self.notes = []

    def refresh(self, cues=None, minutes=None):
        if cues is not None:
            self.cues = cues
        if minutes is not None:
            self.minutes = minutes

    def snapshot(self):
        return {"room": self.room_id, "media": self.media_id, "last_ms": self.last_ms, "seen_ms": self.seen_ms,
                "pushed": sorted(self.pushed), "last_msg_id": self.last_msg_id}

    # ---------- 拼一声门铃 ----------

    def header(self, pos, tag, lo=None):
        span = f" 本次 {C.clock(lo)}–{C.clock(pos)}" if lo is not None and pos - lo >= 1000 else ""
        return f"影院 {str(self.room_id)[:8]} ▶{C.clock(pos)} {tag}《{self.title}》{span}"

    def body(self, lo, hi, msgs):
        """(lo, hi] 里的东西；hi 就是播放头，后面的一概不要。"""
        floor = max(lo, self.seen_ms)      # 倒回去重看的那段不重复
        subs = [c for c in self.cues if floor < c["start_ms"] <= hi]
        mins = [m for m in self.minutes if m["end_ms"] <= hi and m["start_ms"] not in self.pushed]
        out = []
        if self.notes:
            out += self.notes
            self.notes = []
        # 新消化包一分钟里有 beats（一个镜头/动作节拍一条，带到秒的时间）：和台词按时间穿插成一条时间线，
        # 跟台词一样按播放头放行（拍子开始的那一秒放过了才递），重看的部分不重复。
        beats = [b for m in self.minutes for b in (m.get("beats") or []) if floor < b["t_ms"] <= hi]
        if any(m.get("beats") for m in self.minutes):
            items = [(t, 2, f"{C.clock(t)} 「{x}」") for t, x in merge_cues(subs)]
            for b in beats:
                items.append((b["t_ms"], 0, f"{C.clock(b['t_ms'])} {b['picture']}"))
                if b.get("sound"):
                    items.append((b["t_ms"], 1, f"{C.clock(b['t_ms'])} 声：{b['sound']}"))
            if items:
                out.append("时间线")
                out += [x for _, _, x in sorted(items, key=lambda i: (i[0], i[1]))]
        elif subs:
            out.append("台词")
            out += [f"{C.clock(t)} {x}" for t, x in merge_cues(subs)]
        old = [m for m in mins if not m.get("beats")]
        if old:
            out.append("画面")
            out += [f"{C.clock(m['start_ms'])} {m['picture']}" for m in old]
            out.append("声音")
            out += [f"{C.clock(m['start_ms'])} {m['sound']}" for m in old]
        if mins:
            pics = [m for m in mins if m.get("key_push") and m.get("key_ms", 0) <= hi]
            if pics:
                out.append("图")
                out += [f"{C.clock(m['key_ms'])} {m['key_push']}" for m in pics]
            self.pushed.update(m["start_ms"] for m in mins)
        if msgs:
            out.append("她说")
            out += [f"{C.clock(m.get('mediaTimeMs'))} {m.get('content', '').strip()}" for m in msgs]
        return out

    def push(self, pos, tag, msgs, now):
        lo = self.last_ms
        lines = self.body(lo, pos, msgs)
        self.last_ms = pos
        self.seen_ms = max(self.seen_ms, pos)
        self.last_push_t = now
        if not lines:
            lines = ["（这段没有新东西）"]
        return "\n".join([self.header(pos, tag, lo)] + lines)

    # ---------- 一步 ----------

    def step(self, room, new_msgs=(), now=None):
        """room：/api/rooms 的 activeRoom（没有或影院不应就是 None）。new_msgs：房间里新多出来的消息（全部，含我的）。
        返回 (要递的话 list, 要不要停)。"""
        now = now if now is not None else time.time()
        if not room:
            if now - self.last_seen_room >= self.idle_stop:
                bye = [f"影院 散场了：{C.clock(self.idle_stop * 1000)} 没有开着的房间，feed 自己停了。"] if self.rang_ever else []
                return bye, True
            return [], False
        self.last_seen_room = now
        out = []
        pos = int(room.get("lastPositionMs") or 0)
        st = room.get("playbackState") or "paused"

        if room.get("id") != self.room_id:
            self._reset(room)
            saved = self.saved if self.saved.get("room") == self.room_id else {}
            if saved:   # feed 重启：接着上次递到的地方，最多补 10 分钟
                self.last_ms = max(saved.get("last_ms", 0), pos - 600_000)
                self.seen_ms = saved.get("seen_ms", 0)
                self.pushed = set(saved.get("pushed") or [])
                self.last_msg_id = saved.get("last_msg_id", 0)
            else:       # 新开的房：中途进来的话，往前只补一个间隔
                self.last_ms = max(0, pos - self.every * 1000)
                self.seen_ms = self.last_ms
                self.last_msg_id = max([m.get("id", 0) for m in new_msgs] or [0]) if pos > 0 else 0
            self.pushed |= {m["start_ms"] for m in self.minutes if m["end_ms"] <= self.last_ms}
            n = len(self.minutes)
            tail = f"消化包 {n} 分钟" if n else "没有消化包（只有台词）"
            out.append(self.push(pos, "开场" if not saved else "接上", [], now) + f"\n（{tail}）")
            self.state, self.last_pos, self.last_pos_t = st, pos, now
            return out, False

        mine = [m for m in new_msgs if m.get("id", 0) > self.last_msg_id]
        if mine:
            self.last_msg_id = max(m.get("id", 0) for m in mine)
        hers = [m for m in mine if m.get("senderKind") not in ("ai", "system")]

        # 拖动了没有
        if self.last_pos is not None:
            expect = self.last_pos + ((now - self.last_pos_t) * 1000 if self.state == "playing" else 0)
            if pos < expect - 15_000 and pos < self.last_ms - 5_000:
                self.last_ms = pos
                lines = [f"倒回 {C.clock(pos)}（刚才看到 {C.clock(self.seen_ms)}），重看的部分不再重复递"]
                recent = [c for c in self.cues if pos - 60_000 < c["start_ms"] <= pos][-10:]
                if recent:
                    lines.append("台词")
                    lines += [f"{C.clock(c['start_ms'])} {c['text']}" for c in recent]
                prev = [m for m in self.minutes if m["end_ms"] <= pos][-1:]
                if prev:
                    lines.append(f"画面 {C.clock(prev[0]['start_ms'])} {prev[0]['picture']}")
                if hers:
                    lines.append("她说")
                    lines += [f"{C.clock(m.get('mediaTimeMs'))} {m.get('content', '').strip()}" for m in hers]
                    hers = []
                out.append("\n".join([self.header(pos, "倒回")] + lines))
                self.last_push_t = now
            elif pos > expect + 30_000 and pos > self.seen_ms:
                self.notes.append(f"跳到 {C.clock(pos)}（{C.clock(max(self.last_ms, self.seen_ms))}–{C.clock(pos)} 跳过了，没补）")
                self.pushed |= {m["start_ms"] for m in self.minutes if m["end_ms"] <= pos}
                self.last_ms = self.seen_ms = pos
        just_paused = st == "paused" and self.state == "playing"
        resumed = st == "playing" and self.state == "paused"
        self.state, self.last_pos, self.last_pos_t = st, pos, now
        if resumed:
            self.last_push_t = now

        tag = "重看中" if pos <= self.seen_ms and st == "playing" and self.last_ms < self.seen_ms else (
            "播放中" if st == "playing" else "暂停")
        if hers:
            out.append(self.push(pos, tag + "·她说话了", hers, now))
        elif just_paused:
            out.append(self.push(pos, "刚暂停", [], now))
        elif st == "playing" and (self.last_push_t is None or now - self.last_push_t >= self.every):
            if tag == "重看中":
                self.last_ms = pos      # 重看：只报个位置，不重复
                self.last_push_t = now
            else:
                out.append(self.push(pos, tag, [], now))
        return out, False


# ---------- 房间从哪儿来 ----------

class RealRooms:
    def __init__(self):
        self.count = {}

    def get(self):
        """(activeRoom or None, 新消息 list, 出错说明 or None)"""
        try:
            room = C.active_room()
        except C.CinemaDown as e:
            return None, [], str(e)
        if not room:
            return None, [], None
        rid = room["id"]
        n = room.get("messageCount") or 0
        msgs = []
        if self.count.get(rid) is None or n > self.count[rid]:
            try:
                msgs = C.messages(rid)
                self.count[rid] = n
            except C.CinemaDown:
                msgs = []
        return room, msgs, None


class SimRooms:
    """假装有一间房在放：播放头从 start 起按 speed 倍速往前走。没有消息。"""

    def __init__(self, media_id, start_ms=0, speed=1.0, title=None):
        self.media_id, self.start_ms, self.speed = media_id, start_ms, speed
        self.t0 = time.time()
        self.title = title or media_id

    def get(self):
        pos = self.start_ms + (time.time() - self.t0) * 1000 * self.speed
        return ({"id": "sim00000-0000-0000-0000-000000000000", "mediaId": self.media_id, "mediaTitle": self.title,
                 "lastPositionMs": int(pos), "playbackState": "playing", "messageCount": 0}, [], None)


def loader(media_id):
    try:
        cues = C.load_cues(media_id)
    except C.CinemaDown:
        cues = []
    return cues, C.load_minutes(media_id)


def save(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(STATE + ".tmp", STATE)


def run(a):
    target = doorbell_target()
    saved = {}
    try:
        with open(STATE, encoding="utf-8") as f:
            saved = json.load(f).get("feeder") or {}
    except (OSError, ValueError):
        pass
    feeder = Feeder(a.every, a.idle_stop, loader=loader, saved=saved)
    if a.simulate_playhead is not None:
        title = None
        try:
            title = C.find_media(a.simulate_media)["title"]
        except Exception:  # noqa: BLE001
            pass
        src = SimRooms(a.simulate_media, C.parse_time(a.simulate_playhead), a.simulate_speed, title)
    else:
        src = RealRooms()
    log(f"feed 开了：播放中每 {a.every}s 递一次，弹幕立刻递；{a.idle_stop}s 没房间就停；门铃 {target}；影院 {C.BASE}")
    minutes_mtime = None
    pushes = 0
    while True:
        room, msgs, err = src.get()
        if room and feeder.media_id == room.get("mediaId"):
            p = os.path.join(C.digest_dir(feeder.media_id), "minutes.jsonl")
            mt = os.path.getmtime(p) if os.path.exists(p) else None
            if mt != minutes_mtime:     # 消化包还在长（边看边消化）：重新读
                minutes_mtime = mt
                feeder.refresh(minutes=C.load_minutes(feeder.media_id))
        texts, stop = feeder.step(room, msgs)
        for text in texts:
            for part in split(text, a.max_chars):
                if ring(part, target):
                    feeder.rang_ever = True
                    pushes += 1
                log(f"递了 {len(part)} 字：", part.split("\n", 1)[0])
        save({"at": datetime.now().isoformat(timespec="seconds"), "room": feeder.room_id, "state": feeder.state,
              "cinema": "down: " + err if err else ("room" if room else "no room"), "pid": os.getpid(),
              "pushes": pushes, "feeder": feeder.snapshot()})
        if stop or (a.max_pushes and pushes >= a.max_pushes):
            log("停了。")
            return 0
        time.sleep(a.poll)


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def start(a):
    if systemctl("is-active", "--quiet", UNIT).returncode == 0:
        print("feed 已经在跑了。")
        return 0
    systemctl("reset-failed", UNIT)
    keys = ("OPEN_WATCH_CINEMA_URL", "NOX_CINEMA_DOORBELL", "NOX_DAEMON_PORT", "NOX_STATE_DIR", "NOX_CINEMA_ROOMS_FILE")
    env = [f"--setenv={k}={os.environ[k]}" for k in keys if os.environ.get(k)]
    here = os.path.dirname(os.path.abspath(__file__))
    r = subprocess.run(["systemd-run", "--user", f"--unit={UNIT}", "--collect", "--quiet",
                        "--description=Nox 电影院 feed：放映时把看过的几分钟消化好递进门铃", *env,
                        sys.executable, os.path.join(here, "cinema.py"), "feed", "run",
                        "--every", str(a.every), "--idle-stop", str(a.idle_stop), "--poll", str(a.poll),
                        "--max-chars", str(a.max_chars)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("没开起来：", r.stderr.strip())
        return 1
    print(f"feed 开了（{UNIT}）：播放中每 {a.every}s 递一次，弹幕立刻递，{a.idle_stop // 60} 分钟没房间自己停。"
          f"日志：journalctl --user -u {UNIT}")
    return 0


def stop(_a):
    r = systemctl("stop", UNIT)
    print("feed 停了。" if r.returncode == 0 else f"本来就没在跑。{r.stderr.strip()}")
    return 0


def status(_a=None, quiet=False):
    active = systemctl("is-active", UNIT).stdout.strip()
    lines = [f"{UNIT}: {active}"]
    try:
        with open(STATE, encoding="utf-8") as f:
            st = json.load(f)
        fd = st.get("feeder") or {}
        lines.append(f"  最后一眼 {st.get('at')}：{st.get('cinema')}，状态 {st.get('state')}，递了 {st.get('pushes')} 声，"
                     f"递到 {C.clock(fd.get('last_ms'))}")
    except (OSError, ValueError):
        pass
    if not quiet:
        print("\n".join(lines))
    return (0 if active == "active" else 3), lines


def add_args(ap):
    ap.add_argument("action", choices=("start", "stop", "status", "run"))
    ap.add_argument("--every", type=int, default=180, help="播放中隔几秒递一次（默认 180）")
    ap.add_argument("--idle-stop", type=int, default=600, help="几秒没房间就散场停掉（默认 600）")
    ap.add_argument("--poll", type=float, default=10, help="几秒看一眼房间（默认 10）")
    ap.add_argument("--max-chars", type=int, default=6000, help="一声门铃最多几个字，超了拆开（默认 6000）")
    ap.add_argument("--max-pushes", type=int, default=0, help="测试用：递够几声就停")
    ap.add_argument("--simulate-playhead", help="测试用：假装从这个位置开始在放（m:ss）")
    ap.add_argument("--simulate-media", help="测试用：假装放的是哪部（media id）")
    ap.add_argument("--simulate-speed", type=float, default=1.0, help="测试用：假播放头几倍速")


def main(a):
    if a.action == "status":
        return status(a)[0]
    return {"start": start, "stop": stop, "run": run}[a.action](a)
