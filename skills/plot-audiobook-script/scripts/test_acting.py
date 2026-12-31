"""Regression checks for evidence, identity preservation and scene isolation."""
import copy
import unittest

from acting import annotate


CAST = {"n": {"name": "旁白"}, "a": {"name": "张三", "traits": "冷静克制", "voice": "青年男声", "seed": 42},
        "b": {"name": "李四", "traits": "直爽", "voice": "中年男声"}}


def line(role, text, index, **fields):
    return {"id": str(index), "role": role, "text": text,
            "direction": "原有演绎。按人物平常交谈的口吻说，意群之间自然留气。", **fields}


def event(start, end, key="e", phase="combat"):
    return {"id": key, "title": "事件", "summary": "", "start": start, "end": end,
            "phase": phase, "evidence": [str(start)]}


def chapter(lines, **extra):
    return {"id": "c1", "name": "第一章", "lines": lines, **extra}


class ActingTests(unittest.TestCase):
    def test_no_scene_contagion_and_identity_immutable(self):
        source = chapter([line("n", "李四惊恐地躲开刺向他的长剑。", 0),
                          line("a", "“茶还温着。”", 1), line("b", "“我害怕。”", 2)])
        before, cast_before = copy.deepcopy(source), copy.deepcopy(CAST)
        edited, changes = annotate(source, [event(0, 2)], CAST, {})
        self.assertEqual(source, before)
        self.assertEqual(CAST, cast_before)
        self.assertEqual([(x["id"], x["role"], x["text"]) for x in edited],
                         [(x["id"], x["role"], x["text"]) for x in source["lines"]])
        self.assertEqual(edited[1]["delivery"], "plain")
        self.assertNotIn("迟疑", edited[1]["direction"])
        self.assertTrue(all(change["speaker"] == "b" for change in changes))
        self.assertEqual(len(changes), 1)  # repeated same fear is no change point

    def test_composed_urgent_is_not_shouting(self):
        edited, changes = annotate(chapter([line("a", "“快跑！”", 0), line("b", "“快跑！”", 1)]),
                                  [event(0, 1)], CAST, {})
        self.assertEqual(edited[0]["delivery"], "watch")
        self.assertIn("克制", edited[0]["direction"])
        self.assertEqual(edited[1]["delivery"], "urgent")
        self.assertEqual({c["speaker"] for c in changes}, {"a", "b"})
        self.assertEqual(changes[0]["delivery"], "watch")

    def test_reassurance_and_joking_warning_are_not_urgent(self):
        text = "“别急，等笨笨要去酆都进修鬼术时，所有孩子打包都给你送去，这群小崽子越来越不得了了，小心把地府闹翻天。”"
        edited, changes = annotate(chapter([line("b", text, 0, direction="急切叫住对方，重要的词短而清楚。")]),
                                  [event(0, 0)], CAST, {})
        self.assertEqual(edited[0]["delivery"], "plain")
        self.assertEqual(changes, [])
        self.assertIn("稳住对方", edited[0]["direction"])
        self.assertNotIn("急切", edited[0]["direction"])

    def test_shared_voice_is_not_a_character_identity(self):
        cast = {**CAST, "shared": {"name": "通用年长男声", "voice": "老年男声"}}
        memory = {"acting": {"shared": {"state": "恐惧"}}}
        edited, changes = annotate(chapter([line("shared", "“我害怕。”", 0),
                                            line("shared", "“早饭好了。”", 1)]),
                                  [event(0, 1)], cast, memory)
        self.assertEqual(changes, [])
        self.assertNotIn("shared", memory["acting"])
        self.assertIn("迟疑", edited[0]["direction"])
        self.assertNotIn("迟疑", edited[1]["direction"])

    def test_unresolved_speaker_has_local_acting_without_personal_memory(self):
        source = chapter([line("b", "“我害怕。”", 0,
                               direction="说话人待复核。候选：李四。按人物平常交谈的口吻说，意群之间自然留气。"),
                          line("b", "“早饭好了。”", 1)])
        memory = {}
        edited, changes = annotate(source, [event(0, 1)], CAST, memory)
        self.assertEqual(changes, [])
        self.assertEqual(memory["acting"], {})
        self.assertIn("迟疑", edited[0]["direction"])
        self.assertNotIn("迟疑", edited[1]["direction"])
        source["_editorial"] = {"0": {"direction": "确认李四说话，压住惊惧。", "before": "平静", "after": "恐惧"}}
        _, changes = annotate(source, [event(0, 1)], CAST, {})
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["source"], "editorial")

    def test_reading_structure_replaces_template_preserves_specific_edit(self):
        source = chapter([line("n", "然而，门外的人已经换了一副模样。", 0,
                               direction="沿逗号分出长句层次，第一处轻停，后半接紧。"),
                          line("n", "他这才看见桌上的信。", 1,
                               direction="短句一气读完，落在最后一个意群。"),
                          line("n", "然而，门外的人走了。", 2, direction="视线随人影离开，门外二字轻收。")])
        edited, _ = annotate(source, [event(0, 2)], CAST, {})
        self.assertIn("转意", edited[0]["direction"])
        self.assertNotIn("沿逗号", edited[0]["direction"])
        self.assertIn("新信息", edited[1]["direction"])
        self.assertEqual(edited[2]["direction"], source["lines"][2]["direction"])

    def test_sarcastic_direction_outweighs_literal_fear(self):
        edited, changes = annotate(chapter([line("b", "“我害怕。”", 0, direction="故作害怕地调侃他。")]),
                                  [event(0, 0)], CAST, {})
        self.assertEqual(changes, [])
        self.assertEqual(edited[0]["direction"], "故作害怕地调侃他。")

    def test_author_note_does_not_create_plot_acting_or_character_curve(self):
        source = chapter([line("n", "张三愤怒地拔剑，曾是我写得最开心的一幕。", 0),
                          line("b", "“救命！”这句写了好几遍。", 1)])
        edited, changes = annotate(source, [dict(event(0, 1), kind="author_note")], CAST, {})
        self.assertEqual(changes, [])
        self.assertEqual([row["delivery"] for row in edited], ["plain", "plain"])
        self.assertEqual([row["direction"] for row in edited], [row["direction"] for row in source["lines"]])

    def test_negation_hypothesis_and_other_people_are_not_self_emotion(self):
        lines = [line("n", "张三并不害怕；李四如果愤怒，就会拔剑。", 0),
                 line("a", "“你不要害怕，他很愤怒。”", 1),
                 line("n", "张三看着他惊恐的样子。", 2)]
        _, changes = annotate(chapter(lines), [event(0, 2)], CAST, {})
        self.assertEqual(changes, [])

    def test_speech_tag_after_quote_has_exact_source(self):
        edited, changes = annotate(chapter([line("b", "“知道了。”", 0), line("n", "李四焦急地说道。", 1)]),
                                  [event(0, 1)], CAST, {})
        self.assertEqual(edited[0]["delivery"], "urgent")
        self.assertEqual(changes[0]["line_id"], "1")
        self.assertEqual(changes[0]["evidence"], ["1"])
        self.assertEqual(changes[0]["evidence_text"], ["李四焦急地说道。"])

    def test_named_subject_not_target_gets_reaction(self):
        _, changes = annotate(chapter([line("n", "张三怒视李四。", 0)]), [event(0, 0)], CAST, {})
        self.assertEqual([c["speaker"] for c in changes], ["a"])

    def test_clause_boundaries_prevent_wrong_named_subject(self):
        _, changes = annotate(chapter([line("n", "张三看了李四一眼，十分惊讶。", 0)]),
                              [event(0, 0)], CAST, {})
        self.assertEqual(changes, [])

    def test_later_actual_action_survives_earlier_negation(self):
        edited, _ = annotate(chapter([line("n", "张三没有挥拳，却拔剑刺向门外。", 0)]),
                              [event(0, 0)], CAST, {})
        self.assertEqual(edited[0]["delivery"], "action")

    def test_scene_switch_and_cross_chapter_memory_are_historical(self):
        memory = {}
        source = chapter([line("n", "李四惊恐地说：", 0), line("b", "“知道了。”", 1),
                          line("b", "“现在开饭。”", 2)])
        edited, _ = annotate(source, [event(0, 1), event(2, 2, "other", "neutral")], CAST, memory)
        self.assertEqual(edited[1]["delivery"], "watch")
        self.assertEqual(edited[2]["delivery"], "plain")
        edited, changes = annotate(chapter([line("b", "“现在开饭。”", 0)], id="c2"), [event(0, 0)], CAST, memory)
        self.assertEqual(edited[0]["delivery"], "plain")
        self.assertEqual(changes, [])
        _, changes = annotate(chapter([line("n", "李四松了口气。", 0)], id="c3"), [event(0, 0)], CAST, memory)
        self.assertEqual((changes[0]["before"], changes[0]["after"]), ("恐惧", "释然"))
        self.assertEqual(changes[0]["before_source"]["chapter_id"], "c1")

    def test_explicit_delivery_and_existing_fields_preserved(self):
        source = chapter([line("b", "“快跑！”", 0, delivery="plain", extra={"gain": 7})])
        edited, _ = annotate(source, [event(0, 0)], CAST, {})
        self.assertEqual(edited[0]["delivery"], "plain")
        self.assertEqual(edited[0]["extra"], {"gain": 7})
        self.assertIn("原有演绎", edited[0]["direction"])

    def test_editorial_priority_and_no_duplicate_automatic_change(self):
        source = chapter([line("n", "李四惊恐地说：", 0), line("b", "“知道了。”", 1),
                          line("b", "“怎么可能？”", 2)], _editorial={"1": {
                              "direction": "先收住惊惧，装作轻松应答。", "delivery": "plain", "note": "言不由衷",
                              "evidence": ["0", "1"], "before": "恐惧", "after": "强作轻松"}})
        memory = {}
        edited, changes = annotate(source, [event(0, 2)], CAST, memory)
        self.assertEqual(edited[1]["direction"], "先收住惊惧，装作轻松应答。")
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["source"], "editorial")
        self.assertEqual(changes[0]["evidence"], ["0", "1"])
        self.assertEqual(memory["acting"]["b"]["state"], "强作轻松")
        self.assertIn("装作轻松", edited[2]["direction"])

    def test_editorial_without_evidence_uses_line_and_narrator_no_emotion(self):
        source = chapter([line("b", "“好。”", 0), line("n", "天亮了。", 1)], _editorial={
            "0": {"direction": "轻轻应下", "after": "安定", "before": "不安"},
            "1": {"direction": "清楚叙述", "after": "高兴"}})
        edited, changes = annotate(source, [event(0, 1)], CAST, {})
        self.assertEqual(changes[0]["evidence"], ["0"])
        self.assertEqual(len(changes), 1)
        self.assertEqual(edited[1]["direction"], "清楚叙述")

    def test_validation_fails_without_partial_memory_mutation(self):
        source = chapter([line("b", "“我害怕。”", 0)])
        memory = {"other": "preserve"}
        for events in ([event(0, 1)], [event(0, 0), event(0, 0, "f")],
                       [dict(event(0, 0), evidence=["missing"])], [dict(event(0, 0), start=True)]):
            with self.assertRaises(ValueError):
                annotate(source, events, CAST, memory)
            self.assertEqual(memory, {"other": "preserve"})

    def test_long_existing_direction_not_truncated_or_duplicated(self):
        source = chapter([line("b", "“快跑！”", 0, direction="原" * 298)])
        edited, _ = annotate(source, [event(0, 0)], CAST, {})
        self.assertEqual(edited[0]["direction"], "原" * 298)
        source = chapter([line("b", "“快跑！”", 0)])
        first, _ = annotate(source, [event(0, 0)], CAST, {})
        second, _ = annotate(chapter(first), [event(0, 0)], CAST, {})
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
