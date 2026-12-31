"""Device routes use conservative thresholds; no model change or driver install."""
import unittest
from unittest.mock import Mock, patch

from studio import device_policy as devices


def machine(vram=8192, free=7168, cuda="13.1", sm=86, ram=16384):
    return {"cores": 8, "ramMiB": ram, "freeRamMiB": 8000,
            "gpu": {"name": "Demo", "cuda": cuda, "index": 0, "count": 1, "totalMiB": vram,
                    "freeMiB": free, "compute": sm} if vram else None,
            "graphics": "available" if vram else "no-device"}


class Devices(unittest.TestCase):
    def test_only_explicit_cuda_oom_signals_are_typed(self):
        for detail in ("CUDA_ERROR_OUT_OF_MEMORY", "foo cudaErrorMemoryAllocation (2)",
                       "CUDA error: out of memory", "cudaMalloc failed: out of memory",
                       "ggml_cuda_buffer_type_alloc_buffer: failed to allocate 12: out of memory"):
            self.assertIsInstance(devices.inference_failure("failed", detail), devices.CudaMemoryError)
        for detail in ("CPU out of memory", "CUDA found\nout of memory", "CUDA error: invalid device",
                       "CUDA error: launch failed", "cudaMallocHost failed: out of memory",
                       "allocation failed", "bad_alloc", "CUBLAS_STATUS_ALLOC_FAILED"):
            self.assertIs(type(devices.inference_failure("failed", detail)), RuntimeError)

    def test_auto_one_retry_same_model_cooldown_and_expiry(self):
        policy = devices.AutoPlacement()
        attempt = Mock(side_effect=[devices.CudaMemoryError(), "first", "second", "other", "forced", "later"])
        with patch.object(devices, "runtime_device", side_effect=lambda model, selection: selection), \
                patch.object(devices.time, "monotonic", return_value=23) as timer:
            self.assertEqual(policy.run("a", "auto", attempt), "first")
            self.assertIn("5 分钟", policy.note)
            self.assertEqual(policy.run("a", "auto", attempt), "second")
            self.assertIn("暂用", policy.note)
            self.assertEqual(policy.run("b", "auto", attempt), "other")
            self.assertEqual(policy.note, "")
            self.assertEqual(policy.run("a", "cuda", attempt), "forced")
            timer.return_value = 324
            self.assertEqual(policy.run("a", "auto", attempt), "later")
            self.assertEqual([c.args[0] for c in attempt.call_args_list],
                             ["auto", "cpu", "cpu", "auto", "cuda", "auto"])

    def test_failed_cpu_retry_does_not_pin_and_explicit_mode_never_retries(self):
        for request, route in (("auto", "cpu"), ("cuda", "cuda"), ("cuda0", "cuda0"), ("cpu", "cpu")):
            attempt = Mock(side_effect=devices.CudaMemoryError())
            with patch.object(devices, "runtime_device", return_value=route), \
                    self.assertRaises(devices.CudaMemoryError):
                devices.AutoPlacement().run("a", request, attempt)
            attempt.assert_called_once_with(route)
        policy = devices.AutoPlacement()
        attempt = Mock(side_effect=[devices.CudaMemoryError(), ValueError("bad wav"), "new"])
        with patch.object(devices, "runtime_device", return_value="auto"):
            with self.assertRaisesRegex(ValueError, "bad wav"):
                policy.run("a", "auto", attempt)
            self.assertIn("未完成", policy.note)
            self.assertEqual(policy.run("a", "auto", attempt), "new")
            self.assertEqual([c.args[0] for c in attempt.call_args_list], ["auto", "cpu", "auto"])

    def test_reader_priority_uses_available_ram_and_leaves_a_thread_free(self):
        for cores, ram, free, threads, serial in (
            (1, 4096, 1750, 1, True), (4, 8192, 5120, 3, True),
            (12, 32768, 8700, 6, True), (16, 32768, 24000, 6, False),
            (None, None, None, 1, True),
        ):
            with self.subTest(cores=cores, ram=ram):
                actual = devices.reading_policy({"cores":cores, "ramMiB":ram, "freeRamMiB":free})
                self.assertEqual((actual["threads"], actual["serializeVoice"]), (threads, serial))
                if free and free < 3072:
                    self.assertIn("初分", actual["note"])

    def test_cpu_and_vram_bands_across_the_entire_catalog(self):
        for gib, tier, eligible in (
            (0, "cpu", ()), (2, "small", ()), (3, "small", ("voxcpm1",)),
            (4, "4", ("qwen3", "voxcpm1")), (6, "6", ("qwen3", "voxcpm1", "cosyvoice3")),
            (8, "8", tuple(devices.MODELS)), (12, "12", tuple(devices.MODELS)), (24, "12", tuple(devices.MODELS)),
        ):
            with self.subTest(gib=gib):
                report = devices.recommendations(machine(gib * 1024, max(0, gib * 1024 - 700)))
                self.assertEqual(report["tier"], tier)
                self.assertEqual({k for k, m in report["models"].items() if m["route"] == "auto"}, set(eligible))
                self.assertTrue(all(row["route"] in ("cpu", "auto") for row in report["models"].values()))

    def test_freespace_running_applications_and_low_ram_avoid_unrealistic_claims(self):
        available = devices.recommendations(machine(8192, None))
        self.assertEqual(available["models"]["indextts25"]["route"], "auto")
        occupied = devices.recommendations(machine(8192, 2800))
        self.assertEqual(occupied["models"]["indextts25"]["route"], "cpu")
        self.assertEqual(occupied["models"]["qwen3"]["route"], "auto")
        low = devices.recommendations(machine(0, 0, ram=4096))
        self.assertTrue(all(item["grade"] == "warning" for item in low["models"].values()))
        self.assertIn("系统", low["tip"])

    def test_cuda_driver_and_the_shipped_qwen_architecture_are_considered_separately(self):
        old = devices.recommendations(machine(4096, 4010, cuda="9.2", sm=61))
        self.assertTrue(all(item["route"] == "cpu" for item in old["models"].values()))
        self.assertIn("不兼容", old["tip"])
        mixed = devices.recommendations(machine(cuda="12.6"))
        self.assertEqual(mixed["models"]["qwen3"]["route"], "cpu")
        self.assertEqual(mixed["models"]["indextts25"]["route"], "auto")
        self.assertIn("12.6", mixed["models"]["qwen3"]["reason"])
        sm = devices.recommendations(machine(sm=61))
        self.assertIn("7.5", sm["models"]["qwen3"]["reason"])

    def test_explicit_selections_never_change_even_on_an_unsuitable_machine(self):
        for info in (machine(0, 0), machine(16384, 800), machine(cuda="9.2")):
            for device in ("cpu", "cuda"):
                values = devices.recommendations(info, device)
                self.assertTrue(all(row["route"] == device for row in values["models"].values()))
                if device == "cuda":
                    self.assertTrue(all(row["grade"] == "warning" for row in values["models"].values()))
                with patch.object(devices, "inspect_machine", side_effect=AssertionError("unexpected hardware read")):
                    self.assertEqual(devices.runtime_device("indextts25", device), device)

    def test_failure_to_read_driver_is_nonfatal_and_probe_results_are_cached(self):
        with patch.object(devices, "_CACHED", None), patch.object(devices, "_STAMP", 0.0), \
                patch.object(devices, "_gpu", side_effect=OSError("unavailable")) as gpu, \
                patch.object(devices, "_ram", return_value=(11520, 3467)):
            result = devices.inspect_machine()
            self.assertIsNone(result["gpu"])
            self.assertEqual(result["graphics"], "driver-error")
            self.assertEqual(result["freeRamMiB"], 3467)
            self.assertEqual(devices.recommendations(result)["models"]["qwen3"]["route"], "cpu")
            self.assertIs(devices.inspect_machine(), result)
            gpu.assert_called_once()
