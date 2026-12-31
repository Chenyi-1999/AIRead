"""Extractive first pass and source/evidence contracts for API-assisted scripts."""
import copy
import json
import unittest

from studio import story_analysis as analysis
from studio import story_rules as rules
from studio.library import segment
from studio.story_provider import StoryError


def chapter(text, names=()):
    roles = [{"id": "n", "name": "旁白", "voice": "不发送的声音设定", "traits": "不发送的人物履历"}]
    roles.extend({"id": f"r{i}", "name": value} for i, value in enumerate(names))
    lines, _ = segment(text, roles, "c1")
    return {"lines": lines, "roles": roles, "chapter": "第一章", "title": "秘密标题"}


def response(rows, speaker="旁白"):
    first, last = rows[0]["n"], rows[-1]["n"]
    return {
        "scenes": [{"first": first, "last": last, "kind": "present", "title": "渡口重逢",
                    "summary": "久别的故人在渡口重逢。", "evidence": [first, last]}],
        "lines": [{"n": row["n"], "speaker": speaker, "delivery": "watch", "emotion": "calm", "intensity": 42,
                   "direction": "收住急意，再稳稳说完。", "reason": "人物需要安抚同伴",
                   "evidence": [row["n"]], "review": False, "inner": "心中焦急", "intent": "安抚同伴"}
                  for row in rows],
        "characters": [],
    }


class LocalStoryTests(unittest.TestCase):
    def test_extracts_complete_attributed_turn_at_twelfth_line(self):
        state = chapter("一。二。三。四。五。六。七。八。九。十。\n"
                        "“别怕。”苏晚轻声说，“我知道他在等谁。”\n汽笛响了。")
        result = rules.analyze(state)
        self.assertEqual([(s["first"], s["last"]) for s in result["scenes"]], [(1,10), (11,14)])
        last = result["scenes"][-1]
        self.assertIn("“别怕。”苏晚轻声说，“我知道他在等谁。”", last["summary"])
        self.assertEqual(last["title"], "苏晚 · 别怕")
        self.assertEqual(last["evidence"], [11, 12, 13, 14])

    def test_raised_or_lowered_volume_is_not_a_mood(self):
        result = rules.analyze(chapter("林舟低声问：“你看到了吗？”\n苏晚喊道：“看到了。”"))
        self.assertEqual([r["emotion"] for r in result["lines"]], ["auto"]*4)

    def test_standalone_speech_tags_are_avoided_in_local_titles(self):
        result = rules.analyze(chapter("苏晚说：“你答应过他。”\n他没有说话。"))
        self.assertEqual(result["scenes"][0]["title"], "苏晚 · 你答应过他")
        self.assertIn("苏晚说：“你答应过他。”", result["scenes"][0]["summary"])

    def test_quotes_split_into_several_beats_keep_speaker_evidence_and_objects(self):
        state = chapter("林舟对苏晚低声说：“我知道。你先去。”\n“别怕。”苏晚轻声说，“我知道他在哪儿。”")
        original = copy.deepcopy(state)
        result = rules.analyze(state)
        self.assertEqual(state, original)
        self.assertEqual([row["speaker"] for row in result["lines"]],
                         ["旁白", "林舟", "林舟", "苏晚", "旁白", "苏晚"])
        self.assertEqual(result["lines"][1]["target"], "苏晚")
        self.assertEqual(result["lines"][2]["evidence"], [1, 3])
        self.assertEqual(result["lines"][3]["emotion"], "calm")
        self.assertEqual({r["name"] for r in result["characters"]}, {"林舟", "苏晚"})

    def test_pronouns_objects_and_conflicting_names_require_review(self):
        for body in ("他向林舟说：“再见。”", "“我没看到。”", "众人喊道：“快跑！”",
                     "“我等他。”她说。", "老者说道：“凭什么？”"):
            data = rules.analyze(chapter(body, ("林舟",)))
            with self.subTest(body=body):
                self.assertFalse(data["characters"])
                self.assertTrue(any(row["review"] and not row["speaker"] for row in data["lines"]))
        conflict = rules.analyze(chapter("林舟说：“好。”苏晚答道。"))
        self.assertTrue(conflict["lines"][1]["review"])
        self.assertEqual(conflict["lines"][1]["speaker"], "")

    def test_narration_and_negation_do_not_inherit_a_characters_feeling(self):
        state = chapter("苏晚哽咽着说：“还来得及。”\n林舟说：“我并不害怕。”\n苏晚惊讶地说：“怎么会呢？”")
        rows = rules.analyze(state)["lines"]
        self.assertEqual([row["emotion"] for row in rows],
                         ["auto", "sad", "auto", "auto", "auto", "surprised"])
        self.assertEqual(rows[1]["delivery"], "release")
        self.assertEqual(rows[-1]["delivery"], "turn")

    def test_fictional_events_use_distinct_context_types_and_full_coverage(self):
        state = chapter("据说渡口有人。\n如果他还在就好了。\n她想起小时候的事。\n梦里总有一盏灯。\n天亮了。\n作者的话。")
        data = rules.analyze(state)
        self.assertEqual([s["kind"] for s in data["scenes"]],
                         ["reported", "hypothesis", "memory", "dream", "present", "extra"])
        self.assertEqual([n for scene in data["scenes"] for n in range(scene["first"], scene["last"] + 1)],
                         list(range(1, len(state["lines"]) + 1)))
        for scene in data["scenes"]:
            self.assertTrue(all(scene["first"] <= n <= scene["last"] for n in scene["evidence"]))

    def test_all_eight_emotions_and_no_automatic_reassignment_of_narration(self):
        examples = {"happy": "太好了", "angry": "滚开", "surprised": "怎么可能", "afraid": "救命",
                    "disgusted": "令人作呕", "sad": "我很难过", "melancholic": "真遗憾", "calm": "别担心"}
        for code, words in examples.items():
            rows = rules.analyze(chapter(f"林舟说：“{words}！”"))["lines"]
            self.assertEqual(rows[0]["emotion"], "auto")
            self.assertEqual(rows[1]["emotion"], code, words)
            self.assertTrue(0 < rows[1]["intensity"] <= 100)

    def test_first_pass_flags_mixed_manual_lines(self):
        data = chapter("他说了。")
        data["lines"][0]["text"] = "林舟问：“你还好吗？”苏晚没有回答。"
        row = rules.analyze(data)["lines"][0]
        self.assertTrue(row["review"])
        self.assertIn("拆句", row["warning"])


class StoryContractTests(unittest.TestCase):
    def setUp(self):
        self.state = chapter("林舟说：“再等一会儿。”\n她没有走。\n船近了。")
        self.end = len(self.state["lines"])
        self.messages = analysis.prompt(self.state, 0, self.end)
        self.source = json.loads(self.messages[1]["content"])
        self.raw = response(self.source["lines"])

    def check(self, value):
        return analysis.validate(value, self.state, 0, self.end)

    def test_prompt_has_only_source_cast_and_chapter_with_no_other_work_data(self):
        self.assertEqual([msg["role"] for msg in self.messages], ["system", "user"])
        self.assertNotIn("不发送", self.messages[1]["content"])
        self.assertNotIn(self.state["title"], self.messages[1]["content"])
        self.assertNotIn("voice", self.messages[1]["content"])
        self.assertEqual([entry["text"] for entry in self.source["lines"]],
                         [line["text"] for line in self.state["lines"]])
        self.assertEqual(self.source["cast"], ["旁白"])
        self.assertNotIn("id", self.source["lines"][0])

    def test_valid_named_speaker_uses_source_and_no_hidden_instructions_are_copied(self):
        self.raw["lines"][1].update(speaker="林舟", evidence=[1, 2], volume=900, model="unsafe",
                                     role="private", text=self.state["lines"][1]["text"])
        self.raw["characters"] = [{"name": "林舟", "gender": "男", "voice": "沉着清亮", "path": "../"},
                                  {"name": "虚构人物", "gender": "女"}]
        result = self.check(self.raw)
        self.assertFalse(result["lines"][1]["review"])
        self.assertEqual(result["lines"][1]["speaker"], "林舟")
        self.assertEqual(result["characters"], [{"name": "林舟", "gender": "男", "voice": "沉着清亮", "traits": ""}])
        self.assertFalse({"text", "volume", "model", "role"} & result["lines"][1].keys())
        memory = analysis.continuity(result)
        self.assertEqual(memory["voices"][-2]["speaker"], "林舟")
        self.assertNotIn("voice", memory["voices"][-2])

    def test_unverified_name_or_quoted_narration_stays_reviewable(self):
        self.raw["lines"][1].update(speaker="凭空起名", evidence=[1])
        row = self.check(self.raw)["lines"][1]
        self.assertTrue(row["review"])
        self.assertEqual(row["speaker"], "")
        self.raw["lines"][1]["speaker"] = "旁白"
        self.assertTrue(self.check(self.raw)["lines"][1]["review"])

    def test_no_incomplete_reordered_modified_or_unbounded_rows(self):
        edits = [("n", True), ("n", 6), ("text", "重写内容"), ("evidence", []), ("evidence", [False]),
                 ("evidence", [0]), ("evidence", [100]), ("delivery", None), ("intensity", 101),
                 ("emotion", "dubious"), ("direction", "\u0000"), ("direction", "声" * 261), ("review", "false")]
        for key, value in edits:
            raw = copy.deepcopy(self.raw)
            raw["lines"][0][key] = value
            with self.subTest(key=key), self.assertRaises(StoryError):
                self.check(raw)
        for key in ("first", "last", "evidence", "kind", "title", "summary"):
            raw = copy.deepcopy(self.raw)
            del raw["scenes"][0][key]
            with self.subTest(key=key), self.assertRaises(StoryError):
                self.check(raw)
        for rows in (self.raw["lines"][:-1], [], self.raw["lines"][::-1]):
            with self.assertRaises(StoryError):
                self.check(dict(self.raw, lines=rows))
        for update in ({"last": 1}, {"first": 2}, {"last": 9}, {"kind": "unknown"}, {"evidence": [100]}):
            with self.assertRaises(StoryError):
                self.check(dict(self.raw, scenes=[dict(self.raw["scenes"][0], **update)]))

    def test_duplicate_names_require_human_and_alias_is_resolved(self):
        self.state["roles"].append({"id": "a", "name": "林舟", "aliases": ["小舟"]})
        self.raw["lines"][1]["speaker"] = "小舟"
        self.assertEqual(self.check(self.raw)["lines"][1]["speaker"], "林舟")
        self.state["roles"].append({"id": "b", "name": "林舟"})
        self.assertTrue(self.check(self.raw)["lines"][1]["review"])

    def test_ranges_keep_ids_without_losing_source_and_move_speaking_tag(self):
        items = [{"text": text} for text in ["甲", "乙", "丙", "林舟道：", "“好。”", "丁", "甲" * 2100, "乙" * 950]]
        parts = list(analysis.chunks(items, 4))
        self.assertEqual(parts[0], (0, 3))
        self.assertEqual([n for first, end in parts for n in range(first, end)], list(range(len(items))))
        for first, end in parts:
            self.assertLessEqual(sum(len(x["text"]) for x in items[first:end]), analysis.MAX_PART_CHARS)
        for value in (False, 0, 3, -2, 33, None):
            with self.assertRaises(StoryError):
                list(analysis.chunks(items, value))
        with self.assertRaisesRegex(StoryError, "第 1 句"):
            list(analysis.chunks([{"text": "甲" * 2401}]))

    def test_request_boundaries_respect_dialogue_after_tags_and_hard_limits(self):
        items = [{"text": s} for s in ["一。", "二。", "苏晚说道：", "“先走！", "别回头。”",
                                         "“你呢？”", "林舟问。", "三。"]]
        self.assertEqual(list(analysis.chunks(items, 4)), [(0,2), (2,5), (5,8)])
        # Restarting at any verified boundary never repeats a covered line,
        # including after a provider failed partway through an unclosed quote.
        for variant in (items, items + [{"text": "“未完。"}] + [{"text": "长" * 1200}] * 40):
            for size in (1, 2, 4, 8, 16, 32):
                for start in range(len(variant)+1):
                    pieces = list(analysis.chunks(variant, size, resume_at=start))
                    self.assertEqual([n for a,b in pieces for n in range(a,b)], list(range(start, len(variant))))
                    for a,b in pieces:
                        self.assertLessEqual(b-a, size)
                        self.assertLessEqual(sum(len(row["text"]) for row in variant[a:b]), analysis.MAX_PART_CHARS)
