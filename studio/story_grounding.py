"""Cross-check a proposed performance against explicit attribution in the book."""
from __future__ import annotations

import re

try:
    from . import acting, story_analysis as analysis, story_rules, story_cues, story_continuity
except ImportError:
    import acting
    import story_continuity
    import story_cues
    import story_analysis as analysis
    import story_rules


def _labels(state):
    index = {}
    for role in state["roles"]:
        names = (role["name"], *role.get("aliases", ()))
        index[role["name"]] = tuple(name for name in names if name)
    return index


def _mark(row, warning, hint):
    row["review"] = True
    if not row["warning"]:
        row["warning"] = warning
    elif warning not in row["warning"] and len(row["warning"]) + len(warning) < 150:
        row["warning"] += "；" + warning
    row["evidence"] = sorted(set(row["evidence"] + hint["evidence"]))


def _listener(row, hint, aliases, lines, voice):
    """A character mentioned in the segment need not be listening."""
    actor, target = row["speaker"], row["target"].strip()
    if not actor or actor == voice:
        return
    # Prefer an explicit object of a speech verb over an inferred addressee.
    if actor == hint["speaker"] and hint["target"] and hint["target"] != actor:
        if target and target not in aliases.get(hint["target"], (hint["target"],)):
            _mark(row, f"说话提示中的听者是{hint['target']}，请核对人物关系", hint)
        row["target"] = hint["target"]
        return
    if not target or target not in aliases.get(actor, (actor,)):
        return
    source = "".join(lines[i-1]["text"] for i in set(hint["evidence"] + row["evidence"]))
    if re.search(r"自言自语|自问自答|(?:对|告诉|问|提醒|安慰)(?:着)?自己|在心里(?:说|问)", source):
        return
    row["target"] = ""
    _mark(row, "听者与说话人相同且没有独白依据，已留空", hint)


def check(part, state, chapter_hints, context=None, brief=None):
    """Compare proposals in place; disagreements stay inspectable, never silently applied."""
    aliases = _labels(state)
    voice = analysis.narrator(state)["name"]
    roles = {role["id"]: role["name"] for role in state["roles"]}
    lines = state["lines"]
    notes = story_continuity.NoteCheck(brief, state["roles"]) if brief else None
    by_n = {}
    for row in part["lines"]:
        n = row["n"]
        by_n[n] = row
        hint = chapter_hints[n - 1]
        speaker = row["speaker"]
        actor = hint["speaker"]
        if notes and notes.performances(row, hint, lines):
            _mark(row, "原建议引用了本书说明中尚无原文依据的细节，已移除", hint)
        _listener(row, hint, aliases, lines, voice)
        if story_cues.staged_motion(row["inner"]):
            row["inner"] = hint.get("inner", "") if actor == speaker else ""
            _mark(row, "内心建议混入了动作描写，已移除，请核对人物感受", hint)
        if hint["intent"] == "掩饰情绪" and not hint["inner"] and (
                hint["emotion"] == "happy" and re.search("高兴|喜悦|开心|欢喜|快乐", row["inner"]) or
                hint["emotion"] == "calm" and re.search("平静|镇定|从容", row["inner"])):
            row["inner"] = ""
            _mark(row, "人物可能在掩饰情绪，内心判断暂时留空", hint)
        if (hint["review"] and actor and actor != voice and speaker == actor and
                hint["warning"].startswith("代词")):
            _mark(row, hint["warning"], hint)
        if actor and actor != voice and not hint["review"] and actor != speaker:
            detail = f"{speaker}是听者，" if speaker and hint["target"] == speaker else ""
            _mark(row, f"原台本或说话提示指向{actor}，{detail}请核对说话人", hint)
        elif speaker and hint["target"] == speaker and speaker != actor:
            _mark(row, "建议的说话人是本句称呼的对象，请核对说话人", hint)
        if speaker and speaker != voice and speaker != actor:
            # An earlier segment can suggest a candidate, never certify a turn.
            # A name inside the actual quote can be a form of address.
            names = aliases.get(speaker, (speaker,))
            source = any(any(label in lines[i-1]["text"] for label in names) for i in row["evidence"]
                         if not lines[i-1]["text"].lstrip().startswith(("“", "‘", "「", "『", '"')))
            if not source and roles.get(lines[n-1]["role"]) != speaker:
                _mark(row, "本句依据未提及建议的人物，请核对说话人", hint)
        if actor == speaker and hint.get("speechCue") and row["emotion"] != hint["emotion"]:
            label = acting.EMOTIONS[hint["emotion"]][0]
            _mark(row, f"说话提示“{hint['speechCue']}”倾向{label}，请核对实际语气", hint)
        if (hint["intent"] == "示警或催促" and hint["emotion"] == "auto"
                and row["emotion"] in ("melancholic", "calm", "sad")):
            _mark(row, "示警或催促与建议语气有出入，请核对后采用", hint)
        if story_cues.mixed_direction(row["direction"]):
            row["direction"] = hint["direction"]
            _mark(row, "读法混入其他人物或语句不完整，已改用本机读法，请核对", hint)
        elif story_cues.crowded_direction(lines[n - 1]["text"], row["direction"]):
            row["direction"] = hint["direction"]
            _mark(row, "短句中出现重复重音或停顿，已改用本机读法，请核对", hint)
        elif story_cues.repeats_dialogue(lines[n - 1]["text"], row["direction"]):
            row["direction"] = hint["direction"]
            _mark(row, "原读法重复台词，已改用本机读法，请核对", hint)
        elif story_cues.misplaced_stress(lines[n - 1]["text"], row["direction"]):
            row["direction"] = hint["direction"]
            _mark(row, "读法指定了本句没有的词，已改用本机读法，请核对", hint)
        elif re.fullmatch(r".{0,12}(?:说|问|道|答|喊|叫|低语)[：:，,]\s*", row["direction"]):
            row["direction"] = hint["direction"]
            _mark(row, "读法只有说话提示，已改用本机读法，请核对", hint)
    labels = {r["speaker"]: r["speaker"] for r in part["lines"] if r["speaker"] and r["speaker"] != voice}
    labels.update({label: name for name, names in aliases.items() if name != voice for label in names})
    for scene in part["scenes"]:
        lo, hi = scene["first"], scene["last"]
        assigned = [by_n[n] for n in range(lo, hi + 1)]
        stated = {r["speaker"] for r in assigned if not r["review"]}
        text = "".join(row["text"] for row in lines[lo - 1:hi])
        synopsis = scene["title"] + " " + scene["summary"]
        # A canonical name may be supported by an alias. Without such a link
        # use an extract instead of passing an invented fact on to the next call.
        absent = any(
            name != voice and name not in stated
            and any(len(label) > 1 and label in synopsis for label in names)
            and not any(label in text for label in names)
            for name, names in aliases.items()
        )
        if notes and notes.scene(scene, text):
            story_continuity.excerpt(scene, lines)
            if not notes.strict:
                scene["warning"] = "提要含本场原文未出现的说明细节，已改为原文摘录。"
        elif absent:
            story_continuity.excerpt(scene, lines)
            scene.update(title=f"原文摘录 · 第 {lo}–{hi} 句", kind=story_rules._kind(text),
                         warning="提要中的人物缺少本场依据，已显示原文摘录。")
        elif not scene.get("excerpt") and (issue := story_continuity.actor_warning(text, synopsis, labels)):
            story_continuity.excerpt(scene, lines)
            scene.update(kind=story_rules._kind(text), warning=issue)
        elif scene["kind"] == "present":
            cue = story_rules.frame_cue(lines[lo - 1]["text"])
            if cue:
                scene["warning"] = f"开头可能是{analysis.SCENES[cue]}，请核对场景与时间。"
        if not scene.get("warning"):
            warning = story_continuity.scene_warning(text, scene)
            if warning:
                scene["warning"] = warning
    return part
