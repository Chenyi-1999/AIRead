"""Adapter regressions without loading multi-gigabyte models."""
from pathlib import Path
import os
import tempfile
import threading
import subprocess
import sys
import unittest
from unittest.mock import patch
import wave

from studio.desktop_tts import BASE, DESIGN, CODEC, DesktopTTS, DesktopTTSCancelled
from studio import device_policy


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.models = self.root / "models"
        self.native = self.root / "runtime/qwen"
        self.models.mkdir()
        self.native.mkdir(parents=True)
        for name in (BASE, DESIGN, CODEC):
            (self.models / name).write_bytes(b"GGUF" + bytes(20))
        for name in ("qwen-tts.exe", "ggml.dll", "ggml-base.dll", "ggml-cpu-x64.dll"):
            (self.native / name).write_bytes(b"test")
        self.tts = DesktopTTS(self.models, runtime_dir=self.native, device="cpu")
        self.output = self.root / "中文目录/voice.wav"

    def produce(self, command, text, log, cancel):
        self.command = command
        self.text = text
        if "--ref-text" in command:
            self.transcript = Path(command[command.index("--ref-text") + 1]).read_text(encoding="utf-8")
        with wave.open(command[command.index("-o") + 1], "wb") as audio:
            audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(4800))

    def test_design_uses_profile_and_real_cli_contract(self):
        with patch.object(self.tts, "_run", side_effect=self.produce):
            self.assertEqual(self.tts.synthesize("你好。", self.output, direction="沉稳男声"), self.output)
        self.assertEqual(self.command[self.command.index("--model") + 1], str(self.models / DESIGN))
        self.assertEqual(self.command[self.command.index("--instruct") + 1], "沉稳男声")
        self.assertEqual(self.command[self.command.index("--device") + 1], "CPU")
        self.assertEqual(self.text, "你好。")
        self.assertFalse(list(self.output.parent.glob(".qwen-*")))

    def test_auto_device_routes_this_model_only_without_rewriting_preferences(self):
        self.tts.device = "auto"
        with patch.object(self.tts, "_run", side_effect=self.produce), \
                patch("studio.desktop_tts.device_policy.runtime_device", return_value="cpu") as choose:
            self.tts.synthesize("你好。", self.output, direction="沉稳男声")
            choose.assert_called_once_with("qwen3", "auto")
        self.assertEqual(self.command[self.command.index("--device") + 1], "CPU")
        self.assertEqual(self.tts.device, "auto")

    def test_clone_carries_exact_transcript_without_design_flag(self):
        reference = self.root / "参考.wav"
        reference.write_bytes(b"reference")
        with patch.object(self.tts, "_run", side_effect=self.produce):
            self.tts.synthesize("目标", self.output, reference=(reference, "准确参考。"))
        self.assertIn(str(self.models / BASE), self.command)
        self.assertNotIn("--instruct", self.command)
        self.assertEqual(self.transcript, "准确参考。")

    def test_cancel_keeps_previous_output_and_removes_pending(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        event = threading.Event()
        def produce_then_cancel(*args):
            self.produce(*args)
            event.set()
        with patch.object(self.tts, "_run", side_effect=produce_then_cancel):
            with self.assertRaises(DesktopTTSCancelled):
                self.tts.synthesize("目标", self.output, direction="male", cancel=event)
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertFalse(list(self.output.parent.glob(".qwen-*")))

    def test_failed_native_keeps_previous_output(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        with patch.object(self.tts, "_run", side_effect=RuntimeError("native failed")):
            with self.assertRaisesRegex(RuntimeError, "native failed"):
                self.tts.synthesize("目标", self.output, direction="male")
        self.assertEqual(self.output.read_bytes(), b"previous")

    def test_invalid_output_is_never_published(self):
        with patch.object(self.tts, "_run"):
            with self.assertRaisesRegex(RuntimeError, "输出损坏"):
                self.tts.synthesize("目标", self.output, direction="male")
        self.assertFalse(self.output.exists())

    def test_no_model_download_or_legacy_engine_fallback(self):
        with self.assertRaisesRegex(RuntimeError, "仅支持"):
            self.tts.ensure_ready("q4")
        (self.models / BASE).unlink()
        self.assertFalse(self.tts.status()["ready"])
        with self.assertRaisesRegex(RuntimeError, BASE):
            self.tts.ensure_ready()

    def test_reference_transcript_is_required(self):
        reference = self.root / "ref.wav"
        reference.write_bytes(b"audio")
        with self.assertRaisesRegex(ValueError, "准确文本"):
            self.tts.synthesize("目标", self.output, reference=reference)

    def test_environment_device_and_serializable_fingerprint(self):
        import json
        with patch.dict(os.environ, {"AIREAD_DEVICE": "cuda"}):
            native = DesktopTTS(self.models, runtime_dir=self.native)
        self.assertEqual(native.device, "cuda")
        json.dumps(native.fingerprint())

    def test_cancel_reaps_real_child(self):
        event = threading.Event()
        timer = threading.Timer(0.3, event.set)
        timer.start()
        self.addCleanup(timer.cancel)
        children = []
        native_popen = subprocess.Popen
        def record_child(*args, **kwargs):
            child = native_popen(*args, **kwargs)
            children.append(child)
            return child
        with patch("studio.desktop_tts.subprocess.Popen", side_effect=record_child):
            with self.assertRaises(DesktopTTSCancelled):
                self.tts._run([sys.executable, "-c", "import time; time.sleep(60)"],
                              "中文", self.root / "cancel.log", event)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll())

    def test_device_is_observed_and_failed_cuda_clears_stale_state(self):
        self.tts.device = "cuda"
        self.tts.last_device = "CUDA0"
        with self.assertRaisesRegex(RuntimeError, "CUDA 合成失败"):
            self.tts._run([sys.executable, "-c", "import sys; sys.exit(2)"],
                          "text", self.root / "cuda.log", None)
        self.assertIsNone(self.tts.last_device)

    def test_auto_retries_only_a_failing_cuda_process_in_a_fresh_folder(self):
        self.tts.device = "auto"
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        commands = []
        original = self.tts._run

        def run(command, text, log, cancel):
            commands.append(command)
            self.assertEqual(self.output.read_bytes(), b"previous")
            self.assertEqual(text, "没关系。")
            if len(commands) == 1:
                Path(command[command.index("-o") + 1]).write_bytes(b"truncated")
                original([sys.executable, "-c", "import sys; sys.stderr.write('CUDA error: out of memory');sys.exit(2)"],
                         text, log, cancel)
            else:
                self.produce(command, text, log, cancel)

        with patch.object(device_policy, "runtime_device", return_value="auto"), \
                patch.object(self.tts, "_run", side_effect=run):
            self.tts.synthesize("没关系。", self.output, direction="平静")
        first, second = commands
        self.assertNotIn("--device", first)
        self.assertEqual(second[second.index("--device") + 1], "CPU")
        self.assertNotEqual(first[first.index("-o") + 1], second[second.index("-o") + 1])
        for flag in ("--seed", "--model", "--instruct"):
            self.assertEqual(first[first.index(flag) + 1], second[second.index(flag) + 1])
        self.assertEqual(self.output.read_bytes()[:4], b"RIFF")
        self.assertFalse(list(self.output.parent.glob(".qwen-*")))

    def test_cancel_during_cuda_failure_prevents_starting_a_second_child(self):
        self.tts.device = "auto"
        cancelled = threading.Event()
        def stop(*args):
            cancelled.set()
            raise device_policy.CudaMemoryError()
        with patch.object(device_policy, "runtime_device", return_value="auto"), \
                patch.object(self.tts, "_run", side_effect=stop) as child, self.assertRaises(DesktopTTSCancelled):
            self.tts.synthesize("停止。", self.output, direction="平静", cancel=cancelled)
        self.assertEqual(child.call_count, 1)
        self.assertFalse(self.output.exists())

    def test_forced_cuda_refuses_cpu_result(self):
        self.tts.device = "cuda"
        with self.assertRaisesRegex(RuntimeError, "未被原生运行时确认"):
            self.tts._run([sys.executable, "-c", "import sys; sys.stderr.write('[Load] Talker backend: CPU\\n')"],
                          "text", self.root / "fallback.log", None)
        self.assertEqual(self.tts.last_device, "CPU")


if __name__ == "__main__":
    unittest.main()
