"""Book-local, serial auditions using three existing chapter lines and their anchors."""
from __future__ import annotations

import copy
import hashlib
import json
import threading

from desktop.workspace import write_json
from studio.server import APIError


MODELS = ("qwen3", "indextts2", "indextts25", "cosyvoice3")
CHAPTER = "ls-0390"
SAMPLES = (("ls390-249", "ls-liuyumei", "安抚转为下令"),
           ("ls390-240", "ls-xiaoyuan", "危局中的平静自语"),
           ("ls390-044", "ls-nar", "交锋中的男旁白"))


class Comparison:
    def __init__(self, workspace, model_ready):
        self.workspace = workspace
        self.model_ready = model_ready
        self._state = None
        self._thread = None
        self._wake = threading.Event()

    def selection(self):
        with self.workspace.lock, self.workspace.studio.lock:
            studio = self.workspace.studio
            result = {"bookId": self.workspace.config["active"], "chapterId": CHAPTER,
                      "chapter": "第三百九十章", "lines": [], "signature": ""}
            if not studio.book or CHAPTER not in studio.book.chapters:
                return dict(result, reason="请打开含第 390 章的《捞尸人》台本包。")
            state, _ = studio._read_chapter(CHAPTER)
            result["chapter"] = state["chapter"]
            lines = {line["id"]: (i, line) for i, line in enumerate(state["lines"])}
            roles = {role["id"]: role for role in state["roles"]}
            evidence = []
            for line_id, expected_role, label in SAMPLES:
                if line_id not in lines:
                    return dict(result, lines=[], reason="当前版本的第 390 章缺少对比用的原台词。")
                i, line = lines[line_id]
                role = roles.get(line["role"])
                if not role or line["role"] != expected_role:
                    return dict(result, lines=[], reason="对比台词的说话人已改变，请在第 390 章核对这三句的角色。")
                voice = studio._voice_details(role, "qwen3")
                ready = bool(voice and any(char.isalnum() for char in line["text"]))
                result["lines"].append({"id": line_id, "roleId": role["id"], "roleName": role["name"],
                    "text": line["text"], "direction": line.get("direction", ""), "label": label, "ready": ready})
                evidence.append([state["lines"][max(0, i - 2):i + 3], role,
                                 [voice["referenceSha256"], voice["sampleText"]] if voice else None])
            raw = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            result["signature"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            if not all(line["ready"] for line in result["lines"]):
                result["reason"] = "三句都需要有效的台词和对应人物参考音，请核对台本或导入含声线的 .airead。"
            return result

    @property
    def active(self):
        with self.workspace.lock:
            return self._thread is not None and self._thread.is_alive()

    def _save(self):
        write_json(self.workspace.directory(self._state["bookId"]) / "comparison.json", self._state)

    def _load(self):
        book_id = self.workspace.config["active"]
        if self._state and self._state["bookId"] == book_id:
            return
        self._state = {"phase": "idle", "runs": [], "bookId": book_id, "chapterId": CHAPTER,
                       "stopRequested": False, "message": "", "signature": ""}
        path = self.workspace.directory(book_id) / "comparison.json"
        if not path.exists():
            return
        try:
            if path.stat().st_size > 131072:
                raise ValueError("file size")
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["bookId"] != book_id or saved["chapterId"] != CHAPTER or not isinstance(saved["runs"], list):
                raise ValueError("book")
            studio = self.workspace.studio
            with studio.lock:
                jobs = {job["id"]: job for job in studio.store["jobs"] if job.get("comparison")}
                for row in saved["runs"]:
                    job = jobs.get(row.get("jobId"))
                    if job and job.get("chapterId") == CHAPTER and job.get("lineId") == row["lineId"] and job.get("model") == row["model"]:
                        self._sync_row(studio, row, job)
                    elif row["status"] == "done":
                        row.update(status="error", error="上次试听文件缺失，请重新生成。")
                        row.pop("url", None)
                    if row["status"] in ("queued", "running"):
                        row.update(status="skipped", error="上次试听中断")
            if saved["phase"] == "running":
                saved.update(phase="stopped", stopRequested=False, message="上次试听中断，已保留生成完成的片段。")
            elif saved["phase"] == "done" and any(r["status"] == "error" for r in saved["runs"]):
                saved.update(phase="error", message="部分试听文件缺失，可重新生成。")
            self._state = saved
        except (ValueError, TypeError, KeyError, OSError):
            self._state.update(phase="error", message="上次对比记录无法读取，可以重新生成。")

    def status(self):
        with self.workspace.lock:
            self._load()
            return copy.deepcopy(self._state)

    def start(self, book_id, models):
        with self.workspace.lock:
            if book_id != self.workspace.config["active"]:
                raise APIError(409, "作品已切换，请重新打开试听对比。")
            if not isinstance(models, list) or not models or any(m not in MODELS for m in models) or len(set(models)) != len(models):
                raise APIError(400, "请选择要对比的模型。")
            if self.active:
                raise APIError(409, "已有试听正在生成。")
            self.workspace.require_idle()
            self._load()
            selection = self.selection()
            if selection.get("reason"):
                raise APIError(409, selection["reason"])
            for model in models:
                if not self.model_ready(model):
                    raise APIError(409, "请先在「本地模型」完成所选模型的下载与校验。")
            preserved = []
            if self._state.get("signature") == selection["signature"]:
                preserved = [r for r in self._state["runs"] if r["model"] not in models and r["status"] == "done"]
            pending = [{"lineId": line["id"], "model": model, "status": "queued"}
                       for model in models for line in selection["lines"]]
            previous = self._state
            self._state = dict(previous, phase="running", stopRequested=False, signature=selection["signature"],
                               runs=preserved + pending, message="按模型依次生成，只有一个片段占用推理设备。")
            try:
                self._save()
            except OSError:
                self._state = previous
                raise
            self._wake.clear()
            self._thread = threading.Thread(target=self._run, args=(self.workspace.studio, pending),
                                            name="desktop-comparison", daemon=True)
            try:
                self._thread.start()
            except RuntimeError:
                self._finish("error", "无法启动试听线程，可重试。")
                raise

    def stop(self, book_id):
        with self.workspace.lock:
            if book_id != self.workspace.config["active"]:
                raise APIError(409, "作品已切换。")
            if self.active:
                self._state.update(stopRequested=True, message="当前片段生成后暂停。")
                self._save()
                self._wake.set()

    @staticmethod
    def _sync_row(studio, row, job):
        state = job["status"]
        if state == "done":
            url = "/audio/" + job["id"] + ".mp3"
            output = studio.data_dir / "jobs" / job["id"] / "audio.mp3"
            if job.get("url") == url and output.is_file() and output.stat().st_size > 0:
                row.update(status="done", url=url, duration=job.get("duration"))
                return
            row.update(status="error", error="未找到有效的试听 MP3。")
        elif state == "failed":
            row.update(status="error", error=job.get("error") or "合成失败。")
        else:
            row["status"] = state
        row.pop("url", None)

    def _finish(self, phase, message):
        for row in self._state["runs"]:
            if row["status"] in ("queued", "running"):
                row.update(status="skipped", error=message)
        self._state.update(phase=phase, message=message, stopRequested=False)
        self._save()

    def _run(self, studio, pending):
        try:
            for row in pending:
                with self.workspace.lock, studio.lock:
                    if studio is not self.workspace.studio or self._state["stopRequested"]:
                        self._finish("stopped", "试听已暂停，已完成的片段可播放。")
                        return
                    if self.selection()["signature"] != self._state["signature"]:
                        self._finish("stopped", "台词、演绎或参考音已变化，请按最新台本重新生成。")
                        return
                    try:
                        ticket = studio.create_job({"kind":"line", "lineId":row["lineId"],
                            "modelOverride":row["model"], "rev":studio.store["state"]["rev"]}, target_chapter_id=CHAPTER)
                    except (APIError, ValueError, RuntimeError) as error:
                        row.update(status="error", error=str(error))
                        self._save()
                        continue
                    row["jobId"] = ticket["id"]
                    job = studio.store["jobs"][-1]
                    if job["id"] != ticket["id"]:
                        raise RuntimeError("试听任务编号不匹配。")
                    self._save()
                while True:
                    with self.workspace.lock, studio.lock:
                        self._sync_row(studio, row, job)
                        if row["status"] in ("done", "error"):
                            self._save()
                            break
                    self._wake.wait(.35)
                    self._wake.clear()
            with self.workspace.lock:
                errors = sum(row["status"] == "error" for row in pending)
                self._finish("error" if errors else "done",
                             f"{errors} 个片段生成失败，其余已完成的片段可播放。" if errors else "所选模型的三句试听已完成。")
        except Exception as error:
            with self.workspace.lock:
                self._finish("error", str(error))
