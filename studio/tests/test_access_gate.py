"""Exercise mobile and browser sign-in through the same loopback auth gate."""
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from http.server import HTTPServer


class LoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "auth.json"
            config.write_text(json.dumps({"session_key": "ab" * 32,
                "code_sha256": hashlib.sha256(b"test-code").hexdigest()}))
            spec = importlib.util.spec_from_file_location("test_gate_module",
                Path(__file__).resolve().parents[1] / "access_gate.py")
            cls.gate = importlib.util.module_from_spec(spec)
            with patch.dict(os.environ, AIREAD_AUTH=str(config)):
                spec.loader.exec_module(cls.gate)
        cls.server = HTTPServer(("127.0.0.1", 0), cls.gate.Gate)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.gate.attempts.clear()

    def request(self, method, path, headers=None, body=None):
        client = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request(method, path, body=body, headers=headers or {})
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            client.close()

    def login(self, body):
        return self.request("POST", "/login", {"Content-Type": "application/json"}, json.dumps(body))

    def verify(self, bearer, path, method="GET"):
        return self.request("GET", "/verify", {"Authorization": "Bearer " + bearer,
            "X-Forwarded-Uri": path, "X-Forwarded-Method": method})[0]

    def test_reader_scope_is_checked_at_the_gate(self):
        status, headers, body = self.login({"code": "test-code"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", headers)
        result = json.loads(body)
        bearer = result["accessToken"]
        self.assertEqual((result["tokenType"], result["scope"], result["expiresIn"]),
                         ("Bearer", "library:read", 3600))
        job = "a" * 32
        for target in ["/api/v1/library/chapters?limit=2", "/api/v1/library/chapters/ls-0001",
                       f"/api/jobs/{job}/cues", f"/audio/{job}.mp3"]:
            self.assertEqual(self.verify(bearer, target), 200)
            self.assertEqual(self.verify(bearer, target, "HEAD"), 200)
            self.assertEqual(self.verify(bearer, target, "POST"), 401)
        for target in ["/api/state", "/api/library/open", "/api/jobs",
                       "/api/v1/library/chapters/../../state", "/audio/%2e%2e/api/state"]:
            self.assertEqual(self.verify(bearer, target), 401)
        self.assertEqual(self.verify(bearer + "0", "/api/v1/library/chapters"), 401)
        self.assertEqual(self.request("GET", "/verify", {"Cookie": f"__Host-airead={bearer}",
            "X-Forwarded-Uri": "/api/state"})[0], 401)
        with patch.object(self.gate.time, "time", return_value=int(bearer.split(".")[1])):
            self.assertEqual(self.verify(bearer, "/api/v1/library/chapters"), 401)

    def test_browser_cookie_and_existing_bearer_still_authorize_edits(self):
        status, headers, _ = self.request("POST", "/login",
            {"Content-Type": "application/x-www-form-urlencoded"}, "code=test-code")
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertEqual(self.request("GET", "/verify", {"Cookie": cookie,
            "X-Forwarded-Uri": "/api/state", "X-Forwarded-Method": "PUT"})[0], 200)
        self.assertEqual(self.verify("test-code", "/api/state", "PUT"), 200)

    def test_json_errors_and_shared_attempt_limit(self):
        for payload in [[], {"code": 1}, {"code": "\ud800"}]:
            self.assertEqual(self.login(payload)[0], 400)
        for _ in range(10):
            self.assertEqual(self.login({"code": "wrong"})[0], 401)
        self.assertEqual(self.login({"code": "test-code"})[0], 429)
        self.assertEqual(self.request("POST", "/login",
            {"Content-Type": "application/x-www-form-urlencoded"}, "code=test-code")[0], 429)
