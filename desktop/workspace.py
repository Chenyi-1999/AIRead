"""Local works have independent manifests, edits, voice references and MP3s."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from studio import book_import
from studio.books.prepare_laoshiren import build as build_laoshiren
from studio.books.prepare_laoshiren_ch208 import build as build_chapter_208
from studio.server import APIError, Studio, replace_state_file
from desktop.audio_export import publish_chapter
from desktop.script_pack import ScriptPack
from desktop.storage import Storage


def write_json(path, value):
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        replace_state_file(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Workspace:
    def __init__(self, home, resources):
        self.home, self.resources = Path(home), Path(resources)
        self.home.mkdir(parents=True, exist_ok=True)
        self.storage = Storage(self.home)
        self.lock = threading.RLock()
        self.index = self.storage.paths["workspace"] / "desktop.json"
        self.index.parent.mkdir(parents=True, exist_ok=True)
        legacy = self.home / "desktop.json"
        if not self.index.exists() and legacy.is_file():
            write_json(self.index, json.loads(legacy.read_text(encoding="utf-8")))
        if self.index.is_file():
            self.config = json.loads(self.index.read_text(encoding="utf-8"))
        else:
            self.config = {"active": "draft", "books": {"draft": "自由剧本"}, "device": "auto"}
            write_json(self.index, self.config)
        from desktop.book_delete import resume_book_deletes
        resume_book_deletes(self)
        self.studio = self._open(self.config["active"])

    def directory(self, key):
        if key != "draft" and not re.fullmatch(r"[0-9a-f]{32}", key):
            raise ValueError("无效的作品编号")
        return self.storage.paths["workspace"] / key

    def _open(self, key):
        data = self.directory(key)
        os.environ.update(AIREAD_DATA=str(data), AIREAD_ROOT=str(self.resources),
                          AIREAD_DEVICE=self.config["device"])
        studio = Studio(data, self.resources, desktop_mode=True)
        studio.chapter_exporter = self._export_chapter
        return studio

    def _export_chapter(self, job, source):
        return publish_chapter(self.storage.output_directory(), job, source)[0]

    def export_finished(self):
        """Copy the latest published version of each chapter in the active book."""
        self.require_idle()
        studio = self.studio
        with studio.lock:
            if studio.book and studio.store.get("library", {}).get("activeChapterId"):
                chapters = list(studio._chapter_jobs()[1].values())
            else:
                url = (studio.store.get("preview") or {}).get("url")
                chapters = [j for j in studio.store["jobs"] if j["kind"] == "chapter"
                            and j["status"] == "done" and url and j.get("url") == url]
        if not chapters:
            raise APIError(409, "当前作品还没有已生成的整章音频。")
        root = self.storage.output_directory()
        created = 0
        repaired = []
        for job in chapters:
            if not re.fullmatch(r"[a-f0-9]{32}", job["id"]):
                raise APIError(409, "成品记录不可用，请检查生成记录。")
            source = studio.data_dir / "jobs" / job["id"] / "audio.mp3"
            path, added = publish_chapter(root, job, source)
            if job.get("outputError") or job.get("outputName") != path.name:
                repaired.append((job, path.name))
            created += int(added)
        if repaired:
            with studio.lock:
                for job, name in repaired:
                    job["outputName"] = name
                    job.pop("outputError", None)
                studio._save()
        return {"saved": created, "unchanged": len(chapters) - created}

    def busy(self):
        with self.studio.lock:
            return any(job["status"] in ("queued", "running") for job in self.studio.store["jobs"])

    def require_idle(self):
        if self.studio.story.active:
            raise APIError(409, "本书正在分析，请先到「情节制本」暂停。已完成的分段会保留。")
        if self.busy():
            raise APIError(409, "请等当前配音任务完成后再操作。")

    def set_device(self, device):
        if device not in ("auto", "cuda", "cpu"):
            raise APIError(400, "未知的计算设备")
        self.require_idle()
        config = dict(self.config, device=device)
        write_json(self.index, config)
        self.config = config
        os.environ["AIREAD_DEVICE"] = device

    def activate(self, key, title=None, initial_chapter=None, *, example=False):
        self.require_idle()
        if title is None and key not in self.config["books"]:
            raise APIError(404, "没有找到这部作品")
        if key == self.config["active"]:
            return
        old = self.studio
        new = None
        try:
            new = self._open(key)
            if new.book and not new.store["library"].get("activeChapterId"):
                first = initial_chapter or ("ls-0001" if "ls-0001" in new.book.chapters else next(iter(new.book.chapters)))
                new.open_chapter({"chapterId": first, "rev": new.store["state"]["rev"]})
            books = dict(self.config["books"])
            if title:
                books[key] = title
            config = dict(self.config, books=books, active=key)
            details = dict(self.config.get("bookDetails", {}))
            if title and key not in details:
                details[key] = {"importedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                if example:
                    details[key]["example"] = True
            config["bookDetails"] = details
            write_json(self.index, config)
        except Exception:
            os.environ["AIREAD_DATA"] = str(old.data_dir)
            if new is not None:
                new.close_worker()
            raise
        self.studio, self.config = new, config
        old.close_worker()

    def import_book(self, raw, filename):
        # HTTP, batch scheduling and direct callers share the same transaction.
        with self.lock:
            return self._import_book(raw, filename)

    def open_example(self):
        """Only the explicit example action may create a marked, editable project."""
        with self.lock:
            self.require_idle()
            for key, detail in self.config.get("bookDetails", {}).items():
                if key in self.config["books"] and detail.get("example") is True:
                    return self.activate(key)
            text = (self.resources / "desktop/examples/tide.txt").read_bytes()
            return self._import_book(text, "两下短笛.txt", example=True)

    def _import_book(self, raw, filename, *, example=False):
        self.require_idle()
        key = uuid.uuid4().hex
        pack = ScriptPack(raw) if filename.lower().endswith(".airead") else None
        if pack is not None:
            manifest = pack.book
        elif (filename.lower().endswith(".epub") and hashlib.sha256(raw).hexdigest()
                == "a8186d2fb2e4aac107b51a9838b87f929bf3cc9d0d965207dfe42d4c78d099c0"):
            manifest = build_laoshiren(io.BytesIO(raw), checked_208=build_chapter_208(io.BytesIO(raw)))
            manifest["id"] = key
        else:
            parsed = book_import.parse_book(raw, filename)
            roles = [{"id": "narrator", "name": "旁白", "gender": "男",
                      "voice": "成熟清晰的男中音，普通话自然、平稳。", "traits": "",
                      "speed": 1.0, "gain": 0, "pause": 250, "seed": 42, "color": "#69648e"}]
            manifest = {"id": key, "title": parsed["title"], "model": "qwen3", "roles": roles,
                        "chapters": [dict(ch, id=f"ch-{i + 1}") for i, ch in enumerate(parsed["chapters"])]}
        dest = self.directory(key)
        dest.mkdir(parents=True)
        try:
            if pack is not None:
                pack.install(dest, key, write_json)
            else:
                write_json(dest / "library-book.json", manifest)
            self.activate(key, manifest["title"], manifest["chapters"][0]["id"] if pack else None,
                          example=example)
        except BaseException:
            # Only this transaction's never-registered directory is disposable.
            # Existing books, even from an identical package, are never modified.
            if self.config["active"] != key:
                shutil.rmtree(dest)
            raise
