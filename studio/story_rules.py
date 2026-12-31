"""Conservative offline first pass for Chinese fiction, independent of inference.

A rule can point at its evidence. Ambiguous turns stay unassigned. The fully
editable reader can still select any voice from the cast when reviewing.
"""
from __future__ import annotations

import re

try:
    from . import library, prosody, story_cues
    from .story_turns import linked_boundaries
    from .story_analysis import SCENES, _distinct_roles, _name_allowed, name_key, narrator
except ImportError:
    import library
    import prosody
    import story_cues
    from story_turns import linked_boundaries
    from story_analysis import SCENES, _distinct_roles, _name_allowed, name_key, narrator


# Resolve an explicit subject only. In particular, "他向苏晚说" is not
# attributed to 苏晚. A newly inferred name needs a literal speech attribution.
_SPEAK = (r"(?:开口道?|回答道?|低语道?|解释道?|问道?|说(?:道)?|喊道?|高声道|叫道?|吼道?|"
          r"笑道|叹道|安慰道|提醒道|答道?|喝道?|喝问|命令道?|嘱咐道?|道|曰|云|"
          r"(?:补充|打断|质问|追问|反问|询问|央求|嘟囔|嘀咕|喃喃|警告|斥责|低吟|呼喊|叫嚷|"
          r"调侃|辩解|自言自语|责问|答复|附和|回敬|呢喃|回应|应|嘶吼|咆哮)(?:道|说)?)")
_ADVERB = (r"(?:忽然|突然|却|又|也|便|随即|连忙|接着|沉声|低声|轻声|小声|轻轻|"
           r"大声|高声|冷冷|缓缓|笑着|哭着|哽咽着?|愤怒地?|惊讶地?|颤声|急忙|急切地?|"
           r"平静地?|从容地?|着急地?|轻轻地|小心地|不禁|迟疑地?|厉声|怒|反|追|低|高|急|忙|"
           r"咬(?:着)?牙(?:切齿)?(?:地)?|强忍着?|皱(?:着)?眉|挑(?:了挑)?眉|摇(?:了摇)?头|点(?:了点)?头|"
           r"压低(?:了)?声音|叹(?:了)?口气|淡淡地?|冷声|柔声|轻笑着?|含笑|失声|抽噎着?|沉吟|"
           r"面无表情地?|若有所思地?|意味深长地?|不假思索地?|随口|脱口|哑声|沉着脸|正色|"
           r"(?:苦涩|小心翼翼|气愤|无奈|激动|兴奋|不悦|慌张|高兴|疑惑|诧异|惊喜|惊恐|严肃|"
           r"郑重|不解|焦急|冷漠|轻快|委屈|生气|没好气|不耐烦|愕然|缓慢|平淡|幽幽|颤抖)地?|"
           r"(?:强作|故作|佯装|装作|假装|刻意保持)(?:平静|镇定|从容|若无其事|冷静)地?|"
           r"强颜欢笑着?|勉强笑着?|强笑着?|挤出一丝笑(?:容)?|强挤出笑(?:容)?|怒极反笑|气极反笑|"
           r"冷笑着?|讥笑着?|嘲讽地?|嗤笑着?|讥讽地?)")
_POSSIBLE = re.compile(
    rf"^(?P<subject>[\u3400-\u9fff]{{2,4}}?)(?:(?:{_ADVERB}){{0,2}}(?:对着?|冲着?|朝着?|向|跟)"
    rf"(?P<target>[\u3400-\u9fff]{{1,5}}?))?"
    rf"(?:{_ADVERB}){{0,3}}{_SPEAK}$")
_TRANSITIVE = re.compile(
    rf"^(?P<subject>[\u3400-\u9fff]{{2,4}}?)(?:{_ADVERB}){{0,2}}"
    r"(?:反问|追问|质问|责问|询问|问|告诉|嘱咐|提醒|安慰|叮嘱|警告|叫住|喊住|打断|劝|命令)"
    rf"(?P<target>[\u3400-\u9fff]{{1,6}}?)(?:{_ADVERB}){{0,2}}(?:说(?:道)?|道)?$")
_PRONOUN = re.compile(rf"^(他|她)(?:{_ADVERB}){{0,3}}{_SPEAK}$")
_COMPOUND = ("诸葛", "司马", "欧阳", "上官", "司徒", "慕容", "夏侯", "令狐", "公孙", "南宫", "东方", "皇甫")
_SURNAMES = set("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻"
                "柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳唐费廉岑薛雷贺倪汤滕殷罗毕"
                "郝邬安常乐于时傅皮卞齐康伍余顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏"
                "成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路危江童颜郭梅盛林刁钟徐邱"
                "高夏蔡田白胡万程凌霍虞陆莫叶易关龙乔石赖龚刘丁温邓肖曾付包武贾谭沈简左"
                "孟尧叶景裴冷黎段涂宁许楚厉孟程江玉月风顾陆阿小老力")
_BAD_SUBJECT = re.compile(
    r"^(?:那个|此时|忽然|突然|不过|一声|小声|大声|高声|低声|有人|无人|只有|"
    r"一旁|看着|听见|听到|同伴|老者|老人|老大|小孩|小子|年轻|原来|突然|众人|"
    r"老实|男孩|女孩|师父|师兄|对方|大家|青年|门外|只听|再|正|便|她|他|它|你|我|这|那|谁|不)")
_SOUND = re.compile(_SPEAK + r"\s*$")
_BREAK = re.compile(r"^(?:与此同时|片刻之后|许久之后|另[一边处]|到了|翌日|第二天|清晨|天亮|深夜|傍晚|夜幕|"
                    r"远处|此时此刻|镜头一转|几天后|半小时后|当晚|多年后|不久后|次日|然而|突然|忽然)")
_TYPES = [("extra", r"作者有话说|本章完|求月票|求推荐|请假条|上架感言|作者的话|关于更新"),
          ("dream", r"梦中|梦见|梦里|入梦|梦境|梦到"),
          ("hypothesis", r"如果|假如|假设|倘若|也许|要是|或许|说不定|可能是"),
          ("memory", r"忆起|想起了?|回忆|当年|小时候|记得那|多年前|那一年|曾经|往事"),
          ("reported", r"听说|据说|据传|传闻|传说中|有人说|据他所说")]
_CUES = [
    ("calm", 42, r"别怕|别担心|没关系|别慌|放心|冷静|平静|从容|沉着|安慰|安抚|镇定",
     "前半句轻一点，停半拍再把话说稳。", "安抚或稳住局面"),
    ("afraid", 66, r"救命|惊恐|害怕|恐惧|颤声|发抖|胆怯|畏惧|吓得|惊惧|惶恐",
     "起音略紧，吸一小口气，后半句收住。", "表露不安"),
    ("angry", 72, r"怒吼|恼怒|暴喝|怒道|怒喝|愤怒|愤慨|滚开|住口|混账|气得|咬牙切齿",
     "咬紧第一个重音，短句之间留出停顿，收尾干脆。", "表达不满"),
    ("sad", 62, r"悲伤|哭着|哭泣|痛哭|泣不成声|哽咽|含泪|伤心|啜泣|泪眼|难过",
     "气息放轻，断句处多留半拍，别拖长每个字。", "克制悲伤"),
    ("disgusted", 54, r"嫌弃|嫌恶|恶心|厌恶|讨厌|令人作呕|反感|鄙夷",
     "中段略停，尾音短促地下落。", "流露反感"),
    ("melancholic", 50, r"低落|沮丧|失落|叹道|叹息|失望|遗憾|苦笑|无奈|失魂落魄|惆怅",
     "语速稍缓，最后几个字轻轻落下。", "收住失落"),
    ("surprised", 57, r"惊讶|吃惊|惊呼|诧异|震惊|居然|竟然|没想到|怎么可能|什么[？！!?]|怎么会",
     "开头稍抬，停一拍，再落回平常说话的声线。", "确认意料之外的消息"),
    ("happy", 58, r"欣喜|开心|高兴|喜悦|笑着|笑道|欢呼|兴奋|欢快|太好了|终于见到|好极了",
     "带一点笑意，关键字稍亮，句末自然放松。", "流露喜悦"),
]
_NARRATION = {
    "plain": "按叙述节奏平稳推进，句末自然收住。",
    "watch": "视线落定后稍停，为下句留出空间。",
    "action": "动作连贯，动词咬清，转入对白前短停。",
    "urgent": "缩短分句之间的停顿，不抢人物对白。",
    "turn": "变化发生前停半拍，重音放在新出现的细节。",
    "release": "语速逐渐放缓，给场面留一点余韵。",
}


def _possible_name(subject, known):
    if name_key(subject) in known:
        return known[name_key(subject)]
    # Extra verbs must not become part of a new four-character name. A
    # registered long name is handled above, before this conservative check.
    if len(subject) > 3 and subject[:2] not in _COMPOUND:
        return None
    if any(name_key(subject[:i]) in known for i in range(2, len(subject))):
        return None
    if ((subject[0] in _SURNAMES or subject[:2] in _COMPOUND)
            and not _BAD_SUBJECT.search(subject) and _name_allowed(subject)
            and not re.search(r"对|朝|看|望|向|冲|从|让|给|他|她|我|你|便|着|正在|忽然", subject)):
        return subject
    return None


def _attribute(text, roles, known, *, after=False):
    text = text.strip().lstrip("，,。… ")
    # A complete sentence immediately before a new quote is not a tag; a
    # trailing colon after this quote introduces the next turn instead.
    if not text or len(text) > 180 or re.search(r'[“”「」『』"]', text):
        return None
    if after:
        text = re.split(r"[，,。！？!?；;]", text, maxsplit=1)[0]
        if text.endswith((":", "：")):
            return None
    else:
        text = re.split(r"[。！？!?；;]", text)[-1]
    text = text.rstrip("，,:： ").strip()
    if not text:
        return None
    transitive = _TRANSITIVE.fullmatch(text)
    if transitive:
        actor = _possible_name(transitive["subject"], known)
        target = transitive["target"]
        if actor and target != actor and (target in ("他", "她", "众人", "大家")
                                          or name_key(target) in known or _possible_name(target, known)):
            return actor, known.get(name_key(target)) or target, text
    if not _SOUND.search(text):
        return None
    matched = _POSSIBLE.fullmatch(text)
    if matched:
        subject, target = matched["subject"], matched["target"] or ""
        actor = _possible_name(subject, known)
        if actor:
            return actor, known.get(name_key(target)) or target, text
    # Respect a pre-existing speaker only when not the object of a verb.
    found = library._speaker(text, roles)
    if found:
        return found["name"], "", text
    return None


def _pronoun_hint(lines, start, end, roles, names):
    """Only suggest a pronoun's antecedent. Never create or approve a role."""
    if start < 1:
        return None
    options = [(start - 1, start - 2)]
    if end + 1 < len(lines):
        options.append((end + 1, start - 1))
    for tag_index, previous in options:
        if previous < 0:
            continue
        tag = lines[tag_index]["text"].strip().rstrip("，,：:。！？!? ")
        if tag_index > end and lines[tag_index]["text"].strip().endswith((":","：")):
            continue
        pronoun = _PRONOUN.fullmatch(tag)
        if not pronoun:
            continue
        text = lines[previous]["text"].strip()
        if len(text) > 140 or _kind(text) != "present" or re.search(r'[“”「」『』"‘’]', text):
            continue
        found = []
        for role in roles:
            for name in (role["name"], *role.get("aliases", [])):
                if not name or name not in text or names.get(name_key(name)) != role["name"]:
                    continue
                found.append((role, name))
        if len({r["id"] for r, _ in found}) != 1:
            continue
        role, name = max(found, key=lambda pair: len(pair[1]))
        if not text.startswith(name) or role.get("gender") == {"她":"男", "他":"女"}[pronoun[1]]:
            continue
        if re.match(r"(?:和|与|跟|对|向|陪|看|望|等|叫|被|的|让|以及)", text[len(name):]):
            continue
        if role["name"] != "旁白":
            return (role["name"], "", tag), [previous + 1, tag_index + 1]
    return None


def _vocative(text, names):
    """A name used as a direct address is a listener clue, not attribution."""
    text = text.strip().lstrip("“「『‘\"").strip()
    hit = re.match(r"^([\w·]{1,20})[，,！!]\s*(.+)", text)
    if hit and re.search(r"你|您|快|别|请|当心|小心|过来|听我|等等|救|[？?]", hit[2]):
        return names.get(name_key(hit[1])) or ""
    return ""


def _quotes(lines, roles):
    """Index each fragment of one uninterrupted quotation with the same speaker."""
    known = {}
    names = _distinct_roles({"roles": roles})
    cursor = 0
    while cursor < len(lines):
        start = cursor
        text = lines[start]["text"].lstrip()
        if not text or text[0] not in library.PAIRS:
            cursor += 1
            continue
        end = start
        marker = library.PAIRS[text[0]]
        while marker not in (lines[end]["text"].lstrip()[1:] if end == start else lines[end]["text"]):
            if end + 1 >= len(lines) or end - start >= 32 or lines[end + 1]["text"].lstrip()[:1] in library.PAIRS:
                break
            end += 1
        if marker not in (lines[end]["text"].lstrip()[1:] if end == start else lines[end]["text"]):
            end = start
        before = _attribute(lines[start - 1]["text"], roles, names) if start else None
        after = _attribute(lines[end + 1]["text"], roles, names, after=True) if end + 1 < len(lines) else None
        if before and after and name_key(before[0]) != name_key(after[0]):
            tag, source = None, [start, end + 2]
        elif before:
            tag, source = before, [start]
        elif after:
            tag, source = after, [end + 2]
        else:
            tag, source = _pronoun_hint(lines, start, end, roles, names) or (None, [])
        for i in range(start, end + 1):
            known[i] = (tag, source)
        cursor = end + 1
    return known


def _kind(text):
    return next((kind for kind, expression in _TYPES if re.search(expression, text)), "present")


def frame_cue(text):
    # Only a narrative lead-in can quarantine a proposed present-day event.
    # For example, an in-scene quote saying “如果” is not a frame shift.
    text = text.strip()
    for kind, expr in (
        ("extra", r"(?:作者有话说|本章完|作者的话|上架感言)"),
        ("dream", r"(?:在)?(?:梦中|梦里|梦境里|梦境中)|.{1,6}梦见"),
        ("hypothesis", r"(?:如果|假如|假设|倘若|要是)"),
        ("reported", r"(?:听说|据说|据传|传闻|传说中|据.{1,4}所说)"),
        ("memory", r"(?:回忆里|在.{0,4}回忆中|当年|多年以前|多年前|那一年|小时候)"),
    ):
        if text[:1] not in library.PAIRS and re.match(expr, text):
            return kind
    return ""


def _feeling(text, tag):
    performed = story_cues.surface(tag)
    if performed:
        return performed
    # A speech verb belongs to the current speaker. A quoted listener's
    # possible feelings do not. Negation is local to the cue, not the chapter.
    for source in (tag, text):
        for code, intensity, expression, direction, intent in _CUES:
            for match in re.finditer(expression, source):
                prefix = source[max(0, match.start() - 8):match.start()]
                if re.search(r"(?:没(?:有)?|并不|并非|不是|不能|无需|别|未|不再|不必|不|装作|假装|佯装|以为|你很|他很|她很).{0,2}$", prefix):
                    continue
                return code, intensity, direction, intent, match[0]
    return "auto", 0, "", "", ""


def _scene(groups, lines, rows, kind):
    """An extract, never an inferred event. Quote voices and their tags together."""
    lo, hi = groups[0][0], groups[-1][1]
    chosen = [groups[0]]
    # A key turn in the middle may be more informative than the closing
    # narration. Cite its actual words without manufacturing a synopsis.
    if len(groups) > 2:
        pivot = next(((a, b) for a, b in groups[1:-1] if any(
            r["delivery"] in ("urgent", "turn") or r["emotion"] != "auto" for r in rows[a:b])), None)
        if pivot:
            chosen.append(pivot)
    if len(groups) > 1:
        chosen.append(groups[-1])
    fragments, evidence = [], []
    for start, end in chosen:
        text = ""
        for index in range(start, end):
            if len(text) >= 100:
                text += "…"
                break
            text += lines[index]["text"].strip()
            evidence.append(index + 1)
        fragments.append(text[:100] + ("…" if len(text) > 100 else ""))
    title = fragments[0].strip("，。！？：、… ")
    # A heading like “苏晚说” omits the event. Use her first cited utterance
    # instead, without cutting off a closing quote after the attribution.
    for index in range(*groups[0]):
        text = lines[index]["text"].strip()
        if text[:1] in library.PAIRS and index + 1 in evidence:
            phrase = text.strip("“”「」『』‘’\"，。！？：、… ")
            if phrase:
                speaker = rows[index]["speaker"]
                title = (speaker + " · " if speaker else "") + phrase
                break
    if len(title) < 4:
        title = next((r["speaker"] + " · " + r["intent"] for r in rows[lo:hi]
                      if r["speaker"] and r["intent"] and r["n"] in evidence), title or SCENES[kind])
    if len(title) > 30:
        head = re.split("[。！？；]", title[:30], maxsplit=1)[0]
        title = head if len(head) >= 6 and len(head) < 30 else title[:29] + "…"
    return {"first": lo + 1, "last": hi, "kind": kind, "title": title,
            "summary": " … ".join(fragments), "evidence": evidence}


def _scenes(lines, rows):
    linked = linked_boundaries(lines)
    groups, scenes, current = [], [], ""
    start = 0
    for end in range(1, len(lines) + 1):
        if end in linked and end - start < 32:
            continue
        kinds = (_kind(line["text"]) for line in lines[start:end])
        kind = next((name for name in kinds if name != "present"), "present")
        if groups and (kind != current or end - groups[0][0] > 12 or
                       start - groups[0][0] >= 3 and _BREAK.search(lines[start]["text"].strip())):
            scenes.append(_scene(groups, lines, rows, current))
            groups = []
        groups.append((start, end))
        start, current = end, kind
    if groups:
        scenes.append(_scene(groups, lines, rows, current))
    return scenes

def analyze(state):
    lines = state["lines"]
    roles = {r["id"]: r for r in state["roles"]}
    voice = narrator(state)
    quotes = _quotes(lines, list(roles.values()))
    plans = prosody.plan(lines, roles)
    rows, candidates = [], {}
    known = {name_key(r["name"]) for r in roles.values()}
    actor_names = {r["name"]: [r["name"], *r.get("aliases", [])] for r in roles.values()}
    labels = _distinct_roles(state)
    for i, (line, plan) in enumerate(zip(lines, plans)):
        text = line["text"].strip()
        speaker = roles[line["role"]]["name"]
        direction, intent, target, warning, tag_text = "", "", "", "", ""
        inner = speech_cue = ""
        evidence, emotion, intensity = [i + 1], "auto", 0
        phase = plan["phase"]
        if i in quotes:
            attribution, source = quotes[i]
            evidence = sorted(set(evidence + source))
            if attribution and len(source) > 1:
                speaker, target, tag_text = attribution
                warning = f"代词可能指向{speaker}，请结合上下文核对"
                reason = f"第 {source[0]} 句的主语与第 {source[1]} 句的代词相邻"
                if line["role"] != voice["id"]:
                    speaker = roles[line["role"]]["name"]
            elif attribution:
                speaker, target, tag_text = attribution
                reason = f"第 {source[0]} 句有明确的说话提示"
                if name_key(speaker) not in known:
                    candidates[name_key(speaker)] = {"name": speaker, "gender": "", "voice": "", "traits": ""}
            elif line["role"] == voice["id"]:
                warning = "前后说话人不一致" if source else "没有明确的说话人依据"
                reason, speaker = warning, ""
            else:
                reason = "保留原台本的角色分配"
            listener = _vocative(text, labels)
            if listener and listener != speaker and not target:
                target = listener
            elif listener and listener == speaker and not attribution:
                warning = "开头的称呼可能是听者，请核对说话人"
        elif line["role"] != voice["id"]:
            reason = "已有角色台词"
            listener = _vocative(text, labels)
            if listener and listener != speaker:
                target = listener
        else:
            reason = "叙述句保留旁白"
            if re.search(r'[“「『"]', text):
                warning = "同句可能混有旁白和对白，请先拆句"
            if re.match(r"^[\u3400-\u9fff]{2,4}[:：][^「『“]", text):
                warning = "疑似人物署名，请核对朗读范围"
        if i in quotes or line["role"] != voice["id"]:
            emotion, intensity, direction, intent, word = _feeling(text, tag_text)
            if word:
                reason += f"，由“{word}”推测语气"
                if word in tag_text and emotion != "auto":
                    speech_cue = word
            if speaker and speaker != voice["name"]:
                cue = story_cues.inner_state(lines, i + 1, actor_names.get(speaker, [speaker]), quotes)
                if cue:
                    inner, source_line, detail = cue
                    evidence = sorted(set(evidence + [source_line]))
                    reason += f"。第 {source_line} 句的“{detail}”提示人物内心{inner}"
            if (story_cues.immediate_order(text, tag_text) or
                    re.search(r"救命|快跑|快躲|住手|别动|小心|马上|赶快|来不及", text)):
                phase, intent = "urgent", "示警或催促"
                direction = "起句干脆，重读关键动词，句尾收紧。"
            elif emotion == "calm":
                phase = "watch"
            elif emotion == "surprised":
                phase = "turn"
            elif emotion in ("sad", "melancholic"):
                phase = "release"
            if not direction and ("？" in text or "?" in text):
                direction, intent = "在疑问处略停，等对方接话。", "询问"
            direction = direction or "按人物平常的语气说，末尾给对方留出接话的空隙。"
        else:
            if phase == "plain" and _BREAK.search(text) and _kind(text) == "present":
                phase = "turn"
            if _kind(text) in ("memory", "hypothesis", "dream", "reported"):
                phase = "plain"
                direction = "交代" + SCENES[_kind(text)] + "时语速略缓，与眼前的动作分开。"
            direction = direction or _NARRATION[phase]
        if not text or not any(c.isalnum() for c in text):
            warning = "纯标点或空句保留原停顿"
        rows.append({"n": i + 1, "speaker": speaker, "target": target, "intent": intent, "inner": inner,
                     "speechCue": speech_cue,
                     "review": bool(warning), "warning": warning, "reason": reason, "evidence": evidence,
                     "direction": direction, "delivery": phase, "emotion": emotion, "intensity": intensity})
    return {"scenes": _scenes(lines, rows), "lines": rows, "characters": list(candidates.values())}
