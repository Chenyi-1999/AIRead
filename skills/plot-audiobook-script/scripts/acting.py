"""Conservative, offline Chinese acting annotations for existing AIRead lines.

annotate returns copied lines and evidence-backed character change points. It
updates memory['acting'] only after successful validation; pass the same memory
between chapters of ONE book. A remembered emotion is historical evidence, not
permission to carry it across an event boundary. Automatic analysis preserves voice identity and
numeric controls. Explicit reviewed emotion/intensity pairs may override the latter. direction and delivery are the existing import fields;
the separate change records deliberately do not enter the script-pack schema.
"""
from __future__ import annotations

import copy
import re


DELIVERIES = {"auto", "plain", "watch", "action", "urgent", "turn", "release"}
PHASES = {"neutral", "tension", "combat", "urgent", "turn", "release"}
# A scene label alone never establishes a character's emotion.
_CUES = (
    ("释然", r"松了(?:一?口)?气|如释重负|放下心|安心下来", "release", "气息松开，句尾自然落下"),
    ("悲伤", r"哽咽|泣不成声|悲痛|悲伤|伤心|含泪|眼眶.{0,3}红|流下.{0,3}泪", "plain", "话语稍有停顿，难过含在字里"),
    ("恐惧", r"惊恐|恐惧|害怕|吓得|瑟瑟发抖|不寒而栗", "watch", "迟疑中把话说清，气息略紧"),
    ("愤怒", r"愤怒|怒吼|怒喝|怒道|怒视|咬牙切齿|气愤|恼怒|没好气|啐骂", "plain", "字头有分量，怒意落在话意上"),
    ("急切", r"焦急|急切|急促地|催促|惊急|断喝", "urgent", "接话紧凑，重点清楚"),
    ("惊讶", r"震惊|惊讶|吃了一惊|一怔|愣住|瞪大.{0,3}眼|难以置信", "turn", "反应略停，随后把意思说清"),
    ("戒备", r"警惕|戒备|屏住呼吸|屏息|凝神|蓄势", "watch", "注意力集中，停连审慎"),
    ("欣喜", r"欣喜|喜悦|高兴|喜出望外|欢呼|喜道", "plain", "语气轻快，笑意自然"),
    ("平静", r"平静地|平静道|镇定|冷静|从容|沉着|恢复平静", "watch", "说话从容，语意明确"),
    ("带笑开口", r"笑着(?:说|问|答)|微笑(?:着)?(?:道|说)|笑道|笑呵呵地(?:说|问)", "plain", "话音带一点笑，先听清说的是什么，不把笑声演出来"),
    ("苦笑", r"苦笑(?:着|道|了|一声)|露出.{0,3}苦笑", "plain", "气息微松，笑意收住，接下来的事实按平常音量说清"),
    ("迟疑", r"犹豫(?:了|着|片刻)|欲言又止|迟疑(?:了|道|着)|踌躇(?:了|着)", "watch", "开口前留一小拍，后面决定说出的几个字读清"),
    ("叹息", r"叹了(?:一口|口)气|叹息(?:了|一声|道)|轻叹一声", "release", "气口略松再说，保留叹过以后的分量"),
    ("压低声音", r"压低(?:了)?(?:声音|嗓音)|低声(?:说道|说|问|提醒|道)", "plain", "把字送给近处的人；气声收住，字音仍清楚"),
    ("安抚", r"安慰(?:道|起|着)|柔声(?:安慰|劝|道)|轻拍.{0,4}肩膀安慰", "release", "先接住对方，再把劝慰落到后半句"),
    ("郑重应下", r"郑重(?:地)?(?:答应|点头|说道)|一口答应", "plain", "应承的字说实，收尾留出分量"),
)
_PATTERNS = [(state, re.compile(pattern), mode, cue) for state, pattern, mode, cue in _CUES]
_HYPOTHETICAL = re.compile(r"如果|假如|倘若|要是|假设|仿佛|犹如|好像|回忆|想起|曾经|当年|故事里|电影里")
_NEGATION = re.compile(r"(?:没有|并未|并不|未曾|不是|不再|不会|不必|不要|别|毫不|不|未).{0,3}$")
_ACTION = re.compile(r"挥拳|拔剑|挥剑|刺向|砸向|劈向|扑向|冲向|击中|挡住|挡下|躲开|避开|厮杀|围攻|轰飞|一拳|一剑")
_URGENT = re.compile(r"(?:^|[“‘「『\"，,：:；;！!。])(?:快跑|快躲|快走|小心|救命|来不及了|快点|赶快|快救)")
_SPEECH = re.compile(r"说道|说着|说：|道：|问道|问：|答道|喊道|叫道|骂道|喝道|开口")
_COMPOSED = re.compile(r"平静|沉稳|镇定|从容|冷静|克制|安静平直|不.{0,3}喊")
_TITLE = re.compile(r"^\s*(?:第[零〇一二两三四五六七八九十百千万\d]+[章回卷节部]|Chapter\s+\d+)", re.I)
_MARKER = "本句："
_GENERIC = re.compile(r"中年男声自然平稳朗读|沿逗号分出长句层次|短句一气读完|正常读到引语前|把问题问给对方听|按人物平常交谈的口吻说|按人物一贯口吻自然说清|急切叫住对方，重要的词短而清楚")


def stock_directions(chapters):
    """Repeated entire stock sentences across unrelated chapters are replaceable.

    Preserve the attribution/provenance before that sentence and all one-off
    directions. A small new book need not have recurring stock at all.
    """
    from collections import Counter
    frequency = Counter()
    for chapter in chapters:
        ends = {line["direction"].rstrip("。").rsplit("。", 1)[-1] for line in chapter["lines"]}
        frequency.update(t for t in ends if len(t) >= 9)
    return {key for key,count in frequency.items() if count >= 12}


def unresolved_speaker(line):
    return bool(re.search(r"(?:说话人|发言人|人物|角色)待复核", line.get("direction", "")))


def _shared(role):
    return bool(role.get("shared") or re.search(r"通用|共用|未识别|待定|临时配角", role.get("name", "")))


def _reading_cue(text, narrator, event, index):
    """Describe observable sentence structure, never invent an inner feeling."""
    if _TITLE.match(text):
        return ""
    bare = text.lstrip("“‘「『\" ")
    if not narrator and re.match(r"(?:别急|不急|慢慢来|放心|没事|不要紧)", bare):
        return "先稳住对方，后半顺着话意自然说开"
    paired = (
        (r"不是.{1,32}而是", "前面的说法先轻放，“而是”以后才是要听清的判断"),
        (r"(?:本以为|原以为|原本以为).{1,45}(?:却|没想到|竟)", "先交代原先相信的事，落差出现时换一口气"),
        (r"与其.{1,40}(?:不如|倒不如)", "两条路分开说，把落点放在最后选的那条路上"),
        (r"(?:哪怕|即使|就算).{1,45}(?:也|都)", "前半说出代价，停半拍，再把后半仍坚持的意思说稳"),
        (r"一来.{1,55}二来", "第一层理由说完稍停，第二层另起一口气"),
    )
    for pattern, instruction in paired:
        if re.search(pattern, bare):
            return instruction
    if narrator:
        for pattern, cue in (
            (r"^(与此同时|另一边|次日|第二天|天亮|入夜|夜幕|这时|此时|门外|屋内)", "先交代“%s”带出的时空位置，再接眼前所见"),
            (r"^(但|然而|可是|却|只是|不过|反而)", "承接上句，在“%s”处转意，后半说清变化"),
            (r"(原来|竟然|居然|才发现|这才|意识到|忽然看见|突然看见|映入眼帘|赫然|分明)", "“%s”后的新信息读清，揭示处略停"),
            (r"^(紧接着|接着|随后|下一刻|然后|随即)", "顺着“%s”接上前一步，动作按先后说清"),
            (r"(终于|总算|至此|尘埃落定|结束了|停了下来|恢复平静)", "在“%s”处落定结果，句尾留出收束"),
        ):
            match = re.search(pattern, bare)
            if match:
                return cue % match.group(1)
        if index == event.get("start") and len(text) > 20 and not _HYPOTHETICAL.search(text):
            return "先说清这一段的起点，依本句的人物与动作自然展开"
    else:
        if re.search(r"你是说|你的意思是|你是想说",bare) and ("？" in bare or "?" in bare):
            return "像把刚听到的话复述给对方核实，末尾留着等答复"
        if re.match(r"(?:太爷|爷爷|奶奶|[\u4e00-\u9fff]{1,4}(?:哥|姐|叔|姨|伯|师傅|老爷子))[,，]",bare):
            return "先把称呼说给眼前的人，称呼后轻停，再接真正要告诉他的话"
        if re.search(r"开玩笑|闹翻天|哈哈|嘿嘿", bare):
            return "带一点打趣的意味，话意轻松落下"
        if re.match(r"(?:不是|不对|别|不要|我没有|没有)", bare):
            return "先把否定或劝阻的意思说清，再接后面的理由"
        if re.match(r"(?:因为|所以|其实|也就是说|我的意思|你想想)", bare):
            return "把解释的层次说清，重点落在本句理由上"
        if re.search(r"[？?][”」』\"]?$", text):
            focus = re.search(r"为什么|怎么|是谁|谁|哪里|哪儿|多少|是不是|能不能", bare)
            if focus:
                return "把“%s”所问的信息说清，留出对方回应的位置" % focus.group()
            topic = re.match(r"([^，,。！？!?]{2,8})呢[？?]", bare)
            if topic:
                return "把“%s”作为问题焦点，句末留出回话的位置" % topic.group(1)
        if re.match(r"(?:好|嗯|行|知道了|明白了|是的)[，,。！!”]", bare):
            return "先接住对方的话，答复简洁，后半按本意说清"
    return ""


def _signals(text):
    """Return clause-local evidence; negation/hypothesis cannot create a cue."""
    result = []
    for clause in re.finditer(r"[^，,。！？!?；;]+", text):
        part = clause.group()
        if _HYPOTHETICAL.search(part):
            continue
        for state, pattern, mode, cue in _PATTERNS:
            for match in pattern.finditer(part):
                if not _NEGATION.search(part[max(0, match.start() - 7):match.start()]):
                    result.append((clause.start() + match.start(), state, mode, cue))
    return sorted(result, key=lambda item: item[0])


def _names(cast):
    names = {}
    for role_id, role in cast.items():
        if _shared(role):
            continue
        for name in [role.get("name", ""), *role.get("aliases", [])]:
            if isinstance(name, str) and len(name) >= 2 and name not in ("旁白", "叙述者"):
                names.setdefault(name, set()).add(role_id)
    # Ambiguous aliases supply no attribution; longest aliases win overlaps.
    unique = {name: next(iter(ids)) for name, ids in names.items() if len(ids) == 1}
    pattern = re.compile("|".join(re.escape(name) for name in sorted(unique, key=len, reverse=True))) if unique else None
    return unique, pattern


def _attributed(text, names, pattern):
    """Attach a reaction only to a named subject before it in the same clause.

    We intentionally leave pronoun-only narration unresolved. A name merely
    next to a speaker is not evidence of that speaker sharing the reaction.
    """
    mentions = list(pattern.finditer(text)) if pattern else []
    result = []
    for position, state, mode, cue in _signals(text):
        preceding = [mention for mention in mentions if mention.end() <= position]
        if not preceding:
            continue
        subject = preceding[-1]
        between = text[subject.end():position]
        if len(between) > 28 or re.search(r"[，,。！？!?；;：:“”]|(?:听说|据说|觉得|以为|希望|让|令|使得)", between):
            continue
        # "张三看着他惊恐" does not identify whose fear the pronoun denotes.
        if re.search(r"(?:他|她|他们|她们|对方|那人).*$", between):
            continue
        result.append((names[subject.group()], state, mode, cue, "原文明示人物反应", .92))
    return result


def _own_signal(text):
    """Strong first-person/expressive speech only; quoted others are excluded."""
    # Quoting a cry for help or recalling a warning is not a present command.
    direct = text.strip("“”「」\" ")
    if re.search(r"(?:转述|复述|梦见|听说|当年|那时|曾经|还记得|当时|转告|说过|喊过|写着|原话|学着|问过).*?[‘“「『\"]", direct):
        return None
    signals = _signals(text)
    for position, state, mode, cue in signals:
        prefix = text[:position].lstrip("“‘「『\" ")
        if not prefix or re.fullmatch(r"我(?:真的|有点|很|好|太|已经|也|现在|实在|感到)*", prefix):
            return state, mode, cue, "本句自述", .87
    if (_URGENT.search(text) and not _HYPOTHETICAL.search(text)
            and not re.search(r"别急|不急|慢慢来|开玩笑|哈哈|闹翻天|小心把", text)):
        return "急切", "urgent", "催告对象明确，短句紧接，字音清楚", "本句呼救或紧迫指令", .90
    if re.match(r"^[“‘「『\"\s]*(?:怎么可能|怎么会这样|这不可能|竟然是)", text):
        return "惊讶", "turn", "疑问处略停，保留难以置信的反应", "本句惊疑反问", .78
    direct = text.strip("“”‘’「」『』\" \r\n")
    # These are observable speech acts, without assuming a hidden motive.
    for pattern, state, mode, cue in (
        (r"^(?:我向你(?:保证|承诺)|我答应你[，。！])", "作出承诺", "plain", "把答应的事说稳，重音留在愿意做到的那一步"),
        (r"^(?:对不起[，。！]|是我的错[，。！]|是我不好[，。！])", "开口致歉", "plain", "承认的几个字说清，给对方留下回应的一拍"),
        (r"^(?:你放心[，。！]|你别怕[，。！]|别害怕[，。！]|不用担心[，。！])", "出声安慰", "release", "先稳住对方，接着把能让人安心的理由放轻"),
        (r"^(?:求求你|算我求你|我求你了|求您了)", "恳求", "watch", "请求先放轻，把希望对方做的事落清楚"),
        (r"^(?:我不答应|我不同意)[。！，”]", "明确拒绝", "plain", "让对方听清拒绝，字头稳，别把声量抬高"),
    ):
        if re.search(pattern, direct):
            return state, mode, cue, "本句明确言语行为", .82
    return None


def _has_action(text):
    for clause in re.split(r"[，,。！？!?；;]", text):
        if _HYPOTHETICAL.search(clause):
            continue
        for match in _ACTION.finditer(clause):
            if not _NEGATION.search(clause[max(0, match.start() - 7):match.start()]):
                return True
    return False


def _validate(chapter, events, cast, memory):
    if not isinstance(chapter, dict) or not isinstance(chapter.get("lines"), list):
        raise ValueError("chapter.lines must be a list")
    if not isinstance(cast, dict) or not isinstance(memory, dict) or not isinstance(events, list):
        raise ValueError("events/cast/memory have invalid types")
    ids = set()
    for line in chapter["lines"]:
        if (not isinstance(line, dict) or not isinstance(line.get("id"), str) or line["id"] in ids
                or line.get("role") not in cast or not isinstance(line.get("text"), str)
                or not isinstance(line.get("direction", ""), str)
                or line.get("delivery", "auto") not in DELIVERIES):
            raise ValueError("invalid or duplicate line / unknown speaker / delivery")
        ids.add(line["id"])
    assigned = [None] * len(chapter["lines"])
    event_ids = set()
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("invalid event")
        start, end = event.get("start"), event.get("end")
        if (type(start) is not int or type(end) is not int or not 0 <= start <= end < len(assigned)
                or not isinstance(event.get("id"), str) or event["id"] in event_ids
                or event.get("phase") not in PHASES
                or not isinstance(event.get("evidence"), list)
                or any(not isinstance(item, str) or item not in ids for item in event["evidence"])):
            raise ValueError("invalid event range, phase, ID or evidence")
        event_ids.add(event["id"])
        for index in range(start, end + 1):
            if assigned[index] is not None:
                raise ValueError("event ranges overlap")
            assigned[index] = event
    if not isinstance(memory.get("acting", {}), dict):
        raise ValueError("memory.acting must be an object")
    editorial = chapter.get("_editorial", {})
    if not isinstance(editorial, dict) or any(key not in ids for key in editorial):
        raise ValueError("invalid editorial line ID")
    for entry in editorial.values():
        if (not isinstance(entry, dict) or not isinstance(entry.get("direction"), str)
                or len(entry["direction"]) > 300 or entry.get("delivery", "plain") not in DELIVERIES
                or not isinstance(entry.get("evidence", []), list)
                or any(item not in ids for item in entry.get("evidence", []))
                or any(key in entry and not isinstance(entry[key], str) for key in ("before", "after"))):
            raise ValueError("invalid editorial annotation")
    return assigned


def _direction(original, instruction, stock=()):
    if not instruction:
        return original
    # Replace only OUR earlier suffix, never a user's existing direction.
    original = original.split(_MARKER, 1)[0].rstrip("；; ")
    final = original.rstrip("。").rsplit("。", 1)[-1]
    if final and final in stock:
        original = original[:original.rfind(final)].rstrip("；; ")
    template = _GENERIC.search(original)
    if template:
        original = original[:template.start()].rstrip("；; ")
    suffix = _MARKER + instruction + "。"
    if len(original) + len(suffix) + 1 > 300:
        return original  # preserve valid existing prose, never truncate it
    return (original + ("" if original.endswith(("。", "；")) else "；") if original else "") + suffix


def annotate(chapter, events, cast, memory):
    """Return (edited_lines, character_changes), with zero-based closed events.

    Inputs stay unchanged except memory['acting']. Explicit delivery presets
    remain authoritative. Trajectory is sparse: only explicit new evidence can
    create a change; repetition, scene phase and inherited voice cannot.
    """
    assigned = _validate(chapter, events, cast, memory)
    lines = copy.deepcopy(chapter["lines"])
    names, pattern = _names(cast)
    remembered = copy.deepcopy(memory.get("acting", {}))
    # Shared casting slots represent many people, never one emotional identity.
    remembered = {key: value for key, value in remembered.items() if key in cast and not _shared(cast[key])}
    local, changes = {}, []
    chapter_id = chapter.get("id", "")
    editorial = chapter.get("_editorial", {})
    source_lines = {line["id"]: line for line in lines}
    editorial_sources = {(source_lines[line_id]["role"], evidence_id)
                         for line_id, entry in editorial.items()
                         for evidence_id in (entry.get("evidence") or [line_id])}

    def register(role_id, signal, index, event, source_line, edited=None):
        if _shared(cast[role_id]):
            return False
        if edited is None and (role_id, source_line["id"]) in editorial_sources:
            return False
        state, mode, cue, basis, confidence = signal
        if edited is None:
            if _COMPOSED.search(cast[role_id].get("traits", "")) and mode in ("action", "urgent"):
                mode = "watch"
            if source_line["role"] == role_id and source_line.get("delivery", "auto") != "auto":
                mode = source_line["delivery"]
            signal = (state, mode, cue, basis, confidence)
        previous = remembered.get(role_id, {})
        if not isinstance(previous, dict):
            previous = {}
        if (edited is None and previous.get("source") == "editorial"
                and previous.get("chapter_id") == chapter_id and previous.get("event_id") == event.get("id", "")
                and confidence < .90):
            return False
        record = {"state": state, "chapter_id": chapter_id, "event_id": event.get("id", ""),
                  "line_id": source_line["id"], "source": "editorial" if edited is not None else "inferred"}
        evidence = (edited.get("evidence") or [source_line["id"]]) if edited is not None else [source_line["id"]]
        before = edited.get("before", previous.get("state", "未判定")) if edited is not None else previous.get("state", "未判定")
        if before != state:
            changes.append({"chapter_id": chapter_id, "chapter": chapter.get("name", ""),
                            "event_id": event.get("id", ""), "event_title": event.get("title", ""),
                            "line_id": source_line["id"], "speaker": role_id,
                            "speaker_name": cast[role_id].get("name", role_id),
                            "before": before, "after": state,
                            "before_source": {key: previous.get(key, "") for key in ("chapter_id", "event_id", "line_id")}
                                if before == previous.get("state") else {},
                            "evidence": evidence, "evidence_text": [source_lines[item]["text"] for item in evidence],
                            "basis": basis, "confidence": confidence, "delivery": mode,
                            "source": record["source"]})
        remembered[role_id] = record
        local[role_id] = (index, event.get("id", ""), signal, source_line["id"])
        return True

    for index, line in enumerate(lines):
        event = assigned[index] or {"id": "", "phase": "neutral"}
        role_id, text = line["role"], line["text"]
        role = cast[role_id]
        narrator = role.get("name") in ("旁白", "叙述者") or role.get("narrator") is True
        unresolved = unresolved_speaker(line)
        instruction, mode = "", "auto" if narrator else "plain"
        edited = editorial.get(line["id"])
        if line.get("storyLocked"):
            if edited is not None:
                raise ValueError(f"请先在工作室解锁该句 {chapter_id}/{line['id']}")
            local.pop(role_id, None)
            continue
        if event.get("kind") == "author_note":
            if edited is not None:
                line["direction"] = edited["direction"]
            line["delivery"] = "plain"
            if not line.get("direction"):
                line["direction"] = "按作者口吻平实读出，和正文留开停顿。"
            continue
        if edited is not None:
            line["direction"] = edited["direction"]
            line["delivery"] = edited.get("delivery", line.get("delivery", "plain"))
            if "emotion" in edited:
                line["emotion"] = edited["emotion"]
                line["intensity"] = edited["intensity"]
            if not narrator and edited.get("after"):
                signal = (edited["after"], line["delivery"], edited["direction"],
                          "人工语义判断：" + edited.get("note", "按原文校读"), 1.0)
                register(role_id, signal, index, event, line, edited)
            # Perspective notes are tied to a particular listener and wording.
            # Legacy scene-wide editorial attitudes may still carry in-scene.
            if edited.get("perspective") or not edited.get("after"):
                local.pop(role_id, None)
            continue
        if narrator:
            for target, state, target_mode, cue, basis, confidence in _attributed(text, names, pattern):
                if not unresolved:
                    register(target, (state, target_mode, cue, basis, confidence), index, event, line)
            # Narration of a punch has movement, not the narrator's anger.
            if not _TITLE.match(text) and not _HYPOTHETICAL.search(text):
                if _has_action(text):
                    mode, instruction = "action", "动作连贯，按发生顺序递进，叙述口吻保持清楚"
                elif event["phase"] == "turn" and re.search(r"忽然|突然|没想到|陡然", text):
                    mode, instruction = "turn", "变化处略停，再接新信息"
        else:
            masked = re.search(r"反话|故作|装作|佯装|讥讽|调侃|玩笑|假意|安慰", line.get("direction", ""))
            signal = None if masked else _own_signal(text)
            # Speech tags may follow the quotation, but must name THIS role.
            if signal is None and not masked and not unresolved:
                for nearby in (index - 1, index + 1):
                    if not 0 <= nearby < len(lines) or assigned[nearby] is not assigned[index]:
                        continue
                    context = lines[nearby]
                    if (cast[context["role"]].get("name") not in ("旁白", "叙述者")
                            and not cast[context["role"]].get("narrator")):
                        continue
                    if (unresolved_speaker(context) or not _SPEECH.search(context["text"])
                            or (role_id, context["id"]) in editorial_sources):
                        continue
                    candidates = [item for item in _attributed(context["text"], names, pattern) if item[0] == role_id]
                    if candidates:
                        _, state, candidate_mode, cue, basis, confidence = candidates[-1]
                        signal = (state, candidate_mode, cue, basis, confidence)
                        break
            elif signal:
                if not unresolved and not _shared(role) and not register(role_id, signal, index, event, line):
                    signal = None
            if signal is None:
                prior = local.get(role_id)
                if not masked and not unresolved and prior and event["id"] and prior[1] == event["id"] and 0 <= index - prior[0] <= 6:
                    signal = prior[2]
            if signal:
                _, mode, instruction, _, _ = signal
                if _COMPOSED.search(role.get("traits", "")):
                    instruction += "，反应收在话里，保持一贯克制的口吻"
                    if mode in ("action", "urgent"):
                        mode = "watch"
        original = line.get("direction", "")
        if not instruction:
            instruction = _reading_cue(text, narrator, event, index)
        if not original and not instruction:
            instruction = ("章名读清，稍停后进入正文" if _TITLE.match(text)
                           else "叙述保持平稳，按语义自然停连" if narrator else "按人物一贯口吻自然说清")
        # A concrete, already edited direction outranks generic heuristics.
        # Our own suffix is replaceable; all other non-template prose survives.
        stock = memory.get("stock_directions", ())
        if not original or _GENERIC.search(original) or _MARKER in original or original.rstrip("。").rsplit("。", 1)[-1] in stock:
            line["direction"] = _direction(original, instruction, stock)
        if line.get("delivery", "auto") == "auto":
            line["delivery"] = mode
    memory["acting"] = remembered
    return lines, changes
