"""The optional developer launcher must never inherit a production data path or API key."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from desktop import preview


class Preview(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name).resolve()
        env = patch.dict(os.environ, LOCALAPPDATA=str(self.folder / "local"),
                         AIREAD_DESKTOP_HOME=str(self.folder / "local/AIReadStudio"),
                         AIREAD_STORY_KEY="synthetic", AIREAD_MODELS="unrelated", AIREAD_DATA="old")
        env.start()
        self.addCleanup(env.stop)
        self.binary = self.folder / "ffmpeg.exe"
        self.binary.write_bytes(b"stub")

    def test_resolve_without_side_effects_and_refuse_installed_profile(self):
        values = preview.prepare(self.folder, ffmpeg=self.binary)
        self.assertEqual(Path(values["AIREAD_DESKTOP_HOME"]), self.folder / "AIReadStudio-Preview")
        self.assertEqual(Path(values["AIREAD_MODELS"]), self.folder / "AIReadStudio-Preview/models")
        self.assertFalse(Path(values["AIREAD_DESKTOP_HOME"]).exists())
        self.assertEqual(os.environ["AIREAD_DATA"], "old")
        installed = self.folder / "local/AIReadStudio"
        with self.assertRaises(ValueError):
            preview.prepare(installed, ffmpeg=self.binary)
        with self.assertRaises(ValueError):
            preview.prepare(self.folder, ffmpeg=self.binary, models=installed / "models")

    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_launch_with_isolated_environment(self):
        preview_dir = self.folder / "试用"
        with patch.dict(sys.modules, {"webview": object()}), \
                patch("imageio_ffmpeg.get_ffmpeg_exe", return_value=str(self.binary)), \
                patch.object(sys, "argv", ["desktop.preview", "--base", str(preview_dir)]), \
                patch("desktop.launcher.main") as run:
            preview.main()
            run.assert_called_once_with()
        self.assertNotIn("AIREAD_STORY_KEY", os.environ)
        self.assertNotIn("AIREAD_DATA", os.environ)
        self.assertEqual(Path(os.environ["AIREAD_MODELS"]), preview_dir / "AIReadStudio-Preview/models")
        self.assertEqual(os.environ["AIREAD_PREVIEW"], "1")
