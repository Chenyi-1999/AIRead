"""On-demand Windows proofing, including a short real system read if installed."""
from __future__ import annotations

import http.client
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import unittest
from unittest.mock import patch
import wave

from desktop import proof
from desktop import test_story_http as http_fixture
from studio.server import APIError


def pcm():
    return struct.pack("<II", 16000, 48000) + b"\x01\x00" * 24000


class ProofTests(unittest.TestCase):
    def test_offline_input_and_length_bounds(self):
        for payload in (None, {}, {"lines": [None]}, {"lines": []}, {"lines": [""]}, {"lines": ["..."]},
                        {"lines": ["a"] * 17}, {"lines": ["a" * 801]}, {"lines": ["有字\x00"]},
                        {"lines": ["a"], "rate": True}, {"lines": ["a"], "rate": 7},
                        {"lines": ["a"], "language": "xx"}, {"lines": ["\ud800"]},
                        {"lines": ["a"], "command": "fake"}):
            with self.subTest(payload=repr(payload)[:35]), self.assertRaises(APIError):
                proof.request(payload)
        self.assertEqual(proof.request({"lines": ["Hello"]})["language"], "en")
        self.assertEqual(proof.request({"lines": ["一行", "Hello"]})["language"], "zh")

    def test_plain_text_is_stdin_only_and_timestamps_match_the_pcm(self):
        lines = ["这里有 $变量，'引号' 和 <audio/>", "第二句。\n#普通字符"]
        with patch.dict(os.environ, {"AIREAD_STORY_KEY": "dummy-key"}), \
                patch.object(proof, "executable", return_value=Path("fixture/powershell.exe")), \
                patch("desktop.proof.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, pcm())
            result = proof.synthesize({"lines": lines, "rate": 2})
            argv, options = run.call_args.args[0], run.call_args.kwargs
            self.assertEqual(argv[-1], proof._PROGRAM)
            self.assertNotIn(lines[0], repr(argv))
            self.assertNotIn("AIREAD_STORY_KEY", options["env"])
            self.assertEqual(json.loads(options["input"])["lines"], lines)
            self.assertFalse(options.get("shell"))
            self.assertEqual(result.ends, (500, 1500))
            with wave.open(io.BytesIO(result.audio)) as stream:
                self.assertEqual((stream.getnframes(), stream.getframerate(), stream.getnchannels()), (24000, 16000, 1))

    def test_missing_voice_timeout_and_broken_data_are_errors_with_no_book_changes(self):
        with patch.object(proof, "executable", return_value=Path("fixture/powershell.exe")), \
                patch("desktop.proof.subprocess.run") as run:
            for code, message in ((21, "没有找到中文"), (22, "6 分钟"), (23, "朗读不可用")):
                run.return_value = subprocess.CompletedProcess([], code, b"")
                with self.assertRaisesRegex(APIError, message):
                    proof.synthesize({"lines": ["你好"]})
            run.side_effect = subprocess.TimeoutExpired("dummy", 5)
            with self.assertRaisesRegex(APIError, "超时"):
                proof.synthesize({"lines": ["你好"]})
        with patch.object(proof, "executable", return_value=None), self.assertRaisesRegex(APIError, "组件"):
            proof.synthesize({"lines": ["你好"]})
        for raw in (b"", struct.pack("<I", 45) + b"\x00" * 45, struct.pack("<I", 46) + b"\x00" * 44):
            with self.assertRaises(APIError):
                proof._decode(raw, 1, "zh")

    @unittest.skipUnless(os.name == "nt" and os.environ.get("AIREAD_PROOF_E2E") == "1",
                         "set AIREAD_PROOF_E2E=1 for an installed Windows Chinese speech voice")
    def test_real_windows_speech_no_file_or_speaker_output(self):
        reading = proof.synthesize({"lines": ["船靠岸了。", "别担心，我会回来。", "他放下信。"]})
        self.assertEqual(len(reading.ends), 3)
        self.assertTrue(100 < reading.ends[0] < reading.ends[1] < reading.ends[2] < 60000)
        with wave.open(io.BytesIO(reading.audio)) as audio:
            self.assertEqual(round(audio.getnframes() * 1000 / audio.getframerate()), reading.ends[-1])
            self.assertGreater(len(set(audio.readframes(audio.getnframes()))), 50)

    def test_private_audio_route_rejects_other_works_and_never_creates_a_job(self):
        fixture = http_fixture.StoryHTTP()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.start()
        info = {"lines": ["第一句", "第二句"]}
        before = fixture.request("GET", "/api/state")
        before_jobs = fixture.request("GET", "/api/jobs")
        with patch("desktop.launcher.proof.synthesize", return_value=proof._decode(pcm(), 2, "zh")) as read:
            fixture.request("POST", "/desktop/proof", info, expected=409, headers={"X-AIRead-Book": "other"})
            fixture.request("POST", "/desktop/proof", info, expected=403, headers={"Cookie": ""})
            fixture.request("POST", "/desktop/proof", info, expected=403, headers={"Origin": "https://example.org"})
            read.assert_not_called()
            client = http.client.HTTPConnection("127.0.0.1", fixture.server.server_port, timeout=10)
            try:
                client.request("POST", "/desktop/proof", json.dumps(info), {
                    "Cookie": fixture.cookie, "X-AIRead-Book": fixture.active, "Content-Type": "application/json"})
                reply = client.getresponse()
                data = reply.read()
                self.assertEqual(reply.status, 200)
                self.assertEqual(reply.getheader("Content-Type"), "audio/wav")
                self.assertEqual(reply.getheader("X-AIRead-Ends-Ms"), "500,1500")
                self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                self.assertTrue(data.startswith(b"RIFF"))
                read.assert_called_once_with(info)
            finally:
                client.close()
        self.assertEqual(fixture.request("GET", "/api/state"), before)
        self.assertEqual(fixture.request("GET", "/api/jobs"), before_jobs)
