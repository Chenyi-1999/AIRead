"""Strict, bounded offline script packs; archive paths are never extracted.

Only validated data enters a newly allocated work. Anchors are immutable WAVs
bound to the engine's role identity and transcript, with its Qwen design marker.
"""
from __future__ import annotations

import array
import copy
import hashlib
import io
import json
import math
import os
import re
import stat
import sys
import uuid
import wave
import zipfile
import zlib

from studio import engine
from studio.library import DESKTOP_CHAPTER_MODELS, DESKTOP_MANIFEST_LIMIT, SAFE_ID
from studio.server import APIError, DESKTOP_MAX_ROLES, text, validate_state


PACK_LIMIT = 256 * 1024 * 1024
MANIFEST_LIMIT = DESKTOP_MANIFEST_LIMIT
TOTAL_LINE_LIMIT = 500_000
WAV_LIMIT = 180 * 24000 * 2 + 4096
HEX = re.compile(r"[0-9a-f]{64}\Z")
ROLE_FIELDS = {"id", "name", "gender", "voice", "traits", "speed", "gain", "pause", "seed", "color"}


def _fail(message):
    raise ValueError("台本包无效：" + message)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail("JSON 包含重复字段")
        result[key] = value
    return result


def _id(value):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        _fail("无效的作品、章节、角色或句子编号")
    return value


def _bare(value):
    return re.sub(r"\s+", "", value)


def _check_script(chapter, lines, roles):
    """Only declared speaker labels may be silent; all remaining text is exact.

    Offsets are zero-based Python character positions within splitlines()
    paragraphs. Every spoken character in a labelled paragraph belongs to that
    label's role, even when the paragraph spans multiple editable lines.
    """
    paragraphs = chapter["text"].splitlines()
    by_id = {role["id"]: role for role in roles}
    declared = chapter.get("nonSpoken")
    joined = _bare("".join(line["text"] for line in lines))
    if declared is None:
        if joined == _bare(chapter["text"]):
            return
        # Ordinary packages may omit explicit metadata for exact role names.
        # Aliases always require an explicit, role-bound nonSpoken record.
        declared = []
        names = "|".join(re.escape(role["name"]) for role in roles)
        for index, paragraph in enumerate(paragraphs):
            match = re.match(r"\s*((?:" + names + r")[：:][ \t]*)", paragraph)
            if match:
                label = re.split(r"[：:]", match[1])[0]
                candidates = [role for role in roles if role["name"] == label]
                if len(candidates) != 1:
                    _fail("排版角色标签不唯一")
                declared.append({"paragraph": index, "start": match.start(1), "end": match.end(1),
                                 "text": match[1], "reason": "speaker_label", "role": candidates[0]["id"]})
    if not isinstance(declared, list) or len(declared) > engine.DESKTOP_MAX_LINES:
        _fail("不朗读标签清单无效或超限")
    labels = {}
    for item in declared:
        if (not isinstance(item, dict) or item.get("reason") != "speaker_label" or
                not isinstance(item.get("role"), str) or item["role"] not in by_id):
            _fail("不朗读内容必须绑定有效角色的排版标签")
        index, start, end = (item.get(key) for key in ("paragraph", "start", "end"))
        if (any(type(value) is not int for value in (index, start, end)) or
                not 0 <= index < len(paragraphs) or index in labels):
            _fail("不朗读标签段号无效或重复")
        paragraph = paragraphs[index]
        if not 0 <= start < end <= len(paragraph) or paragraph[:start].strip():
            _fail("不朗读标签必须位于段首且偏移有效")
        fragment = paragraph[start:end]
        role = by_id[item["role"]]
        allowed = "|".join(re.escape(name) for name in (role["name"], *role.get("aliases", [])))
        if (item.get("text") != fragment or not re.fullmatch(r"(?:" + allowed + r")[：:][ \t]*", fragment)
                or not paragraph[end:].strip()):
            _fail("不朗读标签原文、别名或范围不符")
        labels[index] = (start, end, item["role"])
    effective, intervals, cursor = [], [], 0
    for index, paragraph in enumerate(paragraphs):
        if index in labels:
            start, end, role_id = labels[index]
            paragraph = paragraph[:start] + paragraph[end:]
            intervals.append((cursor, cursor + len(_bare(paragraph)), role_id))
        normalized = _bare(paragraph)
        effective.append(normalized)
        cursor += len(normalized)
    if joined != "".join(effective):
        _fail("逐句台本与章节原文不完整或不一致")
    cursor = 0
    for line in lines:
        end = cursor + len(_bare(line["text"]))
        if any(min(end, stop) > max(cursor, start) and line["role"] != role_id
               for start, stop, role_id in intervals):
            _fail("排版标签与对应台词角色不一致")
        cursor = end


def _check_wave(raw):
    try:
        if len(raw) < 44 or len(raw) > WAV_LIMIT:
            _fail("声线 WAV 大小超限")
        with wave.open(io.BytesIO(raw), "rb") as audio:
            if (audio.getnchannels(), audio.getframerate(), audio.getsampwidth(), audio.getcomptype()) != (1, 24000, 2, "NONE"):
                _fail("声线必须为单声道 24kHz PCM16 WAV")
            frames = audio.getnframes()
            if not .15 <= frames / 24000 <= 180:
                _fail("声线时长必须为 0.15 至 180 秒")
            count = squares = clipped = peak = 0
            while True:
                chunk = audio.readframes(16384)
                if not chunk:
                    break
                values = array.array("h", chunk)
                if sys.byteorder != "little":
                    values.byteswap()
                count += len(values)
                squares += sum(value * value for value in values)
                peak = max(peak, max((abs(value) for value in values), default=0))
                clipped += sum(abs(value) >= 32760 for value in values)
            if count != frames or not count or peak < 64 or math.sqrt(squares / count) < 12 or clipped / count > .15:
                _fail("声线 WAV 已截断、静音或严重削波")
    except (wave.Error, EOFError) as exc:
        raise ValueError("台本包无效：损坏的 WAV") from exc


class ScriptPack:
    def __init__(self, raw):
        if not raw or len(raw) > PACK_LIMIT:
            _fail("文件大小超限")
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries) > DESKTOP_MAX_ROLES + 2 or sum(entry.file_size for entry in entries) > PACK_LIMIT:
                    _fail("展开大小或文件数量超限")
                files = {}
                for entry in entries:
                    name = entry.filename
                    mode = entry.external_attr >> 16
                    if (entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or
                            name != entry.orig_filename or name in files or "\\" in name or entry.flag_bits & 1 or
                            (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))):
                        _fail("重复、加密或特殊文件")
                    if name == "voices/" and entry.is_dir():
                        files[name] = entry
                        continue
                    if (name != "manifest.json" and not re.fullmatch(r"voices/[0-9a-f]{64}\.wav", name)) or entry.is_dir():
                        _fail("不允许的文件或路径")
                    limit = MANIFEST_LIMIT if name == "manifest.json" else WAV_LIMIT
                    if entry.file_size > limit:
                        _fail("文件展开大小超限")
                    files[name] = entry
                if "manifest.json" not in files:
                    _fail("缺少根目录 manifest.json")
                value = json.loads(archive.read(files["manifest.json"]).decode("utf-8-sig"),
                                   object_pairs_hook=_object, parse_constant=lambda _: _fail("无效数值"))
                self.book, records = self._manifest(value)
                expected = {"manifest.json", *(record["file"] for record in records)}
                if set(files) - {"voices/"} != expected:
                    _fail("声线文件缺失或存在未登记文件")
                self.voices = []
                for record in records:
                    audio = archive.read(files[record["file"]])
                    if hashlib.sha256(audio).hexdigest() != record["sha256"]:
                        _fail("声线 SHA-256 不符")
                    _check_wave(audio)
                    self.voices.append(dict(record, audio=audio))
        except (zipfile.BadZipFile, zipfile.LargeZipFile, UnicodeError, json.JSONDecodeError,
                NotImplementedError, RuntimeError, RecursionError, zlib.error) as exc:
            raise ValueError("台本包无效：无法读取 ZIP 或清单") from exc
        except APIError as exc:
            raise ValueError("台本包无效：" + str(exc)) from exc

    @staticmethod
    def book_state(book):
        """Validate shared metadata once, for both streaming export and import."""
        title = text(book.get("title"), "book title", 300, False)
        roles = book.get("roles")
        if not isinstance(roles, list) or any(not isinstance(role, dict) or not ROLE_FIELDS <= role.keys() for role in roles):
            _fail("角色必须包含完整设定")
        state = validate_state({"rev": 0, "title": title, "chapter": "", "model": "qwen3", "roles": roles, "lines": []}, desktop_mode=True)
        supplied_roles = roles
        roles = state["roles"]
        for role, supplied in zip(roles, supplied_roles):
            if "aliases" in supplied:
                aliases = supplied["aliases"]
                if not isinstance(aliases, list) or len(aliases) > 64:
                    _fail("角色别名无效或超限")
                seen = {role["name"]}
                for alias in aliases:
                    text(alias, "role alias", 80, False)
                    if alias != alias.strip() or re.search(r"[\r\n：:]", alias) or alias in seen:
                        _fail("角色别名无效或重复")
                    seen.add(alias)
                role["aliases"] = copy.deepcopy(aliases)
        for role in roles:
            _id(role["id"])
        return state

    @staticmethod
    def chapter(state, chapter):
        roles = state["roles"]
        if not isinstance(chapter, dict):
            _fail("章节格式无效")
        chapter_id = _id(chapter.get("id"))
        name = text(chapter.get("name"), "chapter name", 300, False)
        body = text(chapter.get("text"), "chapter text", 1_000_000, False)
        lines = chapter.get("lines")
        if not isinstance(lines, list) or not 1 <= len(lines) <= engine.DESKTOP_MAX_LINES:
            _fail("逐句台本数量无效或超限")
        if any(not isinstance(line, dict) or not {"id", "role", "text", "direction"} <= line.keys() for line in lines):
            _fail("逐句台本字段不完整")
        checked = validate_state(dict(state, chapter=name, lines=lines), desktop_mode=True)["lines"]
        for line in checked:
            _id(line["id"])
            text(line["text"], "render line", 2400)
            text(line["direction"], "render direction", 300)
        _check_script(chapter, checked, roles)
        if sum(len(line["text"].strip()) for line in checked) > engine.MAX_TEXT:
            _fail("章节超过生成字数上限")
        result = {"id": chapter_id, "name": name, "text": body, "lines": checked}
        if "model" in chapter:
            if chapter["model"] not in DESKTOP_CHAPTER_MODELS:
                _fail("章节生成模型无效")
            result["model"] = chapter["model"]
        if "nonSpoken" in chapter:
            result["nonSpoken"] = copy.deepcopy(chapter["nonSpoken"])
        return result

    @staticmethod
    def _manifest(value):
        if (not isinstance(value, dict) or value.get("format") != "airead-script-pack" or
                type(value.get("version")) is not int or value["version"] != 1):
            _fail("不支持的格式或版本")
        book = value.get("book")
        if not isinstance(book, dict) or book.get("model") != "qwen3":
            _fail("作品必须使用 qwen3")
        _id(book.get("id"))
        state = ScriptPack.book_state(book)
        title, roles = state["title"], state["roles"]
        by_id = {role["id"]: role for role in roles}
        chapters = book.get("chapters")
        if not isinstance(chapters, list) or not 1 <= len(chapters) <= 10000:
            _fail("章节数量无效")
        clean, ids, total_lines = [], set(), 0
        for chapter in chapters:
            result = ScriptPack.chapter(state, chapter)
            if result["id"] in ids:
                _fail("章节编号重复")
            ids.add(result["id"])
            total_lines += len(result["lines"])
            if total_lines > TOTAL_LINE_LIMIT:
                _fail("整部作品逐句台本数量超限")
            clean.append(result)
        voices = value.get("voices")
        if not isinstance(voices, list) or len(voices) > DESKTOP_MAX_ROLES:
            _fail("声线清单无效")
        voice_ids, records = set(), []
        for voice in voices:
            if (not isinstance(voice, dict) or not isinstance(voice.get("roleId"), str) or
                    voice["roleId"] not in by_id):
                _fail("声线引用未知角色")
            identity, _ = engine._identity(by_id[voice["roleId"]])
            if voice.get("identity") != identity or identity in voice_ids:
                _fail("声线与角色设定不匹配或声线重复")
            voice_ids.add(identity)
            sha = voice.get("sha256")
            if not isinstance(sha, str) or not HEX.fullmatch(sha) or voice.get("file") != f"voices/{identity}.wav":
                _fail("无效的声线指纹或文件名")
            transcript = text(voice.get("text"), "anchor transcript", 1000, False)
            if transcript != transcript.strip() or not engine._has_speech(transcript):
                _fail("声线必须包含准确参考文本")
            records.append({"roleId": voice["roleId"], "identity": identity, "sha256": sha,
                            "text": transcript, "file": voice["file"]})
        return {"id": book["id"], "title": title, "model": "qwen3", "roles": roles, "chapters": clean}, records

    def install(self, destination, key, write_json):
        """Caller owns an empty destination and removes it on every failed import."""
        # Only the allocated work ID changes. Nested chapters remain immutable;
        # duplicating a full-book line graph needlessly doubles peak import RAM.
        book = dict(self.book, id=key)
        write_json(destination / "library-book.json", book)
        for voice in self.voices:
            folder = destination / "voice-anchors" / voice["identity"]
            folder.mkdir(parents=True)
            filename = uuid.uuid4().hex + ".wav"
            with (folder / filename).open("xb") as audio:
                audio.write(voice["audio"])
                audio.flush()
                os.fsync(audio.fileno())
            write_json(folder / "anchor.json", {"version": 1, "identity": voice["identity"],
                       "audio": filename, "sha256": voice["sha256"], "text": voice["text"]})
            write_json(folder / "qwen3.json", {"version": 1, "sha256": voice["sha256"]})
