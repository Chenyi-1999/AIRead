"""Regression checks for source-preserving offline plot proposals."""
import copy
import unittest

from plot_events import PHASES, build_events


CAST = {
    "n": {"name": "旁白"},
    "a": {"name": "林澜", "aliases": ["小林"]},
    "b": {"name": "张宁"},
}


def chapter(*texts):
    return {"id": "fixture", "lines": [
        {"id": f"original-{i * 3 + 7}", "text": text, "role": "n"}
        for i, text in enumerate(texts)
    ]}


class EventTests(unittest.TestCase):
    def assert_partition(self, source, events):
        self.assertEqual([i for event in events for i in range(event["start"], event["end"] + 1)], list(range(len(source["lines"]))))
        for event in events:
            self.assertIn(event["phase"], PHASES)
            self.assertTrue(event["title"])
            self.assertTrue(event["summary"])
            within = source["lines"][event["start"]:event["end"] + 1]
            self.assertTrue(set(event["evidence"]).issubset({line["id"] for line in within}))
            self.assertEqual(event["evidence"], [quote["id"] for quote in event["evidence_quotes"]])
            by_id = {line["id"]: line["text"] for line in within}
            for quote in event["evidence_quotes"]:
                self.assertEqual(quote["text"], by_id[quote["id"]])

    def test_empty_and_bad_input(self):
        self.assertEqual(build_events(chapter(), {}), [])
        for bad in [{}, {"lines": "prose"}, {"lines": [{"text": "缺少ID"}]}, {"lines": [None]}]:
            with self.assertRaises(ValueError):
                build_events(bad, CAST)
        c = chapter("甲", "乙")
        c["lines"][1]["id"] = c["lines"][0]["id"]
        with self.assertRaises(ValueError):
            build_events(c, CAST)

    def test_deterministic_exact_partition_without_mutation(self):
        c = chapter("林澜把钥匙递给张宁。", "张宁收起钥匙。", "……", "第二天，林澜来到山脚下。", "他发现石门已经被打开。", "门后传来低沉的呼吸。")
        before = copy.deepcopy((c, CAST))
        events = build_events(c, CAST)
        self.assertEqual((c, CAST), before)
        self.assertEqual(events, build_events(c, CAST))
        self.assert_partition(c, events)
        self.assertIn(3, [e["start"] for e in events])
        self.assertIn("林澜", events[0]["participants"])

    def test_dialogue_attribution_stays_with_speech(self):
        c = chapter("林澜举起灯，向石门靠近。", "张宁伸手拦住了他。", "门后的呼吸忽然停了。", "张宁大声喊道：", "“快走！快跑！”", "林澜转身冲出院门。", "身后的石门轰然倒塌。")
        c["lines"][4]["role"] = "b"
        events = build_events(c, CAST)
        self.assert_partition(c, events)
        self.assertNotIn(4, [e["start"] for e in events])

    def test_length_alone_cannot_create_events(self):
        c = chapter(*(["林澜仔细核对账册中的借款数目，逐一登记商户姓名。"] * 130))
        events = build_events(c, CAST)
        self.assertEqual(len(events), 1)
        self.assertIn("可能包含未识别的子事件", "".join(events[0]["review_reason"]))
        self.assert_partition(c, events)

    def test_scene_separator_and_short_chapters_are_preserved(self):
        c = chapter("", "……", "林澜回来了。", "", "***", "张宁打开了门。", "")
        self.assert_partition(c, build_events(c, CAST))
        self.assert_partition(chapter("***"), build_events(chapter("***"), CAST))

    def test_real_attacks_but_not_fight_discussion(self):
        combat = chapter("林澜挥剑斩向石像。", "石像一拳砸向林澜。", "林澜后退，又将石像击退。", "张宁举起灯照着前方。")
        events = build_events(combat, CAST)
        self.assertEqual(events[0]["phase"], "combat")
        discussion = chapter("林澜说，如果明天与石像交手，他绝不会退缩。", "张宁记得当年一拳击退敌人的旧事。", "两个人坐下喝茶。")
        self.assertNotIn("combat", [e["phase"] for e in build_events(discussion, CAST)])

    def test_no_invented_speakers_and_direction_is_not_plot(self):
        c = chapter("“城门关了吗？”", "“还没有。”")
        for line in c["lines"]:
            line["role"] = "unknown"
            line["direction"] = "皇帝已死，全军冲杀"
        events = build_events(c, CAST)
        self.assertEqual(events[0]["participants"], [])
        self.assertNotIn("皇帝", events[0]["summary"])
        self.assertIn("未在角色表找到", "".join(events[0]["review_reason"]))

    def test_speaker_and_alias_are_evidence_not_fabricated_presence(self):
        c = chapter("小林的信放在桌上。", "“信是昨天送来的。”")
        c["lines"][1]["role"] = "b"
        events = build_events(c, CAST)
        self.assertIn("林澜", events[0]["participants"])
        self.assertIn("张宁", events[0]["participants"])
        self.assertIn("张宁：", events[0]["summary"])

    def test_shared_voice_is_not_a_person(self):
        c = chapter("崔桂英把碗递给李维汉。", "“快吃饭吧。”", "李维汉接过了碗。")
        c["lines"][1].update(role="generic", direction="崔桂英。像在家里喊人吃饭。")
        cast = dict(CAST, generic={"name": "通用成年女声"})
        events = build_events(c, cast)
        self.assertNotIn("通用成年女声", str(events))
        self.assertIn("崔桂英", events[0]["participants"])
        self.assertIn("短姓名署名", "".join(events[0]["review_reason"]))

    def test_author_note_is_a_separate_non_story_event(self):
        c = chapter("林澜已经走到城门下。", "“我们出发！”", "（全书完）", "完本感言", "连载三年，终于写完了。", "每天来不及更新，想起当年交手的故事。")
        events = build_events(c, CAST)
        self.assertEqual(events[-1]["start"], 3)
        self.assertEqual(events[-1]["kind"], "author_note")
        self.assertEqual(events[-1]["title"], "完本感言")
        self.assertEqual(events[-1]["phase"], "neutral")
        self.assert_partition(c, events)

    def test_recollection_is_not_a_present_arrival(self):
        c = chapter("林澜坐在桌前整理旧信。", "他想起了过去的生活。", "十年前的事，仍历历在目。", "来到农村后，林澜学会了种田。", "他一直记得老家的炊烟。")
        self.assertEqual(len(build_events(c, CAST)), 1)

    def test_evidence_preserves_source_whitespace(self):
        c = chapter("  林澜打开了城门。  ", " 张宁走了出去。 ")
        self.assert_partition(c, build_events(c, CAST))

    def test_multiline_quote_is_indivisible(self):
        c = chapter("林澜停在路口。", "张宁点亮了油灯。", "林澜说：", "“第二天，我们会走出城门，", "与此同时，张宁会进入塔楼，", "然后一起去找那位老人。”", "两个人收起地图。")
        events = build_events(c, CAST)
        self.assertTrue(all(e["start"] not in (3, 4, 5) for e in events))

    def test_ambiguous_alias_does_not_choose_arbitrary_person(self):
        cast = {"n": {"name": "旁白"}, "a": {"name": "王桂英", "aliases": ["奶奶"]}, "b": {"name": "崔玉梅", "aliases": ["奶奶"]}}
        events = build_events(chapter("奶奶走出了院门。"), cast)
        self.assertEqual(events[0]["participants"], [])

    def test_short_factual_answer_survives_long_background(self):
        c = chapter("林澜站在桌边，想起多年以前的往事。", "这些复杂的旧事牵涉很多人物，张宁一时之间还没有完全理解。", "“想知道结果吗？”", "张宁点了点头。", "“龙凤胎。”", "“咳咳咳！”")
        c["lines"][2]["role"] = c["lines"][4]["role"] = "a"
        c["lines"][5]["role"] = "b"
        events = build_events(c, CAST)
        self.assertIn("龙凤胎", "".join(e["summary"] for e in events))


if __name__ == "__main__":
    unittest.main()
