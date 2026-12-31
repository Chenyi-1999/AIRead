"""Deterministic performance pass shared by the editor, batch adoption and outline.

Always project from the original, validated analysis. Do not feed private notes,
relationships or derived moods into the next provider request.
"""
from __future__ import annotations

import re


def _round_ratio(numerator, denominator):
    """Round a nonnegative ratio half up, without a floating point detour."""
    return (numerator + denominator // 2) // denominator


def stage(book, profile, chapter):
    """Only expression may ramp toward a future point. No future labels, directions
    or relationships take effect before the chapter that establishes them."""
    pos, order = book.order[chapter], book.order
    base = profile["base"]
    expression, mood = base["expression"], base["emotion"]
    start, current, ramp = 0, None, None
    for node in profile["nodes"]:
        end = order.get(node["chapterId"])
        if end is None:
            continue
        if end > pos:
            if node["transition"] == "smooth" and pos > start and node["expression"] != expression:
                weighted = expression * (end - pos) + node["expression"] * (pos - start)
                expression = _round_ratio(weighted, end - start)
                ramp = node["chapterId"]
            break
        if node["emotion"] != "inherit":
            mood = node["emotion"]
        start, current, expression = end, node, node["expression"]
    links = {}
    for link in profile["links"]:
        if order.get(link["chapterId"], len(order)) > pos:
            continue
        other = book.effective(link["targetId"], link["target"], link["pending"])
        if other:
            links[other] = link
    return {"expression": expression, "emotion": mood, "node": current,
            "ramp": ramp, "links": links, "base": base}


def _tone(base, mood, power, fallback, limit, previous, *, explicit, urgent):
    """Scale the *outward* feeling. An explicit zero must stay neutral."""
    source = mood
    if not limit or mood != "auto" and not power:
        return (fallback if fallback != "auto" else "calm"), 0, False
    held = False
    if mood == "auto":
        if previous and base["recovery"] == "slow" and not urgent:
            prior, strength = previous
            if prior not in ("auto", "calm") and strength >= 20:
                return prior, min(limit, _round_ratio(strength * 32, 100)), True
        mood = fallback
        if mood == "auto" and limit <= 20:
            mood = "calm"
        if mood == "auto":
            return "auto", 0, False
        power = 45
    # Neutral performance defaults to the selected tone. An evidenced outburst
    # can still be heard, but its strength never exceeds this character's limit.
    if not explicit and mood != "calm" and fallback == "calm" and limit <= 18:
        mood = "calm"
    # Variation is relative to 50 and sensitivity is a percentage. Keep both
    # denominators until the last step so an exact 31.5 cannot become 31.499…
    scale = 50 * 100
    spread = 50 * 50 + (power - 50) * base["variation"]
    drive = min(100 * scale, max(scale, spread * (50 + base["sensitivity"])))
    strength = _round_ratio(limit * drive, 100 * scale)
    if previous and source == previous[0] == mood and base["recovery"] != "fast":
        floor = _round_ratio(previous[1] * (78 if base["recovery"] == "slow" else 46), 100)
        if floor > strength:
            strength, held = min(limit, floor), True
    return mood, strength, held


# A more specific instruction about the same part of a line wins. Keep
# complementary details (e.g. a quiet entry and a rising ending) together.
_PARTS = (("起音", "起句", "开头", "句首"), ("句尾", "语尾", "尾音", "句末", "收尾", "末尾"),
          ("语速", "放慢", "加快", "稍慢", "稍快"), ("重音", "重读", "关键字"))


def _combine(cues):
    phrases, used = [], set()
    for cue in cues:
        parts = set()
        for text in re.split(r"[，,；;。\n]", cue):
            text = text.strip()
            if not text or text in phrases:
                continue
            tags = {i for i, words in enumerate(_PARTS) if any(w in text for w in words)}
            if not used.intersection(tags):
                phrases.append(text)
                parts.update(tags)
        used.update(parts)
    result = "，".join(phrases)
    return (result[:299].rstrip("，。") + "。") if result else ""


def _direction(row, base, node, link, limit, held):
    original = row.get("direction", "")
    style = node if node and node["direction"] else base
    custom = [item["direction"] for item in (link, style) if item and item["direction"]]
    urgent = row.get("delivery") == "urgent"
    cues = []
    if urgent:
        cues.append("示警短促，咬清关键字")
    if limit == 0:
        cues.append("沿用参考音，自然平读")
    elif limit <= 20:
        cues.append("语气收住，只用短停顿带出反应")
    elif held:
        cues.append("保留上一句的一点余韵，逐渐收住")
    elif not custom and base["variation"] < 30:
        cues.append("音高平稳，轻放句尾")
    elif not custom and base["variation"] > 75:
        cues.append("重音清楚，前后语调有起伏")
    # An old direction like “怒吼” must not defeat a deliberately subdued reading.
    if limit:
        cues.extend(custom)
    if not cues:
        return original
    if original and limit > 20 and not held:
        cues.append(original)
    return _combine(cues) or original


def adjust(book, chapter, rows, scenes):
    """Mutate a transient view, never the original analysis or manuscript.

    A carry can affect only the immediate next line of the same exchange.
    Scene changes, uncertainty, new speakers and hidden listeners break it.
    """
    previous = None
    scene_index = 0
    for row in rows:
        n = row["n"]
        while scene_index < len(scenes) and scenes[scene_index]["last"] < n:
            scene_index += 1
            previous = None
        scene = scenes[scene_index] if scene_index < len(scenes) else {}
        rid = book.resolve(row.get("speaker", ""))
        if (not rid or rid == book.narrator or rid != row.get("speakerId", rid)
                or row.get("locked") or row.get("applied") or row.get("manualPart")
                or scene.get("kind") == "extra"):
            previous = None
            continue
        profile = book.at(chapter, rid)
        if not profile:
            previous = None
            continue
        other = row.get("listenerId", book.resolve(row.get("target", "")))
        if other in (rid, book.narrator):
            other = ""
        link = profile["links"].get(other)
        node, base = profile["node"], profile["base"]
        delta = link["delta"] if link else 0
        limit = max(0, min(100, profile["expression"] + delta))
        fallback = profile["emotion"]
        if link and link["emotion"] != "inherit":
            fallback = link["emotion"]
        raw, strength = row["emotion"], row["intensity"]
        pair = (rid, other) if other and not row.get("review") and scene.get("kind") == "present" else None
        carry = previous[1:] if previous and pair and previous[0] == pair else None
        emotion, level, held = _tone(base, raw, strength, fallback, limit, carry,
                                     explicit=bool(row.get("speechCue")), urgent=row.get("delivery") == "urgent")
        previous = (pair, emotion, level) if pair and not held else None
        row["arc"] = {"roleId": rid, "temperament": base["temperament"],
                      "stage": node["label"] if node else "人物底色",
                      "stageChapterId": node["chapterId"] if node else None,
                      "gradual": bool(profile["ramp"]), "expression": profile["expression"],
                      "relation": link["label"] if link else "", "delta": delta, "limit": limit,
                      "listener": book.people[other]["name"] if other else "", "held": held,
                      "sourceEmotion": raw, "sourceIntensity": strength,
                      "sourceDirection": row.get("direction", "")}
        row.update(emotion=emotion, intensity=level, direction=_direction(row, base, node, link, limit, held))

