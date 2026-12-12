#!/usr/bin/env python3
"""cinema：家里 VPS 上看电影的小命令（nox-feed）。不用 MCP。

    cinema status                         房间、播放头、feed 在不在跑、消化包做了多少
    cinema say "……"                      以「阿夜」在当前播放头发一条弹幕（≤800 字）
    cinema shot [m:ss] [--around 2]       截原尺寸的图（不写时间就是播放头；--around N 前后各 N 秒再各一张），只截放过的
    cinema digest <片名或 id> [--cast-file cast.txt] [--from 0 --to 10] [--workers 4] [--redo]
                  [--no-cast-photos] [--scribe auto|on|off] [--film 中文片名或Q号] [--terms "词,词"]
                                          演员照片、台词词表默认都备（castref.py / transcribe.py）
    cinema feed start|stop|status|run     放映时把看过的几分钟递进门铃

没给演员表时 digest 自己从维基凑（片名＋文件名里的年份；原文名＋中文名），演员表、词表存进消化包的
cast.txt / terms.txt，可以改，下次就用改过的。
影院里的「Prepare for AI viewing」按钮走 digestd.py（systemd --user：nox-cinema-digest）：她点了排队，
家里一次消化一部，进度显示在按钮上，做完按门铃。

影院：OPEN_WATCH_CINEMA_URL（默认 http://127.0.0.1:24182，顺着隧道到她 Mac）。
各命令的细节看 digest.py / feed.py 开头。
"""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common as C  # noqa: E402


def need_room(room_id=None):
    try:
        room = C.get_json(f"/api/rooms/{room_id}")["room"] if room_id else C.active_room()
    except C.CinemaDown as e:
        raise SystemExit(f"影院没应（Mac 睡了 / 影院没开 / 隧道没通）：{e}")
    if not room:
        raise SystemExit("现在没有开着的放映房间。")
    return room


def cmd_say(a):
    text = " ".join(a.text).strip()
    if not text:
        raise SystemExit("说什么？")
    if len(text) > 800:
        raise SystemExit(f"太长了（{len(text)} 字），弹幕最多 800 字。")
    room = need_room(a.room)
    pos = int(room.get("lastPositionMs") or 0)
    try:
        msg = C.post_message(room["id"], text, pos)
    except C.CinemaDown as e:
        raise SystemExit(f"没发出去：{e}")
    print(f"发了 #{msg.get('id')} @{C.clock(pos)}")
    return 0


def grab(url, at_ms, out):
    r = subprocess.run([C.find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-rw_timeout", "30000000",
                        "-ss", f"{at_ms / 1000:.3f}", "-i", url, "-frames:v", "1", "-q:v", "2", "-y", out],
                       capture_output=True, text=True, timeout=180)
    return r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 1000


def cmd_shot(a):
    if a.playhead is not None:              # 测试用：不问房间
        if not a.media:
            raise SystemExit("--playhead 要和 --media 一起给")
        media_id, pos = C.find_media(a.media)["id"], C.parse_time(a.playhead)
    else:
        room = need_room(a.room)
        media_id, pos = room["mediaId"], int(room.get("lastPositionMs") or 0)
    t = C.parse_time(a.at) if a.at else pos
    if t > pos:
        raise SystemExit(f"{C.clock(t)} 还没放到（播放头 {C.clock(pos)}），不截。")
    times = [t]
    if a.around:
        d = round(a.around * 1000)
        times = [max(0, t - d), t] + ([t + d] if t + d <= pos else [])
    folder = os.path.join(C.CLIPS_DIR, "shots")
    os.makedirs(folder, exist_ok=True)
    url = C.stream_url(media_id)
    ok = 0
    for x in times:
        out = os.path.join(folder, f"{media_id[:8]}_{x // 1000:05d}_{x % 1000:03d}.jpg")
        if grab(url, x, out):
            print(out)
            ok += 1
        else:
            print(f"{C.clock(x)} 没截出来", file=sys.stderr)
    if a.around and t + round(a.around * 1000) > pos:
        print(f"后面那张 {C.clock(t + round(a.around * 1000))} 还没放到，没截。", file=sys.stderr)
    return 0 if ok else 4


def cmd_status(_a):
    import digest
    import feed
    try:
        room = C.active_room()
        if room:
            print(f"房间 {room['id'][:8]}《{room.get('mediaTitle')}》{room.get('playbackState')} ▶{C.clock(room.get('lastPositionMs'))}"
                  f"，弹幕 {room.get('messageCount')} 条")
        else:
            print("现在没有开着的放映房间。")
    except C.CinemaDown as e:
        room = None
        print(f"影院没应：{e}")
    feed.status(quiet=False)
    ids = [room["mediaId"]] if room else (sorted(os.listdir(C.DIGEST_DIR)) if os.path.isdir(C.DIGEST_DIR) else [])
    for mid in ids:
        n, total = digest.status(mid)
        print(f"消化包 {mid[:8]}：{n}/{total or '?'} 分钟")
    return 0


def cmd_digest(a):
    import digest
    return digest.run(a.media, cast_text=a.cast or "", cast_file=a.cast_file, from_min=a.from_min,
                      to_min=a.to_min, workers=a.workers, cutters=a.cutters, redo=a.redo,
                      cast_photos=a.cast_photos, scribe=a.scribe, film=a.film, terms=a.terms or "",
                      refresh_cast=a.refresh_cast)


def cmd_feed(a):
    import feed
    return feed.main(a)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cinema", description="家里看电影的小命令（不用 MCP）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("say", help="以阿夜在当前播放头发弹幕")
    s.add_argument("text", nargs="+")
    s.add_argument("--room")
    s.set_defaults(fn=cmd_say)

    s = sub.add_parser("shot", help="截原尺寸的图（只截放过的）")
    s.add_argument("at", nargs="?", help="时间 m:ss，不写就是播放头")
    s.add_argument("--around", type=float, default=0, help="前后各 N 秒再各截一张")
    s.add_argument("--room")
    s.add_argument("--media", help="测试用：和 --playhead 一起，不问房间")
    s.add_argument("--playhead", help="测试用：假装播放头在这儿")
    s.set_defaults(fn=cmd_shot)

    s = sub.add_parser("status", help="房间、feed、消化包")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("digest", help="放映前把片子按分钟消化好")
    s.add_argument("media", help="media id 或片名里的一段")
    s.add_argument("--cast", help="'角色=演员; 角色=演员'")
    s.add_argument("--cast-file", help="一行一个 角色=演员")
    s.add_argument("--from", dest="from_min", type=int, default=0, help="从第几分钟（默认 0）")
    s.add_argument("--to", dest="to_min", type=int, help="到第几分钟（不含；默认到片尾）")
    s.add_argument("--workers", type=int, default=4, help="同时问模型几个（默认 4）")
    s.add_argument("--cutters", type=int, default=2, help="同时转小样片几段（默认 2；隧道带宽是瓶颈）")
    s.add_argument("--redo", action="store_true", help="做过的分钟也重做（关键帧沿用旧的）")
    s.add_argument("--cast-photos", dest="cast_photos", action=argparse.BooleanOptionalAction, default=True,
                   help="每一分钟连演员参照照片一起给 Gemini（默认开；--no-cast-photos 关）")
    s.add_argument("--scribe", choices=("auto", "on", "off"), default="auto",
                   help="台词听写：auto=影院没字幕轨就用 Scribe（带词表）；on=这次的段重新听写；off=不听写")
    s.add_argument("--film", help="维基上找片子用的名字或 Q 号（片名对不上时给，如「柔道龙虎榜」）")
    s.add_argument("--terms", help="额外给 Scribe 的词表，逗号隔开（也可写进消化包里的 terms.txt）")
    s.add_argument("--refresh-cast", action="store_true", help="演员照片、词表重新从维基拿")
    s.set_defaults(fn=cmd_digest)

    import feed
    s = sub.add_parser("feed", help="放映时递门铃：start|stop|status|run")
    feed.add_args(s)
    s.set_defaults(fn=cmd_feed)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
