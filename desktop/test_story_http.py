"""Real editor routes against an isolated loopback Chat Completions fixture."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from desktop.launcher import DesktopServer, RESOURCES
from desktop.model_manager import Models
from desktop.script_pack import ScriptPack
from desktop.workspace import Workspace
from studio import server
from studio.story_provider import Profiles
from studio.tests.test_story_analysis import response
from studio.tests.test_story_provider import completion, service


NOVEL = """第一章 渡口
船靠岸了。
林舟低声说：“别担心，我会回来。”
第二章 焚信
天亮时，最后一封信也烧完了。
"""
FAKE_KEY = "dummy-only-do-not-persist"


def provide(body):
    messages = body["messages"]
    if len(messages) == 1:
        return 200, completion({"ready": True})
    value = json.loads(messages[-1]["content"])
    rows = value["lines"]
    answer = response(rows)
    for line, item in zip(rows, answer["lines"]):
        if "别担心" in line["text"]:
            item.update(speaker="林舟", evidence=[line["n"] - 1, line["n"]], target="同行者")
            answer["characters"] = [{"name": "林舟", "voice": "青年声音沉稳", "gender": "", "traits": "温和"}]
    return 200, completion(answer)


class StoryHTTP(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {key: "" for key in ("AIREAD_STORY_URL", "AIREAD_STORY_MODEL",
                                                            "AIREAD_STORY_KEY", "AIREAD_STORY_JSON")})
        env.start()
        self.addCleanup(env.stop)
        self.cookie = None
        self.active = None
        self.servers = []
        self.addCleanup(self.close_all)

    def close_all(self):
        for svc, thread in self.servers:
            studio = svc.studio
            studio.story.close()
            if studio.story._thread:
                studio.story._thread.join(8)
            svc.shutdown()
            svc.server_close()
            thread.join(3)
            studio.close_worker()

    def start(self, desktop=True, profiles=None, *, reopen=False):
        if desktop:
            self.work = Workspace(self.home / "test", RESOURCES)
            if not reopen:
                self.work.import_book(NOVEL.encode(), "雾港.txt")
            self.server = DesktopServer(self.work, Models(self.home / "models"))
            self.active = self.work.config["active"]
        else:
            studio = server.Studio(self.home / "web", self.home, start_worker=False)
            self.server = server.Server(("127.0.0.1", 0), studio, profiles=profiles)
        thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.servers.append((self.server, thread))
        if desktop:
            self.request("GET", "/api/story/status", expected=403)
            self.request("POST", "/api/story/profile", {}, expected=403)
            self.cookie = self.request("GET", "/session/" + self.server.secret, expected=303)["Set-Cookie"].split(";")[0]

    def request(self, verb, path, body=None, expected=200, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        sent = {"Origin": "http://127.0.0.1:%d" % self.server.server_port}
        if self.cookie:
            sent["Cookie"] = self.cookie
        if self.active:
            sent["X-AIRead-Book"] = self.active
        if body is not None:
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        try:
            conn.request(verb, path, body=body, headers=sent)
            result = conn.getresponse()
            data = result.read()
            self.assertEqual(result.status, expected, (verb, result.status, data[:200]))
            if result.status == 303:
                return dict(result.getheaders())
            self.assertEqual(result.getheader("Cache-Control"), "no-store")
            self.assertNotIn(FAKE_KEY.encode("ascii"), data)
            if result.getheader("Content-Type") == "application/octet-stream":
                return data, dict(result.getheaders())
            return json.loads(data) if data else None
        finally:
            conn.close()

    def get(self, name="status", **kwargs):
        return self.request("GET", "/api/story/" + name, **kwargs)

    def post(self, name, body, **kwargs):
        return self.request("POST", "/api/story/" + name, body, **kwargs)

    def target(self):
        status = self.get()
        return {key: status[key] for key in ("bookId", "chapterId", "rev")}

    def test_example_is_explicit_isolated_idempotent_and_editable(self):
        self.start()
        self.work.import_book(NOVEL.encode(), "两下短笛.txt")
        start = self.active = self.work.config["active"]
        original = self.request("GET", "/api/state")
        path = "/desktop/books/example"
        before = len(self.work.config["books"])
        for headers, code in (({"Cookie": ""}, 403), ({"Origin": "https://invalid.example"}, 403),
                              ({"X-AIRead-Book": "draft"}, 409)):
            self.request("POST", path, {"bookId": start}, expected=code, headers=headers)
        self.request("POST", path, {"bookId": "draft"}, expected=409)
        self.assertEqual(before, len(self.work.config["books"]))
        status = self.request("POST", path, {"bookId": start})
        self.active = sample = status["active"]
        self.assertNotEqual(start, sample)
        self.assertEqual([b["id"] for b in status["books"] if b.get("example")], [sample])
        self.assertEqual(len(self.work.studio.book.chapters), 3)
        self.assertIsNone(self.get()["job"])
        state = self.request("GET", "/api/state")
        state["lines"][0]["text"] = "我保留的试改内容。"
        self.request("PUT", "/api/state", state)
        self.request("POST", "/desktop/books/open", {"id": start})
        self.active = start
        self.assertEqual(original["lines"], self.request("GET", "/api/state")["lines"])
        self.close_all()
        self.servers.clear()
        self.cookie = None
        self.start(reopen=True)
        again = self.request("POST", path, {"bookId": start})
        self.assertEqual(sample, again["active"])
        self.active = sample
        self.assertEqual(len(again["books"]), before + 1)
        self.assertEqual(self.request("GET", "/api/state")["lines"][0]["text"], "我保留的试改内容。")

    def test_export_requires_session_origin_active_book_and_revision(self):
        self.start()
        path = "/desktop/books/export"
        target = dict(self.target(), chapterRange=None)
        for headers, status in [({"Cookie": ""}, 403), ({"Origin": "https://invalid.example"}, 403),
                                ({"X-AIRead-Book": ""}, 409)]:
            self.request("POST", path, target, expected=status, headers=headers)
        self.request("POST", path, dict(target, rev=-1), expected=409)
        with self.server.export_lock:
            self.request("POST", path, target, expected=409)
        raw, headers = self.request("POST", path, target)
        book = ScriptPack(raw).book
        self.assertEqual(len(book["chapters"]), 2)
        self.assertEqual(headers["X-AIRead-Chapters"], "2")
        self.assertEqual(int(headers["X-AIRead-Lines"]), sum(len(c["lines"]) for c in book["chapters"]))
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def connect(self, url):
        info = self.post("profile", {"endpoint": url, "model": "fiction-demo", "key": FAKE_KEY})
        self.assertTrue(info["editable"] and info["hasKey"] and info["loopback"])
        return info["profileId"]

    def finish(self):
        self.server.studio.story._thread.join(15)
        state = self.get()
        self.assertFalse(state["active"])
        return state["job"]

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_remembered_profile_restart_needs_consent_and_never_replays_checkpoint(self):
        self.start()
        with service(provide) as (url, calls):
            profile = self.connect(url)
            info = self.get()["profile"]
            saved = self.post("profile", {"remember": True, "connectionId": info["connectionId"]})
            self.assertTrue(saved["remembered"])
            target = self.target()
            plan = self.post("plan", dict(target, profileId=profile, method="api", chapterRange=None))
            start = dict(target, profileId=profile, planId=plan["planId"], stepOnly=True,
                         shareText=True, requestKey=plan["stepPreview"]["requestKey"])
            run = self.post("start", start, expected=202)
            self.assertEqual(self.finish()["status"], "paused")
            self.assertEqual(len(calls), 1)
            self.close_all()
            self.servers.clear()
            self.cookie = None
            self.start(reopen=True)
            current = self.get()
            self.assertFalse(current["active"])
            self.assertEqual(current["job"]["completedParts"], 1)
            self.assertTrue(current["profile"]["remembered"])
            self.assertEqual(current["profile"]["profileId"], profile)
            self.assertEqual(self.target()["bookId"], target["bookId"])
            body = dict(self.target(), runId=run["id"], profileId=profile)
            new = self.post("replan", body)
            consent = dict(body, retryPlanId=new["retryPlanId"], stepOnly=False)
            self.post("resume", consent, expected=409)
            self.assertEqual(len(calls), 1)
            self.post("resume", dict(consent, shareText=True), expected=202)
            self.assertEqual(self.finish()["status"], "done")
            self.assertEqual(len(calls), 2)
            self.assertIn("最后一封信", calls[1][2]["messages"][-1]["content"])
            self.assertNotIn("最后一封信", calls[0][2]["messages"][-1]["content"])
            for _, headers, _ in calls:
                self.assertEqual(headers["Authorization"], "Bearer " + FAKE_KEY)
            for file in self.work.home.rglob("*"):
                if file.is_file():
                    self.assertNotIn(FAKE_KEY.encode(), file.read_bytes())
            self.post("profile", {"clear": True, "connectionId": current["profile"]["connectionId"]})
            self.assertFalse((self.work.home / "story-connection.dat").exists())

    def test_catalog_never_locks_or_sends_the_book_or_discloses_key(self):
        self.start()
        arrived, release = threading.Event(), threading.Event()
        results = []
        def catalog():
            arrived.set()
            release.wait(8)
            return 200, {"data": [{"id": FAKE_KEY}, {"id": "floating", "hint": FAKE_KEY}]}
        with service(provide, catalog=catalog) as (endpoint, calls):
            fields = {"endpoint":endpoint, "key": FAKE_KEY}
            self.post("models", fields, headers={"Origin":"http://wrong.invalid"}, expected=403)
            self.assertFalse(calls)
            worker = threading.Thread(target=lambda: results.append(self.post("models", fields)))
            worker.start()
            try:
                self.assertTrue(arrived.wait(5))
                self.post("models", fields, expected=409)
                self.assertFalse(self.get()["profile"]["configured"])
                self.assertTrue(self.request("GET", "/api/state")["lines"])
                self.assertTrue(worker.is_alive())
            finally:
                release.set()
                worker.join(6)
            self.assertEqual(results, [{"models": ["floating"], "truncated": False}])
            self.assertIsNone(calls[0][2])
            self.assertEqual(len(calls), 1)

    def test_desktop_consent_book_scope_review_and_undo(self):
        self.start()
        self.assertTrue(self.get()["profile"]["editable"])
        self.assertFalse(self.get("review")["available"])
        original = self.request("GET", "/api/state")
        with service(provide) as (url, calls):
            profile = self.connect(url)
            self.assertFalse(calls)
            self.assertTrue(self.post("check", {"profileId": profile})["ok"])
            self.assertNotIn("林舟", str(calls[0][2]))
            target = self.target()
            plan = self.post("plan", dict(target, profileId=profile, method="api", chapterRange=None))
            self.assertEqual(plan["requests"], 2)
            self.assertEqual(len(calls), 1)
            start = dict(target, profileId=profile, planId=plan["planId"])
            self.post("start", start, expected=409)
            self.post("start", dict(start, shareText=True), expected=409, headers={"X-AIRead-Book": "draft"})
            self.assertEqual(len(calls), 1)
            self.post("start", dict(start, shareText=True), expected=202)
            progress = self.finish()
            self.assertEqual((progress["status"], progress["completedParts"]), ("done", 2))
            self.assertEqual(len(calls), 3)
            self.assertNotIn("最后一封信", calls[1][2]["messages"][-1]["content"])
            self.assertNotIn("context", progress)
            self.assertNotIn("chapters", self.get("status?compact=1"))
            review = self.get("review")
            self.assertEqual(review["characters"][0]["name"], "林舟")
            self.assertEqual(review["lines"][-1]["inner"], "心中焦急")
            self.assertEqual(self.get("review?chapterId=ch-2")["title"], "第二章 焚信")
            self.assertEqual(self.request("GET", "/api/state")["lines"], original["lines"])
            row = {"n": review["lines"][-1]["n"], "emotion": "afraid", "intensity": 27}
            items = [{"chapterId": target["chapterId"], "proposalId": review["meta"]["id"], "rows": [row]}]
            applied = self.post("apply", dict(target, items=items))
            self.assertEqual(applied["newRoles"], ["林舟"])
            changed = self.request("GET", "/api/state")
            self.assertEqual(changed["lines"][-1]["text"], original["lines"][-1]["text"])
            self.assertEqual(changed["lines"][-1]["emotion"], "afraid")
            self.assertEqual(changed["lines"][-1]["intensity"], 27)
            self.assertEqual(changed["voiceReview"]["pendingCount"], 2)
            self.post("undo", dict(self.target(), editionId=applied["undo"]["id"]))
            self.assertEqual(self.request("GET", "/api/state")["lines"], original["lines"])
            self.assertFalse(self.post("profile", {"clear": True})["configured"])
            self.post("check", {"profileId": profile}, expected=409)
            self.assertEqual(len(calls), 3)
        for file in self.work.studio.data_dir.rglob("*"):
            if file.is_file():
                self.assertNotIn(FAKE_KEY.encode(), file.read_bytes(), file.name)

    def audition_fixture(self):
        self.start()
        target = self.target()
        with service(provide) as (url, calls):
            profile = self.connect(url)
            plan = self.post("plan", dict(target, method="api", profileId=profile, chapterRange=None))
            self.post("start", dict(target, planId=plan["planId"], profileId=profile, shareText=True), expected=202)
            self.assertEqual(self.finish()["status"], "done")
        studio = self.work.studio
        rendered = []
        def synth(snapshot, kind, line_id, directory, progress):
            rendered.append((kind, next(r for r in snapshot["lines"] if r["id"] == line_id)))
            (directory / "audio.mp3").write_bytes(b"unit-test")
            return {"duration": 1.25}
        studio.renderer = synth
        studio.models = lambda: [{"id": m, "label": m, "available": True}
                                 for m in ("qwen3", "indextts25", "cosyvoice3")]
        self.server.model_ready = lambda m: m != "cosyvoice3"
        studio._voice_details = lambda role, model: {
            "samplePath": "verified.wav", "referenceSha256": "a" * 64,
            "sampleText": "请听本句。", "sampleSha256": "b" * 64}
        state = studio.store["state"]
        ready = studio._voice_review(state, target["chapterId"])["roles"][0]
        review = self.get("review")
        item = dict(target, reviewChapterId=review["chapterId"], proposalId=review["meta"]["id"],
                    latestId=review["latestId"], n=review["lines"][-1]["n"], draftToken=review["draft"]["token"])
        return studio, item, ready, rendered

    def test_arc_adjustment_matches_render_and_refuses_stale_audition(self):
        studio, item, ready, rendered = self.audition_fixture()
        studio.store["voiceApprovals"][ready["sampleToken"]] = True
        target = self.target()
        original = self.post("audition-options", item)
        self.assertEqual((original["speaker"], original["emotion"], original["intensity"]), ("林舟", "calm", 42))
        data = self.post("arcs", target)
        profile = {"base": {"expression": 10, "emotion": "calm", "direction": "轻声应答"}}
        save = dict(target, token=data["token"], action="save", confirmed=True, name="林舟", profile=profile)
        updated = self.post("arcs", save)
        self.post("audition-options", item, expected=409)
        item["arcToken"] = updated["token"]
        options = self.post("audition-options", item)
        self.assertEqual((options["emotion"], options["intensity"]), ("calm", 4))
        self.assertIn("轻声应答", options["direction"])
        req = dict(item, choiceToken=options["choiceToken"], voiceId=ready["roleId"], generationModel="script")
        self.post("audition", dict(req, choiceToken=original["choiceToken"]), expected=409)
        self.post("audition", req, expected=202)
        studio.queue.join()
        self.assertEqual(len(rendered), 1)
        for field in ("emotion", "intensity", "direction", "text"):
            self.assertEqual(rendered[0][1][field], options[field])
        undo = self.post("arcs", dict(target, action="undo", confirmed=True, token=updated["token"]))
        self.post("audition", req, expected=409)
        restored = self.post("audition-options", dict(item, arcToken=undo["token"]))
        self.assertEqual(restored["intensity"], 42)
        self.assertEqual(self.target(), target)
        self.assertEqual(len(rendered), 1)

    def test_arc_routes_keep_identical_characters_in_different_books_separate(self):
        self.start()
        first = self.target()
        data = self.post("arcs", first)
        self.assertEqual([c["chapterNumber"] for c in data["chapters"]], [1, 2])
        save = dict(first, token=data["token"], action="save", confirmed=True, name="林舟",
                    profile={"base": {"expression": 15}})
        for route in ("arcs", "arc-trial", "arc-plan", "arc-suggest", "arc-proof", "recast"):
            with self.subTest(route=route):
                self.post(route, save, expected=403, headers={"Cookie": ""})
                self.post(route, save, expected=409, headers={"X-AIRead-Book": "other"})
        self.post("arcs", dict(save, confirmed=False), expected=400)
        self.assertEqual(self.post("arcs", first)["count"], 0)
        self.assertEqual(self.post("arcs", save)["count"], 1)
        self.work.import_book(NOVEL.encode(), "另一处渡口.txt")
        self.server.studio = self.work.studio  # /desktop/books/import switches the HTTP handler, too.
        self.active = self.work.config["active"]
        second = self.target()
        self.assertNotEqual(first["bookId"], second["bookId"])
        self.post("arcs", first, expected=409)
        self.post("arcs", save, expected=409)
        self.assertEqual(self.post("arcs", second)["profiles"], [])
        fresh = dict(save, **second, profile={"base": {"expression": 90}})
        self.assertEqual(self.post("arcs", fresh)["profiles"][0]["base"]["expression"], 90)
        self.request("POST", "/desktop/books/open", {"id": first["bookId"]})
        self.active = first["bookId"]
        self.assertEqual(self.post("arcs", self.target())["profiles"][0]["base"]["expression"], 15)

    def test_audition_saved_direction_borrowing_and_exact_cache(self):
        studio, item, ready, rendered = self.audition_fixture()
        self.assertEqual(self.post("audition-options", item)["voices"], [])
        studio.store["voiceApprovals"][ready["sampleToken"]] = True
        before = json.dumps({k: v for k, v in studio.store.items() if k != "jobs"}, ensure_ascii=False)
        old = self.post("audition-options", item)
        self.assertEqual(old["speaker"], "林舟")
        self.assertEqual([v["name"] for v in old["voices"]], ["旁白"])
        self.assertEqual([v["id"] for v in old["models"]], ["qwen3", "indextts25"])
        changes = {"emotion": "afraid", "intensity": 52, "direction": "说到最后，吸一口气。"}
        draft = dict(self.target(), reviewChapterId=item["reviewChapterId"], proposalId=item["proposalId"],
                     rows=[{"n": item["n"], "pick": True, "edit": changes}], token=item["draftToken"])
        saved = self.post("draft", draft)
        self.post("audition-options", item, expected=409)
        item["draftToken"] = saved["token"]
        options = self.post("audition-options", item)
        self.assertNotEqual(options["choiceToken"], old["choiceToken"])
        self.assertEqual(options["direction"], changes["direction"])
        request = dict(item, choiceToken=options["choiceToken"], voiceId=ready["roleId"],
                       generationModel="indextts25")
        receipt = self.post("audition", request, expected=202)
        studio.queue.join()
        job = studio._public_jobs()[0]
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(self.request("GET", "/api/jobs/" + receipt["id"]), job)
        self.request("GET", "/api/jobs/" + ("0" * 32), expected=404)
        self.assertNotIn("snapshot", job)
        self.assertEqual(job["storySample"]["model"], "indextts25")
        self.assertTrue(job["storySample"]["borrowed"])
        self.assertEqual(job["storySample"]["voice"], "旁白")
        self.assertEqual(rendered[0][0], "line")
        line = rendered[0][1]
        self.assertEqual(line["text"], options["text"])
        self.assertEqual({k: line[k] for k in changes}, changes)
        self.assertEqual(line["role"], ready["roleId"])
        self.assertEqual(self.post("audition", request), {"id": receipt["id"], "reused": True})
        self.assertEqual(len(rendered), 1)
        different = self.post("audition", dict(request, generationModel="script"), expected=202)
        self.assertNotEqual(receipt["id"], different["id"])
        studio.queue.join()
        self.assertEqual(len(rendered), 2)
        self.assertEqual(json.dumps({k: v for k, v in studio.store.items() if k != "jobs"}, ensure_ascii=False), before)
        self.assertEqual(self.get("review")["draft"]["token"], item["draftToken"])

    def test_audition_target_reference_and_generation_guards(self):
        studio, item, ready, rendered = self.audition_fixture()
        studio.store["voiceApprovals"][ready["sampleToken"]] = True
        options = self.post("audition-options", item)
        request = dict(item, choiceToken=options["choiceToken"], voiceId=ready["roleId"], generationModel="script")
        for change, code in (({"text": "不要读我"}, 400), ({"generationModel": "cosyvoice3"}, 409),
                             ({"voiceId": "missing"}, 409), ({"n": True}, 400),
                             ({"latestId": "changed"}, 409), ({"choiceToken": "changed"}, 409),
                             ({"rev": item["rev"] + 1}, 409), ({"bookId": "wrong"}, 409),
                             ({"reviewChapterId": "ch-2"}, 404)):
            with self.subTest(change=change):
                self.post("audition", dict(request, **change), expected=code)
        self.post("audition", request, expected=409, headers={"X-AIRead-Book": "wrong"})
        studio.store["voiceApprovals"].clear()
        self.post("audition", request, expected=409)
        self.assertEqual(rendered, [])
        self.assertEqual(studio.store["jobs"], [])

    def test_wrong_book_header_keeps_http_conflict_for_late_body(self):
        self.start()
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.putrequest("POST", "/api/story/audition")
        conn.putheader("Cookie", self.cookie)
        conn.putheader("X-AIRead-Book", "another-book")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", "2")
        conn.endheaders()
        response = conn.getresponse()
        self.assertEqual(response.status, 409)
        self.assertIn("作品已切换", json.loads(response.read())["error"])
        self.assertFalse(self.work.studio.store["jobs"])

    def test_audition_unopened_chapter_preserves_selection_and_editor(self):
        studio, item, ready, rendered = self.audition_fixture()
        studio.store["voiceApprovals"][ready["sampleToken"]] = True
        review = self.get("review?chapterId=ch-2")
        item.update(reviewChapterId="ch-2", proposalId=review["meta"]["id"], latestId=review["latestId"],
                    draftToken=review["draft"]["token"], n=1)
        before = json.dumps(studio.store["library"])
        options = self.post("audition-options", item)
        request = dict(item, choiceToken=options["choiceToken"], voiceId=ready["roleId"], generationModel="script")
        self.post("audition", request, expected=202)
        studio.queue.join()
        self.assertEqual(studio.store["jobs"][0]["status"], "done", studio._public_jobs())
        self.assertEqual(json.dumps(studio.store["library"]), before)
        self.assertEqual(rendered[0][1]["text"], review["lines"][0]["original"]["text"])
        self.assertEqual(self.target()["chapterId"], item["chapterId"])

    def test_device_fit_is_private_and_never_switches_the_selected_device(self):
        self.start()
        self.request("GET", "/desktop/device-info", expected=403, headers={"Cookie": ""})
        device = {"cores": 2, "ramMiB": 8176, "freeRamMiB": 5922, "gpu": None, "graphics": "no-device"}
        with patch("desktop.launcher.inspect_machine", return_value=device):
            report = self.request("GET", "/desktop/device-info")
        self.assertEqual(report["selection"], "auto")
        self.assertEqual(report["tier"], "cpu")
        self.assertEqual(report["models"]["indextts25"]["route"], "cpu")
        self.assertEqual(self.work.config["device"], "auto")

    def test_http_guards_and_percent_encoded_routes(self):
        self.start()
        self.get("status?bookId=other", expected=400)
        self.get("review?chapterId=missing", expected=404)
        self.get("review?chapterId=ch-1&chapterId=ch-2", expected=400)
        self.post("profile?key=dummy", {}, expected=400)
        self.post("apply", [], expected=400)
        self.post("plan", {}, headers={"Origin": "https://example.invalid"}, expected=403)
        self.post("profile", {}, headers={"Sec-Fetch-Site": "cross-site"}, expected=403)
        self.request("GET", "/api/story/status", expected=403, headers={"Host": "example.invalid"})
        self.request("POST", "/%61pi/story/plan", {}, expected=409, headers={"X-AIRead-Book": "another"})
        self.assertNotIn("story", repr(self.request("GET", "/api/state")).lower())
        self.assertFalse(self.work.studio.story.db.path.exists())

    def test_slow_provider_probe_is_single_flight_and_does_not_block_editing(self):
        self.start()
        arrived, release = threading.Event(), threading.Event()
        results = []

        def blocked(body):
            arrived.set()
            release.wait(12)
            return provide(body)

        with service(blocked) as (url, calls):
            profile = self.connect(url)
            args = {"profileId": profile}
            worker = threading.Thread(target=lambda: results.append(self.post("check", args)), daemon=True)
            worker.start()
            try:
                self.assertTrue(arrived.wait(5))
                self.post("check", args, expected=409)
                before = self.request("GET", "/api/state")
                before["lines"][0]["direction"] = "压低语气。"
                saved = self.request("PUT", "/api/state", before)
                self.assertEqual(saved["lines"][0]["direction"], "压低语气。")
                self.assertTrue(worker.is_alive())
            finally:
                release.set()
                worker.join(6)
            self.assertEqual(len(calls), 1)
            self.assertTrue(results[0]["ok"])

    def test_pause_across_chapters_and_switch_book_after_checkpoint(self):
        self.start()
        arrived, release = threading.Event(), threading.Event()

        def blocked(body):
            arrived.set()
            release.wait(12)
            return provide(body)

        with service(blocked) as (url, calls):
            profile = self.connect(url)
            target = self.target()
            info = self.post("plan", dict(target, method="api", profileId=profile, chapterRange=None))
            started = self.post("start", dict(target, planId=info["planId"], profileId=profile, shareText=True),
                                expected=202)
            try:
                self.assertTrue(arrived.wait(5))
                self.post("profile", {"clear": True}, expected=409)
                self.request("POST", "/desktop/books/open", {"id": "draft"}, expected=409)
                self.request("POST", "/api/library/open", {"chapterId": "ch-2", "rev": target["rev"]})
                self.post("pause", dict(target, runId=started["id"]), expected=409)
                self.post("pause", dict(self.target(), runId=started["id"]), expected=202)
                self.assertEqual(self.get()["job"]["status"], "pausing")
            finally:
                release.set()
            self.assertEqual(self.finish()["status"], "paused")
            self.assertEqual(len(calls), 1)
            self.request("POST", "/desktop/books/open", {"id": "draft"})
            self.assertIsNone(self.get()["job"])
            self.assertFalse(self.get("review")["available"])
            self.post("resume", dict(target, runId=started["id"], profileId=profile, shareText=True), expected=409)
            self.request("POST", "/desktop/books/open", {"id": self.active}, headers={"X-AIRead-Book": "draft"})
            self.post("resume", dict(self.target(), runId=started["id"], profileId=profile, shareText=True),
                      expected=202)
            self.assertEqual(self.finish()["status"], "done")
            self.assertEqual(len(calls), 2)

    def test_standalone_server_uses_admin_settings_only_and_keeps_rules_offline(self):
        with service(provide) as (url, calls):
            profiles = Profiles(environ={"AIREAD_STORY_URL": url, "AIREAD_STORY_KEY": FAKE_KEY,
                                         "AIREAD_STORY_MODEL": "local-test"})
            self.start(desktop=False, profiles=profiles)
            cfg = self.get()["profile"]
            self.assertTrue(cfg["configured"])
            self.assertFalse(cfg["editable"])
            self.post("profile", {"clear": True}, expected=403)
            state = self.request("GET", "/api/state")
            state["lines"] = [{"id": "a1", "role": state["roles"][0]["id"], "text": "雾散了。"}]
            self.request("PUT", "/api/state", state)
            args = self.target()
            plan = self.post("plan", dict(args, method="rules"))
            self.assertEqual(plan["requests"], 0)
            self.post("start", dict(args, planId=plan["planId"]), expected=202)
            self.assertEqual(self.finish()["status"], "done")
            self.assertFalse(calls)
            self.assertTrue(self.get("review")["available"])
            self.assertTrue(self.post("check", {"profileId": cfg["profileId"]})["ok"])
            self.assertEqual(len(calls), 1)
