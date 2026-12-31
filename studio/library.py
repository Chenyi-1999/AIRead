"""Immutable book manifest and conservative, lazy Chinese dialogue segmentation.

Chapter identifiers are metadata, never paths. A manifest is read once at startup;
only chapters the user opens are segmented and persisted by the studio.
"""
import copy
import hashlib
import json
from pathlib import Path
import re


SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}\Z")
MANIFEST_LIMIT = 64 * 1024 * 1024
DESKTOP_MANIFEST_LIMIT = 128 * 1024 * 1024
DESKTOP_CHAPTER_MODELS = ("qwen3", "indextts2", "indextts25", "cosyvoice3", "voxcpm1")
SPEECH = r"(?:解释道|回答道|回答|说道|问道|答道|喊道|叫道|笑道|叹道|低声道|感慨道|喝道|喝问|道|说|问|喊|答|曰|云)"
ATTRIBUTION = re.compile(SPEECH + r"[：:,，]?\s*$")
OBJECT = re.compile(r"(?:看向|望向|看着|盯着|面对|对着|对|向|朝|给|告诉)\s*$")
PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"'}
# A known name must be followed by speech, an action or punctuation. This keeps
# a short cast name from stealing an unknown longer person's name (张三/张三丰).
NAME_FOLLOW = re.compile(r"^(?:$|[\s，,。：:！？!?；;“”「」‘’]|[道曰云说问答回解喊叫喝感笑怒叹摇点看望盯对向朝给告呵哈嘿哼不只却也便又仍随继低大小高轻冷淡慢缓沉朗正反急忙连忍停接闻听抬转站坐走冲伸拍摆挥皱瞪挑眉眼脸面身心目神嘴语有没已就则和与被让])")


CHAPTER_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
CHAPTER_UNITS = {"十": 10, "百": 100, "千": 1000}


def chapter_number(chapter_id, title):
    """Imported ch-N identifiers are positions, which can include front matter."""
    match = re.search(r"第\s*([\d零〇一二两三四五六七八九十百千万]{1,12})\s*[章回节]", title)
    if not match:
        match = re.search(r"\bchapter\s+(\d+)\b", title, re.I)
    if not match:
        suffix = re.search(r"[-_](\d+)$", chapter_id)
        return int(suffix[1]) if suffix and not re.fullmatch(r"ch-\d+", chapter_id) else None
    value = match[1].translate(CHAPTER_DIGITS)
    if value.isdecimal():
        return int(value)
    total = section = 0
    digits = ""
    for char in value:
        if char.isdecimal():
            digits += char
        elif char == "万":
            total += (section + int(digits or "0") or 1) * 10000
            section, digits = 0, ""
        else:
            section += int(digits or "1") * CHAPTER_UNITS[char]
            digits = ""
    return total + section + int(digits or "0")


def fingerprint(state):
    """Revision/transport metadata never changes the identity of rendered content."""
    content = {key: state[key] for key in ("title", "chapter", "model", "roles", "lines")}
    # A review lock changes editing permissions, never the sound of a line.
    if any("storyLocked" in line for line in content["lines"]):
        content["lines"] = [{k: v for k, v in line.items() if k != "storyLocked"}
                            for line in content["lines"]]
    if any("aliases" in role for role in content["roles"]):
        content["roles"] = [{k: v for k, v in role.items() if k != "aliases"}
                            for role in content["roles"]]
    if state.get("roleBindings"):
        content["roleBindings"] = state["roleBindings"]
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


class Book:
    def __init__(self, path, *, max_bytes=MANIFEST_LIMIT):
        path = Path(path)
        if path.stat().st_size > max_bytes:
            raise ValueError(f"Library manifest exceeds {max_bytes // (1024 * 1024)} MiB")
        with path.open(encoding="utf-8-sig") as handle:
            value = json.load(handle)
        if not isinstance(value, dict) or not isinstance(value.get("id"), str) or not SAFE_ID.fullmatch(value["id"]):
            raise ValueError("Invalid library ID")
        self.id = value["id"]
        self.title = value.get("title")
        self.roles = value.get("roles")
        self.model = value.get("model")
        if self.model is not None and self.model not in ("q4", "q8", "zipvoice", "qwen3"):
            raise ValueError("Invalid library model")
        if not isinstance(self.title, str) or not self.title.strip() or len(self.title) > 300:
            raise ValueError("Invalid library title")
        chapters = value.get("chapters")
        if not isinstance(chapters, list) or not 1 <= len(chapters) <= 10000:
            raise ValueError("Invalid library chapters")
        self.chapters = {}
        for chapter in chapters:
            if not isinstance(chapter, dict):
                raise ValueError("Invalid library chapter")
            chapter_id = chapter.get("id")
            if not isinstance(chapter_id, str) or not SAFE_ID.fullmatch(chapter_id) or chapter_id in self.chapters:
                raise ValueError("Invalid or duplicate library chapter ID")
            name, body = chapter.get("name"), chapter.get("text")
            if not isinstance(name, str) or not name.strip() or len(name) > 300:
                raise ValueError("Invalid library chapter name")
            if not isinstance(body, str) or len(body) > 1_000_000 or "\x00" in body:
                raise ValueError("Invalid library chapter text")
            if "lines" in chapter and not isinstance(chapter["lines"], list):
                raise ValueError("Invalid directed chapter lines")
            if "model" in chapter and chapter["model"] not in DESKTOP_CHAPTER_MODELS:
                raise ValueError("Invalid chapter model")
            self.chapters[chapter_id] = chapter


def _speaker(prefix, roles):
    if not ATTRIBUTION.search(prefix):
        return None
    sentence = re.split(r"[。！？!?；;]", prefix)[-1]
    mentions = []
    # Longest names win overlaps (e.g. 张三 and 张三丰).
    occupied = set()
    for role in sorted(roles, key=lambda role: len(role["name"]), reverse=True):
        if role["name"] == "旁白":
            continue
        for match in re.finditer(re.escape(role["name"]), sentence):
            if not NAME_FOLLOW.match(sentence[match.end():]):
                continue
            positions = set(range(match.start(), match.end()))
            if not positions & occupied:
                occupied.update(positions)
                if not OBJECT.search(sentence[:match.start()]):
                    mentions.append((match.start(), role))
    if not mentions:
        return None
    index, role = max(mentions, key=lambda item: item[0])
    return role if len(sentence) - index <= 100 else None


def _ranges(paragraph):
    stack, ranges, start = [], [], 0
    for index, char in enumerate(paragraph):
        if stack and char == stack[-1]:
            stack.pop()
            if not stack:
                ranges.append((start, index + 1))
        elif char in PAIRS:
            if not stack:
                start = index
            stack.append(PAIRS[char])
    return ranges


def chapter_lines(chapter_id, chapter, roles, exclusions):
    """Prepare an unopened chapter from immutable manifest and cast snapshots."""
    if "lines" in chapter:
        return copy.deepcopy(chapter["lines"]), 0
    # Newly approved characters must not change the implicit assignments or
    # segmentation in an unopened chapter which has already been analyzed.
    excluded = set(exclusions.get(chapter_id, ()))
    cast = [role for role in roles if role["id"] not in excluded]
    return segment(chapter["text"], cast or roles, chapter_id)


def segment(body, roles, chapter_id):
    """Keep narration and quote punctuation; ambiguous speech uses neutral narration.

    No alternating-speaker or pronoun inference is used. Long prose is split at
    sentence punctuation, with a bounded fallback so every line fits the engine.
    """
    narrator = next((role for role in roles if role["name"] == "旁白"), roles[0])
    lines, unassigned = [], 0
    namespace = hashlib.sha256(chapter_id.encode("utf-8")).hexdigest()[:16]

    def add(value, role=None):
        while value.strip():
            terminal = re.search(r"[。！？!?]+[”’」』）]*", value[:1000])
            if terminal:
                end = terminal.end()
            elif len(value) > 1000:
                boundary = max((value.rfind(mark, 0, 1000) + 1 for mark in "；，.;,"), default=0)
                end = boundary if boundary >= 400 else 1000
            else:
                end = len(value)
            part, value = value[:end], value[end:]
            lines.append({"id": namespace + "-l%05d" % (len(lines) + 1), "role": (role or narrator)["id"],
                          "text": part, "direction": ""})

    for paragraph in body.lstrip("\ufeff").splitlines():
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        explicit = re.match(r"^([^：:\n]{1,80})[：:]\s*(.+)$", paragraph)
        role = next((role for role in roles if explicit and role["name"] == explicit[1].strip()), None)
        if role:
            add(explicit[2], role)
            continue
        ranges, cursor = _ranges(paragraph), 0
        for index, (start, end) in enumerate(ranges):
            prefix = paragraph[cursor:start]
            add(prefix)
            role = _speaker(prefix, roles)
            if role is None:
                next_start = ranges[index + 1][0] if index + 1 < len(ranges) else len(paragraph)
                suffix = paragraph[end:next_start].lstrip("，,。 ")
                # Postposed attribution must begin with a known subject. Do not
                # reach into an unrelated later sentence to assign this quote.
                clause = re.split(r"[。！？!?；;]", suffix)[0]
                if any(clause.startswith(candidate["name"]) for candidate in roles):
                    role = _speaker(clause, roles)
            if role is None:
                unassigned += 1
            add(paragraph[start:end], role)
            cursor = end
        add(paragraph[cursor:])
    return lines, unassigned
