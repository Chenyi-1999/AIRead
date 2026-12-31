"""Small, deterministic Chinese scene planner; never rewrite the spoken text.

Invariants: an automatic scene needs concrete text evidence, directions alone
cannot invent a battle, beats concatenate to the original text, and a role's
identity/reference is outside this module. Explicit delivery always wins.
"""
import hashlib
import json
import re

try:
    from . import acting
except ImportError:
    import acting


VERSION = 1
DELIVERIES = ("auto", "plain", "watch", "action", "urgent", "turn", "release")
# Tempo, semitones, pause multiplier. Small shifts preserve speaker identity.
SETTINGS = {"plain": (1.0, 0.0, 1.0), "watch": (0.98, -0.22, 1.12),
            "action": (1.06, 0.28, 0.78), "urgent": (1.10, 0.48, 0.62),
            "turn": (1.025, 0.18, 1.08), "release": (0.97, -0.20, 1.20)}
_ACTION = re.compile(r"挥拳|出拳|挥剑|拔剑|剑光|刀光|刺向|砸向|击中|撞向|冲向|扑向|劈向|掀飞|震飞|轰飞|砸飞|拍飞|挡下|挡住|躲开|避开|对拼|厮杀|围攻|反扑|猛攻|一拳|一剑|放手去打|打爆|杀过来|杀了过来|冲了上去|冲撞|石子飞溅|地面震动")
_NONSCENE = re.compile(r"比喻|仿佛|好像|犹如|像是|假如|假设|如果|要是|倘若|假想|回忆|想起|当年|曾经|小时候|故事里|电影里|书中|讲起|谈起|讨论|比赛|下棋|棋盘|棋子|游戏|打牌|打球|打扫|打工|打电话|吃饭|喝茶|做饭|厨房|购物|上班|考试")
_TITLE = re.compile(r"^\s*(?:第[零〇一二两三四五六七八九十百千万\d]+[章回卷节部]|Chapter\s+\d+)", re.I)
_URGENT = re.compile(r"赶紧|赶快|快点|快跑|快躲|小心|救命|来不及|马上|立刻|最快|打爆|断喝|惊急|急促|急切|催促")
_TURN = re.compile(r"然而|可是|却|忽然|突然|陡然|下一刻|没想到|竟然|不对|转折|反转")
_RELEASE = re.compile(r"收手|战斗结束|终于结束|停战|松了[一口]*气|放松下来|尘埃落定|收束|轻释一口气")
_WATCH = re.compile(r"观察|凝视|望着|看着|看向|目光|打量|蓄势|屏息|等待|审视|判断|战局|镇定|冷静|从容|沉着|有我给你撑着")


def delivery(value):
    if not isinstance(value, str) or value not in DELIVERIES:
        raise ValueError("Invalid delivery (choose %s)" % ", ".join(DELIVERIES))
    return value


def _concrete(text):
    # Negation is clause-local: "没有挥拳，却拔剑刺向他" still has action.
    for clause in re.split(r"[，,。！？!?；;]", text):
        if _NONSCENE.search(clause):
            continue
        for match in _ACTION.finditer(clause):
            before = clause[max(0, match.start() - 8):match.start()]
            if not re.search(r"(?:没有|并未|未曾|不会|不再|不必|不要|别|没|不能|不曾|无需|无意|不想|不肯|不敢).{0,5}$|(?:不|未)$", before):
                return True
    return False


def _phase(text, direction, scene):
    if _RELEASE.search(text) or (scene and _RELEASE.search(direction)):
        return "release"
    if _URGENT.search(text) or (scene and _URGENT.search(direction)):
        return "urgent"
    if _TURN.search(text) or (scene and _TURN.search(direction)):
        return "turn"
    if _concrete(text):
        return "action"
    if _WATCH.search(text + direction):
        return "watch"
    return "action" if scene else "plain"


def plan(lines, roles):
    """Return one plan per input position, using at most two adjacent lines.

    Titles and everyday/figurative/conditional discussion stay plain in auto.
    Context is actual prose, never a neighbouring direction template. Hash the
    exact bounded context used so single-line and chapter cache scopes agree.
    """
    texts = [line.get("text", "") if isinstance(line, dict) else "" for line in lines]
    evidence = [_concrete(text) if isinstance(text, str) else False for text in texts]
    result = []
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            raise ValueError("Invalid line")
        mode = delivery(line.get("delivery", "auto"))
        text, direction = texts[index], line.get("direction", "")
        if not isinstance(text, str) or not isinstance(direction, str):
            raise ValueError("Invalid line text/direction")
        role = roles.get(line.get("role"), {})
        nearby = any(evidence[max(0, index - 2):index + 3])
        # Context can carry short spoken reactions, but cannot turn a normal
        # domestic paragraph or historical explanation into an action passage.
        response = len(text) <= 100 and bool(re.search(r'[“”「」『』"！!？?]', text))
        scene = evidence[index] or (nearby and (response or bool(_WATCH.search(text)) or
                                               bool(_TURN.search(text)) or bool(_RELEASE.search(text))))
        blocked = bool(_TITLE.match(text) or _NONSCENE.search(text))
        if blocked:
            scene = False
        phase = mode if mode != "auto" else _phase(text, direction, True) if scene else "plain"
        # The speaker's composure is a performance choice, not a hard-coded
        # character name. Keep an explicit reaction above the role's defaults.
        emotion = acting.fields(line)
        # General traits ("从容果断") should not flatten a sudden warning
        # or the transition from reassurance to an order in the same line.
        composed = role.get("name") != "旁白" and (
            emotion.get("emotion") == "calm" or
            (not emotion and not re.search(r"惊恐|失声|慌乱|怒吼|慌张|崩溃|转为|再下令", direction)
             and bool(re.search(r"镇定|冷静|从容|沉着|平静|沉稳", direction))))
        if mode == "auto" and phase != "plain" and composed:
            phase = "watch"
        context = [{key: item.get(key, "") for key in ("id", "role", "text", "direction", "delivery")}
                   for item in lines[max(0, index - 2):index + 3] if isinstance(item, dict)]
        scope = {"version": VERSION, "context": context, "roleName": role.get("name", ""),
                 "roleTraits": role.get("traits", "")}
        digest = hashlib.sha256(json.dumps(scope, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        result.append({**emotion, "delivery": mode, "phase": phase, "scene": scene,
                       "composed": composed, "contextHash": digest, "prosodyVersion": VERSION})
    return result


def beats(text, direction, performance):
    """Split only expressive passages at substantial punctuation boundaries.

    Tiny fragments are attached to a neighbour; punctuation and whitespace stay
    verbatim. This prevents punctuation-only synthesized cues and text loss.
    """
    if performance["phase"] == "plain" or len(text) < 18:
        return [(text, performance["phase"])]
    pieces = re.findall(r"[^，,。！？!?；;：:]+[，,。！？!?；;：:]*[”」』\"]*|[，,。！？!?；;：:]+", text)
    if "".join(pieces) != text:
        return [(text, performance["phase"])]
    merged = []
    pending = ""
    for piece in pieces:
        pending += piece
        if sum(char.isalnum() for char in pending) >= 6:
            merged.append(pending)
            pending = ""
    if pending:
        if merged:
            merged[-1] += pending
        else:
            merged.append(pending)
    # Avoid explosive synthesis count for long paragraphs; legacy size limits
    # are still applied to each of these four or fewer meaningful groups.
    while len(merged) > 4:
        smallest = min(range(len(merged) - 1), key=lambda pos: len(merged[pos]) + len(merged[pos + 1]))
        merged[smallest:smallest + 2] = [merged[smallest] + merged[smallest + 1]]
    result = []
    for piece in merged:
        phase = performance["phase"]
        if performance["delivery"] == "auto" and not performance["composed"]:
            phase = _phase(piece, "", True)
            if phase == "action" and performance["phase"] == "watch" and not _concrete(piece):
                phase = "watch"
        result.append((piece, phase))
    return result
