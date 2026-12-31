"""Story review, transactional edits and resumable local Chat Completions."""
import copy
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from studio import server, story_brief, story_outline, story_step
from studio.story_provider import Profiles, StoryError
from studio.tests.test_story_analysis import response
from studio.tests.test_story_compact import make_output
from studio.tests.test_story_provider import completion, service


class ReaderDouble:
    model = "Synthetic local reader"
    signature = "local-reader-double"
    ready = managed = compact = True

    def __init__(self):
        self.parts = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.suspended = threading.Event()
        self.serialize = True
        self.fail = False

    def public(self):
        return {"configured": True, "destination": "local test", "profileId": self.signature}

    def policy(self):
        return {"serializeVoice": self.serialize, "threads": 2}

    def session(self):
        return nullcontext(self)

    def complete(self, messages, *, schema):
        data = json.loads(messages[-1]["content"])
        self.parts.append(next(iter(data["本段"])))
        self.entered.set()
        if not self.release.wait(15) or self.fail:
            raise StoryError("模拟读取失败")
        return make_output(schema)

    def suspend(self):
        self.suspended.set()


def role(key="narrator", name="旁白"):
    return {"id": key, "name": name, "gender": "", "voice": "自然", "traits": "", "speed": 1, "gain": 0,
            "pause": 275, "seed": 42, "color": "#416C6A"}


def manifest():
    return {"id": "new-book", "title": "雾港", "model": "qwen3", "roles": [role(), role("wan", "苏晚")],
            "chapters": [
                {"id": "a", "name": "第一章", "text": "港口静了下来。\n林舟低声说：“到渡口等我。”\n“是谁？”"},
                {"id": "b", "name": "第二章", "text": "林舟忽然说：“太好了！”\n苏晚说：“别怕。”"},
                {"id": "c", "name": "第三章", "text": "一。二。三。四。五。六。七。八。九。十。"},
                {"id": "d", "name": "第四章", "text": "……"}]}


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "library-book.json").write_text(json.dumps(manifest()), encoding="utf-8")
        self.profiles = Profiles(environ={}, desktop=True)
        self.restart()
        self.open("a")
        self.addCleanup(self.finish_worker)

    def finish_worker(self):
        self.jobs.close()
        if self.jobs._thread:
            self.jobs._thread.join(8)
        self.studio.close_worker()

    def restart(self):
        if hasattr(self, "studio"):
            self.finish_worker()
        self.studio = server.Studio(self.root, self.root, desktop_mode=True, start_worker=False)
        self.jobs = self.studio.story
        self.review = self.studio.story_review

    def target(self):
        return {"bookId": self.jobs.book_id, "chapterId": self.jobs.chapter or None, "rev": self.studio.store["state"]["rev"]}

    def open(self, key):
        self.studio.open_chapter({"rev": self.target()["rev"], "chapterId": key})

    def run_plan(self, method="rules", wait=True, **kwargs):
        payload = dict(self.target(), method=method, **kwargs)
        plan = self.jobs.plan(payload, self.profiles)
        job = self.jobs.start(dict(self.target(), planId=plan["planId"], profileId=plan["profileId"],
                                   shareText=method == "api"), self.profiles)
        if wait:
            self.wait()
        return job

    def wait(self, expected="done"):
        self.jobs._thread.join(20)
        self.assertFalse(self.jobs.active)
        job = self.jobs.status()["job"]
        self.assertEqual(job["status"], expected, job)
        return job

    def batch(self, *keys):
        return [{"chapterId": cid, "proposalId": self.review.read(cid)["meta"]["id"]} for cid in keys]

    def apply(self, items):
        return self.review.apply(dict(self.target(), items=items))

    def undo(self, result):
        return self.review.undo(dict(self.target(), editionId=result["undo"]["id"]))

    def draft(self, report, rows, **overrides):
        args = dict(self.target(), reviewChapterId=report["chapterId"], proposalId=report["meta"]["id"],
                    token=report["draft"]["token"], rows=rows)
        args.update(overrides)
        return self.review.save_draft(args)

    def test_draft_restart_versions_no_script_mutation_and_undo(self):
        self.run_plan()
        before = copy.deepcopy(self.studio.store)
        initial = self.review.read("a")
        rows = [{"n": 1, "pick": False},
                {"n": 2, "pick": True, "edit": {"direction": "压低声音", "emotion": "calm", "intensity": 39}},
                {"n": 3, "pick": True, "edit": {"role": "wan"}, "assigned": True}]
        kept = self.draft(initial, rows)
        self.assertEqual(kept["count"], 3)
        self.assertEqual(self.studio.store, before)
        self.restart()
        report = self.review.read("a")
        self.assertEqual(report["draft"], {"rows": rows, "token": kept["token"], "skipped": []})
        self.run_plan(skipExisting=False)
        self.assertIsNone(self.review.read("a")["draft"]["token"])
        old = self.review.read("a", report["meta"]["id"])
        self.assertEqual(old["draft"], report["draft"])
        chosen = dict(chapterId="a", proposalId=old["meta"]["id"], latestId=old["latestId"],
                      rows=[dict(n=2, **rows[1]["edit"])])
        with self.assertRaisesRegex(StoryError, "草稿已更新"):
            self.apply([chosen])
        change = self.apply([dict(chosen, draftToken=kept["token"])])
        self.assertEqual(self.studio.store["state"]["lines"][1]["emotion"], "calm")
        self.assertEqual(self.review.read("a", old["meta"]["id"])["draft"]["rows"], [rows[0], rows[2]])
        self.undo(change)
        self.assertEqual(self.review.read("a", old["meta"]["id"])["draft"]["rows"], rows)

    def test_draft_is_optimistic_and_clear_blocks_old_editors(self):
        self.run_plan()
        editor = self.review.read("a")
        self.draft(editor, [{"n": 1, "pick": False}])
        second = self.review.read("a")
        self.draft(second, [])
        for outdated in (editor, second):
            with self.assertRaises(StoryError) as caught:
                self.draft(outdated, [{"n": 1, "pick": False}])
            self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.review.read("a")["draft"]["rows"], [])

    def test_draft_protects_unchecked_and_edited_rows_from_batch(self):
        self.open("c")
        self.run_plan()
        report = self.review.read("c")
        rows = [{"n": 1, "pick": False}, {"n": 2, "pick": True, "edit": {"direction": "慢一点"}}]
        self.draft(report, rows)
        applied = self.apply(self.batch("c"))
        self.assertEqual(applied["selected"], 8)
        report = self.review.read("c")
        self.assertEqual(report["draft"]["rows"], rows)
        self.assertFalse(report["lines"][0]["applied"])
        self.assertFalse(report["lines"][1]["applied"])
        self.assertTrue(report["lines"][2]["applied"])

    def test_batch_preview_explains_skips_and_matches_committed_choices(self):
        self.run_plan(chapterRange=None)
        self.draft(self.review.read("a"), [{"n": 1, "pick": False}])
        items = self.batch("a", "b", "c")
        original = copy.deepcopy(self.studio.store)
        pre = self.review.preview(dict(self.target(), items=items))
        self.assertEqual(self.studio.store, original)
        self.assertEqual(len(pre["chapters"]), 3)
        self.assertEqual(pre["chapters"][0]["counts"]["draft"], 1)
        self.assertEqual(pre["chapters"][2]["counts"]["suggested"], 10)
        self.assertEqual(pre["roleLimit"], 128)
        self.assertNotIn("港口静了下来", json.dumps(pre, ensure_ascii=False))
        for row in pre["chapters"]:
            self.assertEqual(sum(row["counts"].values()), row["lineCount"])
        self.draft(self.review.read("a"), [])
        picks = [dict(item, draftToken=row["draftToken"]) for item, row in zip(items, pre["chapters"])]
        with self.assertRaisesRegex(StoryError, "草稿已更新"):
            self.apply(picks[::-1])
        self.assertEqual(self.studio.store, original)
        pre = self.review.preview(dict(self.target(), items=items))
        selected = [dict(item, draftToken=row["draftToken"]) for item, row in zip(items, pre["chapters"])]
        updated = self.apply(selected)
        self.assertEqual(updated["selected"], sum(r["counts"]["suggested"] for r in pre["chapters"]))
        self.assertEqual(set(updated["newRoles"]), {role["name"] for r in pre["chapters"] for role in r["newRoles"]})

    def test_offline_groups_flush_only_finished_chapters_on_pause_or_later_error(self):
        from studio import story_rules
        analyze = story_rules.analyze
        seen = []
        def stop_after_second(state):
            result = analyze(state)
            seen.append(state["chapter"])
            if len(seen) == 2:
                self.jobs._stop.set()
            return result

        with patch.object(story_rules, "analyze", stop_after_second):
            self.run_plan(chapterRange=None, wait=False)
            paused = self.wait("paused")
        self.assertEqual(paused["completed"], 2)
        self.assertEqual(set(self.jobs.db.latest_chapters(self.jobs.scope)), {"a", "b"})
        self.restart()
        self.jobs.resume(dict(self.target(), runId=paused["id"]), self.profiles)
        self.assertEqual(self.wait()["completed"], 3)

        def failed_third(state):
            if state["chapter"] == "第三章":
                raise StoryError("第三章已变化")
            return analyze(state)

        with patch.object(story_rules, "analyze", failed_third):
            self.run_plan(chapterRange=None, skipExisting=False, wait=False)
            failed = self.wait("failed")
        self.assertEqual(failed["completed"], 2)
        self.assertEqual(failed["currentTitle"], "第三章")
        self.assertEqual(len(self.review.read("b")["versions"]), 2)
        self.assertEqual(len(self.review.read("c")["versions"]), 1)

    def test_failed_group_commit_does_not_publish_partial_progress_or_outline(self):
        checkpoint = self.jobs.db.checkpoint
        rejected = []
        def fail(progress, **options):
            parts = options.get("proposals", ())
            if len(parts) >= 2:
                rejected.append(progress["completed"])
                # Fail on the second row inside the SQLite transaction.
                broken = list(parts)
                broken[1] = broken[0]
                return checkpoint(progress, proposals=broken)
            return checkpoint(progress, **options)
        with patch.object(self.jobs.db, "checkpoint", fail):
            self.run_plan(chapterRange=None, wait=False)
            failed = self.wait("failed")
        self.assertEqual(failed["completed"], 1)
        self.assertEqual(rejected, [3])
        self.assertEqual(self.outline()["analyzed"], 1)
        self.restart()
        self.assertEqual(self.jobs.status()["job"]["completed"], 1)
        self.jobs.resume(dict(self.target(), runId=failed["id"]), self.profiles)
        self.assertEqual(self.wait()["completed"], 3)
        self.assertEqual(self.outline()["analyzed"], 3)

    def test_batch_preview_skips_stale_and_rejects_unbounded_or_invalid_selection(self):
        self.run_plan(chapterRange=None)
        items = self.batch("a", "b")
        edit = copy.deepcopy(self.studio.store["state"])
        edit["lines"][0]["text"] = "修改第一句。"
        self.studio.put_state(edit)
        pre = self.review.preview(dict(self.target(), items=items))
        self.assertTrue(pre["chapters"][0]["stale"])
        self.assertEqual(pre["chapters"][0]["counts"]["suggested"], 0)
        self.assertGreater(pre["chapters"][1]["counts"]["suggested"], 0)
        for invalid in ([], [None], items * 126, [items[1]] * 2, [dict(items[1], rows=[{"n": 1}])]):
            with self.assertRaises(StoryError):
                self.review.preview(dict(self.target(), items=invalid))
        with patch("studio.story_review._MAX_EDIT_LINES", 2), self.assertRaises(StoryError) as caught:
            self.review.preview(dict(self.target(), items=items))
        self.assertEqual(caught.exception.status, 413)
        self.review.role_limit = 2
        with self.assertRaisesRegex(StoryError, "合并别名"):
            self.apply([items[1]])

    def test_draft_rechecks_locks_original_performance_and_target_role_identity(self):
        self.open("c")
        self.run_plan()
        report = self.review.read("c")
        self.draft(report, [{"n": 1, "pick": False}, {"n": 2, "pick": True, "edit": {"role": "wan"}},
                            {"n": 3, "pick": True, "edit": {"keep": True}}, {"n": 4, "pick": False}])
        edited = copy.deepcopy(self.studio.store["state"])
        edited["lines"][0]["storyLocked"] = True
        edited["roles"][1]["name"] = "白帆"
        edited["lines"][2]["direction"] = "现在的决定"
        self.studio.put_state(edited)
        draft = self.review.read("c")["draft"]
        self.assertEqual(draft["rows"], [{"n": 4, "pick": False}])
        self.assertEqual(draft["skipped"], [1, 2, 3])
        with self.assertRaises(StoryError):
            self.draft(report, [{"n": 1, "pick": False}])

    def outline(self, **kw):
        return story_outline.explore(self.jobs, dict(self.target(), **kw))

    def test_outline_search_matches_only_this_speaker_and_catalog_order(self):
        self.assertFalse(self.outline()["items"])
        self.assertFalse(self.jobs.db.path.exists())
        # Analyze B first. Browsing must still follow book order.
        self.open("b")
        self.run_plan()
        self.run_plan(chapterRange=None)
        before = copy.deepcopy(self.studio.store)
        first = self.outline(person="林舟", limit=1)
        self.assertEqual(first["chapters"], 2)
        self.assertEqual(first["items"][0]["chapterId"], "a")
        self.assertIn("渡口", first["items"][0]["quote"])
        self.assertTrue(first["hasMore"])
        second = self.outline(person="林舟", offset=1, limit=1, snapshot=first["snapshot"])
        self.assertEqual(second["items"][0]["chapterId"], "b")
        self.assertEqual(second["items"][0]["cue"]["speaker"], "林舟")
        self.assertIn("太好了", second["items"][0]["quote"])
        named = self.outline(person="苏晚", q="第二章", kind="present")
        self.assertEqual(named["total"], 1)
        self.assertIn("别怕", named["items"][0]["quote"])
        self.assertEqual(named["items"][0]["cue"]["speaker"], "苏晚")
        self.assertEqual(self.outline(person="苏晚", q="第三章")["total"], 0)
        self.assertEqual(sum(first["emotions"].values()), first["lines"])
        issues = self.outline(issues=True)
        self.assertTrue(issues["items"])
        self.assertTrue(all(r["cue"]["review"] for r in issues["items"]))
        self.assertEqual(before, self.studio.store)

    def test_outline_lines_paging_search_and_reanalysis(self):
        self.run_plan(chapterRange=None)
        scenes = self.outline()
        rows = self.outline(view="lines")
        self.assertEqual(rows["matchedScenes"], scenes["total"])
        self.assertEqual(rows["lines"], rows["total"])
        self.assertGreater(rows["total"], scenes["total"])
        actual = []
        for start in range(0, rows["total"], 3):
            page = self.outline(view="lines", limit=3, offset=start, snapshot=rows["snapshot"])
            self.assertEqual(page["total"], rows["lines"])
            actual.extend(page["items"])
        self.assertEqual(rows["items"], actual)
        self.assertEqual(len({(row["chapterId"], row["focus"]) for row in actual}), len(actual))
        hits = self.outline(view="lines", q="渡口", person="林舟")
        self.assertEqual(hits["total"], 1)
        self.assertEqual(hits["items"][0]["quote"], "“到渡口等我。”")
        self.assertFalse(self.outline(view="lines", q="渡口", person="苏晚")["items"])
        self.assertEqual(self.outline(view="lines", q="第二章", person="苏晚")["lines"], 1)
        self.assertEqual(self.outline(view="lines", q="林舟", person="林舟")["lines"], 2)
        edit = copy.deepcopy(self.studio.store["state"])
        edit["lines"][2]["text"] = "“换成新对白。”"
        self.studio.put_state(edit)
        self.assertFalse(self.outline(view="lines", q="新对白")["items"])
        self.assertFalse(self.outline(view="lines", q="渡口")["items"])
        self.run_plan()
        with self.assertRaisesRegex(StoryError, "新的分析"):
            self.outline(view="lines", q="新对白", snapshot=hits["snapshot"])
        self.assertEqual(self.outline(view="lines", q="新对白")["lines"], 1)

    def test_outline_stale_manuscript_never_displays_the_new_quote_as_prior_evidence(self):
        self.run_plan()
        initial = self.outline()
        edit = copy.deepcopy(self.studio.store["state"])
        edit["lines"][0]["text"] = "这是刚换过的新台词。"
        self.studio.put_state(edit)
        stale = self.outline()
        self.assertTrue(all(item["stale"] and "quote" not in item for item in stale["items"]))
        self.assertNotIn("刚换过", json.dumps(stale, ensure_ascii=False))
        self.run_plan()
        with self.assertRaisesRegex(StoryError, "新的分析"):
            self.outline(snapshot=initial["snapshot"])
        current = self.outline(q="刚换过")
        self.assertTrue(current["items"])
        self.assertNotEqual(initial["snapshot"], current["snapshot"])
        self.assertFalse(current["items"][0]["stale"])

    def test_outline_listener_direction_and_exact_paged_emotion_peaks(self):
        self.root = self.root / "pairs"
        self.root.mkdir()
        scene = ("林舟轻声对苏晚说：“雨快停了。”\n苏晚惊讶地对林舟说：“你怎么在这里？”\n"
                 "林舟对阿明说：“听我说。”\n苏晚说：“只是顺路。”")
        data = manifest()
        data["chapters"] = [{"id": "c" + str(n), "name": "河堤 " + str(n), "text": scene}
                            for n in range(1, 12)]
        data["chapters"].append({"id": "c12", "name": "夜行", "text": "苏晚对林舟说：“再见。”"})
        (self.root / "library-book.json").write_text(json.dumps(data), encoding="utf-8")
        self.restart()
        self.open("c1")
        self.run_plan(chapterRange=None)
        args = {"view": "lines", "person": "林舟", "peer": "苏晚"}
        direct = self.outline(**args)
        self.assertEqual(direct["lines"], 11)
        self.assertEqual(direct["peers"][0], {"name": "苏晚", "outgoing": 11, "incoming": 12})
        self.assertTrue(all(r["cue"]["speaker"] == "林舟" and r["cue"]["target"] == "苏晚"
                            for r in direct["items"]))
        args["includeReplies"] = True
        joined = self.outline(**args)
        self.assertEqual((joined["lines"], joined["chapters"]), (23, 12))
        self.assertNotIn("顺路", str([r["quote"] for r in joined["items"]]))
        self.assertEqual(self.outline(**args, emotion="surprised")["total"], 11)
        self.assertEqual(self.outline(**args, q="夜行")["total"], 1)
        end = self.outline(**args, offset=20, limit=3)
        self.assertEqual(end["arc"]["offset"], 8)
        self.assertEqual(end["arc"]["total"], 12)
        for current_view in ("scenes", "lines"):
            pages = dict(args, view=current_view)
            data = self.outline(**pages, arcOffset=8)
            for hit in data["arc"]["items"]:
                item = self.outline(**pages, offset=hit["offset"], limit=1)["items"][0]
                self.assertEqual((item["chapter"], item["focus"]), (hit["chapter"], hit["n"]))
                self.assertEqual(item["cue"]["emotion"], hit["emotion"])
                self.assertEqual(hit["speaker"], "苏晚")
        self.assertEqual([r["ordinal"] for r in end["arc"]["items"]], [9, 10, 11, 12])
        self.assertEqual(end["items"][-1]["cue"]["speaker"], "苏晚")
        with self.jobs.db.open() as db:
            indexed = db.execute("SELECT data FROM chapter_outline WHERE chapter='c1'").fetchone()
            index = json.loads(indexed[0])
            index.pop("listeners")
            db.execute("UPDATE chapter_outline SET data=? WHERE chapter='c1'", (json.dumps(index),))
        before = self.jobs.db.path.read_bytes()
        self.assertEqual(self.outline(**args), joined)
        self.assertEqual(self.jobs.db.path.read_bytes(), before)

    def test_outline_old_book_no_index_read_only_and_bad_arguments(self):
        self.run_plan(chapterRange=None)
        front = self.outline()
        with self.jobs.db.open() as db:
            db.execute("DROP TABLE chapter_outline")
        self.restart()
        before = self.jobs.db.path.read_bytes()
        self.assertEqual(front, self.outline())
        self.assertEqual(self.jobs.db.path.read_bytes(), before)
        for args in ({"emotion": ["sad"]}, {"kind": 0}, {"view": []}, {"q": "a"*121}, {"q": "line\n2"},
                     {"offset": -1}, {"limit": False}, {"limit": 51}, {"issues": 1}, {"prefix": []},
                     {"arcOffset": -1}, {"arcOffset": True}, {"peer": "苏晚"}, {"includeReplies": True},
                     {"person": "苏晚", "peer": " 苏晚 "}, {"includeReplies": "true"}):
            with self.subTest(args=args), self.assertRaises(StoryError):
                self.outline(**args)

    def test_draft_rejects_invalid_or_misbound_rows(self):
        self.run_plan()
        report = self.review.read("a")
        item = {"n": 1, "pick": False}
        for rows in (None, [None], [item, item], [dict(item, n=0)], [dict(item, n=True)], [dict(item, pick=0)],
                     [dict(item, stamp="fake")], [dict(item, assigned=True)]):
            with self.subTest(rows=rows), self.assertRaises(StoryError):
                self.draft(report, rows)
        for changes in ({"text": "恶意改词"}, {"id": "x"}, {"emotion": "low"}, {"keep": 0},
                        {"role": "missing"}, {"role": []}, {"direction": "a" * 301}, {"delivery": {}},
                        {"intensity": True}, {"intensity": 101}, {"direction": "\udfff"}):
            with self.subTest(edit=changes), self.assertRaises(StoryError):
                self.draft(report, [dict(item, edit=changes)])
        for values in ({"proposalId": None}, {"reviewChapterId": "b"}, {"token": []},
                       {"chapterId": "c"}, {"bookId": "different"}, {"rev": -1}, {"key": "private"}):
            with self.subTest(values=values), self.assertRaises(StoryError):
                self.draft(report, [item], **values)
        self.assertEqual(self.review.read("a")["draft"], {"rows": [], "token": None, "skipped": []})

    def test_api_request_limit_resumes_at_next_chapter_or_within_one(self):
        def answer(payload):
            value = json.loads(payload["messages"][-1]["content"])
            envelope = completion(response(value["lines"]))
            envelope["usage"] = {"prompt_tokens": 100, "completion_tokens": 32, "total_tokens": 132,
                                 "details": "server-private"}
            return 200, envelope
        with service(answer) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "demo"})["profileId"]
            plan = self.jobs.plan(dict(self.target(), method="api", profileId=profile,
                                       chapterRange=None, chunkLines=4), self.profiles)
            start = dict(self.target(), planId=plan["planId"], profileId=profile, shareText=True)
            for value in (-1, 0.2, False, "2", plan["parts"] + 1, None):
                with self.assertRaises(StoryError):
                    self.jobs.start(dict(start, requestLimit=value), self.profiles)
            with self.assertRaises(StoryError):
                self.jobs.start(dict(start, requestLimit=2, stepOnly=True,
                                     requestKey=plan["stepPreview"]["requestKey"]), self.profiles)
            self.assertFalse(calls)
            # The first two chapters each have one chunk. Their proposals
            # must be visible before pausing at the chapter boundary.
            self.jobs.start(dict(start, requestLimit=2), self.profiles)
            job = self.wait("paused")
            self.assertEqual((len(calls), job["completed"], job["limitUsed"]), (2, 2, 2))
            self.assertTrue(job["limitReached"])
            self.assertTrue(self.review.read("b")["available"])
            self.assertFalse(self.review.read("c")["available"])
            self.restart()
            target = dict(self.target(), runId=job["id"], profileId=profile, shareText=True)
            with self.assertRaises(StoryError):
                self.jobs.resume(target, self.profiles)
            preview = self.jobs.replan(target, self.profiles)
            target["retryPlanId"] = preview["retryPlanId"]
            with self.assertRaises(StoryError):
                self.jobs.resume(target, self.profiles)
            self.assertEqual(len(calls), 2)
            self.jobs.resume(dict(target, requestLimit=2), self.profiles)
            job = self.wait("paused")
            self.assertEqual((job["completed"], job["completedParts"], job["nextLine"]), (2, 4, 9))
            self.assertFalse(self.review.read("c")["available"])
            query = dict(self.target(), runId=job["id"], completedParts=4)
            with patch.object(self.jobs.db, "parts", side_effect=AssertionError):
                for i, text in [(1, "一。"), (2, "五。")]:
                    page = story_step.read(self.jobs, dict(query, partNumber=i))
                    self.assertFalse(page["sample"])
                    self.assertEqual(page["lines"][0]["text"], text)
                    self.assertEqual(page["savedParts"], 2)
                    self.assertIsNone(page["proposalId"])
                for change in ({}, {"partNumber": True}, {"partNumber": 3}, {"partNumber": 0},
                               {"partNumber": 1, "completedParts": 3}, {"partNumber": 1, "runId": "x"}):
                    with self.assertRaises(StoryError):
                        story_step.read(self.jobs, {**query, **change})
            self.assertEqual(len(calls), 4)
            preview = self.jobs.replan(target, self.profiles)
            target["retryPlanId"] = preview["retryPlanId"]
            self.jobs.resume(dict(target, requestLimit=0), self.profiles)
            final = self.wait()
            self.assertNotIn("limitReached", final)
            self.assertEqual(len(calls), plan["parts"])
            self.assertEqual(len(self.review.read("c")["lines"]), 10)
            usage = final["usage"]
            self.assertEqual(usage["reported"], len(calls))
            self.assertEqual(usage["attempts"], len(calls))
            self.assertEqual(usage["inputTokens"], 100 * len(calls))
            self.assertEqual(usage["outputTokens"], 32 * len(calls))
            self.assertGreater(usage["elapsedMs"], 0)
            self.assertNotIn("server-private", json.dumps(final))

    def test_api_usage_reports_failed_attempts_but_never_counts_untrusted_numbers(self):
        def answer(payload):
            index = len(calls)
            lines = json.loads(payload["messages"][-1]["content"])["lines"]
            envelope = completion(response(lines), reason="length" if index == 1 else "stop")
            raw = {"prompt_tokens": 27, "completion_tokens": 9}
            changes = [{}, {"prompt_tokens": -5}, {"completion_tokens": False}, {"total_tokens": 2}]
            envelope["usage"] = {**raw, **changes[index - 1]}
            return 200, envelope
        self.open("c")
        with service(answer) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "demo"})["profileId"]
            self.run_plan("api", wait=False, profileId=profile, chunkLines=4)
            job = self.wait("failed")
            self.assertEqual(job["completedParts"], 0)
            self.assertEqual(job["usage"]["reported"], 1)
            self.restart()
            self.jobs.resume(dict(self.target(), runId=job["id"], profileId=profile, shareText=True), self.profiles)
            final = self.wait()
            metrics = final["usage"]
            self.assertEqual((metrics["attempts"], metrics["successful"], metrics["reported"]), (4, 3, 1))
            self.assertEqual((metrics["inputTokens"], metrics["outputTokens"]), (27, 9))
            self.assertEqual(final["completedParts"], 3)

    def test_trial_request_is_exact_one_call_no_following_text_and_resume_from_checkpoint(self):
        def answer(payload):
            value = json.loads(payload["messages"][-1]["content"])
            return 200, completion(response(value["lines"]))
        self.open("c")
        original = copy.deepcopy(self.studio.store["state"])
        with service(answer) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "test"})["profileId"]
            plan = self.jobs.plan(dict(self.target(), method="api", profileId=profile, chunkLines=4), self.profiles)
            sample = plan["stepPreview"]
            self.assertEqual((sample["first"], sample["last"]), (1, 4))
            self.assertNotIn("五。", sample["content"])
            start = dict(self.target(), planId=plan["planId"], profileId=profile,
                         shareText=True, stepOnly=True, requestKey=sample["requestKey"])
            for changes in ({"stepOnly": "true"}, {"stepOnly": False}, {"shareText": False},
                            {"requestKey": None}, {"requestKey": "other"}):
                with self.subTest(changes=changes), self.assertRaises(StoryError):
                    self.jobs.start({**start, **changes}, self.profiles)
            self.assertFalse(calls)
            self.jobs.start(start, self.profiles)
            job = self.wait("paused")
            self.assertEqual((job["completed"], job["completedParts"], job["nextLine"]), (0, 1, 5))
            self.assertFalse(self.review.read()["available"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][2]["messages"][-1]["content"], sample["content"])
            self.assertNotIn("四。", json.dumps(self.jobs.db.latest(self.jobs.scope, with_plan=True)[1], ensure_ascii=False))
            self.restart()
            query = dict(self.target(), runId=job["id"], completedParts=1)
            with self.assertRaises(StoryError):
                story_step.read(self.jobs, {**query, "completedParts": True})
            report = story_step.read(self.jobs, query)
            self.assertEqual([r["text"] for r in report["lines"]], ["一。", "二。", "三。", "四。"])
            self.assertIsNone(report["proposalId"])
            target = dict(self.target(), runId=job["id"], profileId=profile)
            with self.assertRaisesRegex(StoryError, "只授权"):
                self.jobs.resume(dict(target, shareText=True), self.profiles)
            retry = self.jobs.replan(dict(target, chunkLines=2), self.profiles)
            sample = retry["stepPreview"]
            self.assertEqual((sample["first"], sample["last"]), (5, 6))
            self.assertNotIn("七。", sample["content"])
            resume = dict(target, retryPlanId=retry["retryPlanId"], shareText=True)
            with self.assertRaises(StoryError):
                self.jobs.resume(resume, self.profiles)
            self.jobs.resume(dict(resume, stepOnly=True, requestKey=sample["requestKey"]), self.profiles)
            job = self.wait("paused")
            self.assertEqual(job["nextLine"], 7)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[-1][2]["messages"][-1]["content"], sample["content"])
            with self.assertRaises(StoryError):
                story_step.read(self.jobs, query)
            self.assertEqual(story_step.read(self.jobs, dict(query, completedParts=2))["last"], 6)
            plan = self.jobs.replan(target, self.profiles)
            self.jobs.resume(dict(target, retryPlanId=plan["retryPlanId"], shareText=True,
                                  stepOnly=False), self.profiles)
            final = self.wait()
            indices = [json.loads(call[2]["messages"][-1]["content"])["lines"][0]["n"] for call in calls]
            self.assertEqual(indices, [1, 5, 7, 9])
            self.assertNotIn("stepResult", final)
            self.assertEqual(len(self.review.read()["lines"]), 10)
            self.assertEqual(self.studio.store["state"], original)

    def test_single_section_preview_can_finish_a_whole_chapter_and_preserve_evidence(self):
        def answer(payload):
            value = json.loads(payload["messages"][-1]["content"])
            return 200, completion(response(value["lines"]))
        with service(answer) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "sample"})["profileId"]
            plan = self.jobs.plan(dict(self.target(), method="api", profileId=profile,
                                       chapterRange=None), self.profiles)
            sample = plan["stepPreview"]
            payload = dict(self.target(), planId=plan["planId"], profileId=profile,
                           shareText=True, stepOnly=True, requestKey=sample["requestKey"])
            self.jobs.start(payload, self.profiles)
            job = self.wait("paused")
            self.assertEqual((job["completed"], job["completedParts"], len(calls)), (1, 1, 1))
            self.assertEqual(len(self.jobs.db.parts(job["id"], "a")), 0)
            self.assertEqual(job["currentTitle"], "第二章")
            selected = dict(self.target(), runId=job["id"], completedParts=1)
            report = story_step.read(self.jobs, selected)
            self.assertEqual(report["proposalId"], self.review.read()["meta"]["id"])
            self.assertEqual(report["title"], "第一章")
            self.assertNotIn("太好了", str(report))
            state = self.studio.state()
            state["lines"][0]["text"] = "这是后来改写的。"
            self.studio.put_state(state)
            with self.assertRaisesRegex(StoryError, "有修改"):
                story_step.read(self.jobs, dict(selected, rev=self.target()["rev"]))
            self.assertEqual(len(calls), 1)

    def test_trial_compact_does_not_send_later_lines_or_auto_resume_failed_request(self):
        from studio.tests.test_story_compact import serve_compact
        self.open("c")
        with service(serve_compact) as (endpoint, calls):
            profile = self.profiles.replace({"endpoint": endpoint, "model": "test-1b", "compact": True})
            plan = self.jobs.plan(dict(self.target(), method="api", profileId=profile["profileId"]), self.profiles)
            self.jobs.start(dict(self.target(), shareText=True, stepOnly=True, profileId=profile["profileId"],
                                 planId=plan["planId"], requestKey=plan["stepPreview"]["requestKey"]), self.profiles)
            job = self.wait("paused")
            self.assertEqual(len(calls), 1)
            message = calls[0][2]["messages"][-1]["content"]
            self.assertEqual(message, plan["stepPreview"]["content"])
            self.assertNotIn("后句", json.loads(message))
            self.assertNotIn("五。", message)
            self.assertEqual(job["completedParts"], 1)
            self.assertEqual(job["nextLine"], 5)
            self.assertNotIn("content", job)

    def test_local_schema_reader_reuses_normal_approval_and_undo(self):
        from studio.tests.test_story_compact import serve_compact
        self.open("c")
        before = copy.deepcopy(self.studio.store["state"]["lines"])
        with service(serve_compact) as (endpoint, calls):
            config = self.profiles.replace({"endpoint": endpoint, "model": "test-1b", "compact": True})
            job = self.run_plan("api", chunkLines=32, profileId=config["profileId"])
            self.assertEqual(job["chunkLines"], 4)
            self.assertEqual(job["requests"], 3)
            self.assertTrue(job["compact"])
            self.assertEqual(len(calls), 3)
            self.assertEqual(self.studio.store["state"]["lines"], before)
            self.assertTrue(self.review.read()["meta"]["compact"])
            self.assertEqual(len(self.review.read()["scenes"]), 3)
            result = self.apply(self.batch("c"))
            self.assertEqual(result["selected"], 10)
            self.undo(result)
            self.assertEqual(self.studio.store["state"]["lines"], before)

    def test_empty_poll_is_side_effect_free_and_explicit_range_is_required(self):
        self.assertIsNone(self.jobs.status()["job"])
        self.assertFalse(self.review.read()["available"])
        self.assertFalse(self.jobs.db.path.exists())
        for selection in ({"startChapterId": "b", "endChapterId": "a"}, {"startChapterId": "a"},
                          {"startChapterId": "no", "endChapterId": "a"}, False, []):
            with self.subTest(selection=selection), self.assertRaises(StoryError):
                self.jobs.plan(dict(self.target(), method="rules", chapterRange=selection), self.profiles)
        with self.assertRaises(StoryError):
            self.jobs.plan(dict(self.target(), method="rules", chapterRange={"startChapterId": "d",
                                                                             "endChapterId": "d"}), self.profiles)
        plan = self.jobs.plan(dict(self.target(), method="rules"), self.profiles)
        self.assertEqual((plan["first"], plan["last"], plan["total"], plan["requests"]), ("第一章", "第一章", 1, 0))
        self.assertFalse(self.jobs.db.path.exists())

    def test_proposal_does_not_select_chapters_mutate_script_or_approve_voices(self):
        before = copy.deepcopy(self.studio.store)
        plan = self.run_plan(chapterRange={"startChapterId": "a", "endChapterId": "b"})
        self.assertEqual(self.studio.store, before)
        self.assertEqual(self.jobs.chapter, "a")
        self.assertEqual(plan["total"], 2)
        self.assertEqual(self.review.read()["pendingCount"], 1)
        self.assertFalse(self.review.read("c")["available"])
        self.assertEqual(self.review.read("b")["characters"][0]["name"], "林舟")
        self.assertEqual(self.studio.store, before)
        self.assertNotIn("b", self.studio.store["library"]["chapters"])
        self.restart()
        self.assertEqual(self.jobs.status()["job"]["status"], "done")
        self.assertEqual(len(self.jobs.status()["chapters"]), 2)
        self.assertEqual(self.review.read()["lines"][2]["speaker"], "林舟")

    def test_batch_apply_coalesces_roles_across_chapters_undo_survives_restart_and_edit_guard(self):
        self.studio.store["voiceApprovals"] = {"old-approval": "snapshot"}
        original_roles = copy.deepcopy(self.studio.store["state"]["roles"])
        before = {k: self.jobs.state(k)["lines"] for k in ("a", "b")}
        self.run_plan(chapterRange=None)
        applied = self.apply(self.batch("a", "b"))
        self.assertEqual(applied["newRoles"], ["林舟"])
        self.assertEqual(self.jobs.chapter, "a")
        self.assertEqual(self.review.read()["appliedCount"], 3)
        self.assertEqual(self.studio.store["state"]["roles"][:2], original_roles)
        self.assertEqual(self.studio.store["voiceApprovals"], {"old-approval": "snapshot"})
        self.assertEqual(len(self.studio.store["state"]["roles"]), 3)
        self.assertEqual(self.jobs.state("a")["lines"][2]["role"], self.jobs.state("b")["lines"][1]["role"])
        self.assertEqual(self.jobs.state("a")["lines"][-1]["role"], "narrator")
        self.assertEqual(self.jobs.state("b")["lines"][1]["emotion"], "happy")
        self.assertEqual(self.studio.voice_review("b")["pendingCount"], 3)
        for key in ("a", "b"):
            self.assertEqual([(r["id"], r["text"]) for r in self.jobs.state(key)["lines"]],
                             [(r["id"], r["text"]) for r in before[key]])
        self.restart()
        self.open("b")
        self.assertEqual(self.review.read()["appliedCount"], 4)
        self.undo(applied)
        self.assertEqual(self.jobs.chapter, "b")
        self.assertEqual(self.studio.store["state"]["roles"], original_roles)
        self.assertEqual(self.jobs.state("b")["lines"], before["b"])
        self.assertEqual(self.jobs.state("a")["lines"], before["a"])
        self.assertIsNone(self.jobs.status()["undo"])
        with self.assertRaises(StoryError):
            self.undo(applied)

    def test_edited_lines_and_locks_survive_default_apply_and_manual_override_is_scoped(self):
        stored = self.studio.state()
        stored["lines"][0].update(direction="保持已校对的表演", emotion="sad", intensity=21)
        stored["lines"][1].update(storyLocked=True)
        self.studio.put_state(stored)
        self.run_plan()
        review = self.review.read()
        self.assertTrue(review["lines"][0]["protected"])
        self.assertTrue(review["lines"][1]["locked"])
        item = self.batch("a")[0]
        with self.assertRaises(StoryError):
            self.apply([dict(item, rows=[{"n": 2}])])
        result = self.apply([item])
        self.assertEqual(result["selected"], 1)
        self.assertEqual(self.jobs.state("a")["lines"][:2], stored["lines"][:2])
        with self.assertRaises(StoryError):
            self.apply([dict(item, rows=[{"n": 4}])])
        fixed = self.apply([dict(item, rows=[{"n": 4, "role": "wan", "direction": "放慢些",
                                             "emotion": "calm", "intensity": 30}, {"n": 1, "keep": True}])])
        self.assertEqual(fixed["changed"], 1)
        current = self.jobs.state("a")["lines"]
        self.assertEqual(current[0], stored["lines"][0])
        self.assertEqual((current[3]["role"], current[3]["direction"], current[3]["intensity"]), ("wan", "放慢些", 30))
        self.undo(fixed)
        self.undo(result)
        self.assertEqual(self.jobs.state("a")["lines"], stored["lines"])

    def test_stale_plan_scope_and_unknown_fields_block_changes(self):
        opts = self.jobs.plan(dict(self.target(), method="rules"), self.profiles)
        self.open("b")
        with self.assertRaises(StoryError):
            self.jobs.start(dict(self.target(), planId=opts["planId"]), self.profiles)
        self.open("a")
        self.run_plan()
        item = self.batch("a")[0]
        before = copy.deepcopy(self.studio.store)
        bad = ({"n": 1, "text": "伪造"}, {"n": False}, {"n": 99999}, {"n": 1, "role": "out-of-book"},
               {"n": 1, "direction": "超" * 301}, {"n": 1, "intensity": True}, {"n": 1, "delivery": "fast"},
               {"n": 1, "id": "renumber"}, {"n": 1, "keep": None}, {"n": 1, "emotion": "not valid"})
        for selection in bad:
            with self.subTest(selection=selection), self.assertRaises(StoryError):
                self.apply([dict(item, rows=[selection])])
        for override in ({"bookId": "other"}, {"chapterId": "c"}, {"rev": 0}):
            with self.assertRaises(StoryError):
                self.review.apply({**self.target(), **override, "items": [item]})
        with self.assertRaises(StoryError):
            self.apply([item, item])
        with self.assertRaises(StoryError):
            self.apply([dict(item, rows=[{"n": 1}, {"n": 1}])])
        self.assertEqual(self.studio.store, before)

    def test_batch_stale_conflict_and_disk_error_are_atomic(self):
        self.run_plan(chapterRange=None)
        items = self.batch("a", "b")
        self.open("b")
        state = self.studio.state()
        state["lines"][0]["text"] = "人工校对的新版。"
        self.studio.put_state(state)
        self.assertTrue(self.review.read()["stale"])
        before = copy.deepcopy(self.studio.store)
        with self.assertRaisesRegex(StoryError, "未写入"):
            self.apply(items)
        self.assertEqual(self.studio.store, before)
        file_before = self.studio.store_path.read_bytes()
        with patch.object(self.studio, "_save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.apply(items[:1])
        self.assertEqual(self.studio.store, before)
        self.assertEqual(self.studio.store_path.read_bytes(), file_before)
        applied = self.apply(items[:1])
        checkpoint = copy.deepcopy(self.studio.store)
        with patch.object(self.studio, "_save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.undo(applied)
        self.assertEqual(self.studio.store, checkpoint)
        self.open("a")
        value = self.studio.state()
        value["lines"][2]["direction"] = "新的表演"
        self.studio.put_state(value)
        with self.assertRaisesRegex(StoryError, "保留新编辑"):
            self.undo(applied)
        self.assertEqual(self.jobs.state("a")["lines"][2]["direction"], "新的表演")

    def test_new_character_used_elsewhere_or_customized_survives_undo(self):
        self.run_plan()
        applied = self.apply(self.batch("a"))
        role_id = self.studio.store["state"]["roles"][-1]["id"]
        self.open("c")
        value = self.studio.state()
        value["lines"][0]["role"] = role_id
        value["roles"][-1]["voice"] = "我编辑过的音色"
        self.studio.put_state(value)
        self.undo(applied)
        self.assertEqual(self.studio.state()["roles"][-1]["voice"], "我编辑过的音色")
        self.assertEqual(self.jobs.state("c")["lines"][0]["role"], role_id)
        self.assertEqual(self.jobs.state("a")["lines"][2]["role"], "narrator")

    def test_skip_existing_and_new_draft_scope(self):
        self.run_plan()
        plan = self.jobs.plan(dict(self.target(), method="rules", chapterRange=None), self.profiles)
        self.assertEqual((plan["skipped"], plan["total"], plan["silent"]), (1, 2, 1))
        with self.assertRaisesRegex(StoryError, "已有"):
            self.jobs.plan(dict(self.target(), method="rules"), self.profiles)
        self.run_plan(skipExisting=False)
        self.assertEqual(len(self.jobs.status()["chapters"]), 1)

    def test_editing_one_performance_does_not_discard_other_verified_suggestions(self):
        state = self.studio.state()
        state["lines"][0]["direction"] = "稍慢"
        self.studio.put_state(state)
        self.run_plan()
        state = self.studio.state()
        state["lines"][0]["direction"] = ""  # Clearing is a human edit, too.
        state["lines"][1]["storyLocked"] = True
        self.studio.put_state(state)
        report = self.review.read()
        self.assertFalse(report["stale"])
        self.assertEqual(report["editedCount"], 2)
        self.assertTrue(report["lines"][0]["protected"])
        self.assertFalse(report["lines"][0]["suggested"])
        self.assertTrue(report["lines"][1]["locked"])
        self.assertTrue(report["lines"][2]["suggested"])
        saved = self.apply(self.batch("a"))
        self.assertEqual(saved["selected"], 1)
        self.assertEqual(self.studio.state()["lines"][:2], state["lines"][:2])
        self.assertFalse(self.review.read()["lines"][0]["suggested"])
        self.undo(saved)
        self.assertEqual(self.studio.state()["lines"], state["lines"])
        state = self.studio.state()
        state["lines"][0]["text"] += "新的文字"
        self.studio.put_state(state)
        self.assertTrue(self.review.read()["stale"])

    def test_explicit_history_is_bound_to_chapter_and_latest_id(self):
        self.run_plan()
        old = self.review.read()["meta"]["id"]
        self.run_plan(skipExisting=False)
        latest = self.review.read()["meta"]["id"]
        self.assertNotEqual(old, latest)
        self.restart()
        historical = self.review.read("a", old)
        self.assertEqual([v["id"] for v in historical["versions"]], [latest, old])
        self.assertEqual(historical["latestId"], latest)
        self.assertEqual(historical["meta"]["id"], old)
        with self.assertRaises(StoryError):
            self.review.read("b", old)
        item = {"chapterId": "a", "proposalId": old}
        with self.assertRaisesRegex(StoryError, "更新"):
            self.apply([item])
        item["latestId"] = latest
        with self.assertRaisesRegex(StoryError, "历史"):
            self.apply([item])
        item["rows"] = [{"n": 3, "emotion": "surprised", "intensity": 48}]
        result = self.apply([item])
        self.assertEqual(self.studio.state()["lines"][2]["emotion"], "surprised")
        self.assertEqual(self.review.read("a", old)["appliedCount"], 1)
        self.assertTrue(self.review.read()["lines"][2]["protected"])
        self.undo(result)
        self.run_plan(skipExisting=False)
        with self.assertRaisesRegex(StoryError, "更新"):
            self.apply([item])

    def brief(self, **kw):
        return story_brief.edit(self.jobs, {**self.target(), **kw})

    def test_book_brief_read_only_conflict_validation_and_clear(self):
        empty = self.brief()
        self.assertFalse(empty["summary"]["enabled"])
        self.assertFalse(self.jobs.db.path.exists())
        for value in (None, {"setting": 1}, {"relationships": "x"*301}, {"acting": "x\x01"},
                      {"setting": "\ud800"}, {"style": []}, {"style": "custom"}, {"token": True}):
            with self.subTest(brief=value), self.assertRaises(StoryError):
                self.brief(brief=value, token="")
        self.assertFalse(self.jobs.db.path.exists())
        note = self.brief(token="", brief={"style": "drama", "setting": " 旧码头\r\n当夜 "})
        token = note["summary"]["token"]
        self.assertEqual(note["brief"]["setting"], "旧码头\n当夜")
        self.assertTrue(self.jobs.status()["brief"]["enabled"])
        self.assertNotIn("旧码头", json.dumps(self.jobs.status(), ensure_ascii=False))
        self.assertNotIn("brief", self.jobs.status(compact=True))
        with self.assertRaisesRegex(StoryError, "另一窗口"):
            self.brief(token="", brief={"style": "documentary"})
        with self.assertRaises(StoryError):
            self.run_plan(briefToken=token)
        self.open("b")
        self.restart()
        self.assertEqual(self.brief(), note)
        self.assertEqual(self.jobs.db.brief("unrelated-scope"), ("", {}))
        self.brief(brief={}, token=token)
        self.assertFalse(self.jobs.status()["brief"]["enabled"])
        self.assertNotIn("旧码头", json.dumps(self.brief(), ensure_ascii=False))
        with self.assertRaisesRegex(StoryError, "另一窗口"):
            self.brief(token="", brief=note["brief"])

    def test_brief_preview_approval_skip_and_no_automatic_sending(self):
        def handle(payload):
            return 200, completion(response(json.loads(payload["messages"][-1]["content"])["lines"]))

        note = self.brief(token="", brief={"style": "restrained", "relationships": "两人一直以师徒相称。"})
        token = note["summary"]["token"]
        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "first"})["profileId"]
            self.run_plan(method="api", profileId=profile)
            self.assertNotIn("本书说明", calls[0][2]["messages"][1]["content"])
            payload = dict(self.target(), method="api", profileId=profile, briefToken=token)
            plan = self.jobs.plan(payload, self.profiles)
            self.assertIn("克制留白", plan["briefPreview"]["叙述风格"])
            start = dict(self.target(), planId=plan["planId"], profileId=profile, shareText=True)
            with self.assertRaisesRegex(StoryError, "核对本次"):
                self.jobs.start(start, self.profiles)
            self.jobs.start(dict(start, briefId=plan["briefId"]), self.profiles)
            self.wait()
            messages = calls[-1][2]["messages"]
            self.assertNotIn("师徒", messages[0]["content"])
            self.assertEqual(json.loads(messages[1]["content"])["本书说明"], plan["briefPreview"])
            self.assertNotIn("师徒", json.dumps(self.jobs.db.latest(self.jobs.scope, with_plan=True), ensure_ascii=False))
            with self.assertRaisesRegex(StoryError, "已有"):
                self.jobs.plan(payload, self.profiles)
            changed = self.brief(token=token, brief={"style": "family"})
            with self.assertRaisesRegex(StoryError, "更新"):
                self.jobs.plan(payload, self.profiles)
            plan = self.jobs.plan(dict(payload, briefToken=changed["summary"]["token"]), self.profiles)
            self.brief(token=changed["summary"]["token"], brief={})
            with self.assertRaisesRegex(StoryError, "说明与预览"):
                self.jobs.start(dict(start, planId=plan["planId"], briefId=plan["briefId"]), self.profiles)
            self.assertEqual(len(calls), 2)

    def test_brief_resume_requires_identical_notes_with_protected_segment(self):
        fail = {5}

        def handle(payload):
            rows = json.loads(payload["messages"][-1]["content"])["lines"]
            if rows[0]["n"] in fail:
                fail.clear()
                return 200, completion({}, reason="length")
            return 200, completion(response(rows))

        self.open("c")
        note = self.brief(token="", brief={"acting": "着急时也要压住声音。"})
        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "first"})["profileId"]
            plan = self.jobs.plan(dict(self.target(), method="api", profileId=profile, chunkLines=4,
                                       briefToken=note["summary"]["token"]), self.profiles)
            start = dict(self.target(), planId=plan["planId"], profileId=profile, shareText=True,
                         briefId=plan["briefId"])
            self.jobs.start(start, self.profiles)
            job = self.wait("failed")
            self.restart()
            req = dict(self.target(), runId=job["id"], profileId=profile)
            preview = self.jobs.replan(req, self.profiles)
            self.assertEqual(preview["briefPreview"], plan["briefPreview"])
            new = self.brief(token=note["summary"]["token"], brief={"style": "family"})
            with self.assertRaisesRegex(StoryError, "说明与预览"):
                self.jobs.replan(req, self.profiles)
            with self.assertRaisesRegex(StoryError, "说明与预览"):
                self.jobs.resume(dict(req, shareText=True, briefId=plan["briefId"]), self.profiles)
            self.assertEqual(len(calls), 2)
            self.brief(token=new["summary"]["token"], brief=note["brief"])
            self.jobs.resume(dict(req, shareText=True, briefId=plan["briefId"]), self.profiles)
            self.wait()
            self.assertEqual([json.loads(p["messages"][1]["content"])["lines"][0]["n"] for _, _, p in calls],
                             [1, 5, 5, 9])

    def reader_fixture(self):
        self.open("c")
        model = ReaderDouble()
        self.profiles = Profiles(desktop=True, reader=model, environ={})
        self.profiles.replace({"managedReader": True})
        self.addCleanup(model.release.set)
        return model

    def voice_status(self, status):
        with self.studio.lock:
            self.studio.store["jobs"] = [{"status":status, "id":"voice"}] if status else []

    def test_voice_priority_waits_for_checkpoint_then_reloads_once(self):
        model = self.reader_fixture()
        self.run_plan("api", profileId=model.signature, wait=False)
        self.assertTrue(model.entered.wait(5))
        self.voice_status("running")
        warned, entered = threading.Event(), threading.Event()
        def start_voice():
            self.jobs.wait_for_reader(warned.set)
            entered.set()
        worker = threading.Thread(target=start_voice, daemon=True)
        worker.start()
        self.assertTrue(warned.wait(2))
        self.assertFalse(entered.is_set())
        model.release.set()
        self.assertTrue(entered.wait(5))
        self.assertTrue(model.suspended.is_set())
        self.assertTrue(self.jobs.status()["job"]["waitingForVoice"])
        self.assertEqual(self.jobs.db.latest(self.jobs.scope)["completedParts"], 1)
        self.assertEqual(model.parts, ["句1"])
        self.voice_status("queued")
        self.assertFalse(self.jobs._stop.wait(.32))
        self.assertEqual(model.parts, ["句1"])
        self.voice_status(None)
        self.wait()
        worker.join(3)
        self.assertEqual(model.parts, ["句1", "句5", "句9"])
        self.assertNotIn("waitingForVoice", self.jobs.status()["job"])

    def test_voice_priority_pause_while_waiting_replans_on_roomier_device(self):
        model = self.reader_fixture()
        self.voice_status("queued")
        job = self.run_plan("api", profileId=model.signature, wait=False)
        for _ in range(100):
            if self.jobs.status()["job"].get("waitingForVoice"):
                break
            time.sleep(.03)
        self.assertTrue(self.jobs.status()["job"].get("waitingForVoice"))
        self.assertFalse(model.entered.is_set())
        self.jobs.pause(dict(self.target(), runId=job["id"]))
        self.assertEqual(self.wait("paused")["completedParts"], 0)
        model.serialize = False
        request = dict(self.target(), runId=job["id"], profileId=model.signature)
        preview = self.jobs.replan(request, self.profiles)
        self.assertFalse(preview["readerPolicy"]["serializeVoice"])
        self.jobs.resume(dict(request, retryPlanId=preview["retryPlanId"], shareText=True), self.profiles)
        self.assertTrue(model.entered.wait(5))
        self.assertTrue(self.jobs._voice_ready.is_set())
        model.release.set()
        self.wait()
        self.voice_status(None)

    def test_voice_priority_errors_always_release_render_worker(self):
        model = self.reader_fixture()
        model.fail = True
        self.run_plan("api", profileId=model.signature, wait=False)
        self.assertTrue(model.entered.wait(5))
        self.assertFalse(self.jobs._voice_ready.is_set())
        self.voice_status("running")
        model.release.set()
        self.wait("failed")
        self.assertTrue(self.jobs._voice_ready.wait(2))
        self.voice_status(None)

    def test_context_does_not_jump_over_skipped_chapters(self):
        def handle(body):
            rows = json.loads(body["messages"][-1]["content"])["lines"]
            return 200, completion(response(rows))

        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "first"})["profileId"]
            self.open("b")
            self.run_plan(method="api", profileId=profile)
            self.run_plan(method="api", profileId=profile, chapterRange=None)
            sent = [json.loads(body["messages"][-1]["content"]) for _, _, body in calls]
            self.assertEqual([s["chapter"] for s in sent], ["第二章", "第一章", "第三章"])
            self.assertEqual(sent[2]["context"], {})
            # Adjacent narration can carry a synopsis, never a prior actor's tone.
            self.open("c")
            self.run_plan(method="api", profileId=profile, chunkLines=4, skipExisting=False)
            continuation = json.loads(calls[-1][2]["messages"][-1]["content"])["context"]
            self.assertTrue(continuation["events"])

    def test_api_can_follow_offline_and_skip_only_the_same_profile(self):
        def handle(body):
            return 200, completion(response(json.loads(body["messages"][-1]["content"])["lines"]))

        self.run_plan()
        with service(handle) as (url, calls):
            first = self.profiles.replace({"endpoint": url, "model": "first"})
            self.run_plan(method="api", profileId=first["profileId"])
            with self.assertRaisesRegex(StoryError, "已有"):
                self.run_plan(method="api", profileId=first["profileId"])
            second = self.profiles.replace({"endpoint": url, "model": "second"})
            self.run_plan(method="api", profileId=second["profileId"])
            self.assertEqual(len(calls), 2)
            self.assertEqual([v["model"] for v in self.review.read()["versions"]],
                             ["second", "first", "本机规则"])

    def test_preview_reduces_only_unfinished_suffix_and_survives_restart(self):
        fail_at = {7, 9}

        def handle(payload):
            rows = json.loads(payload["messages"][-1]["content"])["lines"]
            first = rows[0]["n"]
            if first in fail_at:
                fail_at.remove(first)
                return 200, completion({}, reason="length")
            return 200, completion(response(rows))

        self.open("c")
        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "test"})
            self.run_plan("api", wait=False, chunkLines=6, profileId=profile["profileId"])
            job = self.wait("failed")
            self.assertEqual(job["nextLine"], 7)
            payload = dict(self.target(), profileId=profile["profileId"], runId=job["id"])
            for size in [True, 0, -1, 3, 7, "1"]:
                with self.subTest(size=size), self.assertRaises(StoryError):
                    self.jobs.replan({**payload, "chunkLines": size}, self.profiles)
            with self.assertRaises(StoryError):
                self.jobs.replan({**payload, "profileId": "changed"}, self.profiles)
            resize = dict(payload, chunkLines=2)
            old = self.jobs.replan(resize, self.profiles)
            plan = self.jobs.replan(resize, self.profiles)
            self.assertEqual((plan["nextLine"], plan["nextEnd"], plan["remainingRequests"]), (7, 8, 2))
            self.assertEqual(self.jobs.status()["job"]["chunkLines"], 6)
            self.assertNotIn("context", plan)
            self.assertEqual(len(calls), 2)
            for invalid in [dict(payload, retryPlanId=old["retryPlanId"], shareText=True),
                            dict(payload, retryPlanId=plan["retryPlanId"]), dict(resize, shareText=True)]:
                with self.assertRaises(StoryError):
                    self.jobs.resume(invalid, self.profiles)
            self.jobs.resume(dict(payload, retryPlanId=plan["retryPlanId"], shareText=True), self.profiles)
            job = self.wait("failed")
            self.assertEqual(job["completedParts"], 2)
            self.assertEqual(job["nextLine"], 9)
            self.restart()
            with self.assertRaises(StoryError):
                self.jobs.resume(dict(payload, retryPlanId=plan["retryPlanId"], shareText=True), self.profiles)
            self.jobs.resume(dict(payload, shareText=True), self.profiles)
            job = self.wait()
            self.assertEqual((job["completedParts"], job["parts"], job["requests"]), (3, 3, 3))
            batches = [json.loads(r[2]["messages"][-1]["content"])["lines"] for r in calls]
            self.assertEqual([(rows[0]["n"], rows[-1]["n"]) for rows in batches],
                             [(1, 6), (7, 10), (7, 8), (9, 10), (9, 10)])
            self.assertEqual([row["n"] for row in self.review.read()["lines"]], list(range(1, 11)))

    def test_failed_part_local_review_is_explicit_skipped_on_batch_and_not_sent_as_fact(self):
        def handle(payload):
            rows = json.loads(payload["messages"][-1]["content"])["lines"]
            if rows[0]["n"] == 5:
                return 200, completion({})
            return 200, completion(response(rows))
        self.open("c")
        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "test"})
            self.run_plan("api", wait=False, chunkLines=4, profileId=profile["profileId"])
            job = self.wait("failed")
            payload = dict(self.target(), profileId=profile["profileId"], runId=job["id"])
            plan = self.jobs.replan(dict(payload, localOnce=True), self.profiles)
            self.assertEqual((plan["nextLine"], plan["nextEnd"], plan["remainingRequests"]), (5, 8, 1))
            self.assertEqual(len(calls), 2)
            self.jobs.resume(dict(payload, retryPlanId=plan["retryPlanId"], shareText=True), self.profiles)
            job = self.wait()
            self.assertEqual((job["completedParts"], job["parts"], job["localParts"], job["requests"]), (3, 3, 1, 2))
            batches = [json.loads(r[2]["messages"][-1]["content"]) for r in calls]
            self.assertEqual([rows["lines"][0]["n"] for rows in batches], [1,5,9])
            self.assertEqual(batches[-1]["context"], {})
            result = self.review.read()
            self.assertEqual(result["meta"]["localLines"], 4)
            self.assertTrue(all(row["manualPart"] and row["review"] for row in result["lines"][4:8]))
            self.assertEqual(self.apply(self.batch("c"))["selected"], 6)
            self.assertEqual(self.review.read()["pendingCount"], 4)

    def test_corrupt_progress_does_not_authorize_retry(self):
        from studio.story_retry import offset
        for bad in [[{}], [{"lines": []}], [{"lines": [{"n": True}]}], [{"lines": [{"n": 2}]}],
                    [{"lines": [{"n": 1}, {"n": 3}]}], []]:
            with self.subTest(bad=bad), self.assertRaises(StoryError):
                offset(bad, {"currentPart": 1}, 10)


    def test_failed_partial_api_call_resumes_from_the_verified_part_after_restart(self):
        fail = [True]
        def handle(payload):
            data = json.loads(payload["messages"][-1]["content"])
            rows = data["lines"]
            if rows[0]["n"] == 5 and fail[0]:
                fail[0] = False
                return 200, completion({"scenes": [], "lines": []})
            return 200, completion(response(rows))
        self.open("c")
        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "local", "key": "fixture-secret"})
            expected = self.run_plan("api", wait=False, chunkLines=4, profileId=profile["profileId"])
            job = self.wait("failed")
            self.assertIn("未通过核对", job["error"])
            self.assertEqual((job["completedParts"], job["currentPart"]), (1, 1))
            self.assertFalse(self.review.read()["available"])
            self.restart()
            self.assertEqual(self.jobs.status()["job"]["id"], expected["id"])
            payload = dict(self.target(), profileId=profile["profileId"], runId=job["id"])
            with self.assertRaises(StoryError):
                self.jobs.resume(payload, self.profiles)
            self.assertEqual(len(calls), 2)
            self.jobs.resume(dict(payload, shareText=True), self.profiles)
            self.assertEqual(self.wait()["completedParts"], 3)
            self.assertEqual(len(self.review.read()["lines"]), 10)
            requests = [json.loads(r[2]["messages"][-1]["content"]) for r in calls]
            self.assertEqual([request["lines"][0]["n"] for request in requests], [1, 5, 5, 9])
            self.assertEqual(requests[2]["context"]["events"][0]["title"], "渡口重逢")
            self.assertFalse(any(b"fixture-secret" in file.read_bytes() for file in self.root.glob("*") if file.is_file()))

    def test_pause_during_http_keeps_chapters_accessible_before_resuming(self):
        sent, release = threading.Event(), threading.Event()
        def handle(payload):
            sent.set()
            release.wait(8)
            return 200, completion(response(json.loads(payload["messages"][-1]["content"])["lines"]))
        self.open("c")
        with service(handle) as (url, calls):
            profile = self.profiles.replace({"endpoint": url, "model": "local"})
            job = self.run_plan("api", wait=False, chunkLines=4, profileId=profile["profileId"])
            try:
                self.assertTrue(sent.wait(5))
                self.open("a")
                with self.assertRaises(StoryError):
                    self.run_plan()
                self.assertEqual(self.jobs.pause(dict(self.target(), runId=job["id"]))["job"]["status"], "pausing")
            finally:
                release.set()
            self.assertEqual(self.wait("paused")["completedParts"], 1)
            self.assertEqual(len(calls), 1)
            self.jobs.resume(dict(self.target(), runId=job["id"], profileId=profile["profileId"],
                                  shareText=True), self.profiles)
            self.wait()
            self.assertEqual(self.jobs.chapter, "a")
            self.assertTrue(self.review.read("c")["available"])
            self.assertFalse(self.review.read("a")["available"])

    def test_unapproved_or_changed_destination_and_changed_chapter_stop_before_more_calls(self):
        self.open("c")
        with service(lambda _: (429, {"private": "message"})) as (url, calls):
            current = self.profiles.replace({"endpoint": url, "model": "first"})
            plan = self.jobs.plan(dict(self.target(), method="api", profileId=current["profileId"]), self.profiles)
            args = dict(self.target(), planId=plan["planId"], profileId=current["profileId"])
            with self.assertRaises(StoryError):
                self.jobs.start(args, self.profiles)
            self.assertEqual(len(calls), 0)
            self.jobs.start(dict(args, shareText=True), self.profiles)
            job = self.wait("failed")
            self.assertIn("429", job["error"])
            self.assertNotIn("private", job["error"])
            self.profiles.replace({"endpoint": url, "model": "second"})
            args = dict(self.target(), runId=job["id"], shareText=True, profileId=current["profileId"])
            with self.assertRaises(StoryError):
                self.jobs.resume(args, self.profiles)
            self.profiles.replace({"endpoint": url, "model": "first"})
            state = self.studio.state()
            state["lines"][0]["text"] = "这句不能发送"
            self.studio.put_state(state)
            self.jobs.resume({**args, **self.target()}, self.profiles)
            self.assertIn("修改", self.wait("failed")["error"])
            self.assertEqual(len(calls), 1)

    def test_sequential_adoption_keeps_analyzed_unopened_splits_over_restart(self):
        self.run_plan(chapterRange=None)
        before = self.jobs.state("b")["lines"]
        first = self.apply(self.batch("a"))
        self.assertEqual(first["newRoles"], ["林舟"])
        self.assertEqual(self.jobs.state("b")["lines"], before)
        self.assertNotIn("b", self.studio.store["library"]["chapters"])
        self.assertFalse(self.review.read("b")["stale"])
        self.restart()
        self.open("b")
        self.assertEqual(self.jobs.state("b")["lines"], before)
        second = self.apply(self.batch("b"))
        self.assertEqual(second["newRoles"], [])
        self.assertEqual(self.jobs.state("a")["lines"][2]["role"], self.jobs.state("b")["lines"][1]["role"])
        self.undo(second)
        self.assertEqual(self.jobs.state("b")["lines"], before)
        self.undo(first)
        self.assertEqual(len(self.studio.state()["roles"]), 2)

    def test_alias_is_preserved_in_proposals_and_manual_saves_without_duplicate_roles(self):
        state = self.studio.state()
        before = server.fingerprint(state)
        state["roles"][1]["aliases"] = ["林舟", "小晚", "小晚"]
        state = self.studio.put_state(state)
        self.assertEqual(state["roles"][1]["aliases"], ["林舟", "小晚"])
        self.assertEqual(before, server.fingerprint(state))
        self.run_plan()
        suggestion = self.review.read()
        self.assertEqual(suggestion["lines"][2]["speakerId"], "wan")
        self.assertFalse(suggestion["characters"])
        self.assertFalse(self.apply(self.batch("a"))["newRoles"])
        self.restart()
        self.assertEqual(self.studio.state()["roles"][1]["aliases"], ["林舟", "小晚"])
        for bad in (True, "错误", [None], ["x"] * 65):
            state = self.studio.state()
            state["roles"][1]["aliases"] = bad
            with self.assertRaises(server.APIError):
                self.studio.put_state(state)

    def test_renamed_unused_role_cannot_be_recreated_from_an_old_suggestion(self):
        state = self.studio.state()
        state["roles"][1]["aliases"] = ["林舟"]
        self.studio.put_state(state)
        self.run_plan()
        state = self.studio.state()
        state["roles"][1]["name"] = "苏晓"
        self.studio.put_state(state)
        reading = self.review.read()
        self.assertFalse(reading["characters"])
        self.assertFalse(reading["lines"][2]["suggested"])
        self.assertIn("更名", reading["lines"][2]["warning"])

    def test_empty_fresh_draft_then_same_title_different_manuscript_isolated(self):
        draft = server.Studio(self.root / "draft", self.root, desktop_mode=True, start_worker=False)
        self.addCleanup(draft.close_worker)
        j = draft.story
        with self.assertRaises(StoryError):
            j.plan(dict(bookId="draft", chapterId=None, rev=0, method="rules"), self.profiles)
        value = draft.state()
        value.update(draftSourceId="1" * 64, lines=[{"id": "l1", "role": "narrator", "text": "天亮了。"}])
        updated = draft.put_state(value)
        args = dict(bookId="draft", chapterId=None, rev=1, method="rules")
        info = j.plan(args, self.profiles)
        j.start(dict(args, planId=info["planId"]), self.profiles)
        j._thread.join(8)
        item = {"chapterId": None, "proposalId": draft.story_review.read()["meta"]["id"]}
        draft.story_review.apply(dict(args, items=[item]))
        self.assertEqual(draft.story_review.read()["appliedCount"], 1)
        updated.update(rev=2, draftSourceId="2" * 64)
        draft.put_state(updated)
        self.assertIsNone(j.status()["job"])
        self.assertIsNone(j.status()["undo"])
        self.assertFalse(draft.story_review.read()["available"])
