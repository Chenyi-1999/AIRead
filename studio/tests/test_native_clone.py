"""Optional clone contract and immutable comparison-job regressions."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
import wave

from studio import engine, server
from studio.desktop_render import DesktopRenderer
from studio.native_clone import NativeCloneTTS, emotion_vector
from studio.tests.test_desktop_render import FakeTTS, ffmpeg


class NativeCloneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"AIREAD_ROOT": str(self.root), "AIREAD_DATA": str(self.data),
                                "AIREAD_DEVICE": "cuda"}).start()
        self.role = {"id": "narrator", "name": "旁白", "voice": "原声", "traits": "沉稳",
                     "gender": "男", "speed": 1, "gain": 0, "pause": 100, "seed": 42, "color": "#aaa"}
        self.lines = [{"id": "l1", "role": "narrator", "text": "他忽然拔剑刺向对方！", "direction": "紧张有力"},
                      {"id": "l2", "role": "narrator", "text": "小心！快躲开！", "direction": "急促"}]
        self.state = {"rev": 0, "title": "测试", "chapter": "第一章", "model": "qwen3",
                      "roles": [self.role], "lines": self.lines}
        self.tts = FakeTTS()
        self.renderer = DesktopRenderer(self.root, self.data, tts=self.tts, native=FakeTTS())

    def anchor(self, text="这是准确的原声文本。"):
        sample = self.data / "source.wav"
        FakeTTS().synthesize(text, sample)
        identity = engine.import_anchor(self.role, sample, text)
        marker = self.data / "voice-anchors" / identity / "qwen3.json"
        marker.write_text(json.dumps({"version": 1, "sha256": hashlib.sha256(sample.read_bytes()).hexdigest()}), encoding="utf-8")
        return engine._load_anchor(self.role)

    def studio(self):
        studio = server.Studio(self.data, self.root, renderer=self.renderer, start_worker=False, desktop_mode=True)
        studio.desktop_renderer = self.renderer
        studio.store["state"] = copy.deepcopy(self.state)
        return studio

    def test_model_validation_is_desktop_only_and_reference_approval_is_shared(self):
        anchor = self.anchor()
        studio = self.studio()
        row = studio.voice_review()["roles"][0]
        studio.confirm_voice({"rev": 0, "roleId": "narrator", "sampleToken": row["sampleToken"]})
        for model in engine.NATIVE_CLONE_MODELS:
            value = dict(self.state, model=model)
            self.assertEqual(server.validate_state(value, desktop_mode=True)["model"], model)
            with self.assertRaises(server.APIError):
                server.validate_state(value, desktop_mode=False)
            studio.store["state"]["model"] = model
            review = studio.voice_review()
            self.assertEqual(review["pendingCount"], 0)
            self.assertEqual(review["roles"][0]["sampleToken"], row["sampleToken"])
            self.assertEqual(studio.review_audio(review["roles"][0]["sampleUrl"]), anchor[0])

    def test_comparison_snapshots_full_context_without_state_or_approval_mutation(self):
        self.anchor()
        studio = self.studio()
        previous = copy.deepcopy(studio.store["state"])
        with patch.object(studio, "models", return_value=[{"id": "indextts25", "available": True}]):
            job_id = studio.create_job({"kind": "line", "rev": 0, "lineId": "l2", "modelOverride": "indextts25"})["id"]
        job = studio.store["jobs"][-1]
        self.assertEqual(job["snapshot"]["lines"], self.lines)
        self.assertEqual(job["snapshot"]["model"], "indextts25")
        self.assertEqual(studio.store["state"], previous)
        self.assertEqual(studio.store["voiceApprovals"], {})
        self.assertTrue(job["comparison"])
        self.assertEqual(studio.jobs()["jobs"][0]["model"], "indextts25")
        # A newly imported transcript is a different reference even if the WAV
        # bytes happen to match. It must fail before inference.
        self.anchor("替换后的文本。")
        studio._render(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertIn("参考声线已改变", job["error"])
        self.assertEqual(self.renderer.native.calls, [])

    def test_override_rejects_remote_chapter_unknown_and_missing_reference(self):
        studio = self.studio()
        payload = {"kind": "line", "rev": 0, "lineId": "l1", "modelOverride": "qwen3"}
        with self.assertRaisesRegex(server.APIError, "原 Qwen 参考音"):
            studio.create_job(payload)
        for update in ({"kind": "chapter"}, {"modelOverride": "q8"}, {"modelOverride": None}):
            with self.assertRaises(server.APIError):
                studio.create_job(dict(payload, **update))
        studio.desktop_mode = False
        with self.assertRaises(server.APIError):
            studio.create_job(payload)

    def test_index_vectors_follow_pinned_order_and_stay_bounded(self):
        for phase in engine.scene_prosody.SETTINGS:
            weights = list(map(float, emotion_vector("愤怒悲伤恐惧惊讶", phase).split(",")))
            self.assertEqual(len(weights), 8)
            self.assertTrue(all(0 <= value <= .8 for value in weights))
            self.assertLessEqual(sum(weights), .801)
        sad = list(map(float, emotion_vector("悲伤哽咽", "plain").split(",")))
        self.assertGreater(sad[2], sad[1])

    def test_cpu_cuda_sampling_warning_is_not_evidence_of_cuda_inference(self):
        from studio.native_clone import observed_device
        detail = ("load_backend: loaded CUDA backend\n"
                  "[TIMING] index_tts2.gpt.weights.buffer_name CPU\n"
                  "[warning] using default Torch RNG: backend is not CUDA")
        self.assertEqual(observed_device(detail, "cpu"), "CPU")
        self.assertEqual(observed_device(detail, "best"), "CPU")
        self.assertIsNone(observed_device("load_backend: loaded CUDA backend", "best"))
        self.assertEqual(observed_device(detail + "\n[TIMING] gpt.weights.buffer_name CUDA0", "cuda"), "CUDA0")

    def test_native_failure_preserves_existing_output_and_never_retries(self):
        anchor = self.anchor()
        native = NativeCloneTTS(self.root, device="cuda")
        target = self.data / "keep.wav"
        target.write_bytes(b"previous-output")
        with patch.object(native, "paths", return_value=(self.root / "audiocpp_cli.exe", self.root / "weights.gguf")), patch.object(native, "_run", side_effect=RuntimeError("CUDA out of memory")) as child:
            with self.assertRaisesRegex(RuntimeError, "out of memory"):
                native.synthesize("这是台词。", target, role=self.role, model="indextts2",
                                  reference=anchor[0], reference_text=anchor[1])
        self.assertEqual(child.call_count, 1)
        self.assertEqual(target.read_bytes(), b"previous-output")
        self.assertEqual(list(self.data.glob(".native-*.wav")), [])

    def test_auto_retry_keeps_the_index_request_and_observes_cpu(self):
        native = NativeCloneTTS(self.root)
        anchor = self.anchor()
        target = self.data / "render.wav"
        target.write_bytes(b"old")
        original = native._run
        attempts = []

        def run(command, cwd, log, timeout=1800):
            self.assertEqual(target.read_bytes(), b"old")
            if "--request-sequence" not in command:
                FakeTTS().synthesize("test", Path(command[-1]))
                return
            request = Path(command[command.index("--request-sequence") + 1])
            attempts.append((command[command.index("--backend") + 1], request, request.read_bytes()))
            if len(attempts) == 1:
                (request.parent / "cue.wav").write_bytes(b"truncated")
                original([sys.executable, "-c", "print('cudaMalloc failed: out of memory');raise SystemExit(1)",
                          "--request-sequence"], cwd, log)
            self.assertFalse(attempts[0][1].exists())
            Path(log).write_text("weights.buffer_name CPU", encoding="utf-8")
            FakeTTS().synthesize("test", request.parent / "cue.wav")

        with patch("studio.native_clone.device_policy.runtime_device", return_value="auto"), \
                patch.object(native, "paths", return_value=(self.root / "cli.exe", self.root / "index.gguf")), \
                patch.object(engine, "ffmpeg_binary", return_value="ffmpeg"), patch.object(native, "_run", side_effect=run):
            result = native.synthesize("别回头。", target, role=self.role, model="indextts25",
                                       reference=anchor[0], reference_text=anchor[1])
        self.assertEqual([it[0] for it in attempts], ["best", "cpu"])
        self.assertEqual(attempts[0][2], attempts[1][2])
        self.assertEqual(native.last_device, "CPU")
        self.assertEqual(native.device, "auto")
        self.assertEqual(result.read_bytes()[:4], b"RIFF")
        self.assertFalse(list(self.data.glob("native-clone-*")))

    def test_native_missing_anchor_never_designs_a_voice(self):
        state = dict(self.state, model="indextts2")
        with patch.object(engine, "ffmpeg_binary", return_value="unused-ffmpeg"), patch.object(engine, "_rubberband_available", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Qwen3"):
                self.renderer(state, "line", "l1", self.data / "missing", lambda *args: None)
        self.assertEqual(self.tts.calls, [])
        self.assertEqual(self.renderer.native.calls, [])

    def test_child_timeout_kills_and_waits_for_process(self):
        native = NativeCloneTTS(self.root)
        process = MagicMock()
        process.poll.return_value = None
        with patch("studio.native_clone.subprocess.Popen", return_value=process), \
                patch("studio.child_lifetime.guard_child", return_value=lambda: None), \
                patch("studio.native_clone.time.monotonic", side_effect=[0, 1801]):
            with self.assertRaisesRegex(RuntimeError, "超时"):
                native._run(["fake.exe"], self.root, self.root / "timeout.log")
        process.kill.assert_called_once()
        process.wait.assert_called_once_with(timeout=10)

    @unittest.skipUnless(os.name == "nt", "Windows native runtime temp root")
    def test_child_extracts_assets_under_the_selected_data_directory(self):
        log = self.root / "native-test.log"
        NativeCloneTTS(self.root)._run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
                                       self.root, log, timeout=30)
        self.assertEqual(Path(log.read_text().strip()), self.data / "native-cache")

    def test_qwen_and_optional_workspaces_serialize_gpu_synthesis(self):
        other = DesktopRenderer(self.root, self.data)
        counts = {"active": 0, "peak": 0}
        gate = threading.Barrier(2)
        guard = threading.Lock()
        class Adapter:
            def synthesize(self):
                with guard:
                    counts["active"] += 1
                    counts["peak"] = max(counts["peak"], counts["active"])
                time.sleep(.02)
                with guard:
                    counts["active"] -= 1
        def run(renderer):
            gate.wait(timeout=2)
            renderer._synthesize(Adapter())
        threads = [threading.Thread(target=run, args=(renderer,)) for renderer in (self.renderer, other)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(counts, {"active": 0, "peak": 1})

    def test_target_chapter_comparison_does_not_materialize_or_select(self):
        self.anchor()
        manifest = {"id": "book", "title": "测试", "model": "qwen3", "roles": [self.role],
                    "chapters": [{"id": "c1", "name": "第一章", "text": "原文", "lines": self.lines}]}
        (self.data / "library-book.json").write_text(json.dumps(manifest), encoding="utf-8")
        studio = self.studio()
        previous = copy.deepcopy(studio.store["library"])
        with patch.object(studio, "models", return_value=[{"id": "qwen3", "available": True}]):
            studio.create_job({"kind": "line", "rev": 0, "lineId": "l1", "modelOverride": "qwen3"},
                              target_chapter_id="c1")
        self.assertEqual(studio.store["library"], previous)
        self.assertIsNone(studio.store["library"]["activeChapterId"])
        self.assertEqual(studio.store["jobs"][-1]["chapterId"], "c1")

    @unittest.skipUnless(ffmpeg(), "FFmpeg is unavailable")
    def test_native_beat_render_reuses_exact_reference_and_cache_then_comparison_is_fresh(self):
        anchor = self.anchor()
        before = {p.name: p.read_bytes() for p in anchor[0].parent.iterdir()}
        state = dict(self.state, model="indextts2")
        with patch.dict(os.environ, {"AIREAD_FFMPEG": ffmpeg()}):
            result = self.renderer(state, "line", "l2", self.data / "first", lambda *args: None)
            second = self.renderer(state, "chapter", None, self.data / "chapter", lambda *args: None)
            calls = len(self.renderer.native.calls)
            state = dict(state, comparisonReferences=self.studio()._comparison_references(state, [self.lines[1]]))
            self.renderer(state, "line", "l2", self.data / "comparison", lambda *args: None)
        self.assertEqual(len(self.renderer.native.calls), calls + 1)
        self.assertEqual(self.tts.calls, [])
        self.assertGreater(second["cacheHits"], 0)
        self.assertLessEqual(abs(result["integratedLufs"] + 18), .5)
        kwargs = self.renderer.native.calls[0][1]
        self.assertEqual(kwargs["reference"], anchor[0])
        self.assertEqual(kwargs["reference_text"], anchor[1])
        self.assertEqual(kwargs["performance"]["phase"], "urgent")
        self.assertEqual({p.name: p.read_bytes() for p in anchor[0].parent.iterdir()}, before)

    @unittest.skipUnless(ffmpeg(), "FFmpeg is unavailable")
    def test_pinned_native_cli_utf8_request_and_real_resampling(self):
        reference = self.anchor()
        native = NativeCloneTTS(self.root, device="cuda")
        exe, weights = self.root / "audiocpp_cli.exe", self.root / "weights.gguf"
        requests = []
        original = native._run
        def run(command, cwd, log, timeout=1800):
            if command[0] == str(exe):
                requests.append((command, json.loads(Path(command[command.index("--request-sequence") + 1]).read_text(encoding="utf-8"))))
                target = Path(command[command.index("--out-dir") + 1]) / "cue.wav"
                with wave.open(str(target), "wb") as audio:
                    audio.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\x00\x10\x00\xf0" * 11025)
                Path(log).write_text("CUDA0 model buffer size = 1024 MiB", encoding="utf-8")
            else:
                original(command, cwd, log, timeout)
        with patch.object(native, "paths", return_value=(exe, weights)), patch.object(native, "_run", side_effect=run), patch.object(engine, "ffmpeg_binary", return_value=ffmpeg()):
            for model in engine.NATIVE_CLONE_MODELS:
                target = self.data / (model + ".wav")
                native.synthesize("小心！", target, role=self.role, model=model, reference=reference[0],
                                  reference_text=reference[1], direction="紧迫", performance={"phase": "urgent"})
                with wave.open(str(target), "rb") as audio:
                    self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (24000, 1, 2))
        for command, items in requests:
            self.assertEqual(command[command.index("--backend") + 1], "cuda")
            self.assertEqual(items[0]["text"], "小心！")
            self.assertEqual(items[0]["seed"], 42)
            self.assertNotIn("speaking_rate", items[0])
        for _, items in requests[:2]:
            self.assertNotIn("reference_text", items[0])
            self.assertNotIn("emotion", items[0])
            self.assertFalse(items[0]["options"]["use_emotion_text"])
            self.assertEqual(items[0]["options"]["num_beams"], 1)
            self.assertEqual(len(items[0]["options"]["emotion_vector"].split(",")), 8)
        self.assertEqual(requests[2][1][0]["options"]["template_name"], "instruct")
        self.assertEqual(requests[2][1][0]["reference_text"], reference[1])
        self.assertIn("紧迫", requests[2][1][0]["options"]["instruct"])
        self.assertEqual(requests[3][0][requests[3][0].index("--family") + 1], "voxcpm1")
        self.assertEqual(requests[3][1][0]["reference_text"], reference[1])
        self.assertEqual(requests[3][1][0]["options"]["language"], "zh")
        self.assertFalse(requests[3][1][0]["options"]["retry_badcase"])
        self.assertNotIn("emotion_vector", requests[3][1][0]["options"])
        self.assertIn("voxcpm1.weight_context_mb=64", requests[3][0])
        self.assertIn("voxcpm1.audiovae_weight_context_mb=64", requests[3][0])
        self.assertEqual(native.last_device, "CUDA0")


if __name__ == "__main__":
    unittest.main()
