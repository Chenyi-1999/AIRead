import hashlib
import io
import json
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest import mock
import zipfile

from desktop import optional_models as om


def asset(name, body, **extra):
    return dict(name=name, size=len(body), sha256=hashlib.sha256(body).hexdigest(),
                urls=["https://github.com/0xShug0/audio.cpp/releases/download/v0.9.5/" + name], **extra)


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return out.getvalue()


class OptionalModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.payloads = {}
        archives = []
        for name, files in [("bin.zip", {"audiocpp_cli.exe": b"native-exe", "ggml-cuda.dll": b"native-dll"}),
                            ("cudart.zip", {"cudart64_12.dll": b"cuda-dll"})]:
            body = zipped(files)
            self.payloads[name] = body
            archives.append(asset(name, body, members=[{k: v for k, v in asset(n, b).items() if k != "urls"}
                                                       for n, b in files.items()]))
        models = {}
        for model in om.MODEL_IDS:
            name = model + ".gguf"
            self.payloads[name] = b"GGUF-" + model.encode()
            models[model] = {"file": asset(name, self.payloads[name])}
        self.data = dict(version=1, runtime=dict(version="v0.9.5", directory="runtime/test",
                                                executable="audiocpp_cli.exe", archives=archives), models=models)
        self.manifest = self.root / "manifest.json"
        self.save_manifest()
        self.manager = om.OptionalModels(self.root, self.manifest)

    def tearDown(self):
        self.manager.close()
        with om._registry_lock:
            om._registry.pop(str(self.root.resolve()), None)
        self.temp.cleanup()

    def save_manifest(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def transfer(self, model, item, path, url):
        offset = path.stat().st_size if path.exists() else 0
        with path.open("ab") as out:
            out.write(self.payloads[item["name"]][offset:])

    def install(self, model="indextts2"):
        with mock.patch.object(self.manager, "_transfer", side_effect=self.transfer):
            self.assertTrue(self.manager.start(model))
            self.manager._thread.join(5)
        self.assertFalse(self.manager._thread.is_alive())
        self.assertTrue(self.manager.status()[model]["ready"], self.manager.status())

    def test_construct_and_poll_never_download_or_create_tree(self):
        with mock.patch.object(om, "build_opener", side_effect=AssertionError("network")):
            self.assertFalse(self.manager.directory.exists())
            self.assertEqual(set(self.manager.status()), set(om.MODEL_IDS))
            self.assertIsNone(om.runtime_paths(self.root, "indextts2"))
            self.assertIs(self.manager, om.OptionalModels(self.root, self.manifest))
            self.assertFalse(self.manager.status()["indextts2"]["ready"])

    def test_idle_poll_does_not_stat_runtime_inventory(self):
        with mock.patch.object(self.manager, "_runtime_files", side_effect=AssertionError("idle runtime scan")):
            self.assertFalse(self.manager.status()["indextts2"]["ready"])

    def test_install_shared_runtime_and_only_requested_model(self):
        self.install()
        exe, model = om.runtime_paths(self.root, "indextts2")
        self.assertEqual(exe.read_bytes(), b"native-exe")
        self.assertEqual(model.read_bytes(), self.payloads["indextts2.gguf"])
        self.assertFalse(self.manager._model_path("cosyvoice3").exists())
        self.assertEqual(self.manager.status()["indextts2"]["progress"], 1)
        missing = self.manager.status()["cosyvoice3"]
        self.assertTrue(missing["runtime_ready"])
        self.assertGreater(missing["done"], 0)
        self.assertEqual(missing["weight_bytes"], 0)
        self.assertEqual(missing["weight_total_bytes"], len(self.payloads["cosyvoice3.gguf"]))
        path = self.manager._model_path("cosyvoice3")
        path.parent.mkdir(exist_ok=True)
        path.with_name(path.name + ".part").write_bytes(self.payloads["cosyvoice3.gguf"][:7])
        self.assertEqual(self.manager.status()["cosyvoice3"]["weight_bytes"], 7)
        with mock.patch.object(self.manager, "_install_runtime", side_effect=AssertionError("runtime downloaded twice")):
            self.install("cosyvoice3")
        self.assertIsNotNone(om.runtime_paths(self.root, "cosyvoice3"))

    def test_restart_rehashes_files_and_detects_corruption(self):
        self.install()
        exe, _ = om.runtime_paths(self.root, "indextts2")
        exe.write_bytes(b"corruption")
        self.assertIsNone(om.runtime_paths(self.root, "indextts2"))
        with om._registry_lock:
            om._registry.pop(str(self.root.resolve()))
        with mock.patch.object(om, "build_opener", side_effect=AssertionError("startup network")):
            restarted = om.OptionalModels(self.root, self.manifest)
            restarted._thread.join(5)
            self.assertFalse(restarted.status()["indextts2"]["ready"])
            self.assertIsNone(om.runtime_paths(self.root, "indextts2"))
        self.manager = restarted
        self.install()

    def test_status_and_paths_do_not_hash(self):
        self.install()
        with mock.patch.object(self.manager, "_hash", side_effect=AssertionError("poll hash")):
            self.assertTrue(self.manager.status()["indextts2"]["ready"])
            self.assertIsNotNone(om.runtime_paths(self.root, "indextts2"))

    def test_partial_resumes_and_cancel_preserves_bytes(self):
        path = self.manager._model_path("indextts2")
        path.parent.mkdir(parents=True)
        partial = path.with_name(path.name + ".part")
        prefix = self.payloads[path.name][:5]
        partial.write_bytes(prefix)
        self.install()
        self.assertEqual(path.read_bytes(), self.payloads[path.name])
        path.unlink()
        partial.write_bytes(prefix)
        self.manager._cancel.set()
        with self.assertRaises(om._Cancelled):
            self.manager._install("indextts2", self.data["models"]["indextts2"]["file"], path)
        self.assertEqual(partial.read_bytes(), prefix)
        self.assertFalse(path.exists())

    def test_corrupt_complete_partial_restarts(self):
        path = self.manager._model_path("indextts2")
        path.parent.mkdir(parents=True)
        path.with_name(path.name + ".part").write_bytes(b"x" * len(self.payloads[path.name]))
        self.install()
        self.assertEqual(path.read_bytes(), self.payloads[path.name])

    def test_hash_mismatch_never_publishes_weight(self):
        expected = self.payloads["indextts2.gguf"]
        self.payloads["indextts2.gguf"] = b"x" * len(expected)
        with mock.patch.object(self.manager, "_transfer", side_effect=self.transfer):
            self.manager.start("indextts2")
            self.manager._thread.join(5)
        self.assertEqual(self.manager.status()["indextts2"]["phase"], "error")
        self.assertFalse(self.manager._model_path("indextts2").exists())
        self.assertIsNone(om.runtime_paths(self.root, "indextts2"))

    def test_zip_traversal_rejected_without_publication(self):
        body = zipped({"../escape": b"bad", "audiocpp_cli.exe": b"native-exe", "ggml-cuda.dll": b"native-dll"})
        self.payloads["bin.zip"] = body
        item = self.manager.manifest["runtime"]["archives"][0]
        item.update(size=len(body), sha256=hashlib.sha256(body).hexdigest())
        with mock.patch.object(self.manager, "_transfer", side_effect=self.transfer):
            self.manager.start("indextts2")
            self.manager._thread.join(5)
        self.assertEqual(self.manager.status()["indextts2"]["phase"], "error")
        self.assertFalse((self.manager.directory / "runtime/test").exists())
        self.assertFalse((self.root / "escape").exists())

    def test_zip_symlink_rejected(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            entry = zipfile.ZipInfo("link")
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(entry, "outside")
        body = out.getvalue()
        self.payloads["bin.zip"] = body
        self.manager.manifest["runtime"]["archives"][0].update(size=len(body), sha256=hashlib.sha256(body).hexdigest())
        with mock.patch.object(self.manager, "_transfer", side_effect=self.transfer):
            self.manager.start("indextts2")
            self.manager._thread.join(5)
        self.assertIn("链接", self.manager.status()["indextts2"]["error"])

    def test_manifest_paths_and_network_origins_are_constrained(self):
        for path in ["../escape", "C:/escape", "foo\\bar", "/root", "CON.txt", "a/../b", "a./b"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                om._relative(path)
        for url in ["http://github.com/a", "https://github.com.evil/a", "https://user@github.com/a", "https://127.0.0.1/a"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                om._url(url)
        self.assertEqual(om._url("https://us.aws.cdn.hf.co/a"), "https://us.aws.cdn.hf.co/a")

    def test_transfer_rejects_wrong_range_and_handles_ignored_range(self):
        class Response(io.BytesIO):
            status = 206
            headers = {"Content-Range": "bytes 2-9/10", "Content-Length": "8"}
            def geturl(self):
                return "https://github.com/asset"
        path = self.root / "transfer.part"
        item = asset("test.gguf", b"0123456789")
        with mock.patch.object(om, "build_opener") as opener:
            opener.return_value.open.return_value = Response(b"23456789")
            with self.assertRaisesRegex(ValueError, "续传范围"):
                self.manager._transfer("indextts2", item, path, item["urls"][0])
            self.assertFalse(path.exists())
            path.write_bytes(b"012")
            response = Response(b"0123456789")
            response.status = 200
            response.headers = {"Content-Length": "10"}
            opener.return_value.open.return_value = response
            self.manager._transfer("indextts2", item, path, item["urls"][0])
            request = opener.return_value.open.call_args.args[0]
            self.assertIn("airead_range=3-9", request.full_url)
            self.assertEqual(request.get_header("Range"), "bytes=3-9")
        self.assertEqual(path.read_bytes(), b"0123456789")

    def test_prioritize_only_reorders_checks_and_pause_is_per_model(self):
        manager = self.manager
        manager.directory.mkdir()
        first, resume = threading.Event(), threading.Event()
        order = []
        real = manager._hash
        def on_hash(path, item):
            model = path.parent.name
            if model in om.MODEL_IDS:
                order.append(model)
                if model == "indextts2":
                    first.set()
                    self.assertTrue(resume.wait(3))
                    manager._check_cancel()
                if model == "indextts25":
                    raise OSError("this weight failed")
            return real(path, item)
        with mock.patch.object(manager, "_hash", side_effect=on_hash), mock.patch.object(manager, "_transfer") as net:
            self.assertTrue(manager._launch(None))
            self.assertTrue(first.wait(2))
            try:
                self.assertTrue(manager.prioritize("voxcpm1"))
                self.assertFalse(manager.prioritize("indextts2"))
                state = manager.status()
                self.assertTrue(state["indextts2"]["local_check"])
                self.assertEqual(state["voxcpm1"]["check_position"], 1)
                manager.cancel("indextts2")
                manager.cancel("cosyvoice3")
                self.assertFalse(manager.prioritize("cosyvoice3"))
            finally:
                resume.set()
                manager._thread.join(3)
            net.assert_not_called()
        self.assertEqual(order, ["indextts2", "voxcpm1", "indextts25"])
        state = manager.status()
        self.assertEqual(state["indextts2"]["phase"], "cancelled")
        self.assertEqual(state["cosyvoice3"]["phase"], "cancelled")
        self.assertEqual(state["indextts25"]["phase"], "error")
        self.assertEqual(state["voxcpm1"]["phase"], "missing")
        self.assertFalse(any(row.get("local_check") or row.get("install_busy") for row in state.values()))

    def test_shared_runtime_progress_is_visible_separately_from_weights(self):
        self.install("cosyvoice3")
        manager = self.manager
        manager._verified.clear()
        actual = manager._hash
        seen = []
        def record(path, item):
            result = actual(path, item)
            seen.append(manager.status()["cosyvoice3"])
            return result
        with mock.patch.object(manager, "_hash", side_effect=record):
            self.assertTrue(manager._launch(None))
            manager._thread.join(3)
        runtime = [state["runtime_check"] for state in seen if state.get("runtime_check")]
        self.assertEqual([r["file_index"] for r in runtime], [1, 2, 3])
        self.assertEqual(runtime[-1]["checked_bytes"], runtime[-1]["check_total_bytes"])
        self.assertLess(runtime[0]["checked_bytes"], runtime[-1]["checked_bytes"])
        self.assertFalse(seen[0]["ready"])
        self.assertTrue(manager.status()["cosyvoice3"]["ready"])
        self.assertNotIn("runtime_check", manager.status()["cosyvoice3"])

    def test_second_writer_fails_before_network(self):
        self.manager.directory.mkdir()
        with om._DirectoryLock(self.manager.directory), mock.patch.object(self.manager, "_transfer") as transfer:
            self.manager.start("indextts2")
            self.manager._thread.join(5)
            self.assertEqual(self.manager.status()["indextts2"]["phase"], "error")
            transfer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
