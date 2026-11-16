"""Build the checked speaker script for chapter 208 of the supplied EPUB."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

HERE = Path(__file__).resolve().parent
if __package__:
    from ..book_import import Prose, decode
else:
    sys.path.insert(0, str(HERE.parent))
    from book_import import Prose, decode


# Paragraph numbers refer to the EPUB body after removing its heading.
# These are actual utterances. Other quotation marks remain with the narrator.
DIALOGUE = {
    15: ("wulian", "从容而带一点自嘲的轻笑，短促自然。"),
    32: ("heipao", "困锁中的不甘与执念，先低低重复，最后一次坚定而压抑。"),
    51: ("run", "憨厚的成年男声，眼前仙景让他看呆，轻声向爷爷念叨，真诚朴实。"),
    62: ("zhaoyi", "清清嗓子后客气道谢，称呼略带熟络讨好。"),
    65: ("xiaoyuan", "平静清朗的青年男声，自然询问，语调起伏很小。"),
    66: ("zhaoyi", "先迟疑一下再说不信，末尾底气稍弱，露出一点心虚。"),
    72: ("xiaoyuan", "青年男声平静分析，先看景色再陈述判断，语速平稳，不渲染。"),
    75: ("zhaoyi", "略有迟疑，想追问接下来怎么办，话留在半截。"),
    76: ("xiaoyuan", "青年男声冷静提醒，顺口而简洁，仍是平时说话。"),
    82: ("xiaoyuan", "青年男声果断招呼伙伴离开，吐字清楚、送远一些，保持冷静。"),
    101: ("xiaoyuan", "青年男声简短叫阴萌，配合动作的清楚指令。"),
    104: ("zhaoyi", "边跑边惊讶地追问，带熟人间的嫉妒与不可思议。"),
    107: ("xiaoyuan", "青年男声平静解释，语气笃定，轻轻收尾。"),
    116: ("wulian", "突如其来的绝望，连续三次否认逐次加重；有呼喊力度，控制刺耳峰值。"),
    123: ("wulian", "绝望中的短笑，笑声破碎，悲愤而失措。"),
    125: ("wulian", "悲愤质问先祖，重复的问句逐渐失控，最后一句痛楚清楚。"),
    140: ("heipao", "灼痛时的一声短促惨叫，属于人物发声，控制长度和刺耳程度。"),
    149: ("heipao", "终于看懂骗局后的苦笑，低沉、断续，越笑越无力。"),
    166: ("xiaoyuan", "这是黑袍人记起的少年先前说过的话。青年男声轻而平静，带一点怜悯。"),
    178: ("zhaoyi", "经历险情后认真发问，仍略喘，语气困惑。"),
    179: ("xiaoyuan", "青年男声平静解释，简洁笃定。"),
    180: ("zhaoyi", "自然追问，短句中保留疑惑。"),
    181: ("xiaoyuan", "青年男声平静给出结论，音高稳定，自然收住。"),
    182: ("bin", "洒脱青年声中突然带出惊恐，清楚喊伙伴看向危险。"),
    190: ("xiaoyuan", "青年男声临危指挥，清楚直接，说完就行动，保持冷静。"),
    192: ("xiaoyuan", "青年男声向润生下达短促指令，坚定利落，送声清楚。"),
    194: ("zhaoyi", "逃命时带一点无奈的自嘲，喘息轻微，句子仍说清楚。"),
    195: ("bin", "青年男声边跑边接话，随意反问里带一点调侃。"),
    213: ("xiaoyuan", "青年男声简短叫林书友，指令清楚而果断。"),
    214: ("shuyou", "本人在起乩前爽快应答，年轻男声，简短而有力。"),
    246: ("zhaoyi", "精疲力竭时仍忍不住问，疑惑与后怕，像对身旁伙伴说话。"),
    249: ("bin", "洒脱青年声边跑边回答，轻描淡写，句尾自然落下。"),
    250: ("zhaoyi", "有点不服气地争辩，熟人间的急切吐槽。"),
    251: ("bin", "青年男声回怼伙伴，随口直白，带喘息但不吼叫。"),
    260: ("xiaoyuan", "青年男声在关键时刻发出极简指令，清楚果断。"),
    277: ("pangjin", "远处发现幸存者后的真切欣喜，成年男声喊同伴，字音开阔。"),
    300: ("zhaoyi", "养伤时主动打招呼，温和熟络里带一点打趣。"),
    312: ("zhaoyi", "休养时和伙伴聊起获救，松弛自然，真诚感慨。"),
    313: ("zhaoyi", "继续上一句，认真回想获救经过，日常说话。"),
    314: ("zhaoyi", "承接前面的感慨，轻轻落在自己的生死上，略有后怕。"),
    315: ("xiaoyuan", "青年男声平静提醒对方也有功劳，语气自然。"),
    316: ("zhaoyi", "顺势认同，熟络随意，自然重复对字。"),
    317: ("xiaoyuan", "青年男声平静纠正，简短笃定。"),
    318: ("zhaoyi", "接话后顺口问起，带好奇，保持养伤闲聊的松弛。"),
    319: ("xiaoyuan", "青年男声如实解释，平静自然，轻收句尾。"),
    320: ("zhaoyi", "半开玩笑地追问，熟人间直来直去，稍带探究。"),
    322: ("zhaoyi", "边喝茶边聊起旧事，先好奇分析，最后带一点惋惜调侃，停顿自然。"),
    323: ("xiaoyuan", "青年男声平静解释分身的弊端，按意思分组，推论清晰，声线稳定。"),
    324: ("zhaoyi", "先恍然大悟，再感慨险境，最后好奇自己能得到什么，像聊天。"),
    325: ("xiaoyuan", "青年男声自然反问，略带熟人间的提醒，平静收住。"),
    326: ("zhaoyi", "自然接话反问，略显不解。"),
    327: ("xiaoyuan", "青年男声平静说自己的打算，思路清楚，语速平稳。"),
    329: ("zhaoyi", "先轻叹，再惋惜黑袍人的遭遇，闲聊式感慨，避免演讲腔。"),
    330: ("xiaoyuan", "青年男声平静告知，准备起身离开，日常口吻。"),
    331: ("zhaoyi", "随口应下，养伤晒太阳时轻松自嘲。"),
}

SOUND_WORDS = {48, 78, 196, 270}
NEW_ROLES = [
    {
        "id": "ls-zhaoyi", "name": "赵毅", "gender": "男",
        "voice": "成年青年男性的自然中音，稍偏低，清楚松弛，有温和的胸声。",
        "traits": "聪明敏锐，和熟人说话随意直白，会调侃。休养时语气轻松，逃生时只随情境略喘，避免油滑和播音腔。",
        "seed": 1201, "speed": 1.0, "pause": 175, "gain": 0, "color": "#8a7354",
        "sample": "啊，对对对，咱们运气不错。",
    },
    {
        "id": "ls-shuyou", "name": "林书友", "gender": "男",
        "voice": "年轻男性的清亮自然声线，音区适中，吐字爽直清楚。",
        "traits": "寺庙长大的年轻人，反应直接真诚。本章这句是起乩前本人作答，声音干净有力。",
        "seed": 1207, "speed": 1.0, "pause": 160, "gain": 0, "color": "#647a91",
        "sample": "明白，我会看着前面的路，你们放心跟上来。",
    },
    {
        "id": "ls-pangjin", "name": "胖金哥", "gender": "男",
        "voice": "普通成年男性的中低音，温厚结实，吐字清楚，有自然生活气。",
        "traits": "热心实在，发现伙伴获救时发自内心高兴，说话爽朗。",
        "seed": 1213, "speed": 1.0, "pause": 175, "gain": 0, "color": "#947c53",
        "sample": "感谢木王爷，我终于找到他们了！",
    },
    {
        "id": "ls-wulian", "name": "无脸人", "gender": "男",
        "voice": "成年男性的中低声线，沉稳而清晰，略有年代感，保持真实人声。",
        "traits": "困于高塔已久，对飞升有强烈执念。从轻笑到失败后的悲愤，变化随文本，避免怪物音效。",
        "seed": 1223, "speed": 0.98, "pause": 185, "gain": 0, "color": "#80768c",
        "sample": "先祖，你为什么要骗我，你骗了我们所有人啊！",
    },
    {
        "id": "ls-heipao", "name": "黑袍人", "gender": "男",
        "voice": "成年男性中低音，略粗而有沙感，压抑沉重，字音完整。",
        "traits": "被锁在塔底，自以为算尽一切，最终意识到自己受骗。情绪有执拗、痛楚和无力的苦笑，不使用变声效果。",
        "seed": 1229, "speed": 0.97, "pause": 190, "gain": 0, "color": "#6a6d77",
        "sample": "成仙……那就成仙吧，成仙！",
    },
]


def narration_direction(index):
    if index in SOUND_WORDS:
        return "按正文简短念出拟声词，清楚自然，随动作带过。"
    if index <= 25:
        return "中年男声自然朗读，稳稳讲述人物的领悟与执念，语速适中，依语义停顿。"
    if index <= 43:
        return "中年男声平稳朗读，锁链挣扎和环境变化按情节稍作力度变化，吐字清楚。"
    if index <= 80:
        return "中年男声自然朗读仙景与众人的反应，保留观察感，按句意停连。"
    if index <= 115:
        return "中年男声清楚叙述撤离与高塔变化，节奏随动作略紧凑，停顿自然。"
    if index <= 167:
        return "中年男声自然朗读灾变及黑袍人的明悟，转折处稍停，语气克制。"
    if index <= 265:
        return "中年男声清楚叙述逃生动作，节奏适度紧凑，保持字音完整与语义停顿。"
    if index <= 284:
        return "中年男声自然讲述醒来与获救，节奏渐缓，语气舒展。"
    if index <= 331:
        return "中年男声日常朗读养伤与闲聊，语速平稳，动作与人物心思自然衔接。"
    return "中年男声平稳讲述少年独处时的思索，推测处稍停，结尾保持克制。"


def build(epub):
    with zipfile.ZipFile(epub) as book:
        raw = book.read("OEBPS/chapter208.html")
    parser = Prose()
    parser.feed(decode(raw))
    parser.close()
    paragraphs = [part.strip() for part in "".join(parser.parts).splitlines() if part.strip()]
    heading = paragraphs.pop(0)
    if heading != "第两百零八章" or len(paragraphs) != 343:
        raise ValueError("第208章与已校对版本不符")
    if paragraphs[0] != "高塔之顶，无脸人扫了一眼站在大钟前一动不动的虞妙妙。":
        raise ValueError("章节开头与分镜不符")
    if paragraphs[-1] != "真正想飞升成仙的，会不会就是他？":
        raise ValueError("章节结尾与分镜不符")
    lines, notes, omitted = [], {}, []

    def add(index, role, text, direction, kind, start, end):
        text = text.strip()
        if not text:
            return
        if len(text) > 120:
            raise ValueError(f"第 {index} 段太长，应重新划分")
        line = {"id": f"ls208-{len(lines) + 1:03d}", "role": role, "text": text, "direction": direction}
        lines.append(line)
        notes[line["id"]] = {"paragraph": index, "start": start, "end": end, "kind": kind}

    for index, original in enumerate(paragraphs, 1):
        direction = narration_direction(index)
        if index not in DIALOGUE:
            kind = "pause" if original == "……" else "onomatopoeia" if index in SOUND_WORDS else "narration"
            if kind == "pause":
                direction = "依段落转场自然停顿。"
            add(index, "ls-nar", original, direction, kind, 0, len(original))
            continue
        actor, acting = DIALOGUE[index]
        role = "ls-" + actor
        prefix = re.match(r"^(李追远|赵毅|谭文彬|林书友)：", original)
        pos = prefix.end() if prefix else 0
        if prefix:
            omitted.append({"paragraph": index, "start": 0, "end": pos, "text": prefix[0], "reason": "speaker_label"})
        if index == 313:
            add(index, role, original, acting, "continued_dialogue", 0, len(original))
            continue
        if index in (312, 314):
            # This one utterance opens in paragraph 312 and closes in 314.
            start = pos + (1 if original[pos:pos + 1] == "“" else 0)
            end = len(original) - (1 if original.endswith("”") else 0)
            add(index, role, original[start:end], acting, "continued_dialogue", start, end)
            continue
        quoted_start = pos
        matches = list(re.finditer(r"“([^”]*)”", original[quoted_start:]))
        if not matches:
            raise ValueError(f"第 {index} 段缺少已校对对白引号")
        for match in matches:
            left, right = quoted_start + match.start(), quoted_start + match.end()
            if left > pos:
                add(index, "ls-nar", original[pos:left], direction, "speaker_action", pos, left)
            kind = "remembered_quote" if index == 166 else "dialogue"
            add(index, role, match[1], acting, kind, left + 1, right - 1)
            pos = right
        add(index, "ls-nar", original[pos:], direction, "speaker_action", pos, len(original))

    bare = lambda value: re.sub(r"[^\w\u3400-\u9fff]", "", value)
    expected = "".join(re.sub(r"^(李追远|赵毅|谭文彬|林书友)：", "", p) for p in paragraphs)
    if bare(expected) != bare("".join(line["text"] for line in lines)):
        raise ValueError("分角色稿有字词遗漏或顺序错误")
    if len(lines) > 800 or len({line["id"] for line in lines}) != len(lines):
        raise ValueError("条目数量或 ID 不符合工作室要求")
    for line in lines:
        note = notes[line["id"]]
        fragment = paragraphs[note["paragraph"] - 1][note["start"]:note["end"]]
        if fragment.strip() != line["text"]:
            raise ValueError("原文跨度与台词不符")
    return {
        "id": "ls-0208", "name": heading, "model": "qwen3",
        "text": "\n".join(paragraphs), "lines": lines,
        "newRoles": NEW_ROLES, "lineNotes": notes, "nonSpoken": omitted,
        "source": {"epubEntry": "OEBPS/chapter208.html", "sha256": hashlib.sha256(raw).hexdigest(),
                   "paragraphs": len(paragraphs), "characters": len("\n".join(paragraphs))},
        "productionNotes": [
            "第166段是李追远先前话语在黑袍人脑中的回忆，用已定青年声平静重现。",
            "第23至25段等无引号内心独白、引用的旧话与假想对白均由旁白自然讲述。",
            "第312至314段属于同一段赵毅对白，保持连续语气。",
            "第214段林书友发声明白发生于起乩之前，使用本人声线。",
            "阴萌本章没有直接引语；哼声和说可以用脚属于叙述，按原文旁白读出。",
            "林书友的角色参考句为制作音色的自拟文本，不属于小说正文。",
        ],
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("epub", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    result = build(args.epub)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    from collections import Counter
    print(json.dumps({"characters": len(result["text"]), "lines": len(result["lines"]),
                      "maxLineCharacters": max(len(line["text"]) for line in result["lines"]),
                      "byRole": Counter(line["role"] for line in result["lines"])}, ensure_ascii=False))
