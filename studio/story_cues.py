"""Ground brief acting suggestions in an explicit, nearby speech attribution.

A thought need not be audible. These helpers deliberately distinguish the
narrator's description of a named person's state from their performed voice.
"""
from __future__ import annotations

import re


_STATE = (
    ("焦急", r"焦急|急得|急坏|着急|心急如焚|急切|焦虑|急得团团转|很急|慌得"),
    ("恐惧", r"害怕|恐惧|惶恐|惊恐|吓得|吓坏|怕得|发慌|很怕"),
    ("紧张", r"紧张|忐忑|不安|心跳加速|捏了把汗"),
    ("愤怒", r"恼怒|愤怒|火冒三丈|气得|气坏了|怒不可遏|怒火中烧|怒极|怒吼|怒喝|怒道|怒气"),
    ("悲伤", r"伤心|难过|悲伤|悲痛|心酸|悲恸|眼眶发红|眼里泛起泪光|泣不成声"),
    ("失落", r"失望|失落|沮丧|惆怅|怅然若失"),
    ("惊讶", r"惊讶|惊呆了|吃惊|震惊|惊愕|诧异"),
    ("喜悦", r"高兴|开心|欣喜|兴奋|欢喜|喜出望外|乐坏了"),
    ("厌恶", r"厌恶|嫌恶|反感|嫌弃|厌烦"),
    ("平静", r"平静|从容|镇定|释然|放心了"),
)
_START = re.compile(r"^(?:的)?(?:此时|此刻|其实|已经|早已|显然|顿时|突然|忽然|一时|明明|仍然|心里|心中|内心|心底|心头|"
                    r"却|很|越发|有些|十分|非常|有点|格外|特别|感到|一阵|一片|满是|无比|异常|暗自|多么|"
                    r"强忍着?|压下|压住|忍住|掩饰着?|难掩|满心|依然|仍旧){0,6}")
_SURFACE = (
    (r"强作镇定|(?:装作|佯装|假装|故作|强作|刻意保持)(?:平静|镇定|从容|若无其事|冷静)",
     "calm", 36, "起音放稳，换气稍短，收尾不要拖长。", "掩饰情绪"),
    (r"强颜欢笑|勉强笑|强笑|挤出一丝笑|强挤出笑",
     "happy", 26, "带很浅的笑意，半句后就收住。", "掩饰情绪"),
    (r"怒极反笑|气极反笑",
     "angry", 52, "语速放慢，字头咬紧，别把笑意读成轻松。", "压住怒火"),
    (r"冷笑|讥笑|嘲讽|嗤笑|讥讽",
     "disgusted", 44, "把重音往后压，尾音利落下落。", "表达讥讽"),
)


def surface(tag):
    for pattern, mood, level, direction, intent in _SURFACE:
        hit = re.search(pattern, tag)
        if hit and not re.search(r"(?:不|没|并非|不要|没有|并未|别).{0,2}$", tag[:hit.start()]):
            return mood, level, direction, intent, hit[0]
    return None


_STOP_ORDER = re.compile(
    r"^[\s“‘「『\x22]*(?:[\u3400-\u9fff]{1,5}[，、,\s])?(?:别|不要|不许|不准|快别)"
    r"(?:碰|按|过去|过来|靠近|进去|进来|出去|开(?:门|灯|枪|窗)|松手|回头|出声|放手|跳|追|再往前)")


def immediate_order(text, tag):
    """Only treat an imperative as urgent when delivery or punctuation supports it."""
    return bool(_STOP_ORDER.search(text) and (
        re.search(r"[！!]", text) or re.search(r"喊|喝道|吼|急忙|急声|急切|厉声|大叫|嘶声|警告", tag)))


def staged_motion(inner):
    """Stage directions are not evidence of an internal feeling."""
    return bool(re.match(r"^\s*[【（(]?(?:动作|肢体(?:动作)?|手势|神态|表情|姿态|面部表情|舞台提示)\s*[：:】）)]", inner))


def mixed_direction(direction):
    """A direction belongs to one actor. Do not pass a whole cast breakdown to TTS."""
    labels = set(re.findall(r"(?:^|[\s，,。！!；;])([\u3400-\u9fff]{2,5})[\s：:]+"
                            r"(?=语速|语气|音量|音调|声音|停顿|重读|声调|节奏)", direction))
    return len(labels) > 1 or bool(re.search(r"(?:语气略带|语气带有|语气中带着|语气显得|语速稍微|重读[“「])$", direction))


def repeats_dialogue(text, direction):
    """Catch full dialogue pasted into a stage direction, allowing emphasis on a word."""
    original = "".join(c for c in text.casefold() if c.isalnum())
    suggested = "".join(c for c in direction.casefold() if c.isalnum())
    if not original or not suggested:
        return False
    if original == suggested or (len(original) >= 5 and original in suggested):
        return True
    # A short quotation accompanied by an attribution is still a transcript.
    # Keep genuine emphasis on a word, including a one-word reply.
    if original not in suggested or _STRESS.search(direction):
        return False
    for match in _WORDS.finditer(direction):
        quoted = "".join(c for c in match[1].casefold() if c.isalnum())
        if quoted == original and (len(quoted) >= 3 or _ATTRIBUTION.search(direction[:match.start()])):
            return True
    return bool(_ATTRIBUTION.search(direction) and len(original) >= 2 and suggested.endswith(original))


_STRESS = re.compile(r"强调|重音|重读|轻读|拖长|断句|停顿|停在|换气|读到|落在|字头|字尾|咬住")
_ATTRIBUTION = re.compile(r"(?:说|问|答|喊|叫|道|低语|嘀咕|回复|自语|念)[^，。！？：:\n]{0,6}[：:]\s*")
_WORDS = re.compile(r"""[“‘"'「『]([^”’"'」』\n]{1,32})[”’"'」』]""")


def crowded_direction(text, direction):
    """Catch a model looping on the same beat or stressing nearly every word."""
    if len(direction) < 8:
        return False
    beats = [re.sub(r"""[\s“‘"'”’「」『』]""", "", item) for item in
             re.split(r"[，,。；;！、\n]", direction)]
    if any(len(beat) >= 3 and beats.count(beat) >= 3 for beat in set(beats)):
        return True
    source = "".join(c for c in text if c.isalnum())
    hits = re.findall(r"""(?:重读|强调|咬住|重音落在)\s*[“‘"'「『]([^”’"'」』\n]{1,24})[”’"'」』]""", direction)
    if any(hits.count(word) > 1 and hits.count(word) > source.count(word) for word in set(hits)):
        return True
    return len(source) <= 10 and len(hits) >= 3 and direction.count("停顿") >= 3


def misplaced_stress(text, direction):
    """Detect stage directions which ask a performer to say absent words."""
    emphasis = _STRESS.search(direction)
    if not emphasis and not _ATTRIBUTION.search(direction):
        return False
    original = "".join(c for c in text.casefold() if c.isalnum())
    for span in _WORDS.finditer(direction):
        # A small reader can put the last actor's question under the next
        # speaker. Distinguish a direct instruction from timing references.
        if not emphasis and not any(cue.end() == span.start() for cue in _ATTRIBUTION.finditer(direction)):
            continue
        word = "".join(c for c in span[1].casefold() if c.isalnum())
        if word and word not in original:
            return True
    return False


def inner_state(lines, n, names, quotes):
    """Return a literal actor-bound state and its one-based source, or none."""
    names = tuple(name for name in names if name)
    if not names:
        return None
    # Read past a speech tag but never past a different utterance. Extend an
    # uninterrupted multi-line quotation back to its own first fragment.
    current = n - 1
    while current > 0 and current in quotes and current - 1 in quotes and quotes[current] == quotes[current - 1]:
        if lines[current]["text"].lstrip().startswith(("“", "「", "『", '"')):
            break
        current -= 1
    for index in range(current - 1, max(-1, current - 4), -1):
        if index in quotes:
            break
        text = lines[index]["text"].strip()
        if len(text) > 320 or re.search(r"[“”「」『』]", text):
            break
        for part in reversed(re.split(r"[。！？；，：,;!?]", text)):
            clause = part.strip()
            name = next((name for name in names if clause.startswith(name)), None)
            if name is None:
                continue
            tail = clause[len(name):].lstrip()
            without_prefix = tail[_START.match(tail).end():]
            for feeling, terms in _STATE:
                hit = re.match(terms, without_prefix)
                if hit:
                    return feeling, index + 1, hit[0]
        if re.search("翌日|与此同时|转眼|几年后|几天后|梦醒|回过神来", text):
            break
    return None
