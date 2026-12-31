"""Line-level review packets and validated, separate character perspectives.

The offline planner points out passages worth reading. Only explicit review
entries can add subtext or knowledge. Never pass that analysis to TTS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

from acting import _shared, unresolved_speaker
from plot_events import build_events


INDIRECT = re.compile(r"据说|听说|传闻|转述|转告|复述|梦见|梦中|回忆|想起|当年|假如|倘若|要是|若是")
SUBTEXT = re.compile(r"冷笑|苦笑|故作|装作|佯装|强笑|反话|试探|讥讽|不动声色|话锋一转|却道|明知故问|嘴上|心里")
SHIFT = re.compile(r"改口|转向|回头对|忽然|突然|打断|压低声音|话音未落|旋即")
PERSPECTIVE = {"listener", "intent", "inner", "outward", "knowledge", "relationship"}
HEADER = ["章序", "章ID", "章名", "事件ID", "句ID", "人物", "听话人", "关系", "意图", "内心",
          "外在表现", "已知信息及来源", "上次同向对话", "原文", "读法"]


def inspect_lines(chapter, cast, events):
    """Stream in reading order. Flags are review hints, never role assignments."""
    lines = chapter["lines"]
    for event in events:
        start, end = event["start"], event["end"]
        speakers = {r["role"] for r in lines[start:end + 1]
                    if cast[r["role"]]["name"] not in ("旁白", "叙述者")}
        for i in range(start, end + 1):
            line = lines[i]
            hints = []
            if unresolved_speaker(line):
                hints.append("说话人待复核")
            if _shared(cast[line["role"]]):
                hints.append("共用声线，核实人物身份")
            if i == start and len(speakers) >= 3:
                hints.append("多人对话，核实每次换人和听者")
            if i == start and event.get("confidence") == "low":
                hints.append("核实场景边界")
            if INDIRECT.search(line["text"]):
                hints.append("传闻、回忆或假设，检查人物知情范围")
            if SUBTEXT.search(line["text"] + line.get("direction", "")):
                hints.append("核对内心与外在表达")
            if SHIFT.search(line["text"]):
                hints.append("核对转折和说话对象")
            if i in (0, len(lines) - 1):
                hints.append("跨章衔接")
            yield i, event["id"], hints


def packets(book, start, end):
    chapters = book["chapters"]
    if not 1 <= start <= end <= len(chapters):
        raise ValueError("章序范围无效，使用从 1 开始的全书顺序，包含起止章")
    cast = {r["id"]: r for r in book["roles"]}
    previous = {}
    for number, chapter in enumerate(chapters[:end], 1):
        lines = chapter["lines"]
        if number >= start:
            rows = []
            events = build_events(chapter, cast)
            for i, event_id, hints in inspect_lines(chapter, cast, events):
                rows.append(dict(lines[i], event=event_id, hints=hints))
            ids = dict.fromkeys(line["role"] for line in lines)
            yield dict(number=number, chapter=chapter["id"], name=chapter["name"],
                       previous_turns={k: previous[k] for k in ids if k in previous},
                       previous_tail=chapters[number-2]["lines"][-2:] if number > 1 else [],
                       next_head_for_attribution_only=chapters[number]["lines"][:2] if number < len(chapters) else [],
                       lines=rows)
        for line in lines:
            role = cast[line["role"]]
            if (not _shared(role) and not unresolved_speaker(line)
                    and role["name"] not in ("旁白", "叙述者")):
                previous[line["role"]] = dict(chapter=chapter["id"], line=line["id"], text=line["text"])


def validate_perspectives(chapters, cast, reviews):
    """Allow later attribution evidence, never a later source of knowledge."""
    wanted = set()
    for chapter in reviews.values():
        for entry in chapter.get("entries", []):
            if "perspective" not in entry:
                continue
            p = entry["perspective"]
            if not isinstance(p, dict) or set(p) - PERSPECTIVE:
                raise ValueError(f"人物视角字段有误 {entry['line']}")
            for field in ("intent", "inner", "outward", "relationship"):
                if field == "relationship" and field not in p:
                    continue
                if not isinstance(p.get(field), str) or not p[field].strip() or len(p[field]) > 300:
                    raise ValueError(f"人物视角缺少有效的 {field}，句 {entry['line']}")
            if "listener" not in p or (p["listener"] is not None and
                    (not isinstance(p["listener"], str) or p["listener"] not in cast)):
                raise ValueError(f"听话人必须使用角色 ID 或 null，句 {entry['line']}")
            if not isinstance(p.get("knowledge"), list) or len(p["knowledge"]) > 12:
                raise ValueError(f"已知依据应为数组，句 {entry['line']}")
            for ref in p["knowledge"]:
                if (not isinstance(ref, dict) or set(ref) != {"chapter", "line", "text", "via"}
                        or not all(isinstance(v, str) and v.strip() for v in ref.values())):
                    raise ValueError(f"已知依据缺少来源、逐字原文或获知方式，句 {entry['line']}")
                wanted.add((ref["chapter"], ref["line"]))
    known = {}
    for chapter in chapters:
        cid = chapter["id"]
        edits = {item["line"]: item for item in reviews.get(cid, {}).get("entries", [])}
        for line in chapter["lines"]:
            key = (cid, line["id"])
            edit = edits.get(line["id"], {})
            p = edit.get("perspective")
            if p:
                if not edit.get("evidence"):
                    raise ValueError(f"人物视角缺少本章依据 {key}")
                speaker = edit.get("role", line["role"])
                if speaker == p["listener"]:
                    raise ValueError(f"说话人与听话人相同，独白请用 null {key}")
                if unresolved_speaker(line) and not speaker_resolved(edit):
                    raise ValueError(f"说话人未确认，不能写入人物视角 {key}")
                for ref in p["knowledge"]:
                    origin = (ref["chapter"], ref["line"])
                    if known.get(origin) != ref["text"]:
                        raise ValueError(f"人物已知依据需逐字匹配更早的原句 {key} ← {origin}")
            if key in wanted:
                known[key] = line["text"]


def speaker_resolved(edit):
    return bool((edit.get("role") or edit.get("speaker_confirmed") is True)
                and edit.get("evidence") and not unresolved_speaker(edit))


def perspective_rows(number, chapter, cast, events, edits, history):
    for event in events:
        for line in chapter["lines"][event["start"]:event["end"] + 1]:
            edit = edits.get(line["id"], {})
            p = edit.get("perspective")
            if not p:
                continue
            role, listener = line["role"], p["listener"]
            pair = (role, listener)
            can_link = listener is not None and not any(_shared(cast[k]) for k in pair)
            previous = history.get(pair, "") if can_link else ""
            if can_link:
                history[pair] = f"{chapter['id']}/{line['id']}"
            sources = " / ".join(f"{r['chapter']}/{r['line']} {r['via']} {r['text']}" for r in p["knowledge"])
            yield [number, chapter["id"], chapter["name"], event["id"], line["id"],
                   edit.get("speaker_name") or cast[role]["name"],
                   cast[listener]["name"] if listener else "未指定", p.get("relationship", ""),
                   p["intent"], p["inner"], p["outward"], sources, previous, line["text"], line["direction"]]


def main():
    parser = argparse.ArgumentParser(description="从底本创建按原书章序分批精读的资料，保留前后文")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--studio-root", type=Path, required=True)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("请指定新目录")
    sys.path.insert(0, str(args.studio_root.resolve()))
    from desktop.script_pack import ScriptPack
    raw = args.source.read_bytes()
    book = ScriptPack(raw).book
    end = len(book["chapters"]) if args.end is None else args.end
    review = {"source_sha256": hashlib.sha256(raw).hexdigest(), "chapters": {}}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        staging = Path(tmp) / "batch"
        staging.mkdir()
        def write(name, obj):
            (staging / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        write("角色表.json", book["roles"])
        with (staging / "逐章精读.jsonl").open("x", encoding="utf-8") as stream:
            for packet in packets(book, args.start, end):
                stream.write(json.dumps(packet, ensure_ascii=False) + "\n")
                review["chapters"][packet["chapter"]] = {"note": "", "entries": [], "events": []}
        write("校读.json", review)
        staging.rename(args.output)
    print(f"已准备第 {args.start} 到 {end} 个章节。空白模板不计入已校读数。")


if __name__ == "__main__":
    main()
