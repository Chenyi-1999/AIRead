"""Build this edition's chapter manifest and checked speaker scripts."""
import argparse
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sys
from urllib.parse import unquote, urldefrag
from xml.etree import ElementTree as ET
import zipfile

HERE = Path(__file__).resolve().parent
if __package__:
    from ..book_import import Prose, decode
else:
    sys.path.insert(0, str(HERE.parent))
    from book_import import Prose, decode


def directed(paragraphs):
    if len(paragraphs) != 224 or "崔桂英" not in paragraphs[1] or paragraphs[-1] != "她笑了。":
        raise ValueError("第一章文本与本版分镜不符，请重新核对。")
    dialogue = {}
    for row in (HERE / "laoshiren_ch01_dialogue.txt").read_text(encoding="utf-8").splitlines():
        left, direction = row.split(" | ", 1)
        index, role = left.split()
        dialogue[int(index)] = ("ls-" + role, direction)
    scenes = {}
    for row in (HERE / "laoshiren_ch01_scenes.txt").read_text(encoding="utf-8").splitlines():
        interval, direction = row.split(" ", 1)
        first, last = map(int, interval.split("-"))
        for i in range(first, last + 1):
            scenes[i] = direction
    scenes.update({int(k): v for k, v in json.loads((HERE / "laoshiren_ch01_details.json").read_text(encoding="utf-8")).items()})
    lines = []

    def add(index, actor, text, direction):
        # Quotation marks and speaker headings are typesetting. Read all spoken words.
        for part in re.split(r"(?<=[。！？!?])(?=[^”’」』])", text):
            part = part.strip(" \t\r\n“”")
            if not part:
                continue
            lines.append({"id": f"ls01-{len(lines) + 1:03d}", "role": actor, "text": part, "direction": direction})

    for i, paragraph in enumerate(paragraphs, 1):
        narrator = scenes[i]
        if i not in dialogue:
            add(i, "ls-nar", paragraph, narrator)
            continue
        role, direction = dialogue[i]
        if i in (167, 168):
            add(i, role, paragraph, direction)
            continue
        pos = 0
        for quote_number, match in enumerate(re.finditer(r"“([^”]+)”", paragraph)):
            middle = paragraph[pos:match.start()].strip("，, ")
            if middle and middle not in ("雷子：", "李维汉："):
                add(i, "ls-nar", middle, narrator)
            if i == 40 and quote_number == 0:
                add(i, "ls-nar", match[1], "按正文念出拟声词，短促清楚，不加额外声音或夸张语气。")
            else:
                add(i, role, match[1], direction)
            pos = match.end()
        if pos == 0:
            raise ValueError(f"第 {i} 段缺少已校对的引语")
        add(i, "ls-nar", paragraph[pos:].strip("，, "), narrator)
    # Verify that every character of literary content survives the speaker split.
    bare = lambda s: re.sub(r"[^\w\u3400-\u9fff]", "", s)
    source = "".join(re.sub(r"^(雷子|李维汉)：(?=“)", "", x) for x in paragraphs)
    if bare(source) != bare("".join(line["text"] for line in lines)):
        raise ValueError("分角色稿有字词遗漏")
    return lines


def build(path, *, checked_208=None):
    roles = json.loads((HERE / "laoshiren_cast.json").read_text(encoding="utf-8"))
    if checked_208 is None:
        checked_208 = json.loads((HERE / "laoshiren_ch208.json").read_text(encoding="utf-8"))
    chapters = []
    with zipfile.ZipFile(path) as book:
        container = ET.fromstring(book.read("META-INF/container.xml"))
        opf = container.find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(book.read(opf))
        base = posixpath.dirname(opf)
        items = {v.get("id"): v for v in package.findall(".//{*}manifest/{*}item")}
        spine = package.find(".//{*}spine")
        tocpath = posixpath.normpath(posixpath.join(base, items[spine.get("toc")].get("href")))
        toc = ET.fromstring(book.read(tocpath))
        names = {}
        for n in toc.findall(".//{*}navPoint"):
            location = n.find("{*}content").get("src")
            location = posixpath.normpath(posixpath.join(posixpath.dirname(tocpath), urldefrag(unquote(location))[0]))
            names[location] = n.findtext("{*}navLabel/{*}text").strip()
        for ref in spine.findall("{*}itemref"):
            item = items[ref.get("idref")]
            loc = posixpath.normpath(posixpath.join(base, unquote(item.get("href"))))
            if not re.fullmatch(r"(?:.*/)?chapter\d+\.html", loc):
                continue
            if loc not in names:
                raise ValueError("书脊中的正文没有对应的导航标题：" + loc)
            source = book.read(loc)
            parser = Prose()
            parser.feed(decode(source))
            parser.close()
            paragraphs = [v.strip() for v in "".join(parser.parts).splitlines() if v.strip()]
            name = names[loc]
            if paragraphs and re.sub(r"\s+", "", paragraphs[0]) == re.sub(r"\s+", "", name):
                paragraphs.pop(0)
            key = int(re.search(r"chapter(\d+)\.html$", loc)[1])
            chapter = {"id": f"ls-{key:04d}", "name": name, "text": "\n".join(paragraphs)}
            if key == 1:
                chapter["lines"] = directed(paragraphs)
            elif (key == 208 and chapter["id"] == checked_208["id"]
                  and chapter["name"] == checked_208["name"]
                  and chapter["text"] == checked_208["text"]
                  and loc == checked_208["source"]["epubEntry"]
                  and hashlib.sha256(source).hexdigest() == checked_208["source"]["sha256"]):
                # A different edition keeps its own text and generic segmentation.
                known_roles = {role["id"]: role for role in roles}
                for role in checked_208["newRoles"]:
                    previous = known_roles.get(role["id"])
                    if previous is not None and previous["name"] != role["name"]:
                        raise ValueError("第208章角色ID与现有角色冲突：" + role["id"])
                    if previous is None:
                        roles.append(role)
                        known_roles[role["id"]] = role
                if any(line["role"] not in known_roles for line in checked_208["lines"]):
                    raise ValueError("第208章分镜使用了缺失的角色")
                chapter["lines"] = checked_208["lines"]
            chapters.append(chapter)
    if not chapters or not any(c.get("lines") for c in chapters):
        raise ValueError("未找到第一章")
    roles = [{k: v for k, v in r.items() if k != "sample"} for r in roles]
    return {"id": "laoshiren", "title": "捞尸人", "roles": roles, "model": "qwen3", "chapters": chapters}


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("epub", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    manifest = build(args.epub)
    args.output.write_text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
