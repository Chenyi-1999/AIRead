"""Loopback-only HTTP doubles. No provider, model, credential or book is required."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch

from studio.story_provider import (MAX_REQUEST, MAX_RESPONSE, Profile, Profiles, StoryError, endpoint_url,
                                   parse_object, serialize)


def completion(content, reason="stop"):
    value = content if isinstance(content, str) else serialize(content)
    return {"choices": [{"finish_reason": reason, "message": {"content": value}}]}


@contextmanager
def service(responder, *, catalog=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers, payload))
            self.reply(*responder(payload))

        def do_GET(self):
            calls.append((self.path, self.headers, None))
            self.reply(*(catalog() if catalog else (404, {})))

        def reply(self, status, data):
            body = data if isinstance(data, bytes) else serialize(data).encode("utf-8")
            self.send_response(status)
            if status == 307:
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/unused")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, OSError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


class ProfileTests(unittest.TestCase):
    def test_catalog_is_an_explicit_read_of_opaque_model_ids_only(self):
        profiles = Profiles(desktop=True, environ={})
        ids = ["模型-1", "local/qwen:4b", "模型-1", "", " bad-id", "token-test-secret",
               "path\\on\\disk", "C:/weights/model", "/root/weights", "<div>", "a"*181, "a\nb", False]
        raw = {"data": [{"id": n, "source": "ignore-this"} for n in ids] + [None]}
        with service(lambda _: (500, {}), catalog=lambda: (200, raw)) as (url, calls):
            settings = {"endpoint": url + "/v1/chat/completions", "key": "test-secret"}
            available = profiles.list_models(settings)
            self.assertEqual(available, {"models": ["模型-1", "local/qwen:4b"], "truncated": False})
            self.assertFalse(profiles.public()["configured"])
            self.assertEqual(calls[0][0], "/v1/models")
            self.assertIsNone(calls[0][2])
            self.assertFalse(calls[0][1].get("Content-Length"))
            self.assertEqual(calls[0][1]["Authorization"], "Bearer test-secret")
            info = profiles.replace(dict(settings, model="first"))
            ref = {"connectionId": info["connectionId"]}
            self.assertEqual(profiles.list_models(ref), available)
            for req in [dict(ref, endpoint=url), dict(ref, key="new"), dict(ref, model="x"),
                        {"connectionId": "stale"}, {"endpoint": "http://example.com/v1"}, {}]:
                with self.assertRaises(StoryError):
                    profiles.list_models(req)
            replace = dict(ref, reuseConnection=True, model="模型-1")
            for forbidden in [{"endpoint": url}, {"key": ""}, {"managedReader": True}]:
                with self.assertRaises(StoryError):
                    profiles.replace(dict(replace, **forbidden))
            chosen = profiles.replace(replace)
            self.assertNotEqual(info["profileId"], chosen["profileId"])
            actual = profiles.require(chosen["profileId"])
            self.assertEqual((actual.model, actual.endpoint, actual.key),
                             ("模型-1", settings["endpoint"], settings["key"]))
            with self.assertRaises(StoryError):
                profiles.list_models(ref)
            self.assertEqual(len(calls), 2)
            with self.assertRaises(StoryError):
                Profiles(environ={}).list_models(settings)
            self.assertEqual(len(calls), 2)

    def test_catalog_never_redirects_or_returns_invalid_entries(self):
        for code, data in [(307, {}), (200, {"data": []}), (200, {"models": ["x"]}),
                           (200, b"x" * (MAX_RESPONSE + 5)), (401, {"error":"server-secret"})]:
            with self.subTest(code=code), service(lambda _: (500, {}), catalog=lambda: (code, data)) as (url, calls):
                with self.assertRaises(StoryError) as error:
                    Profile.create(url, "x").list_models()
                self.assertEqual(len(calls), 1)
                self.assertNotIn("server-secret", str(error.exception))
        with service(lambda _: (500, {}), catalog=lambda: (200, {"data":[{"id":str(i)} for i in range(513)]})) as (url, _):
            result = Profile.create(url + "/custom", "x").list_models()
            self.assertEqual(len(result["models"]), 512)
            self.assertTrue(result["truncated"])

    def test_base_url_normalization_and_no_credentials_in_url(self):
        for url in ("https://EXAMPLE.org", "https://example.org/v1/", "https://example.org/v1/chat/completions"):
            self.assertEqual(endpoint_url(url), "https://example.org/v1/chat/completions")
        for host in ("localhost", "127.0.0.1", "[::1]"):
            self.assertTrue(endpoint_url(f"http://{host}:1234/api/v1").endswith("/api/v1/chat/completions"))
        for address in ("http://example.org", "//localhost", "ftp://localhost", "https://user@host/v1",
                        "https://a:b@host/", "https://localhost:0", "https://localhost:65536/",
                        "https://host:abc/", "http://localhost.invalid", "https://host/a/../b",
                        "https://host/v1?k=key", "https://host/v1#token", "http://localhost\n:123",
                        "https://h\\foo", "http://127.0.0.1@wrong", "https://localhost:"):
            with self.subTest(address=address), self.assertRaises(StoryError):
                endpoint_url(address)
        for bad in (None, [], "x\r\nTest: secret", "x y"):
            with self.assertRaises(StoryError):
                Profile.create("https://example.org", "example", bad)

    def test_secrets_do_not_leave_profiles_and_environment_is_admin_only(self):
        env = {"AIREAD_STORY_URL": "http://127.0.0.1:1234/v1", "AIREAD_STORY_KEY": "secret-fixture",
               "AIREAD_STORY_MODEL": "m", "AIREAD_STORY_JSON": "0"}
        profiles = Profiles(desktop=True, environ=env)
        public = profiles.public()
        self.assertFalse(public["editable"])
        self.assertFalse(public["jsonMode"])
        self.assertTrue(public["hasKey"])
        self.assertNotIn("secret-fixture", serialize(public))
        self.assertNotIn("secret-fixture", repr(profiles.require(public["profileId"])))
        for body in ({"clear": True}, {"endpoint": "https://example.org", "model": "new"}):
            with self.assertRaises(StoryError) as error:
                profiles.replace(body)
            self.assertEqual(error.exception.status, 403)
        self.assertFalse(Profiles(environ={}).public()["editable"])
        incomplete = Profiles(environ={"AIREAD_STORY_KEY": "secret-fixture"})
        self.assertTrue(incomplete.public()["error"])
        self.assertFalse(incomplete.public()["configured"])

    def test_session_only_provider_toggle_and_confirmed_destination(self):
        profiles = Profiles(desktop=True, environ={})
        info = profiles.replace({"endpoint": "http://localhost:11434/v1", "model": "qwen3:4b", "key": "fake"})
        self.assertTrue(info["loopback"])
        self.assertTrue(info["hasKey"])
        self.assertTrue(profiles.require(info["profileId"]))
        changed = profiles.replace({"endpoint": "https://example.org/v1", "model": "qwen3:4b"})
        self.assertFalse(changed["loopback"])
        self.assertFalse(changed["hasKey"])
        with self.assertRaises(StoryError):
            profiles.require(info["profileId"])
        self.assertFalse(profiles.replace({"clear": True})["configured"])
        with self.assertRaises(StoryError):
            profiles.require(changed["profileId"])

    def test_json_validation(self):
        fence = "\x60" * 3
        self.assertEqual(parse_object(fence + 'json\n{"ok":true}\n' + fence), {"ok": True})
        for item in ('x {"a":1}', '{} {}', '[]', 'null', '{"x":NaN}', '{"a":1,"a":2}',
                     '{"q":"\\ud800"}', b"\xff", "", " "):
            with self.subTest(raw=item), self.assertRaises(StoryError):
                parse_object(item)

    def test_http_contract_includes_only_expected_data_and_never_follows_redirects(self):
        with service(lambda _: (200, completion({"ready": True}))) as (url, calls):
            profile = Profile.create(url, "测试模型", "fixture-api-key")
            self.assertTrue(profile.check()["ok"])
            path, headers, body = calls[0]
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(headers["Authorization"], "Bearer fixture-api-key")
            self.assertEqual(body["model"], "测试模型")
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertNotIn("fixture-api-key", serialize(body))
            self.assertFalse(body["stream"])
            self.assertNotIn("tools", body)
            Profile.create(url, "model", json_mode=False).check()
            self.assertNotIn("response_format", calls[1][2])
            self.assertNotIn("Authorization", calls[1][1])
        with service(lambda _: (307, {"redirect": "fixture-api-key"})) as (url, calls):
            with self.assertRaisesRegex(StoryError, "未跟随重定向"):
                Profile.create(url, "model", "fixture-api-key").check()
            self.assertEqual(len(calls), 1)

    def test_errors_do_not_leak_request_credential_or_provider_body(self):
        for code, body in [(401, {"error": "private-source"}), (429, "private-source"), (503, "private-source"),
                           (200, completion("private-source")), (200, completion("", reason="length")),
                           (200, completion("   ")), (200, {"choices": {}}), (200, {"choices": [{}]}),
                           (200, b"a" * (MAX_RESPONSE + 1)), (200, completion({"ready": "true"}))]:
            with self.subTest(status=code), service(lambda _: (code, body)) as (url, calls):
                with self.assertRaises(StoryError) as exc:
                    Profile.create(url, "model", "private-key").check()
                self.assertEqual(len(calls), 1)
                self.assertNotIn("private-source", str(exc.exception))
                self.assertNotIn("private-key", str(exc.exception))

    def test_truncated_http_envelope_is_not_accepted_even_if_the_json_parses(self):
        profile = Profile.create("http://localhost:11434", "model")
        raw = serialize(completion({"ready": True})).encode()
        with patch("studio.story_provider.http.client.HTTPConnection") as connection:
            result = connection.return_value.getresponse.return_value
            result.status, result.length = 200, len(raw) + 7
            result.read1.side_effect = [raw, b""]
            with self.assertRaisesRegex(StoryError, "提前中断"):
                profile.check()

    def test_timeout_and_size_have_actionable_errors_without_retry(self):
        profile = Profile.create("http://localhost:11434", "model")
        with patch("studio.story_provider.http.client.HTTPConnection") as connection:
            connection.return_value.getresponse.side_effect = TimeoutError
            with self.assertRaisesRegex(StoryError, "超时"):
                profile.check()
            connection.return_value.request.assert_called_once()
            connection.return_value.close.assert_called_once()
            with self.assertRaisesRegex(StoryError, "上限"):
                profile.complete([{"content": "x" * MAX_REQUEST}])
            self.assertEqual(connection.call_count, 1)
