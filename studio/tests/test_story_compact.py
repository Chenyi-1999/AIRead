"""A local schema-constrained reader plus the shared transaction boundaries."""
import copy
import json
import unittest
from unittest.mock import Mock

from studio import story_compact as compact, story_rules
from studio.story_provider import Profile, Profiles, StoryError
from studio.tests.test_story_analysis import chapter
from studio.tests.test_story_provider import service, completion


def make_output(schema):
    if schema["type"] == "object":
        return {name: make_output(rule) for name, rule in schema["properties"].items()}
    if schema["type"] == "boolean":
        return True
    return schema["enum"][0] if "enum" in schema else "见到来人"


def serve_compact(payload):
    value = make_output(payload["response_format"]["json_schema"]["schema"])
    return 200, completion(value)


class Compact(unittest.TestCase):
    def test_mode_is_explicit_local_and_bound_to_consent(self):
        for endpoint, flag in [("https://example.com/v1", True), ("http://127.0.0.1", False)]:
            with self.assertRaises(StoryError):
                Profile.create(endpoint, "local", json_mode=flag, compact=True)
        plain = Profile.create("http://localhost:8080", "local")
        profile = Profile.create("http://localhost:8080", "local", compact=True)
        self.assertNotEqual(plain.signature, profile.signature)
        self.assertTrue(profile.public()["compact"])
        with self.assertRaises(StoryError):
            profile.complete([])
        env = {"AIREAD_STORY_URL": profile.endpoint, "AIREAD_STORY_MODEL": profile.model,
               "AIREAD_STORY_COMPACT": "1"}
        self.assertEqual(Profiles(environ=env).public()["profileId"], profile.signature)

    def test_probe_and_local_call_use_strict_response_format(self):
        state = chapter("她看了看门外。\n林舟低声问：“怎么了？”")
        hints = story_rules.analyze(state)["lines"]
        with service(serve_compact) as (endpoint, calls):
            profile = Profile.create(endpoint, "local", "key-only-in-headers", compact=True)
            self.assertTrue(profile.check()["ok"])
            part = compact.read(profile, state, 0, len(hints), hints)
        self.assertEqual(part["lines"][-1]["speaker"], "林舟")
        self.assertEqual(part["lines"][-1]["emotion"], "auto")
        self.assertEqual(len(calls), 2)
        for _, _, req in calls:
            self.assertTrue(req["response_format"]["json_schema"]["strict"])
            self.assertFalse(req["chat_template_kwargs"]["enable_thinking"])
            self.assertNotIn("key-only-in-headers", json.dumps(req))
        self.assertNotIn("门外", str(calls[0][2]))
        self.assertNotIn("不发送的声音设定", str(calls[1][2]))
        self.assertNotIn("秘密标题", str(calls[1][2]))

    def test_listener_choices_exclude_the_only_speaker_and_absent_cast(self):
        for text, choices in [
            ("钟声突然响起。\n苏晚惊讶地问：“你怎么会在这里？”", [""]),
            ("林舟进门。\n苏晚惊讶地问：“你怎么会在这里？”", ["", "林舟"]),
            ("小舟进门。\n苏晚惊讶地问：“你怎么会在这里？”", ["", "林舟"]),
        ]:
            with self.subTest(text=text):
                state = chapter(text, ["林舟", "苏晚", "白帆"])
                next(r for r in state["roles"] if r["name"] == "林舟")["aliases"] = ["小舟"]
                hints = story_rules.analyze(state)["lines"]
                profile = Mock()
                profile.complete.side_effect = lambda _, schema: make_output(schema)
                compact.read(profile, state, 0, 3, hints)
                schema = profile.complete.call_args.kwargs["schema"]
                self.assertEqual(schema["properties"]["句3"]["properties"]["听者"]["enum"], choices)

    def test_hold_suspect_speaker_and_preserve_inner_outer_difference(self):
        state = chapter("楼道里暗了。\n“快回来！”", ["林舟"])
        hints = story_rules.analyze(state)["lines"]
        schema = compact.schema(hints, "旁白")
        raw = make_output(schema)
        raw["句2"].update({"说话人": "林舟", "内心": "心里急得发慌", "语气": "平静", "强度": "适中"})
        model = Mock()
        model.complete.return_value = raw
        part = compact.read(model, state, 0, 2, hints)
        self.assertTrue(part["lines"][1]["review"])
        self.assertEqual(part["lines"][1]["inner"], "心里急得发慌")
        self.assertEqual(part["lines"][1]["emotion"], "calm")
        self.assertEqual(part["lines"][1]["intensity"], 55)
        self.assertEqual(part["lines"][0]["speaker"], "旁白")
        self.assertEqual(part["lines"][0]["emotion"], "auto")

    def test_short_warning_uses_the_original_and_rejects_unrelated_evidence(self):
        state = chapter("“快躲开！”力追远咬牙喊道。", ["力追远"])
        hints = story_rules.analyze(state)["lines"]
        raw = make_output(compact.schema(hints, "旁白"))
        raw["情节"] = "力追远试图阻止某人逃跑。"
        raw["句1"].update({"语气":"低落","意图":"阻止逃跑","依据":"本书说明让人平静地说"})
        model = Mock()
        model.complete.return_value = raw
        data = compact.read(model, state, 0, 2, hints)
        self.assertTrue(data["scenes"][0]["excerpt"])
        self.assertEqual(data["scenes"][0]["summary"], "“快躲开！”力追远咬牙喊道。")
        self.assertTrue(data["lines"][0]["review"])
        self.assertNotIn("阻止逃跑", str(data))
        self.assertNotIn("本书说明", str(data))
        self.assertIn("示警", data["lines"][0]["intent"])

    def test_a_neighbour_and_unfounded_flashback_cannot_be_the_current_scene(self):
        for text, claim, issue in (
                ("雨停了。小张收起伞。对面的钟声响了。", "对面的钟声响了。", "相邻"),
                ("门铃响了。小张跑去开门。", "小张回忆起儿时的老房子。", "回忆"),
                ("她在门口挥手。小张来接他回家。", "小张挥手告别。", "送别"),
                ("天亮了。门外有脚步声。", "小张把伞放进了包里。", "相邻")):
            with self.subTest(claim=claim):
                state = chapter(text, ["小张"])
                hints = story_rules.analyze(state)["lines"]
                raw = make_output(compact.schema(hints[:2], "旁白"))
                raw.update(标题="门口", 场景="现场", 情节=claim)
                model = Mock()
                model.complete.return_value = raw
                context = {"events":[{"kind":"present","title":"收伞","summary":"小张把伞放进了包里。"}]}
                part = compact.read(model, state, 0, 2, hints, context)
                scene = part["scenes"][0]
                self.assertTrue(scene["excerpt"])
                self.assertIn(issue, scene["warning"])
                self.assertEqual(scene["summary"], "".join(x["text"] for x in state["lines"][:2]))
                self.assertEqual(compact.analysis.continuity(part)["events"], [])

    def test_anchored_memory_and_real_goodbye_survive(self):
        for source, claim in (("三年前，他们来接他回家。今日，他来送别他们。", "小张回忆三年前的迎接，今日来送别。"),
                              ("他忆起旧事。她也记起了那间铺子。", "两人回忆起旧事。")):
            state = chapter(source)
            hints = story_rules.analyze(state)["lines"]
            raw = make_output(compact.schema(hints, "旁白"))
            raw.update(标题="回忆", 场景="回忆", 情节=claim)
            model = Mock()
            model.complete.return_value = raw
            scene = compact.read(model, state, 0, len(hints), hints)["scenes"][0]
            self.assertEqual((scene["kind"], scene["summary"]), ("memory", claim))
            self.assertNotIn("warning", scene)

    def test_literal_brief_in_small_model_only_after_selection(self):
        state = chapter("苏晚低声问林舟：“那信呢？”")
        hints = story_rules.analyze(state)["lines"]
        memo = {"人物关系": "林舟和苏晚是老朋友。"}
        direct = compact.prompt(state, 0, 2, hints, brief=memo)
        self.assertFalse("老朋友" in direct[0]["content"])
        self.assertEqual(json.loads(direct[1]["content"])["本书说明"], memo)
        self.assertFalse("老朋友" in str(compact.prompt(state, 0, 2, hints)))

    def test_failed_schema_and_forged_line_never_reach_review(self):
        state = chapter("春风拂面。\n天亮了。")
        hints = story_rules.analyze(state)["lines"]
        raw = make_output(compact.schema(hints, "旁白"))
        original = copy.deepcopy(state)
        wrong = copy.deepcopy(raw)
        wrong["句1"]["节奏"] = "大吼"
        blank = copy.deepcopy(raw)
        blank["句1"]["读法"] = " "
        for value in [wrong, blank, {**raw, "句3": {}}, {"句1": raw["句1"]}, [],
                      {**raw, "情节": "长" * 110}, {**raw, "句2": {**raw["句2"], "text":"改写"}}]:
            model = Mock()
            model.complete.return_value = value
            with self.assertRaises(StoryError):
                compact.read(model, state, 0, 2, hints)
        self.assertEqual(state, original)

    def test_attribution_immediately_before_chunk_is_retained_with_source(self):
        state = chapter("林舟说：“等我。”")
        hints = story_rules.analyze(state)["lines"]
        model = Mock()
        model.complete.return_value = make_output(compact.schema(hints[1:], "旁白"))
        part = compact.read(model, state, 1, 2, hints)
        self.assertEqual(part["lines"][0]["speaker"], "林舟")
        self.assertEqual(part["lines"][0]["evidence"], [1, 2])
        self.assertEqual(part["scenes"][0]["evidence"], [2])


if __name__ == "__main__":
    unittest.main()
