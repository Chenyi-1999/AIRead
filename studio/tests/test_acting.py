"""A script's direction, structured emotion and reference voice are independent."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio import acting, engine, prosody, server
from studio.desktop_render import DesktopRenderer
from studio.library import fingerprint
from studio.native_clone import NativeCloneTTS
from studio.tests.test_desktop_render import FakeTTS, ffmpeg


def state():
    return {"rev": 0, "model": "qwen3", "title": "雾港来信", "chapter": "夜航",
            "roles": [{"id": "lin", "name": "林舟", "voice": "平缓", "traits": "沉着",
                       "gender": "", "seed": 42, "gain": 0, "speed": 1, "pause": 180,
                       "color": "#2a605d"}],
            "lines": [{"id": "n1", "role": "lin", "text": "那盏灯还亮着。", "direction": ""}]}


class ActingTests(unittest.TestCase):
    def test_old_hashes_and_controlled_fields(self):
        original = state()
        for desktop in (True, False):
            self.assertEqual(server.validate_state(original, desktop_mode=desktop), original)
            locked = copy.deepcopy(original)
            locked["lines"][0].update(storyLocked=True, emotion="auto", intensity=80)
            clean = server.validate_state(locked, desktop_mode=desktop)
            self.assertTrue(clean["lines"][0]["storyLocked"])
            self.assertNotIn("intensity", clean["lines"][0])
            self.assertEqual(fingerprint(clean), fingerprint(original))
            for feeling in acting.EMOTIONS:
                locked["lines"][0].update(emotion=feeling, intensity=0)
                self.assertEqual(server.validate_state(locked, desktop_mode=desktop), locked)
                self.assertNotEqual(fingerprint(locked), fingerprint(original))
            for field, value in (("emotion", []), ("emotion", "rage"), ("intensity", False),
                                 ("intensity", 43.2), ("intensity", -1), ("intensity", 101),
                                 ("storyLocked", "false")):
                sample = copy.deepcopy(original)
                sample["lines"][0][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(server.APIError):
                    server.validate_state(sample, desktop_mode=desktop)

    def test_explicit_emotion_and_generic_composure(self):
        line = dict(state()["lines"][0], text="挥剑冲向前方！", direction="沉着应对")
        role = state()["roles"][0]
        self.assertEqual(prosody.plan([line], {"lin": role})[0]["phase"], "watch")
        line.update(emotion="angry", intensity=73)
        plan = prosody.plan([line], {"lin": role})[0]
        self.assertEqual(plan["phase"], "action")
        self.assertEqual(plan["emotion"], "angry")
        line.update(delivery="release")
        self.assertEqual(prosody.plan([line], {"lin": role})[0]["phase"], "release")
        line.update(emotion="auto", delivery="auto", direction="他一反常态地惊恐失声")
        self.assertEqual(prosody.plan([line], {"lin": role})[0]["phase"], "action")

    def test_vector_order_level_and_limits(self):
        expected = ("happy", "angry", "sad", "afraid", "disgusted", "melancholic", "surprised", "calm")
        for index, feeling in enumerate(expected):
            levels = []
            for level in (0, 25, 50, 100):
                spec = {"emotion": feeling, "intensity": level}
                vector, alpha = acting.vector(spec)
                levels.append(alpha)
                weights = list(map(float, vector.split(",")))
                self.assertEqual(len(weights), 8)
                self.assertEqual(weights.index(max(weights)), index)
                self.assertAlmostEqual(sum(weights), .8)
                for model in ("qwen3", "indextts25", "voxcpm1", "cosyvoice3", "zipvoice"):
                    speed, pitch, pause = acting.mix(spec, 1.1, .48, .62, model)
                    self.assertTrue(.88 <= speed <= 1.13 and abs(pitch) <= .65 and .55 <= pause <= 1.5)
                    if model in ("indextts25", "cosyvoice3") or level == 0:
                        self.assertEqual((speed, pitch), (1.1, .48))
            self.assertEqual(levels, sorted(set(levels)))
            self.assertEqual((levels[0], levels[-1]), (0, .85))
        self.assertIsNone(acting.vector({}))

    def test_native_options_and_source_text_are_separate(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            reference = FakeTTS().synthesize("旧参考", root / "sample.wav")
            before = reference.read_bytes()
            adapter = NativeCloneTTS(root, "cpu")
            result = []

            def capture(command, *_args, **_kwargs):
                path = Path(command[command.index("--request-sequence") + 1])
                result.append(json.loads(path.read_text(encoding="utf-8"))[0])
                raise RuntimeError("request collected")

            with patch.object(adapter, "paths", return_value=(root / "cpu.exe", root / "a.gguf")), \
                    patch.object(adapter, "_run", side_effect=capture):
                for model in ("indextts2", "indextts25", "cosyvoice3", "voxcpm1"):
                    with self.assertRaisesRegex(RuntimeError, "request collected"):
                        adapter.synthesize("你回来了。", root / "result.wav", role=state()["roles"][0],
                                           model=model, reference=reference, reference_text="旧参考",
                                           direction="别读成愤怒", performance={"phase": "plain",
                                           "emotion": "happy", "intensity": 40})
            self.assertTrue(all(item["text"] == "你回来了。" for item in result))
            for item in result[:2]:
                options = item["options"]
                self.assertEqual(float(options["emotion_vector"].split(",")[0]), .8)
                self.assertEqual(options["emotion_alpha"], .34)
                self.assertFalse(options["use_emotion_text"])
            self.assertEqual(result[1]["options"]["language"], "zh")
            self.assertIn("喜悦", result[2]["options"]["instruct"])
            self.assertNotIn("emotion_vector", result[3]["options"])
            self.assertNotIn("instruct", result[3]["options"])
            self.assertEqual(reference.read_bytes(), before)

    @unittest.skipUnless(ffmpeg(), "FFmpeg unavailable")
    def test_real_filter_and_cache_do_not_reuse_a_different_emotion(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "AIREAD_ROOT": folder, "AIREAD_DATA": folder, "AIREAD_FFMPEG": ffmpeg(),
                "AIREAD_DEVICE": "cpu", "AIREAD_DESKTOP": "1"}):
            root, tts = Path(folder), FakeTTS()
            renderer = DesktopRenderer(root, root, tts=tts)
            draft = state()
            line = draft["lines"][0]
            for index, level in enumerate((0, 60, 60, 100)):
                line.update(emotion="sad", intensity=level)
                path = root / str(index)
                metrics = renderer(draft, "line", "n1", path, lambda *_: None)
                self.assertEqual(metrics["cacheHits"], int(index == 2))
                self.assertEqual(metrics["emotionCueCount"], 1)
                qc = json.loads((path / "qc.json").read_text(encoding="utf-8"))["cues"][0]
                self.assertEqual((qc["intensity"], qc["emotion"]), (level, "sad"))
                self.assertEqual(qc["pitchSemitones"] < 0, level > 0)
                self.assertTrue((path / "audio.mp3").stat().st_size > 1000)
            self.assertEqual([args[0] for args in tts.calls if args[1].get("reference")],
                             [line["text"]] * 3)
