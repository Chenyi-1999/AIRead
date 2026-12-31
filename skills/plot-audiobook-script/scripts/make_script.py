"""Make a separate, importable production script and its evidence ledgers."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from acting import annotate, stock_directions, unresolved_speaker
from director import HEADER, perspective_rows, speaker_resolved, validate_perspectives
from plot_events import build_events


PHASES = {"neutral": "铺叙", "tension": "对峙", "combat": "交锋", "urgent": "紧迫",
          "turn": "转折", "release": "收势"}
DELIVERY = {"auto": "跟随场景", "plain": "常规", "watch": "对峙", "action": "交锋",
            "urgent": "急令", "turn": "转折", "release": "收势"}


def serialized(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def csv_cell(value):
    value = str(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def store_row(writer, values):
    writer.writerow([csv_cell(v) for v in values])


def source_check(chapter, epub):
    from studio.book_import import Prose, decode
    source = chapter["source"]
    raw = epub.read(source["epubEntry"])
    if hashlib.sha256(raw).hexdigest() != source["sha256"]:
        raise ValueError(f"来源 EPUB 版本不匹配 {chapter['id']}")
    parser = Prose()
    parser.feed(decode(raw))
    parser.close()
    parts = [p.strip() for p in "".join(parser.parts).splitlines() if p.strip()]
    if not parts or parts[0] != chapter["name"]:
        raise ValueError(f"来源章名不匹配 {chapter['id']}")
    paragraphs = parts[1:]
    labels = source.get("layoutLabels", [])
    flatten = lambda s: "".join(s.split())
    for offset in (0, 1):
        if not all(0 <= n - offset < len(paragraphs) and paragraphs[n - offset].startswith(t)
                   for n, t in labels):
            continue
        cleaned = paragraphs.copy()
        for n, label in labels:
            cleaned[n - offset] = cleaned[n - offset][len(label):]
        if flatten("".join(cleaned)) == flatten(chapter["text"]):
            return
    raise ValueError(f"原文与底本不一致 {chapter['id']}")


def check_edits(chapter, review, cast):
    lines = {l["id"]: l for l in chapter["lines"]}
    edits = {}
    for entry in review.get("entries", []):
        k = entry["line"]
        if lines.get(k, {}).get("storyLocked"):
            raise ValueError(f"不能校改锁定的台词 {chapter['id']}/{k}")
        if "emotion" in entry or "intensity" in entry:
            if (entry.get("emotion") not in ("happy", "angry", "sad", "afraid", "disgusted",
                                             "melancholic", "surprised", "calm")
                    or type(entry.get("intensity")) is not int or not 0 <= entry["intensity"] <= 100):
                raise ValueError(f"情绪和强度需要一起指定且合法 {chapter['id']}/{k}")
        if (k in edits or k not in lines or entry["text"] != lines[k]["text"] or
                not all(isinstance(entry.get(field), str) and entry[field].strip() for field in ("direction", "note")) or
                type(entry.get("speaker_confirmed", False)) is not bool or
                not isinstance(entry.get("evidence", []), list) or
                (entry.get("speaker_confirmed") and not speaker_resolved(entry)) or
                entry.get("delivery", "auto") not in DELIVERY or
                any(ref not in lines for ref in entry.get("evidence", [])) or
                ("role" in entry and (entry["role"] not in cast or
                  entry.get("original_role") != lines[k]["role"] or not entry.get("evidence")
                  or not entry.get("speaker_name")))):
            raise ValueError(f"校读原文或引用不符 {chapter['id']} / {k}")
        if unresolved_speaker(lines[k]) and not speaker_resolved(entry):
            if entry.get("after") or entry.get("before"):
                raise ValueError(f"待核说话人的情绪不能写入人物历史 {chapter['id']} / {k}")
            if not unresolved_speaker(entry):
                entry = dict(entry, direction="说话人待复核。" + entry["direction"])
        edits[k] = entry
    return edits


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"校读 JSON 重复字段 {key}")
        result[key] = value
    return result


def read_reviews(paths, source_sha256=None):
    merged = {}
    for path in paths:
        document = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        if "source_sha256" in document and document["source_sha256"] != source_sha256:
            raise ValueError(f"校读批次与底本版本不符 {path.name}")
        for key, chapter in document["chapters"].items():
            combined = merged.setdefault(key, {"note":"", "entries":[], "events":[]})
            combined["entries"].extend(chapter.get("entries",[]))
            combined["events"].extend(chapter.get("events",[]))
            combined["note"] = " ".join(filter(None, (combined["note"],chapter.get("note",""))))
    return merged


def chapter_events(chapter, cast, edits):
    if not edits:
        return build_events(chapter, cast)
    lines = chapter["lines"]
    positions = {l["id"]:i for i,l in enumerate(lines)}
    ordered = sorted(edits,key=lambda row:positions[row["first"]])
    result = []
    cursor = 0

    def fill(start, stop):
        if stop == start:
            return
        for item in build_events(dict(chapter,lines=lines[start:stop]),cast):
            item["start"] += start
            item["end"] += start
            result.append(item)

    for row in ordered:
        first, last = positions[row["first"]], positions[row["last"]]
        if (first<cursor or last<first or row["phase"] not in PHASES or not row.get("title")
                or not row.get("summary") or not row["evidence"]
                or any(not first<=positions[k]<=last for k in row["evidence"])):
            raise ValueError(f"校读事件范围或证据有误 {chapter['id']} / {row['first']}")
        fill(cursor,first)
        eid = f"{chapter['id']}:event:{row['first']}"
        result.append(dict(id=eid,title=row["title"],summary=row["summary"],start=first,end=last,
                           evidence=row["evidence"],phase=row["phase"],kind=row.get("kind","story"),
                           participants=row.get("participants",[]),confidence="校读",
                           evidence_quotes=[{"id":k,"text":lines[positions[k]]["text"]} for k in row["evidence"]],
                           review_reason=[],boundary_reason=["按原文校读起止与动作"],method="editorial"))
        cursor = last+1
    fill(cursor,len(lines))
    return result


def check_events(events, lines):
    cursor = 0
    seen = set()
    for e in events:
        start, end = e["start"], e["end"]
        if start != cursor or not start <= end < len(lines) or e["id"] in seen:
            raise ValueError(f"事件范围错误 {e['id']}")
        ids = {l["id"] for l in lines[start:end+1]}
        if (not e["evidence"] or not set(e["evidence"]) <= ids or e["phase"] not in PHASES
                or not e["summary"] or not e["title"]):
            raise ValueError(f"事件缺少依据 {e['id']}")
        seen.add(e["id"])
        cursor = end + 1
    if cursor != len(lines):
        raise ValueError("全章事件覆盖不完整")


def check_performance(original, edited, edits=None):
    if len(original) != len(edited):
        raise ValueError("逐句数量发生变化")
    for old, new in zip(original, edited):
        if old.get("storyLocked"):
            if old != new:
                raise ValueError(f"锁定行被改变 {old['id']}")
            continue
        requested = (edits or {}).get(old["id"], {})
        expected = dict(old)
        if "emotion" in requested:
            expected.update(emotion=requested["emotion"], intensity=requested["intensity"])
        if (any(new.get(k) != v for k, v in expected.items() if k not in ("direction", "delivery"))
                or set(new) - set(expected) - {"delivery"} or not 0 < len(new["direction"]) <= 300
                or new.get("delivery", "auto") not in DELIVERY):
            raise ValueError(f"逐句原文、声线或演绎不符 {old['id']}")


def render_chapter(number, chapter, events, changes, cast, review, ledgers, scripts):
    event_csv, arc_csv, event_data, arc_data = ledgers
    lines = chapter["lines"]
    lookup = {l["id"]: l for l in lines}
    notes = {e["line"]: e for e in review.get("entries", [])}
    chunks = [chapter["name"], review.get("note", "")]
    for event in events:
        start, end = event["start"], event["end"]
        ids = [l["id"] for l in lines[start:end+1]]
        editorial = [notes[k] for k in ids if k in notes]
        excerpts = [lookup[k]["text"] for k in event["evidence"]]
        ev = dict(event, chapter_id=chapter["id"], chapter=chapter["name"], number=number,
                  first_line=ids[0], last_line=ids[-1], evidence_text=excerpts,
                  editorial=[{"line_id": n["line"], "note": n["note"],
                              "evidence": n.get("evidence", [n["line"]])} for n in editorial])
        event_data.write(serialized(ev) + "\n")
        speakers = list(dict.fromkeys(cast[l["role"]]["name"] for l in lines[start:end+1]))
        store_row(event_csv, [number, chapter["name"], ev["id"], start+1, end+1, ids[0], ids[-1],
                              ev["title"], ev["summary"], PHASES[ev["phase"]], "、".join(speakers),
                              " / ".join(ev["evidence"]), " / ".join(excerpts),
                              " / ".join(f"{n['line']} {n['note']}" for n in editorial),
                              ev.get("confidence", ""), " / ".join(ev.get("review_reason", []))
                              if isinstance(ev.get("review_reason"), list) else ev.get("review_reason","")])
        chunks += ["", f"〔{event['id']}〕{event['title']}　{PHASES[event['phase']]}",
                   f"事件　{event['summary']}"]
        for l in lines[start:end+1]:
            who = notes.get(l["id"],{}).get("speaker_name",cast[l["role"]]["name"])
            chunks += [f"{l['id']}　{who}　{l['text']}",
                       f"  {DELIVERY[l.get('delivery','auto')]} · {l['direction']}"]
            if l["id"] in notes:
                chunks.append("  校读 · " + notes[l["id"]]["note"])
    covered = {lines[i]["id"]: e["id"] for e in events for i in range(e["start"],e["end"]+1)}
    for ch in changes:
        if (ch["chapter_id"] != chapter["id"] or ch["speaker"] not in cast or
                ch["event_id"] != covered[ch["line_id"]] or not ch["evidence"] or
                any(k not in lookup for k in ch["evidence"]) or
                ch["evidence_text"] != [lookup[k]["text"] for k in ch["evidence"]]):
            raise ValueError(f"人物情绪引用失败 {ch['line_id']}")
        arc_data.write(serialized(ch) + "\n")
        origin = ch.get("before_source") or {}
        store_row(arc_csv, [ch["speaker_name"], ch["speaker"], number, chapter["name"],
                            ch["event_id"], ch["line_id"], ch["before"], origin.get("chapter_id",""),
                            origin.get("line_id",""), ch["after"], ch["basis"],
                            " / ".join(ch["evidence"]), " / ".join(ch["evidence_text"]),
                            ch["confidence"], "人工校读" if ch.get("source")=="editorial" else "自动推断"])
    scripts.writestr(f"逐章台本/{number:04}.txt", "\r\n".join(chunks).encode("utf-8-sig"))


def flag_speakers(writer, chapter, number, events, cast, reviewed):
    count = 0
    lines = chapter["lines"]
    for ev in events:
        for i in range(ev["start"], ev["end"] + 1):
            row = lines[i]
            if not unresolved_speaker(row) or speaker_resolved(reviewed.get(row["id"], {})):
                continue
            store_row(writer,[number,chapter["name"],ev["id"],row["id"],cast[row["role"]]["name"],
                              lines[i-1]["text"] if i else "", row["text"],
                              lines[i+1]["text"] if i+1 < len(lines) else "",row["direction"]])
            count += 1
    return count


def cross_chapter(staging, links, anchors, scripts):
    with (staging/"跨章情节对照.csv").open("x",encoding="utf-8-sig",newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["情节","人物","前章","前句ID","前事件ID","前句原文","后章","后句ID","后事件ID",
                         "后句原文","承接依据","两场如何演"])
        for link in links:
            sides = []
            for side in ("from","to"):
                key = (link[side+"_chapter"],link[side+"_line"])
                item = anchors.get(key)
                if not item or item["text"] != link[side+"_text"]:
                    raise ValueError(f"跨章索引与底本不符 {key}")
                sides.append(item)
            first,last = sides
            if first["number"] >= last["number"]:
                raise ValueError("跨章对照顺序错误")
            store_row(writer,[link["title"],link["character"],first["name"],link["from_line"],first["event"],
                              first["text"],last["name"],link["to_line"],last["event"],last["text"],
                              link["connection"],link["performance"]])
    scripts.writestr("跨章校读.json",json.dumps(links,ensure_ascii=False,indent=2))


def build(args, staging):
    source_sha = digest(args.input)
    review = read_reviews(args.review, source_sha)
    links = json.loads(args.links.read_text(encoding="utf-8-sig")) if args.links else []
    wanted = {(l[side+"_chapter"],l[side+"_line"]) for l in links for side in ("from","to")}
    link_anchors = {}
    totals = Counter()
    deliveries = Counter()
    library = {}
    package_path = staging / "全书情节版.airead"
    data_path = staging / "逐章台本与事件数据.zip"
    with ExitStack() as scope:
        source = scope.enter_context(ZipFile(args.input))
        manifest = json.loads(source.read("manifest.json").decode("utf-8-sig"), object_pairs_hook=unique_object)
        if manifest.get("format") != "airead-script-pack" or manifest.get("version") != 1:
            raise ValueError("底本必须是版本 1 的 .airead 台本")
        book = manifest["book"]
        chapters = book["chapters"]
        cast = {r["id"]:r for r in book["roles"]}
        chapter_ids = {c["id"] for c in chapters}
        if set(review)-chapter_ids:
            raise ValueError("校读记录含未知章节")
        if len(chapter_ids) != len(chapters) or len(cast) != len(book["roles"]):
            raise ValueError("底本存在重复的章节或角色 ID")
        validate_perspectives(chapters, cast, review)
        linked_ids = {cid for cid,_ in wanted}
        if linked_ids - chapter_ids:
            raise ValueError(f"跨章校读必须使用底本章 ID：{sorted(linked_ids-chapter_ids)}")
        slots = {(c["id"],l["id"]):(i,l["text"]) for i,c in enumerate(chapters)
                 if c["id"] in linked_ids for l in c["lines"] if (c["id"],l["id"]) in wanted}
        for link in links:
            endpoints = []
            for side in ("from","to"):
                key = (link[side+"_chapter"],link[side+"_line"])
                if key not in slots or slots[key][1] != link[side+"_text"]:
                    raise ValueError(f"跨章校读原句不一致 {key}")
                endpoints.append(slots[key][0])
            if endpoints[0] >= endpoints[1]:
                raise ValueError("跨章校读顺序错误")
        if args.title:
            book["title"] = args.title
        else:
            book["title"] += " · 情节版"
        epub = scope.enter_context(ZipFile(args.epub)) if args.epub else None
        extracted = None
        if epub and any("editionSHA256" in c.get("source", {}) for c in chapters):
            from prepare_source import load_chapters
            _, extracted = load_chapters(args.epub)
            previous_index = 0
        scripts = scope.enter_context(ZipFile(data_path, "x", ZIP_DEFLATED, compresslevel=5))
        headings = [
            ("全书事件.csv", ["章序","章名","事件ID","起句序号","止句序号","起句ID","止句ID","事件标题","情节摘要",
                           "场面阶段","本段发声角色","证据句ID","原文证据","人工校读","置信度","复核提示"]),
            ("人物情绪变化.csv", ["人物","角色ID","章序","章名","事件ID","句ID","前态","前次证据章","前次证据句","此刻表现","判断依据",
                                "证据句ID","原文证据","置信度","标注方式"])]
        writers = []
        for name, header in headings:
            stream = scope.enter_context((staging/name).open("x", encoding="utf-8-sig",newline=""))
            writer = csv.writer(stream)
            writer.writerow(header)
            writers.append(writer)
        json_paths = [staging/n for n in ("全书事件.jsonl","人物情绪变化.jsonl")]
        ledgers = [*writers, *(scope.enter_context(p.open("x", encoding="utf-8", newline="\n")) for p in json_paths)]
        flag_path = staging/"待核说话人.csv"
        flag_stream = scope.enter_context(flag_path.open("x",encoding="utf-8-sig",newline=""))
        flag_writer = csv.writer(flag_stream)
        flag_writer.writerow(["章序","章名","事件ID","句ID","底本候选声线","上句","目标句","下句","底本待核说明"])
        views = csv.writer(scope.enter_context((staging/"人物视角.csv").open("x", encoding="utf-8-sig", newline="")))
        views.writerow(HEADER)
        relationships = {}
        memory = {"stock_directions":stock_directions(chapters)}
        for number, chapter in enumerate(chapters, 1):
            if extracted is not None:
                index = chapter.get("source", {}).get("chapterIndex")
                if type(index) is not int or not previous_index < index <= len(extracted):
                    raise ValueError(f"EPUB 原章序缺失、重复或逆序 {chapter['id']}")
                previous_index = index
                expected = extracted[index - 1]
                if any(chapter.get(k) != expected[k] for k in ("id", "name", "text", "source")):
                    raise ValueError(f"EPUB 版次、顺序或正文不符 {chapter['id']}")
            elif epub:
                if "epubEntry" not in chapter.get("source", {}):
                    raise ValueError(f"底本缺少可回查的 EPUB 索引 {chapter['id']}")
                source_check(chapter, epub)
            original = chapter["lines"]
            edit = review.get(chapter["id"], {})
            edits = check_edits(chapter, edit, cast)
            if any("emotion" in e for e in edits.values()) and not args.studio_root:
                raise ValueError("使用逐句情绪需指定 --studio-root 验证工作室兼容性")
            corrections = {k:v["role"] for k,v in edits.items() if "role" in v}
            if corrections:
                original = [dict(line,role=corrections[line["id"]]) if line["id"] in corrections else line
                            for line in original]
                chapter["lines"] = original
            events = chapter_events(chapter, cast, edit.get("events",[]))
            check_events(events, original)
            if any(key[0] == chapter["id"] for key in wanted):
                for ev in events:
                    for line in original[ev["start"]:ev["end"]+1]:
                        key = (chapter["id"],line["id"])
                        if key in wanted:
                            link_anchors[key] = dict(number=number,name=chapter["name"],event=ev["id"],text=line["text"])
            totals["pending_speaker_lines"] += flag_speakers(flag_writer,chapter,number,events,cast,edits)
            directed, changes = annotate(dict(chapter, _editorial=edits), events, cast, memory)
            check_performance(original, directed, edits)
            totals["locked_lines"] += sum(bool(l.get("storyLocked")) for l in original)
            totals["reviewed_emotions"] += sum("emotion" in e for e in edits.values())
            for line in directed:
                manual = edits.get(line["id"])
                if manual and (line["direction"] != manual["direction"] or
                               ("delivery" in manual and line.get("delivery","auto") != manual["delivery"])):
                    raise ValueError(f"人工校读未进入台本 {line['id']}")
            totals["new_direction"] += sum(a["direction"] != b["direction"] for a,b in zip(original,directed))
            chapter["lines"] = directed
            for row in perspective_rows(number, chapter, cast, events, edits, relationships):
                store_row(views, row)
                totals["perspective_lines"] += 1
            # Reused voice assets and offsets stay immutable; event data travels separately.
            render_chapter(number, chapter, events, changes, cast, edit, ledgers, scripts)
            totals.update(chapters=1, lines=len(directed),events=len(events),changes=len(changes),
                          editorial_lines=len(edits),editorial_chapters=int(bool(edits)),
                          corrected_speaker_lines=len(corrections),editorial_events=len(edit.get("events",[])))
            deliveries.update(l.get("delivery","auto") for l in directed)
            if not number % 100:
                print(f"已制作 {number}/{len(chapters)} 章", flush=True)
        for stream in ledgers[2:]:
            stream.flush()
        for p in json_paths:
            scripts.write(p, p.name)
        flag_stream.flush()
        scripts.write(flag_path,flag_path.name)
        if review:
            scripts.writestr("人工校读.json",json.dumps({"source_sha256":source_sha, "chapters":review},ensure_ascii=False,indent=2))
        if links:
            cross_chapter(staging,links,link_anchors,scripts)
            totals["editorial_links"] = len(links)
        with ZipFile(package_path, "x", ZIP_DEFLATED, compresslevel=5) as dest:
            raw = serialized(manifest).encode("utf-8")
            if len(raw)>128*1024*1024:
                raise ValueError("台本超出工作室导入上限")
            dest.writestr("manifest.json", raw)
            for voice in manifest["voices"]:
                audio = source.read(voice["file"])
                if hashlib.sha256(audio).hexdigest() != voice["sha256"]:
                    raise ValueError(f"底本声线校验失败 {voice['roleId']}")
                dest.writestr(voice["file"], audio)
        totals["perspective_lines"] += 0
        totals["automatic_lines"] = totals["lines"] - totals["editorial_lines"] - totals["locked_lines"]
        if digest(args.input) != source_sha:
            raise ValueError("制作期间底本已变化，请重新核对")
        library = dict(book=book["title"], roles=len(cast), voices=len(manifest["voices"]),
                       **totals, delivery=dict(deliveries), source_sha256=source_sha,
                       epub_sha256=digest(args.epub) if args.epub else None)
        if extracted is not None:
            library["epub_total_entries"] = len(extracted)
            library["epub_verified_indices"] = [c["source"]["chapterIndex"] for c in chapters]
    for p in [*json_paths, flag_path]:
        p.unlink()
    return library


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, help="新建一个交付目录")
    parser.add_argument("--title")
    parser.add_argument("--require-resolved", action="store_true", help="若仍有待核的说话人，则不交付")
    parser.add_argument("--review", type=Path, action="append",default=[])
    parser.add_argument("--links", type=Path, help="已校读的跨章情节对照 JSON")
    parser.add_argument("--epub", type=Path, help="用台本登记的 EPUB entry 逐章核对来源")
    parser.add_argument("--studio-root", type=Path, help="工作室源码目录，用实际 ScriptPack 入口验证")
    args = parser.parse_args()
    if args.epub and not args.studio_root:
        parser.error("--epub 需要 --studio-root 中的正文读取器")
    if args.output.exists():
        parser.error("交付目录已存在，请选新目录")
    if args.studio_root:
        sys.path.insert(0, str(args.studio_root.resolve()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        staging = Path(tmp)/"release"
        staging.mkdir()
        report = build(args, staging)
        if args.require_resolved and report["pending_speaker_lines"]:
            raise ValueError(f"尚有 {report['pending_speaker_lines']} 句说话人待核，未生成定稿")
        if args.studio_root:
            from desktop.script_pack import ScriptPack
            pack = ScriptPack((staging/"全书情节版.airead").read_bytes())
            if (len(pack.book["chapters"]) != report["chapters"] or len(pack.voices) != report["voices"]
                    or sum(len(c["lines"]) for c in pack.book["chapters"]) != report["lines"]):
                raise ValueError("导入器回读数量不符")
            report["studio_import_verified"] = True
            with ZipFile(staging/"全书情节版.airead") as z:
                authored = json.loads(z.read("manifest.json"))["book"]["chapters"]
            for src, loaded in zip(authored, pack.book["chapters"], strict=True):
                if src["id"] != loaded["id"] or src.get("model") != loaded.get("model"):
                    raise ValueError("导入后章号或章节模型与台本不符")
                for a, b in zip(src["lines"], loaded["lines"], strict=True):
                    fields = ["id", "role", "text", "direction", "delivery"]
                    if a.get("emotion", "auto") != "auto":
                        fields.append("emotion")
                        if "intensity" in a:
                            fields.append("intensity")
                    if a.get("storyLocked"):
                        fields.append("storyLocked")
                    if any(a.get(field) != b.get(field) for field in fields):
                        raise ValueError(f"导入后逐句字段不符 {src['id']}/{a['id']}")
        report["sha256"] = {p.name:digest(p) for p in sorted(staging.iterdir())}
        (staging/"制作核验.json").write_text(json.dumps(report,ensure_ascii=False,indent=2), encoding="utf-8")
        staging.rename(args.output)
    print(serialized(report), flush=True)


if __name__ == "__main__":
    main()
