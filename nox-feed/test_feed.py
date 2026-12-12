"""python3 nox-feed/test_feed.py：剧透门、拖动、暂停、弹幕、散场、字幕解析、提示词。不连影院、不响门铃。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import castref  # noqa: E402
import common as C  # noqa: E402
import digest  # noqa: E402
import transcribe  # noqa: E402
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
            if x in ("台词", "时间线", "画面", "声音", "图", "她说"):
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


class Beats(unittest.TestCase):
    MIN = [{"start_ms": m * 60000, "end_ms": (m + 1) * 60000, "picture": f"pic{m}", "sound": "",
            "beats": [{"t_ms": m * 60000 + 2000, "picture": f"推近 {m}"},
                      {"t_ms": m * 60000 + 8000, "picture": f"切 {m}", "sound": "配乐进"}],
            "key_ms": m * 60000 + 30000, "key_push": None} for m in range(10)]

    def test_beats_interleave_with_subtitles_up_to_playhead(self):
        f = Feeder(every=180, idle_stop=600, loader=lambda mid: (CUES, self.MIN), now=0)
        f.step(room(0), now=0)
        out, _ = f.step(room(185_500), now=180)
        tl = lines_after(out[0], "时间线")
        self.assertEqual(tl[:4], ["0:02 推近 0", "0:05 「line5」", "0:08 切 0", "0:08 声：配乐进"])
        self.assertIn("3:02 推近 3", tl)                 # 播放头 3:05.5 之前的拍子放行
        self.assertNotIn("3:08 切 3", tl)                # 之后的不递
        self.assertNotIn("画面", out[0].split("\n"))
        out, _ = f.step(room(370_000), now=360)
        self.assertEqual(lines_after(out[0], "时间线")[0], "3:08 切 3")   # 接着往后，不重复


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
        self.assertIn("[77s] Dan.", p)                      # 小样片时间轴上的秒
        self.assertIn("第 60–120 秒", p)
        self.assertNotIn("later", p)
        self.assertIn("不要使用你对这部电影的任何了解", p)
        r = digest.parse_reply('```json\n{"beats": [{"t": "1:05", "picture": "切到 Fritz 低头", "sound": "配乐进"},'
                               ' {"t": 62, "picture": "推近 Kay 的脸"}, {"t": 70, "picture": " "}], "key_second": "64"}\n```')
        self.assertEqual(r, {"beats": [{"t": 62.0, "picture": "推近 Kay 的脸"},
                                       {"t": 65.0, "picture": "切到 Fritz 低头", "sound": "配乐进"}],
                             "key_second": 64.0})
        with self.assertRaises(ValueError):
            digest.parse_reply('{"beats": []}')

    def test_beats_to_film_time(self):
        # 第 34 分钟在第 3 段小样片（30:00 起）里是第 240–300 秒
        reply = {"beats": [{"t": 252, "picture": "推近 Kay 的脸"}, {"t": 258, "picture": "切到 Fritz 低头", "sound": "配乐进"}],
                 "key_second": 255}
        beats, key = digest.film_beats(reply, 1_800_000, 2_040_000, 2_100_000)
        self.assertEqual([b["t_ms"] for b in beats], [2_052_000, 2_058_000])
        self.assertEqual(key, 2_055_000)
        # 模型从这一分钟开头算起的（12 秒）：补上起点
        beats, _ = digest.film_beats({"beats": [{"t": 12, "picture": "x"}], "key_second": 999}, 1_800_000, 2_040_000, 2_100_000)
        self.assertEqual(beats[0]["t_ms"], 2_052_000)


class CastAndWords(unittest.TestCase):
    def test_prompt_with_photos_asks_for_unsure(self):
        p = digest.build_prompt(60_000, 120_000, digest.parse_cast("司徒宝=古天乐"), [], [], photos=True)
        self.assertIn("参照照片", p)
        self.assertIn("看不清是谁", p)
        self.assertNotIn("参照照片", digest.build_prompt(60_000, 120_000, [], [], []))

    def test_role_names_for_keyterms(self):
        cast = [{"role": "司徒宝（Sze-to Bo，前柔道冠军，酒吧老板）", "actor": "古天乐"},
                {"role": "Mona 的经纪人", "actor": "陈小春"}, {"role": "Kong（李江，柔道高手）", "actor": "梁家辉"}]
        terms = castref.keyterms(cast, "致敬《姿三四郎》", extra=["琛哥"], llm_terms=["阿正", "x"])
        self.assertEqual(terms, ["琛哥", "司徒宝", "Sze-to Bo", "Kong", "李江", "阿正", "姿三四郎"])

    def test_scribe_words_to_cues(self):
        w = [{"type": "audio_event", "text": "[笑]", "start": 1.0, "end": 1.5, "speaker_id": "speaker_0"},
             {"type": "word", "text": "我做", "start": 2.0, "end": 2.4, "speaker_id": "speaker_0"},
             {"type": "word", "text": "姿三四郎。", "start": 2.4, "end": 3.0, "speaker_id": "speaker_0"},
             {"type": "spacing", "text": " ", "start": 3.0, "end": 3.1, "speaker_id": "speaker_0"},
             {"type": "word", "text": "好", "start": 3.2, "end": 3.4, "speaker_id": "speaker_1"}]
        cues = transcribe.words_to_cues(w, offset_ms=600_000)
        self.assertEqual([(c["start_ms"], c["text"]) for c in cues],
                         [(601_000, "[笑]"), (602_000, "[S1] 我做姿三四郎。"), (603_200, "[S2] 好")])
        self.assertEqual(C.parse_vtt(transcribe.vtt(cues))[1]["text"], "[S1] 我做姿三四郎。")


if __name__ == "__main__":
    unittest.main()
