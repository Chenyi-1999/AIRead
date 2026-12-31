"""Character settings in a synthetic book. HTTP calls go only to loopback doubles."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from studio import server, story_arc_ai as ai, story_arc_samples, story_arcs as arcs, story_outline, story_performance
from studio.story_provider import Profiles, StoryError
from studio.tests.test_story_workflow import role
from studio.tests.test_story_provider import service, completion


def sample_manifest():
    return {"id": "harbor", "title": "渡口来信", "model": "qwen3",
            "roles": [role(), role("wan", "苏晚"), role("zhou", "林舟")],
            "chapters": [{"id": key, "name": "第" + str(i) + "章", "text": text}
                         for i, (key, text) in enumerate([
                             ("z", "李追远对苏晚说：“太好了！”\n苏晚对李追远低声说：“别怕。”"),
                             ("m", "李追远对苏晚说：“太好了！”\n李追远对林舟说：“太好了！”"),
                             ("a", "李追远对苏晚说：“太好了！”\n李追远低声说：“船来了。”"),
                             ("s", "李追远对苏晚说：“太好了！”\n天边只有三点微光。"),
                             ("b", "李追远对苏晚说：“太好了！”\n河对岸，有人在回信。")], 1)]}


def setup_data():
    return {"base": {"temperament": "极少流露情绪", "emotion": "calm", "expression": 10, "direction": "尾音放平"},
            "nodes": [{"chapterId": "b", "label": "戒备", "transition": "step", "expression": 5},
                      {"chapterId": "a", "label": "初次信任", "expression": 50, "direction": "重音放松"}],
            "links": [{"chapterId": "m", "targetId": "wan", "label": "老友", "delta": 15, "direction": "轻声"},
                      {"chapterId": "s", "targetId": "wan", "label": "误会", "delta": -20}]}


def reply(base_sample=1, target="苏晚", link_sample=1):
    return {"base": dict(arcs.BASE, temperament="克制，先思考再说", expression=20, emotion="calm",
                         direction="短暂停顿", sample=base_sample),
            "nodes": [{"sample": 1, "label": "等待", "transition": "step", "expression": 22}],
            "links": [{"sample": link_sample, "target": target, "label": "信任", "delta": 10}]}


class PerformancePrecision(unittest.TestCase):
    def test_long_ramps_round_half_up_in_both_directions(self):
        book = SimpleNamespace(order={f"c{i}": i for i in range(101)})
        for start, end in ((10, 60), (60, 10)):
            profile = {"base": dict(arcs.BASE, expression=start), "links": [],
                       "nodes": [{"chapterId": "c100", "expression": end, "emotion": "inherit",
                                  "transition": "smooth"}]}
            for key, offset in book.order.items():
                with self.subTest(start=start, chapter=offset + 1):
                    result = story_performance.stage(book, profile, key)
                    expected = start + (0.5 if end > start else -0.5) * offset
                    self.assertEqual(result["expression"], int(expected + 0.5))

    def test_sensitivity_is_rounded_only_after_the_expression_limit(self):
        base = dict(arcs.BASE, sensitivity=20, variation=50)
        for power, limit, expected in ((45, 100, 32), (85, 100, 60), (45, 50, 16), (45, 30, 9)):
            with self.subTest(power=power, limit=limit):
                _, strength, _ = story_performance._tone(base, "happy", power, "auto", limit, None,
                                                        explicit=True, urgent=False)
                self.assertEqual(strength, expected)


class CharacterArcs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "library-book.json").write_text(json.dumps(sample_manifest()), encoding="utf-8")
        self.profiles = Profiles(environ={}, desktop=True)
        self.start()
        self.studio.open_chapter(dict(rev=self.target()["rev"], chapterId="z"))

    def start(self):
        self.studio = server.Studio(self.root, self.root, desktop_mode=True, start_worker=False)
        self.addCleanup(self.studio.close_worker)
        self.jobs = self.studio.story
        self.review = self.studio.story_review

    def target(self):
        return dict(bookId=self.jobs.book_id, chapterId=self.jobs.chapter or None,
                    rev=self.studio.store["state"]["rev"])

    def edit(self, **fields):
        return arcs.edit(self.jobs, dict(self.target(), **fields))

    def save(self, data=None, **overrides):
        args = dict(name="李追远", action="save", confirmed=True,
                    token=self.edit()["token"], profile=setup_data() if data is None else data)
        args.update(overrides)
        return self.edit(**args)

    def run_rules(self):
        plan = self.jobs.plan(dict(self.target(), method="rules", chapterRange=None), self.profiles)
        self.jobs.start(dict(self.target(), planId=plan["planId"], profileId=None, shareText=False), self.profiles)
        self.jobs._thread.join(15)
        self.assertEqual(self.jobs.status()["job"]["status"], "done")

    def plan(self, endpoint, **opts):
        config = self.profiles.replace({"endpoint": endpoint, "model": "fixture"})
        request = dict(self.target(), token=self.edit()["token"], profileId=config["profileId"], name="李追远")
        request.update(opts)
        return ai.plan(self.jobs, request, self.profiles)

    def approved(self, plan, **kwargs):
        payload = dict(self.target(), planId=plan["planId"], profileId=plan["profileId"],
                       shareText=True, token=self.edit()["token"])
        payload.update(kwargs)
        return ai.suggest(self.jobs, payload, self.profiles)


    def test_pending_prebook_settings_are_versioned_and_do_not_register_or_touch_voices(self):
        original = copy.deepcopy(self.studio.store)
        self.assertFalse(self.jobs.db.path.exists())
        self.assertEqual(self.edit()["profiles"], [])
        self.assertFalse(self.jobs.db.path.exists())
        with self.assertRaises(StoryError):
            self.save(confirmed=False)
        self.assertFalse(self.jobs.db.path.exists())
        result = self.save()
        self.assertTrue(result["profiles"][0]["pending"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.studio.store, original)
        self.assertEqual(self.save()["token"], result["token"])
        with self.assertRaisesRegex(StoryError, "已变化"):
            self.save(token="")
        self.studio.close_worker()
        self.start()
        self.assertEqual(self.edit(), {k: v for k, v in result.items() if k != "savedId"})
        empty = self.edit(action="reset", confirmed=True, token=result["token"], roleId=result["savedId"])
        self.assertEqual(empty["profiles"], [])
        self.assertTrue(empty["token"])
        restored = self.edit(action="undo", confirmed=True, token=empty["token"])
        self.assertEqual(restored["profiles"], result["profiles"])
        self.assertFalse(restored["canUndo"])
        with self.assertRaises(StoryError):
            self.edit(action="undo", confirmed=True, token=restored["token"])

    def test_catalog_ramp_step_direction_and_no_spoilers(self):
        self.save()
        self.run_rules()
        rows = [self.review.read(k)["lines"][1] for k in "zmasb"]
        self.assertEqual([r["arc"]["expression"] for r in rows], [10, 30, 50, 50, 5])
        self.assertEqual([r["arc"]["limit"] for r in rows], [10, 45, 65, 30, 0])
        self.assertEqual([r["arc"]["relation"] for r in rows], ["", "老友", "老友", "误会", "误会"])
        self.assertEqual(rows[0]["emotion"], "calm")
        self.assertEqual(rows[0]["arc"]["sourceEmotion"], "happy")
        self.assertEqual([r["intensity"] for r in rows], [6, 26, 38, 17, 0])
        self.assertTrue(rows[1]["arc"]["gradual"])
        self.assertFalse(rows[3]["arc"]["gradual"])
        self.assertNotIn("初次信任", str(rows[1]))
        self.assertNotIn("重音放松", rows[1]["direction"])
        self.assertIn("轻声", rows[1]["direction"])
        self.assertIn("重音放松", rows[2]["direction"])
        self.assertEqual(self.review.read("m")["lines"][3]["arc"]["limit"], 30)
        self.assertEqual(self.review.read("a")["lines"][3]["arc"]["limit"], 50)
        for i in (0, 2, 3):
            self.assertNotIn("arc", self.review.read("z")["lines"][i])
        meta, raw = self.jobs.db.proposal(self.jobs.scope, "z")
        self.assertNotIn("arc", raw["lines"][1])
        self.assertEqual(raw["lines"][1]["emotion"], "happy")

    def test_acting_directions_do_not_repeat_or_cancel_a_more_specific_cue(self):
        self.save({"base": {"direction": "起音放重，句尾放平", "expression": 60, "variation": 20},
                   "nodes": [{"chapterId": "m", "label": "愿意表达", "expression": 60,
                              "direction": "语尾略抬，带一点笑意"}],
                   "links": [{"chapterId": "m", "targetId": "wan", "label": "重逢", "delta": 10,
                              "direction": "轻声起句，尾音放低"}]})
        self.run_rules()
        with_friend, other = self.review.read("m")["lines"][1::2]
        self.assertIn("轻声起句，尾音放低", with_friend["direction"])
        self.assertIn("语尾略抬", other["direction"])
        self.assertNotIn("语尾略抬", with_friend["direction"])
        for line in (with_friend, other):
            self.assertEqual(line["direction"].count("带一点笑意"), 1)
            self.assertNotIn("句尾放平", line["direction"])
            self.assertNotIn("句末自然放松", line["direction"])
            self.assertIn("句末自然放松", line["arc"]["sourceDirection"])

    def test_changes_reproject_raw_candidates_and_bind_exact_batch(self):
        self.run_rules()
        original = self.review.read("m")
        items = [dict(chapterId=k, proposalId=self.review.read(k)["meta"]["id"]) for k in "zma"]
        self.assertNotIn("arc", original["lines"][1])
        token = self.save()["token"]
        after = self.review.read("m")
        self.assertEqual(original["meta"]["id"], after["meta"]["id"])
        self.assertEqual(after["lines"][1]["arc"]["relation"], "老友")
        preview = self.review.preview(dict(self.target(), items=items))
        self.assertEqual(preview["arcToken"], token)
        with self.assertRaisesRegex(StoryError, "人物设定"):
            self.review.apply(dict(self.target(), items=items))
        self.save({"base": {"expression": 99}})
        with self.assertRaisesRegex(StoryError, "人物设定"):
            self.review.apply(dict(self.target(), items=items, arcToken=token))
        current = self.save()
        result = self.review.apply(dict(self.target(), items=items, arcToken=current["token"]))
        self.assertEqual(result["newRoles"], ["李追远"])
        self.assertFalse(self.edit()["profiles"][0]["pending"])
        self.assertEqual(self.jobs.state("m")["lines"][1]["intensity"], 26)
        self.assertNotIn("arc", self.jobs.state("m")["lines"][1])
        self.save({"base": {"expression": 100}})
        self.assertEqual(self.jobs.state("m")["lines"][1]["intensity"], 26)
        self.assertNotIn("arc", self.review.read("m")["lines"][1])
        self.review.undo(dict(self.target(), editionId=result["undo"]["id"]))
        self.assertEqual(self.jobs.state("m")["lines"][1]["role"], "narrator")

    def test_listener_recast_draft_and_explicit_manual_choice_win(self):
        self.run_rules()
        token = self.save()["token"]
        report = self.review.read("m")
        args = dict(self.target(), reviewChapterId="m", proposalId=report["meta"]["id"])
        changes = [{"n": 2, "listenerId": "zhou"}, {"n": 4, "listenerId": "wan"}]
        preview = self.review.recast(dict(args, rows=changes, arcToken=token))
        self.assertEqual([r["arc"]["limit"] for r in preview["rows"]], [30, 45])
        changed = self.review.recast(dict(args, rows=[{"n": 2, "role": "zhou"}], arcToken=token))["rows"][0]
        self.assertIsNone(changed["arc"])
        self.assertEqual(changed["intensity"], 58)
        with self.assertRaises(StoryError):
            self.review.recast(dict(args, rows=[{"n": 2, "listenerId": "narrator"}], arcToken=token))
        draft = self.review.save_draft(dict(args, token=None, rows=[dict(n=2, pick=True, edit={"listenerId": "zhou"})]))
        self.assertEqual(self.review.read("m")["draft"]["rows"][0]["edit"], {"listenerId": "zhou"})
        changes[1].update(emotion="sad", intensity=92, direction="压住鼻音")
        item = dict(chapterId="m", proposalId=args["proposalId"], rows=changes, draftToken=draft["token"])
        self.review.apply(dict(self.target(), items=[item], arcToken=token))
        script = self.jobs.state("m")["lines"]
        self.assertEqual(script[1]["intensity"], 17)
        self.assertEqual((script[3]["emotion"], script[3]["intensity"], script[3]["direction"]), ("sad", 92, "压住鼻音"))
        self.assertNotIn("listenerId", script[1])
        self.assertEqual(self.review.read("m")["lines"][1]["target"], "林舟")
        listing = story_outline.explore(self.jobs, dict(self.target(), person="李追远", peer="苏晚", view="lines"))
        hits = [item for item in listing["items"] if item["chapterId"] == "m"]
        self.assertEqual([r["focus"] for r in hits], [4])
        self.assertEqual(hits[0]["cue"]["intensity"], 92)

    def test_outline_and_review_match_a_vocative_in_a_never_opened_chapter(self):
        self.studio.book.chapters["s"]["text"] = "李追远说：“阿宁，你终于回来了！”"
        self.run_rules()
        self.assertNotIn("s", self.studio.store["library"]["chapters"])
        self.assertFalse(self.review.read("s")["lines"][1].get("target"))
        self.save({"base": {"expression": 40}, "links": [
            {"chapterId": "s", "target": "阿宁", "delta": 20, "label": "信赖"}]})
        row = self.review.read("s")["lines"][1]
        self.assertEqual((row["target"], row["arc"]["limit"]), ("阿宁", 60))
        result = story_outline.explore(self.jobs, dict(self.target(), person="李追远", peer="阿宁", view="lines"))
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["cue"]["intensity"], row["intensity"])
        self.assertNotIn("s", self.studio.store["library"]["chapters"])

    def test_manually_corrected_speaker_and_listener_are_consistent_after_apply_and_undo(self):
        token = self.save({"base": {"expression": 60},
                           "links": [{"chapterId": "z", "targetId": "wan", "delta": 10, "label": "旧识"}]},
                          roleId="zhou", name="林舟")["token"]
        self.run_rules()
        report = self.review.read("m")
        args = dict(self.target(), reviewChapterId="m", proposalId=report["meta"]["id"], arcToken=token)
        rows = [{"n": 2, "role": "zhou", "listenerId": "wan"}]
        expected = self.review.recast(dict(args, rows=rows))["rows"][0]
        self.assertEqual(expected["arc"]["limit"], 70)
        item = dict(chapterId="m", proposalId=report["meta"]["id"], rows=rows)
        out = self.review.apply(dict(self.target(), items=[item], arcToken=token))
        item = self.review.read("m")["lines"][1]
        self.assertEqual(item["original"]["role"], "zhou")
        self.assertEqual(item["original"]["intensity"], expected["intensity"])
        self.assertEqual(item["speaker"], "林舟")
        def corrected():
            return story_outline.explore(self.jobs, dict(self.target(), person="林舟", peer="苏晚", view="lines"))
        self.assertEqual(corrected()["total"], 1)
        self.assertEqual(corrected()["items"][0]["cue"]["intensity"], expected["intensity"])
        self.review.undo(dict(self.target(), editionId=out["undo"]["id"]))
        self.assertEqual(corrected()["total"], 0)
        self.assertEqual(self.review.read("m")["lines"][1]["speaker"], "李追远")

    def test_invalid_or_duplicate_nodes_links_malformed_input_and_wrong_work_are_rejected(self):
        node = setup_data()["nodes"][0]
        rel = setup_data()["links"][0]
        for values in ({"base": {"expression": True}}, {"base": {"recovery": []}}, {"base": {"variation": -2}},
                       {"base": {"traits": "篡改角色"}}, {"base": {"temperament": "x" * 121}},
                       {"nodes": [node, node]}, {"nodes": [dict(node, chapterId="other")]},
                       {"links": [rel, rel]}, {"links": [dict(rel, targetId="narrator")]},
                       {"links": [dict(rel, targetId="", target="李追远")]}, {"links": [dict(rel, delta=120)]}):
            with self.subTest(values=values), self.assertRaises(StoryError):
                self.save({"base": {}, **values})
        with self.assertRaises(StoryError):
            arcs.edit(self.jobs, dict(self.target(), bookId="foreign"))
        self.assertFalse(self.jobs.db.path.exists())

    def test_live_trial_matches_review_without_a_profile_or_cast_write(self):
        args = dict(self.target(), name="李追远", token="", profile=setup_data(),
                    at="m", targetId="wan", emotion="happy", intensity=58)
        before = copy.deepcopy(self.studio.store)
        examples = arcs.trial(self.jobs, args)["examples"]
        self.assertFalse(self.jobs.db.path.exists())
        self.assertEqual(self.studio.store, before)
        self.assertEqual([v["intensity"] for v in examples], [6, 26, 0])
        self.assertEqual([v["limit"] for v in examples], [10, 45, 0])
        with self.assertRaises(StoryError):
            arcs.trial(self.jobs, dict(args, at="other-book"))
        with self.assertRaises(StoryError):
            arcs.trial(self.jobs, dict(args, intensity=0.5))
        self.save()
        self.run_rules()
        for example in examples:
            real = self.review.read(example["chapterId"])["lines"][1]
            self.assertEqual((example["emotion"], example["intensity"], example["limit"]),
                             (real["emotion"], real["intensity"], real["arc"]["limit"]))

    def test_recovery_stays_local_to_speaker_listener_scene_and_only_one_followup(self):
        self.save({"base": dict(expression=100, recovery="slow")})
        book = arcs.Book(self.jobs)
        def row(n, emotion="auto", intensity=0, **props):
            return dict(n=n, speaker="李追远", target="苏晚", emotion=emotion,
                        intensity=intensity, direction="", **props)
        def perform(rows, boundary=0):
            scenes = [{"kind": "present", "last": len(rows)}]
            if boundary:
                scenes.insert(0, {"kind": "present", "last": boundary})
            book.apply("m", rows, scenes)
            return rows
        strong = lambda: row(1, "sad", 90)
        rows = perform([strong(), row(2), row(3)])
        self.assertEqual([r["emotion"] for r in rows], ["sad", "sad", "auto"])
        self.assertEqual(rows[1]["intensity"], 29)
        self.assertTrue(rows[1]["arc"]["held"])
        for changed in (dict(row(2), target="林舟"), dict(row(2), target=""), row(2, review=True),
                        row(2, delivery="urgent"), row(2, "calm", 0)):
            with self.subTest(row=changed):
                self.assertFalse(perform([strong(), changed])[1]["arc"]["held"])
        self.assertFalse(perform([strong(), row(2)], 1)[1]["arc"]["held"])
        for flag in ("locked", "applied", "manualPart"):
            protected = row(1, "happy", 70, **{flag: True})
            self.assertNotIn("arc", perform([protected])[0])
        self.assertEqual(story_performance._tone(dict(arcs.BASE), "happy", 90, "auto", 0, None,
                                               explicit=False, urgent=False)[1], 0)

    def test_late_manual_role_can_resolve_preset_without_merging_two_actors(self):
        self.save()
        state = copy.deepcopy(self.studio.store["state"])
        state["roles"].append(role("li", "李追远"))
        self.studio.put_state(state)
        self.assertEqual(self.edit()["profiles"][0]["roleId"], "li")
        new = self.save({"base": {"expression": 19}}, roleId="li")
        self.assertEqual(len(new["profiles"]), 1)
        self.assertEqual(new["profiles"][0]["storedId"], "li")
        state = copy.deepcopy(self.studio.store["state"])
        state["roles"][-1]["name"] = "追远"
        self.studio.put_state(state)
        self.assertEqual(self.edit()["profiles"][0]["name"], "追远")
        state = copy.deepcopy(self.studio.store["state"])
        state["roles"].pop()
        state["roles"].append(role("other", "追远"))
        self.studio.put_state(state)
        self.assertEqual(self.edit()["count"], 0)
        self.assertTrue(self.edit()["profiles"][0]["inactive"])

    def test_link_does_not_silently_transfer_to_another_character_with_the_same_name(self):
        self.save()
        state = copy.deepcopy(self.studio.store["state"])
        state["roles"] = [r for r in state["roles"] if r["id"] != "wan"] + [role("new-wan", "苏晚")]
        for line in state["lines"]:
            if line["role"] == "wan":
                line["role"] = "new-wan"
        self.studio.put_state(state)
        view = self.edit()["profiles"][0]
        self.assertTrue(all(link["inactive"] for link in view["links"]))
        self.assertEqual(arcs.Book(self.jobs).at("m", view["roleId"])["links"], {})
        data = {key: view[key] for key in ("base", "nodes", "links")}
        with self.assertRaisesRegex(StoryError, "已失效"):
            self.save(data)
        for link in data["links"]:
            del link["inactive"]
            link["targetId"] = "new-wan"
        saved = self.save(data)["profiles"][0]
        self.assertFalse(any(link.get("inactive") for link in saved["links"]))
        self.assertIn("new-wan", arcs.Book(self.jobs).at("m", view["roleId"])["links"])

    def test_large_book_skips_untouched_chapters_but_keeps_dialogue_assigned_by_id(self):
        catalog = self.studio.book.chapters
        for i in range(700):
            key = "ch-" + str(i + 20)
            catalog[key] = {"id": key, "name": f"第{i + 20}章", "text": "船到了。" * 120}
        catalog["ch-209"]["text"] = "苏晚说：“明天出发。”"
        catalog["ch-400"]["lines"] = [{"id": "assigned", "role": "wan", "text": "雨下得真大。"}]
        catalog["ch-718"]["text"] = "苏晚望向窗外。"
        with service(lambda _: (200, completion(reply()))) as (ep, calls), patch.object(
                self.jobs, "state", wraps=self.jobs.state) as read:
            info = self.plan(ep, name="苏晚", chapterRange=None)
            self.assertFalse(calls)
            self.assertLessEqual(read.call_count, 8)
            self.assertEqual(info["chapters"], 705)
            self.assertIn("雨下得真大", str(info["samples"]))
            self.assertIn("明天出发", str(info["samples"]))
            self.assertIn("苏晚望向窗外", str(info["samples"]))
            self.assertTrue(all(c not in self.studio.store["library"]["chapters"] for c in ("ch-209", "ch-400", "ch-718")))

    def test_rare_speech_and_partners_are_not_lost_among_mentions(self):
        def chapter(i):
            return [{"kind": "原文提及", "n": 1, "ordinal": i, "listener": ""}]
        matches = [chapter(i) for i in range(350)]
        for i in (17, 127, 242):
            matches[i].append({"kind": "署名对白", "n": 2, "ordinal": i, "listener": "苏晚"})
        matches[127].append({"kind": "已分配对白", "n": 3, "ordinal": 127, "listener": "林舟"})
        for budget in (8, 24):
            sampled = story_arc_samples._select(matches, budget)
            self.assertEqual(len(sampled), budget)
            self.assertEqual(len({(r["ordinal"], r["n"]) for r in sampled}), budget)
            self.assertEqual({r["listener"] for r in sampled}, {"苏晚", "林舟", ""})
            self.assertIn(matches[17][1], sampled)
            self.assertIn(matches[242][1], sampled)
            self.assertIn(matches[127][2], sampled)

    def test_free_script_can_confirm_ai_temperament_and_relation_without_fake_chapters(self):
        self.studio = server.Studio(self.root / "free", self.root, start_worker=False, desktop_mode=True)
        self.addCleanup(self.studio.close_worker)
        self.jobs = self.studio.story
        state = copy.deepcopy(self.studio.store["state"])
        state["roles"] = [role(), role("wan", "苏晚")]
        state["lines"] = [{"id": "a", "role": "narrator", "text": "李追远对苏晚说："},
                          {"id": "b", "role": "narrator", "text": "“太好了！”"}]
        self.studio.put_state(state)
        self.assertIsNone(self.target()["chapterId"])
        with service(lambda _: (200, completion(reply()))) as (ep, calls):
            candidate = self.approved(self.plan(ep))["candidate"]
            self.assertIn("自由剧本", str(calls))
        self.assertFalse(self.edit()["profiles"])
        self.assertEqual(candidate["nodes"], [])
        self.assertEqual(candidate["links"][0]["chapterId"], "")
        cfg = self.save(candidate)
        script = self.studio.store["state"]
        self.assertEqual(len(script["roles"]), 2)
        self.assertEqual(len(script["lines"]), 2)
        self.assertEqual(self.edit()["count"], 1)
        self.assertEqual(cfg["profiles"][0]["links"][0]["targetId"], "wan")
        preview = arcs.trial(self.jobs, dict(self.target(), token=cfg["token"], name="李追远", profile=candidate,
                                             at="", targetId="wan", emotion="happy", intensity=80))
        self.assertEqual([r["intensity"] for r in preview["examples"]], [24])
        with self.assertRaises(StoryError):
            self.save(dict(candidate, nodes=[dict(chapterId="", expression=75, label="虚构")]))

    def test_same_quoted_evidence_cannot_be_attached_to_another_chapter(self):
        with service(lambda _: (200, completion(reply()))) as (ep, _):
            profile = self.approved(self.plan(ep))["candidate"]
        saved = self.save(profile)
        profile["nodes"][0]["chapterId"] = "s"
        with self.assertRaisesRegex(StoryError, "章节与原文依据"):
            self.save(profile)
        self.assertEqual(self.edit()["token"], saved["token"])

    def test_cited_attribution_and_text_are_verified_together(self):
        with service(lambda _: (200, completion(reply()))) as (ep, _):
            result = self.approved(self.plan(ep))["candidate"]
        evidence = result["base"]["evidence"]
        self.assertEqual(evidence["contextN"], 1)
        self.assertEqual(evidence["n"], 2)
        value = arcs.proof(self.jobs, dict(self.target(), evidence=evidence))
        self.assertIn("李追远对苏晚", value["quote"])
        self.assertIn("太好了", value["quote"])
        state = copy.deepcopy(self.studio.store["state"])
        state["lines"][0]["text"] = "李追远对林舟说："
        self.studio.put_state(state)
        with self.assertRaisesRegex(StoryError, "旧序号"):
            arcs.proof(self.jobs, dict(self.target(), evidence=evidence))
        with self.assertRaisesRegex(StoryError, "原文依据"):
            self.save(result)
        self.assertFalse(self.jobs.db.path.exists())


    def test_ai_permission_scope_explicit_acceptance_and_no_unrequested_data(self):
        with service(lambda _: (200, completion(reply()))) as (ep, calls):
            before = copy.deepcopy(self.studio.store)
            p = self.plan(ep, chapterRange={"startChapterId": "m", "endChapterId": "a"})
            self.assertFalse(calls)
            self.assertEqual({r["chapterId"] for r in p["samples"]}, {"m", "a"})
            self.assertEqual(p["samples"][0]["listener"], "苏晚")
            with self.assertRaises(StoryError):
                self.approved(p, shareText=False)
            with self.assertRaises(StoryError):
                self.approved(p, planId="fake")
            self.assertFalse(calls)
            candidate = self.approved(p)
            self.assertFalse(candidate["saved"])
            self.assertEqual(self.studio.store, before)
            self.assertFalse(self.jobs.db.path.exists())
            self.assertEqual(self.edit()["profiles"], [])
            self.assertEqual(json.loads(calls[0][2]["messages"][-1]["content"]), p["input"])
            self.assertNotIn("河对岸", str(calls))
            self.assertNotIn("渡口来信", str(calls))
            with self.assertRaises(StoryError):
                self.approved(p)
            self.assertEqual(len(calls), 1)
            saved = self.save(candidate["candidate"])
            self.assertEqual(saved["profiles"][0]["base"]["evidence"]["chapterId"], "m")
            self.assertEqual(saved["profiles"][0]["links"][0]["targetId"], "wan")
            p = self.plan(ep)
            self.assertNotIn("克制，先思考再说", str(p["input"]))
            self.save()
            with self.assertRaises(StoryError):
                self.approved(p)
            self.assertEqual(len(calls), 1)

    def test_ai_hallucinations_extra_fields_and_stale_evidence_are_rejected(self):
        result = [reply(target="陌生人"), reply(base_sample=100), dict(reply(), voice="改声线"),
                  dict(reply(), nodes=[{"sample": 1, "chapterId": "s"}]), reply()]
        with service(lambda _: (200, completion(result.pop(0)))) as (ep, calls):
            for _ in range(4):
                p = self.plan(ep)
                with self.assertRaises(StoryError):
                    self.approved(p)
                self.assertFalse(self.jobs.db.path.exists())
            data = self.approved(self.plan(ep))["candidate"]
            data["base"]["evidence"]["digest"] = "0" * 64
            with self.assertRaisesRegex(StoryError, "原文依据"):
                self.save(data)
            self.assertFalse(self.jobs.db.path.exists())

    def test_book_and_profile_are_checked_before_and_after_request_without_blocking_edits(self):
        started, release = threading.Event(), threading.Event()

        def respond(_):
            started.set()
            release.wait(6)
            return 200, completion(reply())

        with service(respond) as (ep, calls):
            p = self.plan(ep)
            errors = []

            def call():
                try:
                    self.approved(p)
                except StoryError as exc:
                    errors.append(exc.status)

            t = threading.Thread(target=call)
            t.start()
            try:
                self.assertTrue(started.wait(5))
                with self.assertRaisesRegex(StoryError, "已在分析"):
                    self.approved(p)
                self.save()
            finally:
                release.set()
                t.join(8)
            self.assertEqual(errors, [409])
            self.assertEqual(self.edit()["profiles"][0]["base"]["expression"], 10)

    def test_compact_reader_schema_and_no_match_no_upload(self):
        def respond(payload):
            need = payload["response_format"]["json_schema"]["schema"]
            self.assertEqual(need["properties"]["关系"]["properties"]["对话依据"]["enum"][1], "1")
            self.assertNotIn("低落", need["properties"]["自然语气"]["enum"])
            return 200, completion({"底色": "性情内敛", "依据": "1", "自然语气": "自然", "外露上限": "15",
                                    "敏感度": "40", "语调起伏": "30", "平复速度": "很快平复",
                                    "平时读法": "轻声起句，尾音收住", "关系": {"对话依据": "1", "相处方式": "亲近",
                                    "外露增减": "10", "读法": "先停半拍，语调放平"}})

        with service(respond) as (ep, calls):
            config = self.profiles.replace({"endpoint": ep, "model": "fixture", "compact": True})
            args = dict(self.target(), token="", profileId=config["profileId"])
            with self.assertRaisesRegex(StoryError, "未找到"):
                ai.plan(self.jobs, dict(args, name="空白姓名"), self.profiles)
            self.assertFalse(calls)
            p = ai.plan(self.jobs, dict(args, name="李追远"), self.profiles)
            result = self.approved(p)["candidate"]
            self.assertEqual(result["base"]["expression"], 15)
            self.assertEqual(result["links"][0]["target"], "苏晚")
            self.assertEqual(result["links"][0]["delta"], 10)
            self.assertEqual(self.edit()["count"], 0)

