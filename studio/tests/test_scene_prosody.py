"""Deterministic scene regressions and applied PCM/FFmpeg pitch verification."""
import array
import copy
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import engine, prosody


EXAMPLE = "“有我给你撑着，你尽管放手去打，给本小姐以最快的速度，打爆它的龟壳！”"
DIRECTION = "先让对方听清“有我给你撑着”，再果断下令。“最快”略快，最后“打爆它的龟壳”收得干脆有力。"


def line(text, direction="", **kwargs):
    return dict(id="l1", role="r", text=text, direction=direction, **kwargs)


def plan(text, direction="", **kwargs):
    item = line(text, direction, **kwargs)
    return prosody.plan([item], {"r": {"name": "柳玉梅"}})[0]


def tone(path, seconds=1.5):
    values = array.array("h", (int(6000 * math.sin(2 * math.pi * 230 * index / 24000))
                              for index in range(int(seconds * 24000))))
    if sys.byteorder != "little":
        values.byteswap()
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(values.tobytes())


def frequency(path):
    # Count positive-going zero crossings in the middle of the rendered PCM;
    # normalization and fades cannot manufacture a frequency shift.
    with wave.open(str(path), "rb") as audio:
        rate = audio.getframerate()
        values = array.array("h", audio.readframes(audio.getnframes()))
    if sys.byteorder != "little":
        values.byteswap()
    values = values[int(rate * 0.2):-int(rate * 0.2)]
    return sum(a <= 0 < b for a, b in zip(values, values[1:])) * rate / (len(values) - 1)


class PlanningTests(unittest.TestCase):
    def test_exact_example_has_ordered_meaningful_phases(self):
        performance = plan(EXAMPLE, DIRECTION)
        beats = prosody.beats(EXAMPLE, DIRECTION, performance)
        self.assertEqual("".join(text for text, _ in beats), EXAMPLE)
        self.assertEqual([phase for _, phase in beats], ["watch", "action", "urgent", "urgent"])
        self.assertTrue(all(engine._has_speech(text) for text, _ in beats))

    def test_normal_negated_daily_figurative_and_titles_stay_plain(self):
        for text in ("第390章 战斗", "他谈起当年的战斗。", "他没有挥拳，也没有拔剑。", "他不挥拳，只是站着。", "他未挥剑。",
                     "她像是一剑刺向了我的心。", "如果他挥拳，我就跑。", "他们在下棋，棋子冲向对手。",
                     "他打电话叫我吃饭。", "他说：“这一句要急促，下一句缓慢。”", "这是普通的一句话。"):
            with self.subTest(text=text):
                self.assertEqual(plan(text, "战斗场面，紧张急促，准备反扑")["phase"], "plain")
        self.assertEqual(plan("他没有挥拳，却拔剑刺向对手。")["phase"], "turn")
        self.assertEqual(plan("他毫不犹豫地挥剑劈向对方。")["phase"], "action")

    def test_context_is_text_based_and_bounded(self):
        roles = {"r": {"name": "旁白"}}
        lines = [dict(line("对手挥剑劈向他。"), id="a"), dict(line("“小心！”"), id="b"),
                 dict(line("她走进厨房开始做饭。"), id="c")]
        plans = prosody.plan(lines, roles)
        self.assertEqual(plans[1]["phase"], "urgent")
        self.assertEqual(plans[2]["phase"], "plain")
        lines[0]["text"] = "他缓缓放下茶杯。"
        after = prosody.plan(lines, roles)
        self.assertEqual(after[1]["phase"], "plain")
        self.assertNotEqual(after[1]["contextHash"], plans[1]["contextHash"])

    def test_composed_li_is_stable_while_narrator_can_move(self):
        roles = {"r": {"name": "李追远", "traits": "镇定、冷静"}}
        lines = [line("“快躲开，敌人挥剑冲过来了！”", "沉着，略快")]
        self.assertEqual(prosody.plan(lines, roles)[0]["phase"], "watch")
        roles["r"]["name"] = "旁白"
        self.assertEqual(prosody.plan(lines, roles)[0]["phase"], "urgent")
        lines[0]["delivery"] = "urgent"
        roles["r"]["name"] = "李追远"
        self.assertEqual(prosody.plan(lines, roles)[0]["phase"], "urgent")

    def test_override_enum_plain_and_phase_bounds(self):
        for mode in prosody.DELIVERIES:
            value = plan(EXAMPLE, delivery=mode)
            self.assertEqual(value["delivery"], mode)
            if mode != "auto":
                self.assertEqual(value["phase"], mode)
        for mode in (None, "battle", "", [], True):
            with self.assertRaisesRegex(ValueError, "delivery"):
                plan(EXAMPLE, delivery=mode)
        self.assertEqual(prosody.beats(EXAMPLE, "", plan(EXAMPLE, delivery="plain")), [(EXAMPLE, "plain")])
        self.assertGreater(engine._prosody("略快，字音清楚")[0], 1)
        self.assertTrue(all(0.9 <= tempo <= 1.12 and abs(pitch) < 0.5
                            for tempo, pitch, _ in prosody.SETTINGS.values()))

    def test_turn_and_release_follow_surrounding_action(self):
        lines = [dict(line("他挥拳击中对方。"), id="a"), dict(line("下一刻，局势完全变了。"), id="b"),
                 dict(line("战斗结束，他终于松了一口气。"), id="c")]
        self.assertEqual([item["phase"] for item in prosody.plan(lines, {"r": {"name": "旁白"}})],
                         ["action", "turn", "release"])


class Backend:
    def __init__(self, reference):
        self.reference, self.calls = reference, []

    def ensure_ready(self, _model):
        pass

    def fingerprint(self, _model):
        return {"test": "unchanged-existing-qwen-base"}

    def anchor(self, _role, _existing, _temp, _index):
        return self.reference, "这是参考音。"

    def generate(self, text, output, role, model, anchor, direction, temp):
        self.calls.append((text, role["id"]))
        tone(output)


def ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return shutil.which("ffmpeg")


@unittest.skipUnless(ffmpeg(), "FFmpeg required")
class AppliedAudioTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.reference = self.root / "reference.wav"
        tone(self.reference)
        self.backend = Backend(self.reference)
        env = patch.dict(os.environ, {"AIREAD_ROOT": str(self.root), "AIREAD_DATA": str(self.root / "data")})
        env.start()
        self.addCleanup(env.stop)
        binary = patch.object(engine, "ffmpeg_binary", return_value=ffmpeg())
        binary.start()
        self.addCleanup(binary.stop)
        sample = patch.object(engine, "_qwen_sample")
        sample.start()
        self.addCleanup(sample.stop)
        self.state = {"model": "qwen3", "roles": [{"id": "r", "name": "柳玉梅", "voice": "自然女中音",
                      "traits": "从容果断", "pause": 175}], "lines": [line(EXAMPLE, DIRECTION)]}

    def render(self, name, state=None, kind="chapter", line_id=None):
        target = self.root / name
        result = engine.render(state or self.state, kind, line_id, target, lambda *_args: None, backend=self.backend)
        return result, json.loads((target / "qc.json").read_text(encoding="utf-8"))

    def test_actual_beats_pitch_tempo_pauses_and_line_chapter_cache(self):
        result, qc = self.render("chapter")
        self.assertEqual(result["cueCount"], 4)
        self.assertEqual([row["phase"] for row in qc["cues"]], ["watch", "action", "urgent", "urgent"])
        self.assertEqual("".join(row["text"] for row in qc["cues"]), EXAMPLE)
        self.assertEqual({row["roleId"] for row in qc["cues"]}, {"r"})
        self.assertTrue(all(not row["pauseOnly"] for row in qc["cues"]))
        self.assertLess(qc["cues"][0]["tempo"], qc["cues"][1]["tempo"])
        self.assertLess(qc["cues"][1]["tempo"], qc["cues"][2]["tempo"])
        self.assertLess(qc["cues"][0]["pitchSemitones"], 0)
        self.assertGreater(qc["cues"][2]["pitchSemitones"], 0)
        for pos, row in enumerate(qc["cues"]):
            actual_hz = frequency(self.root / "chapter" / row["audio"])
            self.assertAlmostEqual(actual_hz, 230 * 2 ** (row["pitchSemitones"] / 12), delta=2)
            self.assertAlmostEqual(row["speechDuration"], 1.5 / row["tempo"], delta=0.08)
            self.assertAlmostEqual(row["end"] - row["start"] - row["speechDuration"], row["pauseSeconds"], delta=0.002)
        retry, retry_qc = self.render("line", kind="line", line_id="l1")
        self.assertEqual(retry["cacheHits"], 4)
        self.assertEqual([row["key"] for row in qc["cues"]], [row["key"] for row in retry_qc["cues"]])
        self.assertEqual(len(self.backend.calls), 4)
        self.assertLessEqual(result["truePeakDbtp"], -1.5)
        self.assertAlmostEqual(result["integratedLufs"], -18, delta=0.5)

    def test_plain_override_and_reviewed_whole_take_never_split(self):
        state = copy.deepcopy(self.state)
        state["lines"][0]["delivery"] = "plain"
        _, qc = self.render("plain", state)
        self.assertEqual(len(qc["cues"]), 1)
        self.assertEqual(qc["cues"][0]["pitchSemitones"], 0)
        self.assertEqual(qc["cues"][0]["tempo"], engine._prosody(DIRECTION)[0])
        take = engine._cache_dir().parent / "reviewed-takes" / (
            engine.reviewed_key(state["roles"][0], EXAMPLE, DIRECTION, "qwen3") + ".wav")
        take.parent.mkdir(parents=True)
        tone(take)
        calls = len(self.backend.calls)
        _, qc = self.render("reviewed")
        self.assertEqual(len(self.backend.calls), calls)
        self.assertEqual(len(qc["cues"]), 1)
        self.assertTrue(qc["cues"][0]["reviewedTake"])
        self.assertEqual(qc["cues"][0]["pitchSemitones"], 0)

    def test_context_change_invalidates_single_line_scope_and_no_scene_is_plain(self):
        state = copy.deepcopy(self.state)
        state["lines"] = [dict(line("敌人挥剑冲向他。"), id="context"), dict(line("“小心！”"), id="target")]
        _, before = self.render("before", state, "line", "target")
        state["lines"][0]["text"] = "他平静地坐在窗边。"
        result, after = self.render("after", state, "line", "target")
        self.assertEqual(before["cues"][0]["phase"], "urgent")
        self.assertEqual(after["cues"][0]["phase"], "plain")
        self.assertNotEqual(before["cues"][0]["key"], after["cues"][0]["key"])
        self.assertEqual(result["cacheHits"], 0)

    def test_pitch_shift_keeps_silent_tail_and_separates_old_cache(self):
        if not engine._rubberband_available(ffmpeg()):
            self.skipTest("FFmpeg with Rubber Band required")

        def with_tail(text, output, *args):
            # A voiced take with a real rest at the end. Smoothing used to
            # inject a loud pulse into the last 45 ms, after the voice stopped.
            tone(output)
            with wave.open(str(output), "rb") as src:
                params, pcm = src.getparams(), src.readframes(src.getnframes())
            with wave.open(str(output), "wb") as dest:
                dest.setparams(params)
                dest.writeframes(pcm + bytes(14400))

        self.backend.generate = with_tail
        for phase in ("watch", "turn"):
            with self.subTest(phase=phase):
                state = copy.deepcopy(self.state)
                state["lines"] = [line("说完，停了一会儿。", delivery=phase)]
                _, qc = self.render(phase, state)
                row = qc["cues"][0]
                self.assertEqual(row["pitchMethod"], "rubberband-formant-preserved")
                self.assertAlmostEqual(row["speechDuration"], 1.8 / row["tempo"], delta=0.01)
                with wave.open(str(self.root / phase / row["audio"]), "rb") as src:
                    src.setpos(src.getnframes() - 2400)
                    tail = array.array("h", src.readframes(2400))
                if sys.byteorder != "little":
                    tail.byteswap()
                self.assertLess(max(map(abs, tail)), 32)
                with patch.object(engine, "RUBBERBAND_MIX_VERSION", 1):
                    retry, old = self.render(phase + "-old", state)
                self.assertEqual(retry["cacheHits"], 0)
                self.assertNotEqual(row["key"], old["cues"][0]["key"])

    def test_actual_pitch_fallback_keeps_independent_tempo(self):
        state = copy.deepcopy(self.state)
        state["lines"] = [line("动作保持清楚。", delivery="urgent")]
        with patch.object(engine, "_rubberband_available", return_value=False):
            _, qc = self.render("fallback", state)
        row = qc["cues"][0]
        self.assertEqual(row["pitchMethod"], "sample-rate-bounded-fallback")
        self.assertLessEqual(abs(row["pitchSemitones"]), 0.301)
        self.assertAlmostEqual(frequency(self.root / "fallback" / row["audio"]),
                               230 * 2 ** (row["pitchSemitones"] / 12), delta=2)
        self.assertAlmostEqual(row["speechDuration"], 1.5 / row["tempo"], delta=0.04)

    def test_explicit_phase_overrides_reviewed_audio_without_changing_reference(self):
        state = copy.deepcopy(self.state)
        state["lines"] = [line("这一句保持清楚。", delivery="urgent")]
        take = engine._cache_dir().parent / "reviewed-takes" / (
            engine.reviewed_key(state["roles"][0], state["lines"][0]["text"], "", "qwen3") + ".wav")
        take.parent.mkdir(parents=True)
        tone(take)
        original_reference = self.reference.read_bytes()
        _, qc = self.render("explicit-reviewed", state)
        row = qc["cues"][0]
        self.assertTrue(row["reviewedTake"])
        self.assertEqual(row["phase"], "urgent")
        self.assertGreater(row["pitchSemitones"], 0)
        self.assertGreater(row["tempo"], 1)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.reference.read_bytes(), original_reference)
        self.assertAlmostEqual(frequency(self.root / "explicit-reviewed" / row["audio"]),
                               230 * 2 ** (row["pitchSemitones"] / 12), delta=2)
        # A full-line approval cannot suppress explicit internal beats either.
        state["lines"] = [line(EXAMPLE, DIRECTION, delivery="action")]
        full = take.with_name(engine.reviewed_key(state["roles"][0], EXAMPLE, DIRECTION, "qwen3") + ".wav")
        tone(full)
        _, qc = self.render("explicit-reviewed-split", state)
        self.assertEqual(len(qc["cues"]), 4)
        self.assertEqual({row["phase"] for row in qc["cues"]}, {"action"})
        self.assertEqual(len(self.backend.calls), 4)

    def test_unchanged_plain_cues_retain_legacy_cache_scope(self):
        state = copy.deepcopy(self.state)
        state["lines"] = [line("这是日常的普通台词。", "平静")]
        _, qc = self.render("normal-legacy", state)
        anchor = (self.reference, "这是参考音。")
        expected = engine._cue_key(state["roles"][0], state["lines"][0]["text"], "平静",
                                   self.backend.fingerprint("qwen3"), anchor, "qwen3")
        self.assertEqual(qc["cues"][0]["key"], expected)
        state["lines"][0]["delivery"] = "plain"
        result, plain_qc = self.render("plain-legacy", state)
        self.assertEqual(result["cacheHits"], 1)
        self.assertEqual(plain_qc["cues"][0]["key"], expected)
        state["lines"][0]["direction"] = "略快"
        _, changed = self.render("new-pacing", state)
        self.assertGreater(changed["cues"][0]["tempo"], 1)
        self.assertNotEqual(changed["cues"][0]["key"], expected)

    def test_punctuation_only_is_one_pause_with_no_applied_pitch_or_empty_audio(self):
        state = copy.deepcopy(self.state)
        state["lines"] = [line("……？！", delivery="urgent")]
        result, qc = self.render("punctuation", state)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(result["duration"], 0.25)
        self.assertEqual(result["expressiveCueCount"], 0)
        self.assertEqual(len(qc["cues"]), 1)
        row = qc["cues"][0]
        self.assertTrue(row["pauseOnly"])
        self.assertEqual(row["pitchSemitones"], 0)
        self.assertNotIn("audio", row)
        self.assertEqual(row["pauseSeconds"], 0.25)


if __name__ == "__main__":
    unittest.main()
