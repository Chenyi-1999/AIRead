"""Offline, evidence-preserving event proposals for Chinese fiction.

``build_events(chapter, cast)`` consumes a chapter.json-style object whose
``lines`` retain source order, and roles keyed by their original IDs. It never
changes either input. Ranges are zero-based, inclusive and form an exact
partition, including blank and separator lines. Evidence always names source
line IDs in that range; no invented speaker or plot facts enter the synopsis.

This is deliberately an extractive editorial aid, not a claim of semantic
understanding. Boundaries need a scene, topic, focus or sustained action change;
length alone cannot make a boundary. Confidence describes rule support, not an
empirically calibrated probability. Every result still needs human review.
Only the standard library is used; importing this module performs no I/O.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re


PHASES = ("neutral", "tension", "combat", "urgent", "turn", "release")
METHOD = "offline-extractive-events-v1"
_SEP = re.compile(r"^[\s…⋯.。*＊—\-~～·•]+$")
_HAN = re.compile(r"[\u3400-\u9fff]{2,}")
_CLAUSE = re.compile(r"[^，,。！？!?；;\n]+[，,。！？!?；;]?")
_SPEECH = re.compile(r"[：:]\s*[‘’“”\"']?$")
_TIME = re.compile(
    r"^(?:与此同时|同一时间|另一边|另一头|镜头转|再看|回到|转眼(?:间)?|"
    r"翌日|次日|第二天|当晚|当天夜里|翌晨|清晨|次日清晨|天亮后|夜幕降临|"
    r"(?:半|[一两二三四五六七八九十百几数]+|\d+)(?:个)?"
    r"(?:时辰|小时|分钟|刻钟|天|日|月|年)(?:之)?后)[，,、。\s]"
)
_SPACE = re.compile(
    r"(?:来到|抵达|赶到|回到|走进|走出|走入|步入|进入|离开|驶入|驶出|"
    r"开进|开出|跳上|登上|上了|下了|撑到了|终于到)[^，。！？]{0,15}"
    r"(?:屋|房|院|门|街|路|河|岸|船|车|楼|城|镇|村|店|馆|宫|殿|山|塔|海|码头)"
)
_ENTRANCE = re.compile(
    r"(?:门口|门外|屋外|院外|身后|远处|对面)[^。！？]{0,18}"
    r"(?:出现|传来|响起|走来|走进|站着)|(?:有人|一人|身影)[^。！？]{0,10}(?:走进|推门|出现)"
)
_FOCUS = re.compile(r"(?:目光|视线|注意力)[^。！？]{0,16}(?:转向|落向|投向|移向|挪向)|(?:扭头|转头|回头)[，,]")
_TURN = re.compile(r"(?:原来|这分明|这哪里|竟是|居然是|认出|证实|意识到|明白了|看清|不对劲|真相|才知道|才发现)")
_TOPIC = re.compile(r"^(?:至于|说起|提到|说到|谈到|问起|这时|就在这时|正在这时|忽然|突然|然而|可是|但就在|可就在|接下来|剩下的|再说)[，,、\s]")
_ACTION = re.compile(r"(?:将|把|递|拿|取|推|拉|扶|抱|拍|敲|指|问|答|喊|叫|说|笑|哭|走|跑|飞|看|听|发现|认出|决定|打算|准备|拒绝|答应|救|杀|击|斩|砸|冲|躲|挡|逃|回|站|落|喷)")
_RESULT = re.compile(r"(?:最终|终于|结果|只得|不得不|原来|竟是|居然是|证实|认出|倒下|死了|死去|逃走|离开|停下|结束|消失|成功|失败|决定|答应|拒绝|落入了水中|落水|不见了|失踪|解除了|回溯年轻)")
_PHASE_PATTERNS = {
    "combat": re.compile(r"(?:一拳|一剑|一刀|挥拳|挥剑|挥刀|砍向|刺向|斩向|劈向|砸向|击退|击飞|击中|击杀|对拼|交手|扑向|冲杀|厮杀|搏杀|格杀|暴揍|震飞|洞穿|轰击|斩断|斩落|剑光|刀光|鲜血喷|血肉横飞|身形跃出|吞噬着|屠戮)"),
    "urgent": re.compile(r"(?:快[，,！!]|快走|快跑|快逃|快退|快救|救命|来不及|赶紧|赶快|马上撤|不要靠近|不要靠过去|调向|躲开[！!]|小心[！!]|立刻撤|撑过去救人|气门全开|冲出漩涡|逃命|亡命|逃离|逃出|完全吞没)"),
    "tension": re.compile(r"(?:杀意|敌意|警惕|戒备|对峙|威胁|惊恐|恐惧|毛骨悚然|不寒而栗|心悸|后背发凉|屏住呼吸|不敢动|步步逼近|死死盯|阴森|诡异|不对劲|害怕)"),
    "turn": _TURN,
    "release": re.compile(r"(?:松了(?:一口)?气|松一口气|如释重负|尘埃落定|平静下来|恢复平静|放下心|放下了心|终于结束|结束了|脱离危险|安全了|心满意足|欢呼|恭喜|团聚)"),
}
# Bigrams containing these characters mostly encode grammar rather than topic.
_GRAMMAR = set("的一了是在这那着和有也就都为与而及或之于以把被但可很更还又才已并却让对其所从将会能没不个地得时后前上下中他她它我你们自只到来去说道一个什么怎么为什么因为所以")
_GENERIC_ROLES = re.compile(r"^(?:旁白|叙述(?:者)?|待复核|待确认|未知|未定|不明|通用|普通|配角|男声|女声|儿童|众人|路人|群声)")
_META = re.compile(r"^(?:完本感言|上架感言|作者的话|作者后记|作者感言|致读者|后记|写在最后)[：:。\s]*$")


@dataclass
class _Line:
    index: int
    source_id: str
    text: str
    speaker: str
    names: frozenset[str]
    grams: frozenset[str]
    phase: str
    separator: bool
    speaker_basis: str = ""


def _grams(text):
    return frozenset(
        run[i:i + 2] for run in _HAN.findall(text) for i in range(len(run) - 1)
        if not (set(run[i:i + 2]) & _GRAMMAR)
    )


def _line_phase(text):
    scores = {phase: len(pattern.findall(text)) for phase, pattern in _PHASE_PATTERNS.items()}
    # Mentioning a possible or remembered fight is not present-tense combat.
    hypothetical = re.search(r"(?:如果|要是|假如|当年|曾经|记得|想象|不曾|没有|未曾|并未)[^。！？]{0,16}(?:交手|一拳|一剑|挥刀|厮杀|击杀)", text)
    if hypothetical:
        scores["combat"] = 0
    return max(scores, key=lambda p: (scores[p], {"urgent": 5, "combat": 4, "tension": 3, "turn": 2, "release": 1}[p])) if any(scores.values()) else "neutral"


def _prepare(raw_lines, cast):
    aliases = {}
    ambiguous = set()
    for role_id, role in cast.items():
        if not isinstance(role, dict):
            continue
        name = str(role.get("name") or "").strip()
        if not name or _GENERIC_ROLES.match(name):
            continue
        # Parenthesised editorial labels are not part of a person's name.
        name = re.split(r"[（(]", name)[0].strip()
        values = [name] + (role.get("aliases") if isinstance(role.get("aliases"), list) else [])
        for alias in values:
            if isinstance(alias, str) and len(alias.strip()) >= 2:
                alias = alias.strip()
                if alias in aliases and aliases[alias] != name:
                    ambiguous.add(alias)
                    aliases.pop(alias)
                elif alias not in ambiguous:
                    aliases[alias] = name
    # Early packs sometimes assign a shared voice role and put the actual
    # attribution in a short direction prefix. Use only a bare name corroborated
    # by nearby SOURCE text, never the rest of the performance direction.
    attributed = {}
    for i, raw in enumerate(raw_lines):
        if not isinstance(raw, dict):
            continue
        match = re.match(r"^([\u3400-\u9fff]{2,4})[。．：:]", str(raw.get("direction") or ""))
        if match and not _GENERIC_ROLES.match(match[1]):
            name = match[1]
            if any(name in str(other.get("text") or "") for other in raw_lines[max(0, i - 4):i + 5] if isinstance(other, dict)):
                attributed[i] = name
                if name not in ambiguous:
                    aliases.setdefault(name, name)
    name_re = re.compile("|".join(map(re.escape, sorted(aliases, key=len, reverse=True)))) if aliases else None
    lines = []
    for i, raw in enumerate(raw_lines):
        if not isinstance(raw, dict) or not isinstance(raw.get("text", ""), str):
            raise ValueError(f"chapter.lines[{i}] must be an object with string text")
        source_id = raw.get("id")
        if not isinstance(source_id, str) or not source_id:
            raise ValueError(f"chapter.lines[{i}] needs a source line ID for evidence")
        text = raw.get("text", "").strip()
        role = cast.get(raw.get("role"), {})
        name = str(role.get("name") or "") if isinstance(role, dict) else ""
        speaker = re.split(r"[（(]", name)[0] if name and not _GENERIC_ROLES.match(name) else ""
        basis = "cast" if speaker else ""
        if not speaker and i in attributed:
            speaker, basis = attributed[i], "source-corroborated-direction-prefix"
        names = {aliases[match.group()] for match in name_re.finditer(text)} if name_re else set()
        if speaker:
            names.add(speaker)
        lines.append(_Line(i, source_id, text, speaker, frozenset(names), _grams(text), _line_phase(text), bool(not text or _SEP.fullmatch(text)), basis))
    return lines


def _overlap(a, b):
    return len(a & b) / max(1, min(len(a), len(b)))


def _window(lines, start, stop):
    selected = [line for line in lines[max(0, start):min(len(lines), stop)] if not line.separator]
    grams = frozenset().union(*(line.grams for line in selected))
    names = frozenset().union(*(line.names for line in selected))
    counts = Counter(line.phase for line in selected if line.phase != "neutral")
    return grams, names, counts


def _boundary_candidates(lines):
    candidates = []
    meta = bool(_META.fullmatch(lines[0].text))
    quote_depth = 0
    for i in range(1, len(lines)):
        prev, cur = lines[i - 1], lines[i]
        quote_depth = max(0, quote_depth + prev.text.count("“") - prev.text.count("”"))
        if _META.fullmatch(cur.text):
            candidates.append((i, 10.0, ["原文作者附记标题，非剧情"])); meta = True
            continue
        if meta:
            continue
        if cur.separator:
            continue
        # Keep attributed speech and incomplete quoted paragraphs together.
        if _SPEECH.search(prev.text):
            continue
        if quote_depth and not prev.separator:
            continue
        reason, score = [], 0.0
        if prev.separator:
            reason.append("原文场景分隔")
            score += 8
        if _TIME.search(cur.text):
            reason.append("时间或平行场景切换")
            score += 6
        move = _SPACE.search(cur.text)
        retrospective = bool(move and re.match(r"[后时]", cur.text[move.end():])) or bool(re.match(r"^(?:当年|曾经|以前|那年|半月前|\d+年前)", cur.text))
        if move and not cur.speaker and not retrospective:
            reason.append("地点或行动位置变化")
            score += 2.8
        if _ENTRANCE.search(cur.text) and not cur.speaker:
            reason.append("人物进入或外界动静")
            score += 3
        left_g, left_n, left_p = _window(lines, i - 7, i)
        right_g, right_n, right_p = _window(lines, i, i + 7)
        topical = _overlap(left_g, right_g)
        new_focus = bool(right_n - left_n) and _overlap(left_n, right_n) < .5
        if _FOCUS.search(cur.text) or (cur.names and not (cur.names & left_n) and _ACTION.search(cur.text)):
            reason.append("叙事视线转移")
            score += 2.4
        if _TOPIC.search(cur.text):
            reason.append("新话题或转折起句")
            score += 1.5
        if new_focus:
            reason.append("人物焦点变化")
            score += 1.5
        if len(left_g) >= 6 and len(right_g) >= 6 and topical < .13:
            reason.append("前后话题词变化")
            score += 2.2
        before = left_p.most_common(1)[0][0] if left_p else "neutral"
        after = right_p.most_common(1)[0][0] if right_p else "neutral"
        # A single shout, metaphor or emotional word must not manufacture a
        # separate fight. Require repeated action evidence in the new window.
        if after != before and after != "neutral" and right_p[after] >= 2:
            if cur.phase == after or (_TURN.search(cur.text) and after in ("urgent", "combat", "tension")):
                reason.append(f"局势转为{after}")
                score += 2.4
        if cur.phase == "turn" and _TURN.search(cur.text) and not cur.speaker:
            score += .7
        # The first sentence of a long quoted speech is not a new setting.
        if cur.speaker and prev.speaker == cur.speaker:
            score -= 1.5
        if len(prev.text) < 10 and prev.text.startswith("“") and not cur.speaker and not prev.separator:
            score -= 2
        if score >= 4.2:
            candidates.append((i, score, reason))
    return candidates


def _boundaries(lines):
    candidates = _boundary_candidates(lines)
    # Nearby cues often describe one transition (arrival -> look -> discovery).
    # Keep its strongest onset, while explicit printed scene breaks always win.
    chosen = []
    for item in candidates:
        i, score, reason = item
        if chosen:
            j, old_score, old_reason = chosen[-1]
            mass = sum(len(line.text) for line in lines[j:i])
            if (i - j < 5 or mass < 100) and "原文作者附记标题，非剧情" not in reason:
                if score > old_score and "原文场景分隔" not in old_reason:
                    chosen[-1] = item
                elif "原文场景分隔" in reason:
                    chosen.append(item)
                continue
        if not chosen and i < 3 and score < 6:
            continue
        chosen.append(item)
    return [(0, 8.0, ["章首"])] + chosen


def _excerpt(text, limit):
    text = text.strip().strip("“”‘’\" ").rstrip("：:")
    if len(text) <= limit:
        return text
    prefix = text[:limit]
    stops = [m.end() for m in re.finditer(r"[，,。！？!?；;]", prefix)]
    cut = max((pos for pos in stops if pos >= limit // 2), default=limit)
    return prefix[:cut].rstrip("，,。；; ") + "…"


def _sentence_score(line, topic, offset, total):
    if line.separator or not line.text or _SPEECH.search(line.text):
        return -20
    text = line.text
    lexical = sum(min(topic[g], 4) for g in line.grams) / max(4, len(line.grams))
    score = lexical + min(len(text), 90) / 65 + bool(line.names) * 1.2
    score += min(3, len(_ACTION.findall(text))) * .28
    score += bool(_RESULT.search(text)) * 1.5 + bool(_TURN.search(text)) * 2 + (line.phase != "neutral") * .5
    # Establishing incident is more useful than an arbitrary late aside.
    score += max(0, 1.4 - offset / max(1, total) * 2)
    if len(text) < 8:
        score -= 1.5
    if re.match(r"^(?:因为|所以|但是|当然|毕竟|例如|如果|换言之|也就是说)", text):
        score -= .5
    return score


def _describe(segment):
    useful = [line for line in segment if not line.separator]
    if not useful:
        return "原文分隔", "本段仅含原文空白或分隔符。", [segment[0]], []
    topic = Counter(g for line in useful for g in line.grams)
    def rank(line):
        score = _sentence_score(line, topic, line.index - segment[0].index, len(segment))
        # Brief factual answers can carry the whole revelation (a name, a
        # place, a diagnosis). Do not bury them under long expository sentences.
        answer = line.text.strip("“”‘’。.!！ ")
        prior = segment[max(0, line.index - segment[0].index - 5):line.index - segment[0].index]
        if (line.speaker and re.fullmatch(r"[\u3400-\u9fff]{3,12}", answer)
                and answer not in {"不知道", "不清楚", "没什么", "没关系", "不用谢", "没问题"}
                and not re.search(r"(.)\1\1", answer)
                and any("？" in old.text or "?" in old.text for old in prior)):
            score += 6
        return score
    ranked = sorted(useful, key=lambda line: (-rank(line), line.index))
    anchor = ranked[0]
    # Choose a concrete opening incident as well as a salient later change or
    # consequence, instead of three near-duplicate lines from one exchange.
    opening_options = useful[:min(8, len(useful))]
    opening = next((line for line in opening_options if len(line.text) >= 12 and _ACTION.search(line.text) and not _SPEECH.search(line.text)), None)
    if opening is None:
        opening = max(opening_options, key=lambda line: _sentence_score(line, topic, line.index - segment[0].index, len(segment)) - (line.index - segment[0].index) * .35)
    selected = [opening]
    for candidate in ranked:
        if candidate not in selected and all(_overlap(candidate.grams, old.grams) < .7 for old in selected):
            selected.append(candidate)
        if len(selected) == 2:
            break
    ending_candidates = [line for line in useful if line.index > segment[0].index + len(segment) * .55 and _RESULT.search(line.text)]
    if ending_candidates:
        ending = max(ending_candidates, key=lambda line: _sentence_score(line, topic, line.index - segment[0].index, len(segment)))
        if ending not in selected:
            selected.append(ending)
    # Very long events with no explicit consequence need the closing evidence
    # too; quote it without inventing a causal relationship.
    closing = next((line for line in reversed(useful) if len(line.text) >= 12 and not _SPEECH.search(line.text)), None)
    if len(segment) > 30 and len(selected) < 3 and closing is not None and closing not in selected:
        selected.append(closing)
    selected.sort(key=lambda line: line.index)
    title_line = opening if _ACTION.search(opening.text) and len(opening.text) >= 8 else anchor
    prefix = f"{title_line.speaker}：" if title_line.speaker else ""
    title = prefix + _excerpt(title_line.text, 42 - min(len(prefix), 16))
    summary = "；".join((f"{line.speaker}：" if line.speaker else "") + _excerpt(line.text, 112).rstrip("；;") for line in selected)
    people = Counter(name for line in useful for name in line.names)
    return title, summary, selected, [name for name, _ in people.most_common(8)]


def build_events(chapter: dict, cast: dict) -> list[dict]:
    """Return reviewable event proposals with exact, closed line ranges.

    Required input: ``chapter['lines']`` is a list of dictionaries with unique
    nonempty string ``id`` and string ``text``. Empty chapters return ``[]``.
    Shared voice-role names are not people. Bare attribution prefixes in
    ``direction`` are used only when corroborated by nearby source text; all
    performance instructions are ignored. ``cast`` may be empty. Malformed input raises ValueError rather
    than silently dropping source lines or fabricating evidence anchors.

    Public fields: id/title/summary/start/end/evidence/phase. Additional fields
    expose participants (observed mentions, not guaranteed present characters),
    verbatim evidence_quotes, boundary_reason, confidence and review_reason.
    IDs are deterministic for a chapter ID and the first source line ID.
    """
    if not isinstance(chapter, dict) or not isinstance(chapter.get("lines"), list):
        raise ValueError("chapter.lines must be a list")
    if not isinstance(cast, dict):
        raise ValueError("cast must be keyed by source speaker ID")
    lines = _prepare(chapter["lines"], cast)
    if not lines:
        return []
    if len({line.source_id for line in lines}) != len(lines):
        raise ValueError("source line IDs must be unique within a chapter")
    starts = _boundaries(lines)
    events = []
    for number, (start, boundary_score, reasons) in enumerate(starts):
        end = starts[number + 1][0] - 1 if number + 1 < len(starts) else len(lines) - 1
        segment = lines[start:end + 1]
        title, summary, evidence, participants = _describe(segment)
        is_meta = bool(_META.fullmatch(segment[0].text))
        counts = Counter(line.phase for line in segment if not line.separator)
        action_counts = Counter({phase: count for phase, count in counts.items() if phase != "neutral"})
        phase, strength = action_counts.most_common(1)[0] if action_counts else ("neutral", 0)
        # A discovery can be momentary, whereas combat requires multiple actual
        # action lines. Neutral exposition remains neutral despite one cue.
        if strength < 2:
            phase = "neutral"
        if is_meta:
            phase, title, participants = "neutral", segment[0].text, []
        review = ["离线提取式事件草案；需人工核对边界、指代与因果，不代表已完成剧情理解。"]
        unknown = sum(1 for raw in chapter["lines"][start:end + 1] if raw.get("role") not in cast)
        if unknown:
            review.append(f"{unknown}行角色ID未在角色表找到；未据此补造说话人。")
        if len(segment) > 100:
            review.append("本段较长且缺少强切换线索，可能包含未识别的子事件。")
        mixed = [p for p, c in action_counts.items() if c >= 2]
        if len(mixed) > 2:
            review.append("段内有多种局势线索；主phase仅为概括，不能替代逐句演绎。")
        if any(line.speaker_basis == "source-corroborated-direction-prefix" for line in segment):
            review.append("部分说话人取自既有短姓名署名，并与附近原文核对；该归属仍需人工复核。")
        events.append({
            "id": f"{chapter.get('id') or 'chapter'}:event:{lines[start].source_id}",
            "title": title, "summary": summary, "start": start, "end": end,
            "evidence": [line.source_id for line in evidence], "phase": phase,
            "participants": participants,
            "evidence_quotes": [{"id": line.source_id, "text": chapter["lines"][line.index].get("text", "")} for line in evidence],
            "boundary_reason": reasons,
            "confidence": "medium" if boundary_score >= 6 and len(segment) <= 100 else "low",
            "review_reason": review, "method": METHOD,
            "kind": "author_note" if is_meta else "story",
        })
    return events
