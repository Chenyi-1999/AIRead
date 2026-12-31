"""Start a transcript from TXT/EPUB or bind completed speaker markings to its edition."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


def load_chapters(source):
    from studio.book_import import parse_book
    raw = source.read_bytes()
    book = parse_book(raw, source.name)
    sha = hashlib.sha256(raw).hexdigest()
    chapters = [dict(c, id=f"ch-{i:04d}", source={"editionSHA256":sha, "chapterIndex":i})
                for i,c in enumerate(book["chapters"], 1)]
    return book["title"], chapters


def select_chapters(originals, selection):
    if selection is None:
        return originals
    result, previous = [], 0
    for part in selection.split(","):
        match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", part.strip())
        if not match:
            raise ValueError("选章用原书顺序号，例如 2,4-6")
        first = int(match[1])
        last = int(match[2] or match[1])
        if not previous < first <= last <= len(originals):
            raise ValueError(f"章序重复、逆序或超出全书范围 {part}")
        result.extend(originals[first-1:last])
        previous = last
    return result


def merge_chapters(originals, paths):
    """Merge independent annotation batches by stable ID, never by book titles."""
    expected = {c["id"]: c for c in originals}
    found = {}
    for path in paths:
        with path.open(encoding="utf-8-sig") as stream:
            for n, raw in enumerate(stream, 1):
                if not raw.strip():
                    continue
                chapter = json.loads(raw)
                key = chapter.get("id")
                if key not in expected or key in found:
                    raise ValueError(f"未知或重复章节 {key}（{path.name} 第 {n} 行）")
                if any(chapter.get(k) != v for k, v in expected[key].items()):
                    raise ValueError(f"对照原书，章名、正文、来源或版次有变化 {key}")
                if not chapter.get("lines"):
                    raise ValueError(f"尚未标注逐句台词 {key}")
                if len(paths) == 1 and originals[len(found)]["id"] != key:
                    raise ValueError(f"单文件章节顺序有变化 {key}")
                found[key] = chapter
    missing = [k for k in expected if k not in found]
    if missing:
        raise ValueError(f"缺少 {len(missing)} 章，首处 {missing[0]}")
    return [found[key] for key in expected]


def run(args, temp):
    from desktop.script_pack import ScriptPack
    title, originals = load_chapters(args.source)
    originals = select_chapters(originals, getattr(args, "select", None))
    if args.mode == "extract":
        with temp.open("x", encoding="utf-8") as out:
            for c in originals:
                out.write(json.dumps(dict(c, lines=[]), ensure_ascii=False) + "\n")
        return
    chapters = merge_chapters(originals, args.lines if isinstance(args.lines, list) else [args.lines])
    if getattr(args, "model", None):
        for chapter in chapters:
            chapter.setdefault("model", args.model)
    anchors = {}
    if args.cast.suffix.lower() == ".airead":
        with ZipFile(args.cast) as z:
            base = json.loads(z.read("manifest.json"))
            roles, voices = base["book"]["roles"], base["voices"]
            anchors = {v["file"]:z.read(v["file"]) for v in voices}
    else:
        spec = json.loads(args.cast.read_text(encoding="utf-8-sig"))
        roles = spec["roles"]
        voices = []
        from studio.engine import _identity
        ids = {r["id"]:r for r in roles}
        for v in spec.get("voices", []):
            path = (args.cast.parent/v["wav"]).resolve()
            if not path.is_relative_to(args.cast.parent.resolve()) or path.suffix.lower() != ".wav":
                raise ValueError("参考 WAV 需要放在角色表所在目录或子目录")
            audio = path.read_bytes()
            identity = _identity(ids[v["roleId"]])[0]
            name = f"voices/{identity}.wav"
            voices.append(dict(roleId=v["roleId"], identity=identity, file=name,
                               sha256=hashlib.sha256(audio).hexdigest(), text=v["text"]))
            anchors[name] = audio
    book = dict(id="book-"+originals[0]["source"]["editionSHA256"][:20], title=title,
                roles=roles, model="qwen3", chapters=chapters)
    manifest = dict(format="airead-script-pack", version=1, book=book, voices=voices)
    with ZipFile(temp, "x", ZIP_DEFLATED) as z:
        z.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,separators=(",",":")))
        for name,audio in anchors.items():
            z.writestr(name,audio)
    ScriptPack(temp.read_bytes())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["extract","pack"])
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--studio-root",type=Path,required=True)
    p.add_argument("--select", help="按原书顺序号选章，例如 2,4-6。extract 和 pack 使用相同范围")
    p.add_argument("--lines",type=Path,action="append",help="标注章稿 JSONL，可按批次重复传入")
    p.add_argument("--model", choices=("qwen3","indextts2","indextts25","cosyvoice3","voxcpm1"),
                   help="只补未指定模型的章节，已有选择优先")
    p.add_argument("--cast",type=Path,help="有完整角色设定的 JSON 或本书同一阵容的 .airead")
    args = p.parse_args()
    if args.mode == "extract" and (args.lines or args.model or args.cast):
        p.error("仅 pack 支持 --lines、--model 和 --cast")
    if args.output.exists() or (args.mode=="pack" and not (args.lines and args.cast)):
        p.error("输出需为新文件；pack 需要 --lines 和 --cast")
    sys.path.insert(0,str(args.studio_root.resolve()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as scratch:
        temp = Path(scratch)/"output"
        run(args, temp)
        if args.output.exists():
            raise FileExistsError(args.output)
        temp.rename(args.output)


if __name__ == "__main__":
    main()
