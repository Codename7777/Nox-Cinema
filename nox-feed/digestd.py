#!/usr/bin/env python3
"""digestd：影院里的「Prepare for AI viewing」按钮 → 家里的 cinema digest（12/11）。

她在影院里点按钮，影院只记一条「排队」；这个小守护进程在家里 VPS 上常驻（systemd --user：nox-cinema-digest），
顺着隧道每 15 秒问一次影院（POST /api/digest/worker/claim），一次只领一部：

1. 认人的底：消化包里已经有 cast.txt（我手写的、她确认过的）就用；没有就从维基按片名＋文件名里的年份凑一份
   （castref.pick_film / prepare，不拿照片），连词表 terms.txt 一起存进消化包，以后可以改。
   对不准是哪部片子（同名好几部、文件名没年份）→ 报 confirm，影院里请她看一眼演员表，改好了点确认再排回来；
   她也可以填「Cure 1997」这样的片名重新找。
2. 跑 `cinema digest <id>`（子进程），从它的日志里读「[k/N]」报进度。
3. 做完按门铃（daemon 通道，X-From: cinema）：「《片名》消化好了，演员表：…」；没成也按一声，说为什么。

影院没开（Mac 睡了、隧道没通）就一分钟问一次，不吵。和手敲的 cinema digest 共用一把锁（digest.lock），不会同时跑两部。

    python3 digestd.py            常驻
    python3 digestd.py --once     只问一次、做完一部就退（测试用）
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import castref  # noqa: E402
import common as C  # noqa: E402
import digest  # noqa: E402
from feed import doorbell_target, log, ring  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
LOCK = os.path.join(C.STATE_DIR, "digest.lock")


class Lock:
    """和 digest.run 共用的那把锁：拿不到说明家里手上正在消化别的。"""

    def __init__(self):
        os.makedirs(C.STATE_DIR, exist_ok=True)
        self.f = open(LOCK, "a+")

    def busy(self):
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(self.f, fcntl.LOCK_UN)
        return False


def packages():
    """家里有哪些消化包、各做了几分钟——影院按钮靠这个知道哪部「已经消化过」。"""
    out = {}
    if not os.path.isdir(C.DIGEST_DIR):
        return out
    for mid in os.listdir(C.DIGEST_DIR):
        if re.fullmatch(r"[a-f0-9]{24}", mid):
            done, total = digest.status(mid)
            out[mid] = {"done": done, "total": total or 0}
    return out


def report(mid, **body):
    try:
        C.post_json(f"/api/digest/worker/report/{mid}", body)
    except C.CinemaDown as e:
        log(f"进度没报上：{e}")


def cast_lines(ddir):
    try:
        with open(os.path.join(ddir, "cast.txt"), encoding="utf-8") as f:
            return [x.strip() for x in f if x.strip() and not x.startswith("#")]
    except OSError:
        return []


def film_name(ddir, title):
    try:
        with open(os.path.join(ddir, "cast_photos.json"), encoding="utf-8") as f:
            label = json.load(f).get("film_label")
    except (OSError, ValueError):
        label = None
    return f"{label} / {title}" if label and label != title else title


def pick_track(ddir, track_id):
    """她这次挑的台词轨和上回不一样：扔掉存着的 subs.vtt，让 digest 重新拉。"""
    path = os.path.join(ddir, "dialogue_track.txt")
    old = open(path, encoding="utf-8").read().strip() if os.path.exists(path) else None
    if track_id and track_id != old:
        meta = {}
        try:
            with open(os.path.join(ddir, "meta.json"), encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            pass
        if old is not None and meta.get("subs_source") != "scribe":
            try:
                os.remove(os.path.join(ddir, "subs.vtt"))
            except OSError:
                pass
        with open(path, "w", encoding="utf-8") as f:
            f.write(track_id + "\n")


def prepare_cast(job, media, ddir):
    """→ True 可以开始消化；False 已经报了 confirm，等她。"""
    mid, title = job["mediaId"], (media or {}).get("title") or job.get("title") or job["mediaId"]
    if job.get("castConfirmed"):
        castref.write_cast(ddir, digest.parse_cast(job.get("castText") or ""))
        log(f"《{title}》演员表她确认过了（{len(cast_lines(ddir))} 人）。")
        return True
    if cast_lines(ddir) and not castref.cast_unsure(ddir) and not job.get("relookup"):
        log(f"《{title}》消化包里已经有演员表，照用。")
        return True
    hint = job.get("filmHint") or None
    film_hint = (castref.clean_title(hint) or hint) if hint else None
    year = castref.title_year(hint or "") or castref.title_year(title)
    report(mid, state="preparing", reason="在维基上找演员表")
    ref = castref.prepare(ddir, title, [], film_hint=film_hint, photos=False, refresh=True, year=year, log=log)
    cast = ref.get("cast") or []
    film = f"{ref.get('film_label') or '?'}（{ref.get('film_year') or '年份不明'}）" if ref.get("film") else None
    reason = None if ref.get("sure") and cast else (ref.get("reason") or "维基上没凑出演员表")
    castref.write_cast(ddir, cast, reason)
    if reason:
        text = "\n".join(f"{c['role'] or '?'}={c['actor']}" for c in cast)
        report(mid, state="confirm", reason=reason, film=film, castText=text)
        log(f"《{title}》拿不准（{reason}），等她在影院里确认演员表。")
        return False
    report(mid, film=film)
    return True


PROGRESS = re.compile(r"\[(\d+)/(\d+)\]")
PLAN = re.compile(r"这次 (\d+)–(\d+) 分钟，已有 (\d+)，要做 (\d+)")


def run_digest(job, ddir):
    mid = job["mediaId"]
    cmd = [sys.executable, "-u", os.path.join(HERE, "cinema.py"), "digest", mid]
    if job.get("redo"):
        cmd.append("--redo")
    if job.get("fromMin") is not None:
        cmd += ["--from", str(job["fromMin"])]
    if job.get("toMin") is not None:
        cmd += ["--to", str(job["toMin"])]
    if job.get("filmHint"):
        cmd += ["--film", castref.clean_title(job["filmHint"]) or job["filmHint"]]
    log("开始消化：" + " ".join(cmd[2:]))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    base, total, done, last_sent, tail = 0, None, 0, 0.0, []
    for line in p.stdout:
        line = line.rstrip()
        print(line, flush=True)
        tail = (tail + [line])[-30:]
        m = PLAN.search(line)
        if m:
            a, b, base = int(m.group(1)), int(m.group(2)), int(m.group(3))
            total, done = b - a, int(m.group(3))
            report(mid, state="digesting", done=done, total=total, reason=None)
            last_sent = time.time()
            continue
        m = PROGRESS.search(line)
        if m:
            done = base + int(m.group(1))
            if time.time() - last_sent > 5:
                report(mid, state="digesting", done=done, total=total, reason=None)
                last_sent = time.time()
    rc = p.wait()
    return rc, done, total, tail


def why(tail):
    for line in reversed(tail):
        if re.search(r"失败|没成|没应|Error|error|Traceback|没有对得上|SystemExit", line):
            return re.sub(r"^\d\d:\d\d:\d\d\s+", "", line)[:200]
    return (tail[-1] if tail else "不知道为什么")[:200]


def handle(job, media, target):
    mid = job["mediaId"]
    title = (media or {}).get("title") or job.get("title") or mid
    ddir = C.digest_dir(mid)
    os.makedirs(ddir, exist_ok=True)
    try:
        pick_track(ddir, job.get("dialogueTrackId"))
        if not prepare_cast(job, media, ddir):
            return
        report(mid, state="digesting", done=0, total=job.get("total"), reason="开始转小样片")
        rc, done, total, tail = run_digest(job, ddir)
    except Exception as e:  # noqa: BLE001 —— 报给影院，别让守护进程死掉
        rc, done, total, tail = 99, 0, None, [f"{type(e).__name__}: {e}"]
    name = film_name(ddir, title)
    cast = cast_lines(ddir)
    summary = "；".join(cast) if cast else "（没有演员表）"
    if rc == 0:
        report(mid, state="done", done=total if total is not None else done, total=total, reason=None,
               castSummary=summary)
        ring(f"《{name}》消化好了，演员表：{summary}\n（消化包 {ddir}：cast.txt、terms.txt 都能改）", target)
        log(f"《{name}》消化好了。")
    else:
        reason = f"{(total or 0) - done} 分钟没做成，再点一次会接着做" if rc == 1 else why(tail)
        report(mid, state="failed", done=done, total=total, reason=reason, castSummary=summary)
        ring(f"《{name}》消化没成：{reason}", target)
        log(f"《{name}》没成：{reason}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="影院按钮 → 家里的 cinema digest")
    ap.add_argument("--poll", type=float, default=15, help="影院开着时几秒问一次（默认 15）")
    ap.add_argument("--idle", type=float, default=60, help="影院没开时几秒问一次（默认 60）")
    ap.add_argument("--once", action="store_true", help="只问一次（有活就做完一部）再退")
    a = ap.parse_args(argv)
    target = doorbell_target()
    lock = Lock()
    log(f"digestd 开了：影院 {C.BASE}，门铃 {target}")
    down = False
    while True:
        busy = lock.busy()       # 我手敲的 cinema digest 正在跑：只报个到，先不领新的
        try:
            got = C.post_json("/api/digest/worker/claim", {"packages": packages(), "busy": busy}, timeout=20)
            if down:
                log("影院又应了。")
            down = False
        except C.CinemaDown as e:
            if not down:
                log(f"影院没应（{e}），{a.idle:.0f}s 问一次。")
            down = True
            if a.once:
                return 2
            time.sleep(a.idle)
            continue
        job = got.get("job")
        if busy:
            if a.once:
                log("家里正在消化别的，这次不领。")
                return 0
            time.sleep(a.poll)
            continue
        if job:
            handle(job, got.get("media"), target)
            if a.once:
                return 0
            continue
        if a.once:
            return 0
        time.sleep(a.poll)


if __name__ == "__main__":
    sys.exit(main())
