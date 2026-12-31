"""Local, synthetic fixtures. Only the explicit native smoke uses real weights."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from desktop import reader
from desktop.optional_models import OptionalModels, runtime_paths
from desktop.test_optional_models import asset, zipped
from studio.story_provider import Profiles, StoryError

MODEL = reader.MODEL_ID


class ReadingAssets(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runtime = {"llama-server.exe": b"fixture-reader", "ggml.dll": b"fixture-runtime"}
        self.files = {"reader.zip": zipped(self.runtime), "novel.gguf": b"fixture-small-model"}
        members = [{k: v for k,v in asset(name,data).items() if k != "urls"}
                   for name, data in self.runtime.items()]
        document = {"version": 1, "runtime": {"version":"cpu-fixture","directory":"test-cpu",
                    "executable":"llama-server.exe",
                    "archives":[asset("reader.zip", self.files["reader.zip"], members=members)]},
                    "models": {MODEL: {"file": asset("novel.gguf", self.files["novel.gguf"])}}}
        manifest = self.root / "fixture.json"
        manifest.write_text(json.dumps(document), "utf-8")
        self.assets = reader.ReaderAssets(self.root, manifest)
        self.profile = reader.ReaderProfile(self.assets)
        self.addCleanup(self.assets.close)
        self.addCleanup(self.profile.close)

    def install(self):
        def copy(_model, item, path, _url):
            path.write_bytes(self.files[item["name"]])
        with patch.object(self.assets, "_transfer", side_effect=copy) as get:
            self.assertTrue(self.assets.start(MODEL))
            self.assets._thread.join(6)
        self.assertFalse(self.assets._thread.is_alive())
        self.assertEqual(get.call_count, 2)
        self.assertTrue(self.profile.ready)

    def test_catalog_separation_and_unverified_files(self):
        speech = OptionalModels(self.root)
        self.addCleanup(speech.close)
        self.assertIsNot(speech, self.assets)
        self.assertNotIn(MODEL, speech.status())
        self.assertIsNone(runtime_paths(self.root, MODEL))
        self.assertFalse((self.root / "reading").exists())
        self.assertFalse(self.profile.ready)
        with self.assertRaises(StoryError):
            self.assets.paths()
        self.install()
        program, weights = self.assets.paths()
        self.assertTrue(program.is_relative_to(self.root / "reading"))
        self.assertTrue(weights.is_relative_to(self.root / "reading"))
        (program.parent / "unlisted.dll").write_bytes(b"untrusted")
        with self.assertRaisesRegex(StoryError, "清单外"):
            self.assets.paths()
        weights.write_bytes(b"damaged local fixture")
        self.assertFalse(self.profile.ready)
        self.assertFalse((self.root / "optional").exists())

    def test_reader_selection_only_on_desktop_and_ready(self):
        body = {"managedReader": True}
        profiles = Profiles(desktop=True, environ={}, reader=self.profile)
        with self.assertRaises(StoryError):
            profiles.replace(body)
        self.assertTrue(profiles.public()["readerAvailable"])
        self.install()
        locked = Profiles(desktop=True, environ={"AIREAD_STORY_MODEL":"admin"}, reader=self.profile)
        for restricted in (Profiles(environ={}, reader=self.profile), Profiles(desktop=True, environ={}), locked):
            with self.assertRaises(StoryError):
                restricted.replace(body)
        for extra in ({"model":"new-model"}, {"key":"not-a-real-key"}, {"endpoint":"https://example.com"}):
            with self.assertRaises(StoryError):
                profiles.replace(dict(body, **extra))
        config = profiles.replace(body)
        self.assertTrue(config["readerReady"])
        self.assertTrue(config["managedReader"])
        self.assertTrue(config["compact"])
        self.assertIs(profiles.require(config["profileId"]), self.profile)
        self.assertNotIn("127.0.0.1", str(config))
        self.assertEqual(config["profileId"], reader.ReaderProfile(self.assets).signature)
        self.assertFalse(profiles.replace({"clear": True})["configured"])

    def test_session_releases_on_error_and_blocks_overlapping_load(self):
        self.install()
        with self.assertRaisesRegex(StoryError, "试验中断"):
            with self.profile.session() as current:
                self.assertTrue(self.profile.active)
                self.assertIsNone(current.process)
                with self.assertRaisesRegex(StoryError, "正在使用"):
                    self.profile.check()
                raise StoryError("试验中断")
        self.assertFalse(self.profile.active)
        self.profile.close()
        with self.assertRaisesRegex(StoryError, "正在关闭"):
            self.profile.check()

    def test_private_child_has_no_user_api_or_download_configuration(self):
        with patch.dict(os.environ, {"AIREAD_STORY_KEY": "do-not-forward", "LLAMA_ARG_HOST": "other",
                                     "HF_TOKEN": "user-value", "HTTPS_PROXY": "other"}):
            env = reader._child_env(Path("C:/runtime"), "ephemeral")
        self.assertEqual(env["LLAMA_API_KEY"], "ephemeral")
        for name in ("AIREAD_STORY_KEY", "LLAMA_ARG_HOST", "HF_TOKEN", "HTTPS_PROXY"):
            self.assertNotIn(name, env)
        args = reader._arguments("program", "model", 55001, "test-alias")
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertEqual(args[args.index("--n-gpu-layers") + 1], "0")
        for flag in ("--offline", "--no-webui", "--no-slots", "--log-disable"):
            self.assertIn(flag, args)
        for option in ("--tools", "--agent", "--mcp-servers-config", "--api-key", "ephemeral"):
            self.assertNotIn(option, args)

    @unittest.skipUnless(os.name == "nt", "Windows child lifetime")
    def test_windows_lifetime_guard(self):
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(35)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(reader._terminate, child)
        close = reader._guard_child(child)
        self.assertIsNone(child.poll())
        close()
        child.wait(timeout=5)
        self.assertIsNotNone(child.poll())


if __name__ == "__main__":
    unittest.main()
