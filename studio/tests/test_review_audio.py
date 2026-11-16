"""Voice preparation must retain the exact reference used for production."""
import array
import copy
import hashlib
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from studio import engine
from studio.desktop_render import DesktopRenderer


def write_voice(path):
    values = array.array("h", (int(5000 * math.sin(2 * math.pi * 230 * i / 24000))
                                for i in range(24000)))
    if sys.byteorder != "little":
        values.byteswap()
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(values.tobytes())


def ffmpeg_binary():
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None


class FakeTTS:
    def __init__(self):
        self.calls = []

    def ensure_ready(self, model):
        if model != "qwen3":
            raise RuntimeError("Qwen3 required")

    def fingerprint(self, model):
        return {"model": model, "weights": "review-test-v1"}

    def synthesize(self, text, output, **kwargs):
        self.calls.append((text, kwargs))
        write_voice(output)


class ReviewAudioTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root / "data"
        self.environment = patch.dict(os.environ, {"AIREAD_ROOT": str(self.root),
            "AIREAD_DATA": str(self.data), "AIREAD_DESKTOP": "1"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.role = {"id": "speaker", "name": "人物", "voice": "温和男声",
                     "traits": "平静", "gender": "男", "seed": 51}
        self.tts = FakeTTS()
        self.backend = DesktopRenderer(self.root, self.data, tts=self.tts)

    def prepare(self):
        return engine.prepare_voice_sample(self.role, "qwen3", self.data / "review",
                                           lambda *args: None, backend=self.backend)

    def test_desktop_preparation_is_reusable_and_survives_mix_changes(self):
        sample = self.prepare()
        details = engine.voice_sample_details(self.role, "qwen3", data_dir=self.data)
        self.assertTrue(sample.is_file())
        self.assertEqual(sample, details["samplePath"])
        self.assertEqual(details["referenceSha256"], hashlib.sha256(sample.read_bytes()).hexdigest())
        self.assertEqual(details["sampleText"], self.tts.calls[0][0])
        self.assertNotIn("reference", self.tts.calls[0][1])
        self.assertEqual(self.prepare(), sample)
        self.assertEqual(len(self.tts.calls), 1)
        mixed = dict(self.role, gain=5, speed=1.2, pause=800, color="#ffffff")
        self.assertEqual(engine.voice_sample_details(mixed, "qwen3"), details)
        self.assertIsNone(engine.voice_sample_details(dict(self.role, voice="沙哑低音"), "qwen3"))
        self.assertFalse((self.data / "review" / "audio.mp3").exists())

    def test_samples_are_bound_to_valid_reference_and_explicit_data_directory(self):
        sample = self.prepare()
        details = engine.voice_sample_details(self.role, "qwen3")
        with patch.dict(os.environ, {"AIREAD_DATA": str(self.root / "other")}):
            self.assertIsNone(engine.voice_sample_details(self.role, "qwen3"))
            self.assertEqual(engine.voice_sample_details(self.role, "qwen3", data_dir=self.data), details)
        marker = sample.parent / "qwen3.json"
        marker.unlink()
        self.assertIsNone(engine.voice_sample_details(self.role, "qwen3"))
        self.assertIsNotNone(engine.voice_sample_details(self.role, "q8"))
        sample.write_bytes(b"invalid waveform")
        self.assertIsNone(engine.voice_sample_details(self.role, "q8"))

    def test_unchanged_audio_is_validated_once_and_deletion_invalidates_cache(self):
        sample = self.prepare()
        engine._validated_anchor_checksum.cache_clear()
        original = engine._wave_stats
        with patch.object(engine, "_wave_stats", wraps=original) as validate:
            for _ in range(4):
                self.assertIsNotNone(engine.voice_sample_details(self.role, "qwen3"))
            self.assertEqual(validate.call_count, 1)
            sample.unlink()
            self.assertIsNone(engine.voice_sample_details(self.role, "qwen3"))
        self.assertEqual(engine._validated_anchor_checksum.cache_info().maxsize, 256)

    def test_legacy_role_sample_never_establishes_voice_identity(self):
        folder = self.data / "voice-samples"
        folder.mkdir(parents=True)
        (folder / "speaker.mp3").write_bytes(b"old role sample")
        self.assertIsNone(engine.voice_sample_details(self.role, "q8"))

    def test_breeze_and_zipvoice_design_the_expected_bootstrap_model(self):
        binary = self.root / "runtime/build/breeze-cli"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"test executable")
        model_dir = self.root / "models"
        model_dir.mkdir()
        for name in ("breeze-tts-2-q4_k.gguf", "breeze-tts-2-q8_0.gguf"):
            (model_dir / name).write_bytes(b"test weights")
        def design(runner, ffmpeg, executable, model, role, temp, index):
            source = temp / "voice.wav"
            write_voice(source)
            engine.import_anchor(role, source, "这是试听参考。")
            return engine._load_anchor(role)
        for index, (model, expected) in enumerate((("q4", "q4_k"), ("q8", "q8_0"), ("zipvoice", "q8_0"))):
            role = dict(self.role, seed=100 + index)
            with patch.object(engine, "ffmpeg_binary", return_value="ffmpeg"), \
                    patch.object(engine, "_designed_anchor", side_effect=design) as designed:
                sample = engine.prepare_voice_sample(role, model, self.data / "review", lambda *args: None)
            self.assertIn(expected, designed.call_args.args[3].name)
            self.assertTrue(sample.is_file())
            self.assertEqual(engine.voice_sample_details(role, model)["sampleText"], "这是试听参考。")

    def test_native_qwen_preparation_does_not_need_ffmpeg_or_chapter_synthesis(self):
        design = self.root / "design.gguf"
        design.write_bytes(b"test design")
        def run(runner, arguments, **kwargs):
            write_voice(arguments[arguments.index("-o") + 1])
        with patch.dict(os.environ, {"AIREAD_QWEN_DESIGN_MODEL": str(design)}), \
                patch.object(engine, "qwen_files", return_value={"binary": "qwen", "codec": "codec"}), \
                patch.object(engine, "_qwen_resident_info", return_value=None), \
                patch.object(engine._Runner, "run", run), \
                patch.object(engine, "ffmpeg_binary", side_effect=AssertionError("no conversion needed")), \
                patch.object(engine, "_qwen", side_effect=AssertionError("no dialogue generation")):
            sample = engine.prepare_voice_sample(self.role, "qwen3", self.data / "review", lambda *args: None)
        self.assertTrue(sample.is_file())
        self.assertTrue(engine._qwen_voice(self.role, engine._load_anchor(self.role)))
        self.assertFalse((sample.parent / "sample.mp3").exists())

    def test_unpersisted_voice_is_not_returned_for_confirmation(self):
        binary = self.root / "runtime/build/breeze-cli"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"test executable")
        model = self.root / "models/breeze-tts-2-q8_0.gguf"
        model.parent.mkdir()
        model.write_bytes(b"test model")
        with patch.object(engine, "ffmpeg_binary", return_value="ffmpeg"), \
                patch.object(engine, "_designed_anchor", return_value=(self.root / "temp.wav", "试听")):
            with self.assertRaisesRegex(RuntimeError, "保存失败"):
                engine.prepare_voice_sample(self.role, "q8", self.data / "review", lambda *args: None)

    @unittest.skipUnless(ffmpeg_binary(), "FFmpeg is unavailable")
    def test_production_clones_the_approved_sample_and_retains_its_fingerprint(self):
        sample = self.prepare()
        before = engine.voice_sample_details(self.role, "qwen3")
        state = {"model": "qwen3", "roles": [copy.deepcopy(self.role)],
                 "lines": [{"id": "line", "role": "speaker", "text": "正式生成的一句话。", "direction": "平静"}]}
        self.backend(state, "chapter", None, self.data / "production", lambda *args: None)
        self.assertEqual(len(self.tts.calls), 2)
        self.assertEqual(self.tts.calls[1][1]["reference"], sample)
        self.assertEqual(self.tts.calls[1][1]["reference_text"], before["sampleText"])
        self.assertEqual(engine.voice_sample_details(self.role, "qwen3"), before)


if __name__ == "__main__":
    unittest.main()
