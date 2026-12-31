"""Keep book notes from being mistaken for events in the current scene.

The model still directs the speech. Where the brief describes unrevealed
events, assemble the plot summary from the cited manuscript instead. This
requires neither an additional inference nor a copy of the full book.
"""
from __future__ import annotations

import re
import unicodedata


_CONFIDENTIAL = re.compile(
    r"未(?:曾|能|向.{1,8})?(?:得知|获知|知情|发现|揭晓|揭开|揭穿|告知|透露|说明|公开|暴露)|"
    r"不(?:会|能|可|宜|要|曾|应|得)?(?:让.{0,8})?(?:知道|知情|知晓|得知|清楚|明白|透露|揭露|说破|点破|揭晓|公开|剧透)|"
    r"还没|尚未|被蒙在鼓里|守口如瓶|无从得知|保密|伏笔|后文|剧透|隐情|秘密|结局|真相.{0,6}(?:后来|才)|瞒着|隐瞒|"
    r"spoiler|secret|not (?:yet )?(?:aware|know)|unrevealed", re.I)
_TEXT = re.compile(r"[\u3400-\u9fff]{2,}|[a-z0-9]{4,}", re.I)
_FUNCTION = frozenset("的了和就是还要会他她它很也在有都被已你我着得不让再才于对将到过并能用把由个那些这")
_GENERIC = {"两人","他们","此时","已经","一起","没有","后来","之后","现在","时候","知道","对方","人物",
            "语气","旁白","内心","动作","说明","当时","发现","时间","事情","一天","表示","正在","其实","开始"}


def restricted(brief):
    return any(_CONFIDENTIAL.search(brief.get(field, "")) for field in ("情节背景", "人物关系", "表演约定"))


def _words(text):
    for group in _TEXT.findall(unicodedata.normalize("NFKC", text).casefold()):
        if group.isascii():
            yield group
            continue
        for i in range(len(group) - 1):
            word = group[i:i + 2]
            if word not in _GENERIC and not _FUNCTION.intersection(word):
                yield word


# These are review cues, not a general inference engine.  An uncertain
# paraphrase stays visible, but should not become evidence for another scene.
_QUOTE = re.compile(r"""[“‘「『"]([^”’」』"\n]{4,120})[”’」』"]""")
_NUMBER = re.compile(
    r"(?<![\d零〇一二两三四五六七八九十百千万几约近余第.～~至到—-])"
    r"([0-9]{1,4}|[零〇一二两三四五六七八九十]{1,4})[ \t]*"
    r"(分钟|小时|个月|年前|年后|点钟|点|天|人|封|艘|枚|把|本|辆|页|层|岁|号|年|元|块钱)"
    r"(?![零〇一二两三四五六七八九十几多余点儿0-9～~至—-])")
_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_ACTION = re.compile(
    r"(?P<before>从未|没能|并未|没有|尚未|还没|未曾|未能|没|已经|终于|确实|当场|已)?"
    r"(?P<action>离开|出发|抵达|到达|回来|答应|承认|拒绝|签字|签下|交出|收到|打开|关上|找到|看见|"
    r"拿到|接到|见到|读完|烧毁|烧掉|销毁|说出|通知|逃走|逃脱|醒来|认出|发现|去世|死亡)"
    r"(?P<after>了|过)?")
_NEGATIVE = {"从未", "没能", "并未", "没有", "尚未", "还没", "未曾", "未能", "没"}
_TENTATIVE = re.compile(r"假如|如果|万一|要是|只要|希望|打算|计划|似乎|可能|以为|据说|听说|想象|是否|会不会|难道|好像|[？?]")


def _amounts(text):
    result = {}
    for amount, unit in _NUMBER.findall(unicodedata.normalize("NFKC", text)):
        amount = amount.translate(_DIGITS)
        if "十" in amount:
            if not re.fullmatch("[1-9]?十[0-9]?", amount):
                continue
            tens, singles = amount.split("十")
            number = int(tens or 1) * 10 + int(singles or 0)
        else:
            number = int(amount)
        unit = {"点钟": "点", "块钱": "元"}.get(unit, unit)
        result.setdefault(unit, set()).add(number)
    return result


def _events(text):
    events = {}
    for clause in re.split(r"[。！!；;\n]", text):
        if _TENTATIVE.search(clause):
            continue
        for match in _ACTION.finditer(clause):
            before = match["before"]
            prefix = clause[max(0, match.start() - 3):match.start()]
            if re.search("没|不|未|别|无|勿|难|否|若|怕|想|待", prefix):
                continue
            if before in _NEGATIVE:
                polarity = False
            elif before or match["after"] == "了":
                polarity = True
            else:
                continue
            events.setdefault(match["action"], set()).add(polarity)
    return events


_RECALL = re.compile(
    r"(?:^|[。？！!?\n，,；：:」』”\s])([\u3400-\u9fff]{2,4}?)(?:忽然|突然|又|不禁|这才)?"
    r"(?:想起|记起|忆起|回忆起?|回想起?|记得)")
_NARRATOR_ACTION = re.compile(
    r"旁白(?:在(?:一旁|旁边|场|身边)|亲自|指导|劝|告诉|阻止|陪|走|拉住|替|帮|教|接住|递给|跟随|找到)")


def actor_warning(text, synopsis, labels):
    """Conservative checks on the subject, even when both names occur in the scene."""
    if "旁白" not in text and _NARRATOR_ACTION.search(synopsis):
        return "提要把旁白写成场内人物，已显示原文摘录。"
    if not _RECALL.search(synopsis):
        return ""

    def participants(value):
        return {labels.get(name, name) for name in _RECALL.findall(value)
                if name in labels or name in text and not name.startswith(("他", "她", "我", "你", "这", "那", "只是"))}

    actual = participants(text)
    proposed = participants(synopsis)
    if len(actual) == len(proposed) == 1 and actual != proposed and next(iter(proposed)) in labels.values():
        return f"提要与原文的回忆人不一致，原文指向{next(iter(actual))}，已显示原文摘录。"
    return ""


def scene_warning(text, scene):
    """Prefer a precise discrepancy to a lexical-overlap hint."""
    if scene.get("excerpt"):
        return ""
    summary = scene["summary"]
    proposed = scene["title"] + "。" + summary
    def scrub(s):
        return "".join(c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum())
    for quote in _QUOTE.findall(summary):
        target = scrub(quote)
        if len(target) >= 4 and target not in scrub(text) and "…" not in quote:
            return "提要的引语与原文不同，请核对原句。"
    source = _amounts(text)
    for unit, values in _amounts(proposed).items():
        original = source.get(unit, set())
        if len(values) == len(original) == 1 and values != original:
            return f"提要写作 {next(iter(values))}{unit}，原文出现 {next(iter(original))}{unit}，请核对。"
    actual = _events(text)
    for event, polarities in _events(proposed).items():
        mentioned = actual.get(event, set())
        if len(mentioned) == len(polarities) == 1 and mentioned != polarities:
            return f"提要和原文对「{event}」是否发生的表述不同，请核对。"
    original, claims = set(_words(text)), set(_words(summary))
    if len(original) >= 4 and len(claims) >= 3 and claims.isdisjoint(original):
        return "提要与原文缺少相同的关键词，请对照本场原句。"
    return ""


class NoteCheck:
    """Flag literal overlap with details present only in book-specific notes."""

    def __init__(self, brief, roles):
        self.strict = restricted(brief)
        self.details = set(_words("\n".join(brief.get(field, "") for field in ("情节背景", "人物关系"))))
        # Canonical/alias spelling changes are supported elsewhere by the
        # speaker validator and cannot establish a plot fact by themselves.
        for role in roles:
            for label in (role["name"], *role.get("aliases", [])):
                self.details.difference_update(_words(label))

    def _unsupported(self, source, generated):
        return bool(self.details and self.details.intersection(_words(generated)).difference(_words(source)))

    def scene(self, scene, text):
        return self.strict or self._unsupported(text, scene["title"] + "\n" + scene["summary"])

    def performances(self, row, hint, lines):
        if not self.details:
            return False
        source = "\n".join(lines[n - 1]["text"] for n in set(row["evidence"] + hint["evidence"]))
        changed = False
        for field in ("inner", "intent", "target", "reason", "direction"):
            if row.get(field) and self._unsupported(source, row[field]):
                row[field] = hint.get(field, "")
                changed = True
        return changed


def excerpt(scene, lines):
    """Quote the actual opening, decisive cue and closing in reading order."""
    lo, hi = scene["first"], scene["last"]
    order = list(range(lo, hi + 1)) if hi - lo < 5 else sorted({lo, *scene["evidence"][:2], hi})
    selections, last = [], lo - 1
    budget = max(45, 320 // len(order))
    for n in order:
        original = lines[n - 1]["text"].strip()
        clip = original if len(original) <= budget else original[:budget] + "…"
        if n > last + 1:
            selections.append(" … ")
        selections.append(clip)
        last = n
    title = next((text.strip() for text in selections if text.strip() not in ("", "…")), "原文摘录")
    # A short leading attribution alone rarely describes a scene.
    if len(title) < 9 and len(selections) > 1:
        title = "".join(selections[:2])
    scene.update(title=title[:30] + ("…" if len(title) > 30 else ""),
                 summary="".join(selections), evidence=order, excerpt=True)
