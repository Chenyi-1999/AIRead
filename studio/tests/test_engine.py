"""Model-free regressions plus real ffmpeg EBU R128/MP3 integration checks."""
import array
import copy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine
import zipvoice_cpu


def tone(path, amplitude=0.2, duration=2.0):
    values = array.array("h", (int(32767 * amplitude * math.sin(2 * math.pi * 230 * i / 24000))
                              for i in range(int(duration * 24000))))
    if sys.byteorder != "little":
        values.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(values.tobytes())


def segmented_wave(path, segments):
    values = array.array("h")
    for duration, amplitude in segments:
        count = int(duration * 24000)
        values.extend(int(amplitude * math.sin(2 * math.pi * 230 * i / 24000)) for i in range(count))
    if sys.byteorder != "little":
        values.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(values.tobytes())


def ffmpeg_binary():
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None


class IdentityAndProtocolTests(unittest.TestCase):
    def test_level_cue_selects_the_nearest_peak_safe_loudness_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw, processed = root / "source.wav", root / "selected.wav"
            tone(raw)
            measurements = iter([(-18.9, -2.0), (-19.2, -4.0), (-18.3, -1.4), (-18.4, -1.8)])

            class Runner:
                threads = 1

                def __init__(self):
                    self.calls = 0

                def run(self, args, *_unused, **_options):
                    amplitude = (0.11, 0.08, 0.2, 0.09)[self.calls]
                    self.calls += 1
                    tone(args[-1], amplitude)

            def measure(*_args, **_kwargs):
                integrated_lufs, true_peak = next(measurements)
                return {"input_i": integrated_lufs, "input_tp": true_peak}

            runner = Runner()
            with patch.object(engine, "_measure", side_effect=measure):
                selected = engine._level_cue(
                    runner, "ffmpeg", raw, processed, root, 0, "anull", {"input_i": -18.0}, 0)

            self.assertGreaterEqual(runner.calls, 2)
            self.assertAlmostEqual(selected["input_i"], -18.4)
            self.assertEqual(selected["input_tp"], -1.8)
            with wave.open(str(processed), "rb") as output:
                samples = array.array("h", output.readframes(output.getnframes()))
            self.assertGreater(max(map(abs, samples)), 2800)
            self.assertLess(max(map(abs, samples)), 3200)

    def test_voice_identity_ignores_mixer_and_keeps_v1(self):
        role = {"id": "narrator", "name": "旁白", "voice": "温暖", "traits": "沉稳", "seed": 42, "gender": "male"}
        identity, profile = engine._identity(role)
        changed = dict(role, gain=6, speed=1.2, pause=400, color="#fff")
        self.assertEqual(engine._identity(changed)[0], identity)
        self.assertEqual(profile["version"], 1)
        self.assertNotEqual(engine._identity(dict(role, voice="沙哑"))[0], identity)

    def test_qwen_mix_cache_version_isolated_from_zipvoice_and_reviewed_takes(self):
        role = {"id": "narrator", "name": "旁白", "voice": "平静"}
        zip_before = engine._cue_key(role, "正文", "", [], None, "zipvoice")
        reviewed_before = engine.reviewed_key(role, "正文", "", "qwen3")
        qwen_before = engine._cue_key(role, "正文", "", [], None, "qwen3")
        with patch.object(engine, "QWEN_MIX_VERSION", engine.QWEN_MIX_VERSION + 1):
            self.assertEqual(engine._cue_key(role, "正文", "", [], None, "zipvoice"), zip_before)
            self.assertEqual(engine.reviewed_key(role, "正文", "", "qwen3"), reviewed_before)
            self.assertNotEqual(engine._cue_key(role, "正文", "", [], None, "qwen3"), qwen_before)

    def test_qwen_edge_trim_keeps_soft_onset_and_all_interior_pauses(self):
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder) / "source.wav", Path(folder) / "trimmed.wav"
            segmented_wave(source, [(0.8, 0), (0.08, 70), (0.12, 0), (0.4, 5000),
                                    (0.08, 0), (0.3, 3000), (0.75, 0)])
            result = engine._qwen_trim_edges(source, output)
            self.assertEqual(result, output)
            self.assertAlmostEqual(engine._wave_stats(result), 1.27, delta=0.002)
            with wave.open(str(result), "rb") as audio:
                values = array.array("h", audio.readframes(audio.getnframes()))
            # 120 ms of lead room precedes the quiet onset; the two short
            # silences between spoken pieces remain in the mixed cue.
            self.assertTrue(all(value == 0 for value in values[:int(0.11 * 24000)]))
            self.assertTrue(any(abs(value) >= 64 for value in values[int(0.12 * 24000):int(0.21 * 24000)]))
            interior = values[int(0.21 * 24000):int(0.34 * 24000)]
            self.assertGreater(sum(value == 0 for value in interior), int(0.10 * 24000))
            self.assertTrue(any(abs(value) >= 64 for value in values[-int(0.35 * 24000):]))

    def test_qwen_edge_trim_leaves_short_edges_and_unsupported_wav_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder) / "source.wav", Path(folder) / "trimmed.wav"
            segmented_wave(source, [(0.2, 0), (0.6, 1000), (0.2, 0)])
            self.assertEqual(engine._qwen_trim_edges(source, output), source)
            self.assertFalse(output.exists())
            with wave.open(str(source), "rb") as audio:
                data = audio.readframes(audio.getnframes())
            unsupported = Path(folder) / "unsupported.wav"
            with wave.open(str(unsupported), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(1)
                audio.setframerate(24000)
                audio.writeframes(b"\x80" * int(0.8 * 24000))
            self.assertEqual(engine._qwen_trim_edges(unsupported, output), unsupported)

    def test_sentence_grouping_and_directions(self):
        self.assertEqual(engine._chunks("你好！这是完整的一句话。", 360), ["你好！这是完整的一句话。"])
        self.assertFalse(engine._has_speech("……？！——"))
        self.assertTrue(engine._has_speech("第1章"))
        self.assertLess(engine._prosody("低声犹豫地说")[0], 1)
        self.assertGreater(engine._prosody("急切催促")[0], 1)
        self.assertEqual(engine._prosody("平静"), (1, 1))
        self.assertEqual((engine.MAX_LINES, engine.MAX_TEXT, engine.MAX_DURATION), (800, 40000, 7200))

    def test_qwen_input_uses_exact_utf8_text_and_reference_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = {"binary": root / "qwen-tts", "model": root / "base.gguf", "codec": root / "codec.gguf"}
            calls = []
            class Runner:
                def run(self, args, **kwargs):
                    calls.append((args, kwargs))
                    reference = Path(args[args.index("--ref-text") + 1])
                    self.reference = reference.read_text(encoding="utf-8")
            runner = Runner()
            text = '文字内有 "引号"、$() 和换行\n仍要完整朗读。'
            with patch.dict(os.environ, {"AIREAD_ROOT": str(root), "AIREAD_DATA": str(root / "data")}):
                engine._qwen(runner, files, {"seed": 7}, text, root / "out.wav",
                             (root / "ref.wav", "这是参考音的原文。"), root, 1)
            args, kwargs = calls[0]
            self.assertEqual(kwargs["input_text"], text + "\n")
            self.assertEqual(runner.reference, "这是参考音的原文。")
            self.assertEqual(args[args.index("--device") + 1], "CPU")
            self.assertNotIn("--instruct", args)
            actual = root / "stdin.txt"
            engine._Runner(lambda *args: None, 1).run(
                [sys.executable, "-c", "import pathlib,sys;pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())", actual],
                input_text=text)
            self.assertEqual(actual.read_bytes(), text.encode("utf-8"))

    def test_qwen_resident_reuses_matching_reference_and_publishes_valid_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reference, output = root / "reference.wav", root / "output.wav"
            tone(reference)
            response = reference.read_bytes()
            bodies = []
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass
                def do_POST(self):
                    bodies.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(response)))
                    self.end_headers()
                    self.wfile.write(response)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                voice = {"name": "ls-nar", "text": "这是准确的参考原文。"}
                metadata = {"version": 1, "port": server.server_port, "pid": 4321,
                            "voices": {hashlib.sha256(response).hexdigest(): voice}}
                (root / "qwen-resident.json").write_text(json.dumps(metadata), encoding="utf-8")
                with patch.dict(os.environ, {"AIREAD_ROOT": str(root), "AIREAD_DATA": str(root)}), \
                     patch.object(engine.os, "readlink", return_value=str(root / "studio/qwen-cpu/build/tts-server")):
                    engine._qwen(engine._Runner(lambda *args: None, 1), {}, {"seed": 17},
                                 "保持平静地说完。", output, (reference, voice["text"]), root, 0)
                self.assertEqual(output.read_bytes(), response)
                self.assertEqual(bodies[0][0], "/v1/audio/speech")
                self.assertEqual(bodies[0][1]["input"], "保持平静地说完。")
                self.assertEqual(bodies[0][1]["voice"], "ls-nar")
                self.assertEqual(bodies[0][1]["model"], "airead-qwen3-base")
                self.assertFalse(list(root.glob("*.part")))
            finally:
                server.shutdown()
                server.server_close()

    def test_qwen_resident_failure_does_not_retry_native_or_publish_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reference, output = root / "reference.wav", root / "output.wav"
            tone(reference)
            metadata = {"version": 1, "port": 18657, "pid": 4321,
                        "voices": {hashlib.sha256(reference.read_bytes()).hexdigest():
                                   {"name": "ls-nar", "text": "准确原文。"}}}
            (root / "qwen-resident.json").write_text(json.dumps(metadata), encoding="utf-8")
            runner = engine._Runner(lambda *args: None, 1)
            calls = []
            def timeout(args, **kwargs):
                calls.append(args)
                pending = Path(json.loads(kwargs["input_text"])["output"])
                pending.write_bytes(b"partial WAV")
                raise TimeoutError("queued request timed out")
            with patch.dict(os.environ, {"AIREAD_ROOT": str(root), "AIREAD_DATA": str(root)}), \
                 patch.object(engine.os, "readlink", return_value=str(root / "studio/qwen-cpu/build/tts-server")), \
                 patch.object(runner, "run", side_effect=timeout):
                with self.assertRaisesRegex(TimeoutError, "queued request"):
                    engine._qwen(runner, {"binary": root / "must-not-start"}, {}, "正文。", output,
                                 (reference, "准确原文。"), root, 0)
                with self.assertRaisesRegex(RuntimeError, "尚未注册"):
                    engine._qwen(runner, {}, {}, "正文。", output,
                                 (reference, "另一份参考原文。"), root, 0)
            self.assertEqual(len(calls), 1)
            self.assertFalse(output.exists())
            self.assertFalse(list(root.glob("*.part")))
            with patch.dict(os.environ, {"AIREAD_ROOT": str(root), "AIREAD_DATA": str(root)}), \
                 patch.object(engine.os, "readlink", side_effect=FileNotFoundError):
                self.assertFalse(engine._qwen_resident(runner, {}, "正文。", output, (reference, "准确原文。")))

    def test_worker_loads_once_and_reuses_exact_reference(self):
        loads, generated, reads, writes = [], [], [], []
        class Config:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
            def validate(self):
                return True
        class Tts:
            def __init__(self, config):
                loads.append(config)
            def generate(self, text, config):
                generated.append((text, config))
                return types.SimpleNamespace(samples=[0.1, 0.2], sample_rate=24000)
        class Samples:
            def mean(self, axis):
                return [0.2, 0.3]
        fake_sherpa = types.SimpleNamespace(OfflineTtsConfig=Config, OfflineTtsModelConfig=Config,
            OfflineTtsZipvoiceModelConfig=Config, OfflineTts=Tts, GenerationConfig=Config, __version__="test")
        fake_sf = types.SimpleNamespace(read=lambda *args, **kwargs: (reads.append(args) or Samples(), 24000),
            write=lambda *args, **kwargs: writes.append(args))
        with tempfile.TemporaryDirectory() as folder:
            requests = [{"text": "第一句。", "reference_audio": "same.wav", "reference_text": "准确原文。",
                         "output": str(Path(folder) / "one.wav"), "result": str(Path(folder) / "one.json")},
                        {"text": "第二句。", "reference_audio": "same.wav", "reference_text": "准确原文。",
                         "output": str(Path(folder) / "two.wav"), "result": str(Path(folder) / "two.json")}]
            with patch.dict(sys.modules, {"sherpa_onnx": fake_sherpa, "soundfile": fake_sf}), \
                 patch.object(zipvoice_cpu, "model_files", return_value={}), \
                 patch.object(sys, "stdin", io.StringIO("\n".join(json.dumps(item) for item in requests))):
                zipvoice_cpu.serve(folder, 4)
            self.assertEqual((len(loads), len(generated), len(reads), len(writes)), (1, 2, 1, 2))
            self.assertEqual(generated[1][1].reference_text, "准确原文。")
            self.assertEqual(generated[1][1].num_steps, 4)
            self.assertEqual(generated[1][1].extra, {"min_char_in_sentence": "30"})
            self.assertTrue(json.loads(Path(requests[1]["result"]).read_text())["ok"])


@unittest.skipUnless(ffmpeg_binary(), "ffmpeg is not available")
class RenderIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        model = self.root / "studio/zipvoice/model"
        model.mkdir(parents=True)
        for name in ("tokens.txt", "encoder.int8.onnx", "decoder.int8.onnx", "vocos_24khz.onnx", "lexicon.txt"):
            (model / name).write_text("test")
        (model / "espeak-ng-data").mkdir()
        self.roles = [{"id": "a", "name": "甲", "voice": "温暖", "gain": 0, "pause": 200, "speed": 1},
                      {"id": "b", "name": "乙", "voice": "清亮", "gain": 0, "pause": 200, "speed": 1}]
        self.state = {"model": "zipvoice", "roles": self.roles, "lines": [
            {"id": "one", "role": "a", "text": "这是第一句完整的台词。", "direction": "平静"},
            {"id": "pause", "role": "a", "text": "……", "direction": ""},
            {"id": "two", "role": "b", "text": "这是第二句完整的台词。", "direction": "低声犹豫"}]}
        self.env = patch.dict(os.environ, {"AIREAD_ROOT": str(self.root), "AIREAD_DATA": str(self.root / "data")})
        self.env.start()
        self.addCleanup(self.env.stop)
        original_which = shutil.which
        self.which = patch.object(engine.shutil, "which", side_effect=lambda name: ffmpeg_binary_cached if name == "ffmpeg" else original_which(name))
        ffmpeg_binary_cached = ffmpeg_binary()
        self.which.start()
        self.addCleanup(self.which.stop)
        reference = self.root / "reference.wav"
        tone(reference)
        for role in self.roles:
            engine.import_anchor(role, reference, "这是参考录音的准确原文。")
        self.calls = []
        self.loads = []
        calls, loads = self.calls, self.loads
        class FakeSession:
            def __init__(self, *args):
                loads.append(True)
            def generate(self, text, anchor, output, index):
                calls.append(text)
                tone(output, 0.06 if "第一" in text else 0.45)
                return {"ok": True}
            def close(self):
                pass
        self.session = patch.object(engine, "_ZipSession", FakeSession)
        self.session.start()
        self.addCleanup(self.session.stop)

    def render(self, name, state=None):
        return engine.render(state or self.state, "chapter", None, self.root / name, lambda *args: None)

    def qc(self, name):
        return json.loads((self.root / name / "qc.json").read_text(encoding="utf-8"))

    def test_loudness_cache_directions_replay_and_punctuation(self):
        result = self.render("first")
        self.assertEqual((len(self.calls), len(self.loads)), (2, 1))
        self.assertLess(abs(result["integratedLufs"] + 18), 0.4)
        self.assertLessEqual(result["truePeakDbtp"], -1.5)
        cues = self.qc("first")["cues"]
        self.assertTrue(cues[1]["pauseOnly"])
        self.assertGreaterEqual(cues[1]["end"] - cues[1]["start"], 0.44)
        self.assertLess(abs(cues[0]["integratedLufs"] - cues[2]["integratedLufs"]), 0.4)
        self.assertLess(cues[2]["tempo"], 1)
        self.assertTrue((self.root / "first" / cues[0]["audio"]).is_file())
        reused = self.render("second")
        self.assertEqual(reused["cacheHits"], 2)
        self.assertEqual(len(self.calls), 2)
        edited = copy.deepcopy(self.state)
        edited["lines"][0]["direction"] = "急切催促"
        result = self.render("edited", edited)
        self.assertEqual(result["cacheHits"], 1)
        self.assertEqual(len(self.calls), 3)

    def test_point_nine_lu_residual_keeps_rendering_and_verified_cache(self):
        measure = engine._measure
        attempts = []

        def slightly_low(runner, ffmpeg, inputs, temp, name, *args, **kwargs):
            actual = measure(runner, ffmpeg, inputs, temp, name, *args, **kwargs)
            if name.startswith("cue-0-output-"):
                attempts.append(name)
                return dict(actual, input_i=-18.9)
            return actual

        with patch.object(engine, "_measure", side_effect=slightly_low):
            first = self.render("point-nine-residual")
        cues = self.qc("point-nine-residual")["cues"]
        self.assertGreaterEqual(len(attempts), 2)
        self.assertAlmostEqual(cues[0]["integratedLufs"], -18.9)
        self.assertEqual([cue["lineId"] for cue in cues], ["one", "pause", "two"])
        self.assertIn("这是第二句完整的台词。", self.calls)
        self.assertLess(abs(first["integratedLufs"] + 18), 0.5)
        self.assertLessEqual(first["truePeakDbtp"], engine.TRUE_PEAK_DBTP)
        self.assertTrue((self.root / "point-nine-residual/audio.mp3").is_file())

        generated = len(self.calls)
        with patch.object(engine, "_measure", side_effect=slightly_low):
            second = self.render("point-nine-cache")
        self.assertEqual(len(self.calls), generated)
        self.assertEqual(second["cacheHits"], 2)
        self.assertLess(abs(second["integratedLufs"] + 18), 0.5)
        self.assertLessEqual(second["truePeakDbtp"], engine.TRUE_PEAK_DBTP)

    def test_manual_db_adjustments_survive_normalization(self):
        state = copy.deepcopy(self.state)
        state["roles"][1]["gain"] = 6
        result = self.render("gain", state)
        cues = self.qc("gain")["cues"]
        self.assertTrue(result["manualGainPreserved"])
        self.assertAlmostEqual(cues[2]["integratedLufs"] - cues[0]["integratedLufs"], 6, delta=0.4)
        self.assertLessEqual(result["truePeakDbtp"], -1.5)

    def test_master_recovers_loudness_after_codec_peak_attenuation(self):
        self.render("before-master-recovery")
        original = self.qc("before-master-recovery")["cues"]
        measure = engine._measure
        measured_stages = []

        def codec_overshoot(runner, ffmpeg, inputs, temp, name, *args, **kwargs):
            actual = measure(runner, ffmpeg, inputs, temp, name, *args, **kwargs)
            measured_stages.append(name)
            # Simulate a codec peak that forces the existing post-limit gain
            # below the allowed LUFS range. Recovery is measured by real ffmpeg.
            if name == "encoded":
                return dict(actual, input_tp=1.0)
            return actual

        with patch.object(engine, "_measure", side_effect=codec_overshoot):
            result = self.render("master-recovery")
        self.assertTrue(any(name.startswith("encoded-relimited-") for name in measured_stages))
        self.assertLessEqual(abs(result["integratedLufs"] + 18), 0.5)
        self.assertLessEqual(result["truePeakDbtp"], -1.5)
        recovered = self.qc("master-recovery")["cues"]
        self.assertEqual([cue.get("sha256") for cue in original],
                         [cue.get("sha256") for cue in recovered])
        self.assertEqual(result["cacheHits"], 2)
        self.assertEqual(len(self.calls), 2)

    def test_failed_master_recovery_is_bounded_and_does_not_publish(self):
        measure = engine._measure
        recovery_stages = []

        def unattainable_levels(runner, ffmpeg, inputs, temp, name, *args, **kwargs):
            actual = measure(runner, ffmpeg, inputs, temp, name, *args, **kwargs)
            if name.startswith("encoded"):
                if name.startswith("encoded-relimited-"):
                    recovery_stages.append(name)
                return dict(actual, input_i=-21.0, input_tp=-2.0)
            return actual

        with patch.object(engine, "_measure", side_effect=unattainable_levels):
            with self.assertRaisesRegex(ValueError, "loudness consistency"):
                self.render("unattainable-master")
        self.assertEqual(len(recovery_stages), 3)
        self.assertFalse((self.root / "unattainable-master/audio.mp3").exists())

    def test_punctuation_only_line_is_a_real_silent_pause(self):
        state = copy.deepcopy(self.state)
        state["lines"] = [state["lines"][1]]
        result = self.render("pause", state)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(result["duration"], 0.25)
        self.assertIsNone(result["integratedLufs"])
        self.assertTrue((self.root / "pause/audio.mp3").is_file())

    def test_failure_does_not_publish_partial_audio(self):
        with patch.object(engine, "_measure", side_effect=RuntimeError("bad audio")):
            with self.assertRaisesRegex(RuntimeError, "bad audio"):
                self.render("failed")
        self.assertFalse((self.root / "failed/audio.mp3").exists())

    def install_qwen(self, role):
        folder = self.root / "studio/qwen-cpu"
        for name in ("build/qwen-tts", "models/qwen-talker-1.7b-base-Q4_K_M.gguf", "models/qwen-tokenizer-12hz-Q8_0.gguf"):
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test")
        anchor = engine._load_anchor(role)
        marker = engine._cache_dir() / engine._identity(role)[0] / "qwen3.json"
        marker.write_text(json.dumps({"version": 1, "sha256": hashlib.sha256(anchor[0].read_bytes()).hexdigest()}))
        return marker

    def test_qwen_designs_unregistered_secondary_and_never_reuses_zipvoice_audio(self):
        self.render("old")
        old = self.qc("old")["cues"]
        marker = self.install_qwen(self.roles[0])
        design = self.root / "studio/qwen-cpu/models/qwen-talker-1.7b-voicedesign-Q4_K_M.gguf"
        design.write_text("test")
        shutil.rmtree(self.root / "studio/zipvoice/model")
        self.assertTrue(engine._qwen_voice(self.roles[0], engine._load_anchor(self.roles[0])))
        state = copy.deepcopy(self.state)
        state["model"] = "qwen3"
        native_calls, designs = [], []
        original_run = engine._Runner.run
        def run(runner, args, *rest, **kwargs):
            if str(args[0]) == str(self.root / "studio/qwen-cpu/build/qwen-tts"):
                self.assertIn("--instruct", args)
                self.assertEqual(args[args.index("--device") + 1], "CPU")
                self.assertIn(self.roles[1]["voice"], args[args.index("--instruct") + 1])
                designs.append(kwargs["input_text"].strip())
                tone(Path(args[args.index("-o") + 1]), 0.13)
            else:
                return original_run(runner, args, *rest, **kwargs)
        def native(runner, files, role, text, output, anchor, temp, index):
            native_calls.append(text)
            tone(output, 0.15)
        with patch.object(engine, "_qwen", side_effect=native), \
             patch.object(engine._Runner, "run", new=run), \
             patch.object(engine, "_ZipSession", side_effect=AssertionError("Qwen must not start ZipVoice")), \
             patch.object(engine, "_breeze", side_effect=AssertionError("Qwen must not start Breeze")), \
             patch.object(engine, "_qwen_trim_edges", wraps=engine._qwen_trim_edges) as trim_edges:
            result = self.render("all-qwen", state)
            self.assertEqual(trim_edges.call_count, 2)
            cached = self.render("same-qwen", state)
        cues = self.qc("all-qwen")["cues"]
        self.assertEqual(result["cacheHits"], 0)
        self.assertEqual(cached["cacheHits"], 2)
        self.assertEqual((len(native_calls), len(self.calls)), (2, 2))
        self.assertEqual(designs, ["我听见了。你慢慢说，我在这里听着。"])
        self.assertEqual(cues[0]["renderer"], "qwen3")
        self.assertEqual(cues[2]["renderer"], "qwen3")
        self.assertNotEqual(cues[2]["key"], old[2]["key"])
        self.assertEqual(self.qc("old")["cues"], old)
        self.assertTrue(engine._qwen_voice(self.roles[1], engine._load_anchor(self.roles[1])))
        self.assertTrue((engine._cache_dir() / engine._identity(self.roles[1])[0] / "sample.mp3").is_file())
        design.unlink()
        marker.write_text(json.dumps({"version": 1, "sha256": "stale"}))
        with self.assertRaisesRegex(RuntimeError, "声线设计模型尚未安装"):
            self.render("missing-design", state)
        self.assertFalse((self.root / "missing-design/audio.mp3").exists())

    def test_qwen_reviewed_take_and_session_lifetime(self):
        self.install_qwen(self.roles[0])
        self.install_qwen(self.roles[1])
        state = copy.deepcopy(self.state)
        state["model"] = "qwen3"
        state["lines"] = [dict(state["lines"][2], id="b-first", text="配角先说。"),
                          state["lines"][0], dict(state["lines"][2], id="b-last", text="配角随后回答。")]
        events = []
        def native(runner, files, role, text, output, anchor, temp, index):
            events.append("qwen")
            tone(output, 0.1)
        with patch.object(engine, "_ZipSession", side_effect=AssertionError("No ZipVoice session")), \
             patch.object(engine, "_qwen", side_effect=native):
            self.render("sequential", state)
        self.assertEqual(events, ["qwen", "qwen", "qwen"])
        take = engine._cache_dir().parent / "reviewed-takes" / (
            engine.reviewed_key(self.roles[0], state["lines"][1]["text"], state["lines"][1]["direction"], "qwen3") + ".wav")
        take.parent.mkdir()
        tone(take, 0.17)
        with patch.object(engine, "_qwen", side_effect=AssertionError("reviewed speech must be reused")):
            self.render("reviewed", state)
        self.assertTrue(self.qc("reviewed")["cues"][1]["reviewedTake"])

    def register_qwen_character(self):
        self.install_qwen(self.roles[0])
        design = self.root / "studio/qwen-cpu/models/qwen-talker-1.7b-voicedesign-Q4_K_M.gguf"
        design.write_text("test")
        registration = {"version": 1, "roles": {"a": {"name": self.roles[0]["name"], "sample": "这是新声线的参考原文。"}}}
        (self.root / "data/qwen-cast.json").write_text(json.dumps(registration), encoding="utf-8")

    def test_registered_qwen_profile_edit_designs_a_new_voice_and_sample(self):
        self.register_qwen_character()
        state = copy.deepcopy(self.state)
        state["model"] = "qwen3"
        state["lines"] = state["lines"][:1]
        state["roles"][0].update(voice="平静的中年男声", traits="自然朗读")
        role = state["roles"][0]
        self.assertIsNone(engine._load_anchor(role))
        native_calls, designs = [], []
        original_run = engine._Runner.run
        def run(runner, args, *rest, **kwargs):
            if str(args[0]) == str(self.root / "studio/qwen-cpu/build/qwen-tts"):
                self.assertIn("--instruct", args)
                prompt = args[args.index("--instruct") + 1]
                self.assertIn(role["voice"], prompt)
                self.assertIn(role["traits"], prompt)
                designs.append(kwargs["input_text"])
                tone(Path(args[args.index("-o") + 1]), 0.13)
            else:
                return original_run(runner, args, *rest, **kwargs)
        def native(runner, files, role, text, output, anchor, temp, index):
            native_calls.append(anchor[1])
            tone(output, 0.17)
        with patch.object(engine._Runner, "run", new=run), patch.object(engine, "_qwen", side_effect=native), \
             patch.object(engine, "_breeze", side_effect=AssertionError("Qwen character must retain Qwen rendering")):
            self.render("new-profile", state)
            self.render("same-profile", state)
        self.assertEqual(designs, ["这是新声线的参考原文。\n"])
        self.assertEqual(native_calls, ["这是新声线的参考原文。"])
        self.assertTrue(engine._qwen_voice(role, engine._load_anchor(role)))
        self.assertTrue((engine._cache_dir() / engine._identity(role)[0] / "sample.mp3").is_file())
        self.assertEqual(self.qc("new-profile")["cues"][0]["renderer"], "qwen3")
        self.assertIsNone(engine.qwen_cast_role(dict(role, name="名字不匹配")))

    def test_live_qwen_resident_defers_redesign_of_registered_character(self):
        self.register_qwen_character()
        state = copy.deepcopy(self.state)
        state["model"] = "qwen3"
        state["roles"][0]["voice"] = "修改后的另一种声线"
        with patch.object(engine, "_qwen_resident_info", return_value={"pid": 4321}), \
             patch.object(engine._Runner, "run", side_effect=AssertionError("No second model may start")):
            with self.assertRaisesRegex(RuntimeError, "正在录制章节"):
                self.render("deferred-profile", state)
        self.assertIsNone(engine._load_anchor(state["roles"][0]))
        self.assertFalse((self.root / "deferred-profile/audio.mp3").exists())


if __name__ == "__main__":
    unittest.main()
