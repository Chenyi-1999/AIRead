"""Evidence, performed speech and safeguards for a weak proposal."""
import unittest

from studio import story_analysis as analysis, story_compact, story_continuity, story_cues, story_grounding, story_rules
from studio.tests.test_story_analysis import chapter, response


def assess(state, answer, context=None):
    hints = story_rules.analyze(state)["lines"]
    checked = analysis.validate(answer, state, 0, len(hints), context)
    return story_grounding.check(checked, state, hints, context)


class Evidence(unittest.TestCase):
    def test_direct_alarm_but_not_reported_advice_holds_conflicting_delivery(self):
        for text in ("林舟喊道：“别碰那个红钮！”", "林舟急声说：“不要开门。”", "林舟说：“别过去！”"):
            with self.subTest(text=text):
                state = chapter(text, ("林舟",))
                hint = story_rules.analyze(state)["lines"][-1]
                self.assertEqual(hint["delivery"], "urgent")
                raw = response([{"n":1}, {"n":2}])
                raw["lines"][-1].update(speaker="林舟", evidence=[1, 2], emotion="melancholic")
                part = assess(state, raw)
                row = part["lines"][-1]
                self.assertTrue(row["review"])
                self.assertIn("示警", row["warning"])
                self.assertEqual(row["emotion"], "melancholic")
                self.assertFalse(analysis.continuity(part)["events"])
        for text in ("林舟轻声说：“别碰那件衣服。”", "林舟说：“上回他让我别碰那个红钮。”",
                     "林舟说：“我不记得他说过不要开门。”"):
            hint = story_rules.analyze(chapter(text, ("林舟",)))["lines"][-1]
            self.assertNotEqual(hint["intent"], "示警或催促")

    def test_unfounded_gestures_and_multi_actor_directions_never_reach_a_voice(self):
        state = chapter("苏晚问林舟：“你也听见了？”", ("苏晚", "林舟"))
        raw = response([{"n":1}, {"n":2}])
        raw["lines"][1].update(speaker="苏晚", evidence=[1,2], inner="动作：手指轻敲桌面",
                               direction="苏晚 语速快，重读也。林舟 语速轻缓，停顿自然。")
        row = assess(state, raw)["lines"][1]
        self.assertEqual(row["inner"], "")
        self.assertNotIn("林舟", row["direction"])
        self.assertIn("疑问", row["direction"])
        self.assertIn("动作描写", row["warning"])
        self.assertIn("其他人物", row["warning"])
        self.assertTrue(row["review"])
        self.assertFalse(story_cues.staged_motion("担心自己的动作引起对方怀疑"))
        self.assertFalse(story_cues.mixed_direction("提起林舟时停顿，最后四个字稍快。"))

    def test_director_does_not_repeat_one_stress_or_pause_at_every_word(self):
        state = chapter("林舟问：“你看见他了？”", ("林舟",))
        for direction in ("轻声问，停顿稍长，重读'看'字，停顿短，重读'见'字，停顿短，重读'了'字，停顿短",
                          "重读“看”，再重读「看」，尾音抬高。",
                          "放慢一点，放慢一点，放慢一点，放慢一点"):
            raw = response([{"n": 1}, {"n": 2}])
            raw["lines"][1].update(speaker="林舟", evidence=[1, 2], direction=direction)
            row = assess(state, raw)["lines"][1]
            self.assertIn("重复重音", row["warning"])
            self.assertTrue(row["review"])
            self.assertIn("疑问", row["direction"])
            self.assertEqual(row["speaker"], "林舟")
        self.assertFalse(story_cues.crowded_direction("“跑，快跑！”", "第一个重读‘跑’，结尾再重读‘跑’。"))
        self.assertFalse(story_cues.crowded_direction("“你来还是我去？”", "重读‘你’，停半拍，重读‘我’。"))

    def test_scenes_cannot_swap_whose_memory_or_make_a_narrator_a_character(self):
        for text, summary, cause in (
                ("林远吹响了口哨。林舟想起小时候的练习。", "林远回忆起小时候的练习。", "林舟"),
                ("苏晚在练习吹口哨。", "苏晚练习，旁白在一旁指导。", "场内人物")):
            state = chapter(text, ("苏晚", "林远", "林舟"))
            raw = response([{"n": n + 1} for n in range(len(state["lines"]))])
            raw["scenes"][0].update(summary=summary, title="哨声")
            part = assess(state, raw)
            scene = part["scenes"][0]
            self.assertIn(cause, scene["warning"])
            self.assertTrue(scene["excerpt"])
            self.assertEqual(scene["summary"], text)
            self.assertFalse(analysis.continuity(part)["events"])
        labels = {"小舟":"林舟", "林舟":"林舟", "林远":"林远"}
        self.assertFalse(story_continuity.actor_warning("小舟想起林远。", "林舟回忆起童年。", labels))
        self.assertFalse(story_continuity.actor_warning("林舟想起学校。林远想起家。", "林舟想起学校。", labels))
        self.assertFalse(story_continuity.actor_warning("旁白在铺子里。", "旁白在一旁看热闹。", labels))

    def test_scene_discrepancies_visible_but_not_carried_to_next_part(self):
        for text, summary, cue in (
            ("雨停了。船来了。码头上亮起灯。她放下行李。", "久别的故人在渡口重逢。", "关键词"),
            ("林舟没有离开渔村。", "林舟离开了渔村。", "离开"),
            ("他关上了窗户。", "他没关上窗户。", "关上"),
            ("他们约好明早七点钟见。", "两人约好明早 8 点见。", "7点"),
            ("桌上放着三封信。", "桌上只有两封信。", "3封"),
            ("她去找钥匙。", "她说：“我来救你了。”", "引语")
        ):
            with self.subTest(summary=summary):
                state = chapter(text)
                raw = response([{"n": n+1} for n in range(len(state["lines"]))])
                raw["scenes"][0].update(title="场景", summary=summary)
                part = assess(state, raw)
                scene = part["scenes"][0]
                self.assertIn(cue, scene["warning"])
                self.assertEqual(scene["summary"], summary)
                self.assertEqual(analysis.continuity(part)["events"], [])

    def test_same_number_common_rephrasings_ambiguous_time_and_events_are_not_conflicts(self):
        for text, summary in (
            ("她留下两封信。", "她留下了2 封信。"),
            ("过了二十七年。", "过了 27 年。"),
            ("二〇二六年，她十八岁。", "2026 年她 18 岁。"),
            ("晚上七点、八点都有人来。", "有人在晚上八点来到。"),
            ("门打开了又关上了。后来怎么也没打开。", "后来没打开。"),
            ("如果他离开了呢？", "他没有离开。"),
            ("他并不是没有离开。", "他离开了。"),
            ("“先往南走，别回头。”", "她提醒：“先往南走……别回头！”"),
        ):
            with self.subTest(summary=summary):
                self.assertFalse(story_continuity.scene_warning(text, {"title": "场景", "summary": summary}))

    def test_book_notes_can_direct_a_turn_but_must_not_rewrite_the_event(self):
        state = chapter("天光渐亮，门仍紧闭。\n苏晚低声问林舟：“信还在吗？”", ("苏晚","林舟"))
        hints = story_rules.analyze(state)["lines"]
        for clue, synopsis, expected in (
            ("两人都不知道信已经烧毁。", "两人在清晨发现信件已焚毁。", True),
            ("档案室失火，一封信被烧毁。", "一封信已经烧毁。", True),
            ("此时两人正在门外。", "清晨，苏晚问林舟信还在不在。", False),
        ):
            with self.subTest(clue=clue):
                raw = response([{"n":n} for n in range(1,4)])
                raw["scenes"][0].update(title="寒暄", summary=synopsis)
                raw["lines"][2].update(speaker="苏晚", target="林舟", evidence=[2,3], inner="害怕信被烧毁")
                checked = analysis.validate(raw, state, 0, 3)
                part = story_grounding.check(checked, state, hints, brief={"情节背景":clue})
                scene = part["scenes"][0]
                if expected:
                    self.assertTrue(scene["excerpt"])
                    self.assertIn("信还在吗", scene["summary"])
                    self.assertNotIn("焚毁", str(part))
                    self.assertNotIn("烧毁", str(part))
                    self.assertTrue(part["lines"][2]["review"])
                    self.assertFalse(analysis.continuity(part)["events"])
                else:
                    self.assertEqual(scene["summary"], synopsis)
        text = "档案室那封信已经烧毁了。"
        normal = story_continuity.NoteCheck({"情节背景":"信已经烧毁。"}, state["roles"])
        self.assertFalse(normal.scene({"title":"信已烧毁", "summary":text}, text))
        self.assertTrue(story_continuity.restricted({"表演约定":"这句话是伏笔。"}))

    def test_compelled_smile_is_not_proof_of_a_joyful_inner_state(self):
        state = chapter("林舟挤出一丝笑说：“都是雨水。”", ("林舟",))
        raw = response([{"n":1},{"n":2}])
        raw["lines"][1].update(speaker="林舟", inner="喜悦", evidence=[1,2],
                               emotion="happy", direction="轻声说：")
        part = assess(state, raw)
        self.assertEqual(part["lines"][1]["inner"], "")
        self.assertIn("掩饰", part["lines"][1]["warning"])
        self.assertNotEqual(part["lines"][1]["direction"], "轻声说：")

    def test_verbs_are_not_names_and_questions_have_a_listener(self):
        for tag in ("咬牙道", "皱眉问道", "低声嘟囔", "忽然补充道", "焦急地喊道", "点了点头说道",
                    "急忙追问", "苦涩地说", "压低了声音说", "轻轻地问"):
            with self.subTest(tag=tag):
                data = story_rules.analyze(chapter(f"林舟{tag}：“还要等多久？”"))
                self.assertEqual([role["name"] for role in data["characters"]], ["林舟"])
                self.assertEqual(data["lines"][1]["speaker"], "林舟")
        for text in ("苏晚问林舟：“还要等多久？”", "苏晚轻声告诉林舟：“别再去了。”",
                     "“别再去了。”苏晚叮嘱林舟。", "苏晚忽然追问林舟道：“你知道？”",
                     "苏晚皱眉对林舟说：“快走！”"):
            for roles in ((), ("林舟","苏晚")):
                with self.subTest(text=text, roles=roles):
                    state = chapter(text, roles)
                    result = story_rules.analyze(state)
                    turn = next(row for row in result["lines"] if row["speaker"] != "旁白")
                    self.assertEqual((turn["speaker"], turn["target"]), ("苏晚", "林舟"))
        for text in ("林舟不情愿地说：“走吧。”", "她轻声问林舟：“你知道？”"):
            self.assertFalse(story_rules.analyze(chapter(text, ("林舟",)))["characters"])

    def test_review_only_pronoun_proposal_with_alias_and_ambiguous_sources(self):
        state = chapter("小晚心中焦急，脸上却很平静。她轻声说：“我等你。”", ("林舟", "苏晚"))
        state["roles"][-1].update(aliases=["小晚"], gender="女")
        row = story_rules.analyze(state)["lines"][-1]
        self.assertEqual((row["speaker"], row["inner"], row["evidence"]), ("苏晚", "焦急", [1, 2, 3]))
        self.assertTrue(row["review"])
        self.assertIn("代词", row["warning"])
        raw = response([{"n":1},{"n":2},{"n":3}])
        raw["lines"][2].update(speaker="苏晚",evidence=[1,2,3])
        self.assertTrue(assess(state, raw)["lines"][-1]["review"])
        for text in ("林舟和苏晚走上前。她说：“等一下。”", "苏晚点了点头。他说道：“等一下。”",
                     "听说苏晚还在。她说：“等一下。”", "苏晚的脚步声忽然停了。她说：“等一下。”"):
            with self.subTest(text=text):
                state = chapter(text, ("林舟", "苏晚"))
                state["roles"][-1].update(gender="女")
                turn = story_rules.analyze(state)["lines"][-1]
                self.assertTrue(turn["review"])
                self.assertFalse(turn["speaker"])

    def test_recency_and_vocatives_are_not_attribution(self):
        state = chapter("“阿舟，你没事吧？”", ("林舟",))
        state["roles"][-1].update(aliases=["阿舟"])
        row = story_rules.analyze(state)["lines"][0]
        self.assertEqual((row["speaker"], row["target"]), ("", "林舟"))
        part = assess(state, response([{"n":1}], "林舟"), {"voices":[{"speaker":"林舟"}]})
        self.assertTrue(part["lines"][0]["review"])
        self.assertIn("称呼", part["lines"][0]["warning"])
        state = chapter("“你没事吧？”", ("林舟",))
        part = assess(state, response([{"n":1}], "林舟"), {"voices":[{"speaker":"林舟"}]})
        self.assertTrue(part["lines"][0]["review"])

    def test_listener_not_the_speaker_or_an_unrelated_cast_member(self):
        raw = response([{"n":1},{"n":2}])
        raw["lines"][1].update(speaker="苏晚", target="小晚", evidence=[1,2])
        state = chapter("苏晚轻声说：“我等你。”", ("苏晚",))
        state["roles"][-1]["aliases"] = ["小晚"]
        item = assess(state, raw)["lines"][1]
        self.assertEqual(item["target"], "")
        self.assertIn("独白", item["warning"])
        state = chapter("苏晚自言自语道：“先冷静。”", ("苏晚",))
        raw["lines"][1]["target"] = "苏晚"
        self.assertEqual(assess(state, raw)["lines"][1]["target"], "苏晚")
        state = chapter("苏晚问林舟：“你要去哪？”", ("苏晚","林舟"))
        item = assess(state, raw)["lines"][1]
        self.assertEqual(item["target"], "林舟")
        self.assertTrue(item["review"])

    def test_narrative_frames_quarantine_voices_while_preserving_event_labels(self):
        earlier = {"voices": [{"speaker":"力追远","emotion":"sad"}]}
        for kind in ("dream","memory","reported","hypothesis","extra"):
            data = response([{"n":1}], "林舟")
            data["scenes"][0]["kind"] = kind
            memory = analysis.continuity(data, earlier)
            self.assertFalse(memory["voices"])
            self.assertEqual([event["kind"] for event in memory["events"]], [] if kind == "extra" else [kind])
        state = chapter("梦里，渡口站着一个陌生人。")
        part = assess(state, response([{"n":1}]))
        self.assertIn("梦境", part["scenes"][0]["warning"])
        self.assertFalse(analysis.continuity(part)["events"])
        first = response([{"n":1}], "林舟")
        first = analysis.validate(first, chapter("林舟过来了。", ("林舟",)), 0, 1)
        now = analysis.continuity(first, earlier)
        self.assertEqual(len(now["voices"]), 2)
        later = analysis.continuity(first, now)
        self.assertEqual([item["speaker"] for item in later["voices"]], ["林舟"])
        first["lines"][0]["emotion"] = "auto"
        self.assertFalse(analysis.continuity(first, later)["voices"])

    def test_uncommon_names_both_adverb_orders_and_nested_targets(self):
        for actor in ("林舟", "力追远", "慕容远", "欧阳明"):
            for tag in ("轻声对苏晚说", "对苏晚轻声说", "小声向苏晚问道", "对着苏晚轻轻地说"):
                state = chapter(f"{actor}急得手指发抖。\n{actor}{tag}：“别怕，我在这里。”")
                item = story_rules.analyze(state)["lines"][-1]
                with self.subTest(actor=actor, tag=tag):
                    self.assertEqual((item["speaker"], item["target"]), (actor, "苏晚"))
                    self.assertEqual((item["inner"], item["emotion"]), ("焦急", "calm"))
                    self.assertEqual(item["evidence"], [1,2,3])

    def test_suppressed_and_acted_emotion_with_no_transfer_to_an_interlocutor(self):
        for tag, outer in (("强作镇定地说", "calm"), ("勉强笑着说", "happy"),
                           ("冷笑道", "disgusted"), ("怒极反笑道", "angry")):
            state = chapter(f"林舟心里很害怕。\n林舟{tag}：“没事。”\n苏晚问道：“当真？”")
            rows = story_rules.analyze(state)["lines"]
            with self.subTest(tag=tag):
                self.assertEqual((rows[2]["speaker"], rows[2]["emotion"]), ("林舟", outer))
                if "怒极" not in tag:
                    self.assertEqual(rows[2]["inner"], "恐惧")
                self.assertEqual(rows[-1]["inner"], "")
        for unrelated in ("林舟并不害怕。", "苏晚心里很焦急。", "林舟望着苏晚害怕的样子。"):
            state = chapter(unrelated + "\n林舟说：“我在这里。”")
            self.assertEqual(story_rules.analyze(state)["lines"][-1]["inner"], "")

    def test_model_correctly_spells_a_name_but_picks_the_listener(self):
        state = chapter("力追远轻声对苏晚说：“下雨了。”", ("力追远", "苏晚"))
        raw = response([{"n":1},{"n":2}])
        raw["lines"][1].update(speaker="苏晚",evidence=[1,2])
        part = assess(state, raw)
        self.assertTrue(part["lines"][1]["review"])
        self.assertIn("力追远", part["lines"][1]["warning"])
        self.assertEqual(analysis.continuity(part)["events"], [])

    def test_explicit_actor_cue_conflict_stays_visible_in_deep_review(self):
        state = chapter("苏晚惊讶地问：“你来了？”", ("苏晚",))
        raw = response([{"n":1},{"n":2}])
        raw["lines"][1].update(speaker="苏晚",evidence=[1,2],emotion="calm")
        item = assess(state, raw)["lines"][1]
        self.assertTrue(item["review"])
        self.assertIn("惊讶", item["warning"])
        self.assertEqual(item["emotion"], "calm")

    def test_unsupported_cast_cannot_leak_into_synopsis_or_next_context(self):
        state = chapter("外面黑得看不清人影。\n“你知道门后是谁吗？”", ("林舟", "苏晚"))
        hints = story_rules.analyze(state)["lines"]
        req = story_compact.prompt(state, 0, 2, hints, {"events": [{"summary":"苏晚在门口"}]})
        for name in ("林舟", "苏晚"):
            self.assertNotIn(name, str(req))
        raw = response([{"n":1},{"n":2}])
        raw["lines"][1].update(speaker="苏晚",evidence=[1,2])
        raw["scenes"][0].update(title="林舟在外面",summary="苏晚问林舟门后是谁。")
        part = assess(state, raw)
        self.assertTrue(part["lines"][1]["review"])
        self.assertIn("原文摘录", part["scenes"][0]["title"])
        self.assertNotIn("林舟", part["scenes"][0]["summary"])
        memory = analysis.continuity(part)
        self.assertFalse(memory["events"])
        self.assertNotIn("苏晚", str(memory))

    def test_alias_in_evidence_supports_canonical_role(self):
        state = chapter("阿舟说：“外面下雨了。”", ("林舟",))
        state["roles"][-1]["aliases"] = ["阿舟"]
        raw = response([{"n":1},{"n":2}])
        raw["lines"][1].update(speaker="林舟", evidence=[1,2])
        raw["scenes"][0].update(title="林舟提醒",summary="林舟说外面下雨了。")
        part = assess(state, raw)
        self.assertFalse(part["lines"][1]["review"])
        self.assertNotIn("warning",part["scenes"][0])
        self.assertEqual(analysis.continuity(part)["events"][0]["title"], "林舟提醒")

    def test_short_attributed_copy_is_not_a_performance_direction(self):
        for text, instruction in (("“信还在吗？”", "苏晚轻声问林舟：‘信还在吗？’"),
                                  ("“跑！”", "用力喊：“跑！”"), ("“我来。”", "轻声说：我来。"),
                                  ("“看着我！”", "‘看着我’，有急切感。")):
            self.assertTrue(story_cues.repeats_dialogue(text, instruction), instruction)
        for text, instruction in (("“快！”", "语速稍快，急促些。"), ("“我来。”", "重读‘我来’。"),
                                  ("“好。”", "‘好’字读得很慢。"), ("“走吧。”", "轻声劝她走吧")):
            self.assertFalse(story_cues.repeats_dialogue(text, instruction), instruction)

    def test_dialogue_copy_in_direction_is_removed_even_with_a_changed_pause(self):
        state = chapter("林舟说：“你知道门后是谁吗？”", ("林舟",))
        raw = response([{"n":1},{"n":2}])
        row = raw["lines"][1]
        row.update(speaker="林舟", evidence=[1,2], direction="（低沉）‘你……知道门后是谁吗？’（语气渐弱）")
        checked = assess(state, raw)["lines"][1]
        self.assertTrue(checked["review"])
        self.assertNotIn("门后", checked["direction"])
        row["direction"] = "轻轻重读“门后”，末尾略抬。"
        self.assertFalse(assess(state, raw)["lines"][1]["review"])
        for bad in ("强调'咬牙'和'问'字，音调略降。", "重音落在‘他’字上。", "说到「他们」时停顿。",
                    "轻声问：‘还在吗？’", "带着笑意答道: 「我同意。」"):
            row["direction"] = bad
            fixed = assess(state, raw)["lines"][1]
            self.assertTrue(fixed["review"])
            self.assertIn("没有的词", fixed["warning"])
            self.assertNotEqual(fixed["direction"], bad)
        self.assertFalse(story_cues.misplaced_stress("好。", "等对方说完‘请进’，再接话。"))


if __name__ == "__main__":
    unittest.main()
