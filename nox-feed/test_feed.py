"""python3 nox-feed/test_feed.py：剧透门、拖动、暂停、弹幕、散场、字幕解析、提示词。不连影院、不响门铃。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402
import digest  # noqa: E402
from feed import Feeder, split  # noqa: E402

CUES = [{"start_ms": s * 1000, "end_ms": s * 1000 + 2000, "text": f"line{s}"} for s in range(5, 600, 10)]
MINUTES = [{"start_ms": m * 60000, "end_ms": (m + 1) * 60000, "picture": f"pic{m}", "sound": f"snd{m}",
            "key_ms": m * 60000 + 30000, "key_push": f"/k/{m:04d}.jpg" if m % 2 == 0 else None} for m in range(10)]


def room(pos, state="playing", rid="r1", count=0):
    return {"id": rid, "mediaId": "m1", "mediaTitle": "片", "lastPositionMs": pos, "playbackState": state,
            "messageCount": count}


def feeder(**kw):
    return Feeder(every=180, idle_stop=600, loader=lambda mid: (CUES, MINUTES), now=0, **kw)


def lines_after(text, label):
    ls = text.split("\n")
    out = []
    if label in ls:
        for x in ls[ls.index(label) + 1:]:
            if x in ("台词", "画面", "声音", "图", "她说"):
                break
            out.append(x)
    return out


class Gate(unittest.TestCase):
    def test_open_then_tick_never_past_playhead(self):
        f = feeder()
        out, _ = f.step(room(0), now=0)
        self.assertIn("开场", out[0])
        out, _ = f.step(room(170_000), now=170)
        self.assertEqual(out, [])
        out, _ = f.step(room(185_500), now=180)
        text = out[0]
        subs = lines_after(text, "台词")
        self.assertEqual(subs[0], "0:05 line5")
        self.assertEqual(subs[-1], "3:05 line185")          # 3:05 ≤ 播放头 3:05.5
        self.assertNotIn("3:15", text)
        pics = lines_after(text, "画面")
        self.assertEqual(pics, ["0:00 pic0", "1:00 pic1", "2:00 pic2"])   # 3:00–4:00 还没整分钟放完
        self.assertIn("0:30 /k/0000.jpg", text)
        self.assertNotIn("/k/0001.jpg", text)
        # 下一次接着往后，不重复
        out, _ = f.step(room(370_000), now=360)
        self.assertTrue(lines_after(out[0], "台词")[0].startswith("3:15"))
        self.assertEqual(lines_after(out[0], "画面"), ["3:00 pic3", "4:00 pic4", "5:00 pic5"])

    def test_her_message_rings_now(self):
        f = feeder()
        f.step(room(0), now=0)
        msgs = [{"id": 5, "senderKind": "user", "content": "哇", "mediaTimeMs": 40_000},
                {"id": 6, "senderKind": "ai", "content": "我说的", "mediaTimeMs": 41_000}]
        out, _ = f.step(room(42_000, count=2), msgs, now=40)
        self.assertEqual(len(out), 1)
        self.assertIn("她说话了", out[0])
        self.assertIn("0:40 哇", out[0])
        self.assertNotIn("我说的", out[0])
        out, _ = f.step(room(52_000, count=2), msgs, now=50)    # 同样的消息不再递
        self.assertEqual(out, [])

    def test_pause_once_then_quiet(self):
        f = feeder()
        f.step(room(0), now=0)
        f.step(room(60_000), now=60)
        out, _ = f.step(room(70_000, "paused"), now=70)
        self.assertIn("刚暂停", out[0])
        out, _ = f.step(room(70_000, "paused"), now=900)
        self.assertEqual(out, [])
        out, _ = f.step(room(71_000), now=910)                  # 接着放：不马上递
        self.assertEqual(out, [])
        out, _ = f.step(room(250_000), now=1090)
        self.assertEqual(len(out), 1)

    def test_seek_back_brief_then_no_repeat(self):
        f = feeder()
        f.step(room(0), now=0)
        f.step(room(300_000), now=300)                           # 递到 5:00
        out, _ = f.step(room(120_000), now=310)                  # 倒回 2:00
        self.assertIn("倒回 2:00", out[0])
        self.assertIn("1:55 line115", out[0])
        self.assertNotIn("2:05", out[0])
        out, _ = f.step(room(300_000), now=490)                  # 重看到 5:00：不重复递
        self.assertEqual(out, [])
        out, _ = f.step(room(490_000), now=680)                  # 过了原来的地方：只递新的
        subs = lines_after(out[0], "台词")
        self.assertTrue(subs[0].startswith("5:05"), subs[:2])
        self.assertEqual(lines_after(out[0], "画面"), ["5:00 pic5", "6:00 pic6", "7:00 pic7"])

    def test_seek_forward_note_no_backfill(self):
        f = feeder()
        f.step(room(0), now=0)
        f.step(room(60_000), now=60)
        out, _ = f.step(room(400_000), now=70)                   # 跳到 6:40
        self.assertEqual(out, [])
        out, _ = f.step(room(560_000), now=250)
        self.assertIn("跳到 6:40", out[0])
        self.assertTrue(lines_after(out[0], "台词")[0].startswith("6:45"))
        self.assertEqual(lines_after(out[0], "画面"), ["6:00 pic6", "7:00 pic7", "8:00 pic8"])   # 6:40 落在 6:00 那分钟里，整分钟放完了就递

    def test_room_gone_says_goodbye_and_stops(self):
        f = feeder()
        f.step(room(0), now=0)
        f.rang_ever = True
        out, stop = f.step(None, now=300)
        self.assertEqual((out, stop), ([], False))
        out, stop = f.step(None, now=700)
        self.assertTrue(stop)
        self.assertIn("散场了", out[0])

    def test_restart_resumes_saved_window(self):
        saved = {"room": "r1", "last_ms": 240_000, "seen_ms": 240_000, "pushed": [0, 60000, 120000, 180000],
                 "last_msg_id": 9}
        f = feeder(saved=saved)
        out, _ = f.step(room(300_000), now=0)
        self.assertIn("接上", out[0])
        self.assertTrue(lines_after(out[0], "台词")[0].startswith("4:05"))
        self.assertEqual(lines_after(out[0], "画面"), ["4:00 pic4"])


class Bits(unittest.TestCase):
    def test_split(self):
        text = "头\n" + "\n".join("x" * 50 for _ in range(100))
        parts = split(text, 1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertTrue(parts[0].startswith("头（1/"))

    def test_vtt(self):
        cues = C.parse_vtt("WEBVTT\n\n00:59.434 --> 01:01.801\n(HELICOPTER)\n\n"
                           "01:06.942 --> 01:11.937\n(SINGING) Well,\n<i>take me back</i>\n\n"
                           "1:00:00.000 --> 1:00:01.000\nSOLDIER: All right, go.\n")
        self.assertEqual(cues[1], {"start_ms": 66942, "end_ms": 71937, "text": "(SINGING) Well, take me back"})
        self.assertEqual(cues[2]["start_ms"], 3_600_000)
        self.assertEqual(C.speakers(cues), ["SOLDIER"])

    def test_time(self):
        self.assertEqual(C.parse_time("1:23"), 83_000)
        self.assertEqual(C.parse_time("1:02:03"), 3_723_000)
        self.assertEqual(C.clock(3_723_000), "1:02:03")

    def test_prompt_and_reply(self):
        p = digest.build_prompt(60_000, 120_000, digest.parse_cast("Kay Graham=Meryl Streep; Ben Bradlee=Tom Hanks"),
                                ["SOLDIER"], [{"start_ms": 77_000, "end_ms": 79_000, "text": "Dan."},
                                              {"start_ms": 130_000, "end_ms": 131_000, "text": "later"}])
        self.assertIn("- Kay Graham=Meryl Streep", p)
        self.assertIn("[17s] Dan.", p)
        self.assertNotIn("later", p)
        self.assertIn("不要使用你对这部电影的任何了解", p)
        r = digest.parse_reply('```json\n{"picture": "画", "sound": "声", "key_second": "12"}\n```')
        self.assertEqual(r, {"picture": "画", "sound": "声", "key_second": 12})


if __name__ == "__main__":
    unittest.main()
