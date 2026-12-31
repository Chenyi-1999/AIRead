"""Window and private loopback transport for 声间."""
from __future__ import annotations

import ctypes
import json
import logging
import multiprocessing
import os
from contextlib import nullcontext
from http.cookies import SimpleCookie
from pathlib import Path
import secrets
import sys
import threading
from urllib.parse import parse_qs, unquote, urlsplit

from desktop.batch import DesktopBatch
from desktop.comparison import Comparison, MODELS
from desktop.cast_reference import prepare_reference
from desktop.voice_cast import VoiceCast
from desktop.model_manager import Models
from desktop.optional_models import OptionalModels
from desktop.reader import ReaderAssets, ReaderProfile, MODEL_ID as READER_ID
from desktop import proof
from desktop.script_pack import PACK_LIMIT
from desktop.script_export import export_script
from desktop.workspace import Workspace
from desktop.storage import Storage
from desktop.story_settings import local_settings
from desktop.book_delete import delete_book, pending_book_deletes
from studio.server import APIError, Handler, IMPORT_LIMIT, Server, single_instance
from studio.story_provider import Profiles, StoryError
from studio.device_policy import inspect_machine, recommendations


RESOURCES = Path(__file__).resolve().parent.parent


class DesktopHandler(Handler):
    def _dispatch(self):
        service = self.server
        try:
            parsed = urlsplit(self.path)
            if parsed.scheme or parsed.netloc:
                raise APIError(400, "请使用工作室内的请求地址。")
            path = unquote(parsed.path, errors="strict")
            if self.headers.get("Host") != service.netloc:
                raise APIError(403, "无效的本机地址")
            if self.command == "GET" and path.startswith("/session/"):
                if not secrets.compare_digest(path[len("/session/"):], service.secret):
                    raise APIError(403, "无效的工作室会话")
                self.send_response(303)
                self.send_header("Set-Cookie", f"{service.cookie}={service.secret}; Path=/; HttpOnly; SameSite=Strict")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Location", "/")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            cookies = SimpleCookie()
            cookies.load(self.headers.get("Cookie", ""))
            token = cookies.get(service.cookie)
            if not token or not secrets.compare_digest(token.value, service.secret):
                raise APIError(403, "请从声间桌面窗口打开工作室。")
            if path in ("/", "/index.html") and self.command in ("GET", "HEAD"):
                body = service.index_html
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                return
            if path in ("/desktop/desktop.js", "/desktop/cast.js", "/desktop/script-export.js",
                        "/desktop/desktop.css") and self.command in ("GET", "HEAD"):
                root = RESOURCES / "desktop" / "web"
                name = path.rsplit("/", 1)[1]
                return self._file(root / name, "text/css" if name.endswith(".css") else "text/javascript", root)
            work = service.workspace
            if self.command == "GET" and path == "/desktop/device-info":
                machine = inspect_machine(refresh=True)
                with work.lock:
                    selection = work.config["device"]
                return self._json(dict(recommendations(machine, selection),
                                       proofAvailable=bool(proof.executable())))
            if self.command == "POST" and path == "/desktop/books/export":
                self._origin()
                data = self._payload(16384)
                with work.lock:
                    if self.headers.get("X-AIRead-Book") != work.config["active"]:
                        raise APIError(409, "作品已切换，请重新选择要导出的台本。")
                    source = work.studio
                if not service.export_lock.acquire(blocking=False):
                    raise APIError(409, "正在导出台本，请稍后再试。")
                try:
                    package, count, lines = export_script(source, data)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", 'attachment; filename="script.airead"')
                    self.send_header("Content-Length", str(len(package)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("X-AIRead-Chapters", str(count))
                    self.send_header("X-AIRead-Lines", str(lines))
                    self.end_headers()
                    self.wfile.write(package)
                finally:
                    service.export_lock.release()
                return
            if self.command == "POST" and path == "/desktop/proof":
                self._origin()
                data = self._payload(16384)
                with work.lock:
                    if self.headers.get("X-AIRead-Book") != work.config["active"]:
                        raise APIError(409, "作品已切换，请重新选择要校听的台词。")
                # Only the submitted plain text goes to the system reader.
                # No I/O in the book, no render job, no workspace lock held.
                reading = proof.synthesize(data)
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(reading.audio)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-AIRead-Ends-Ms", ",".join(str(n) for n in reading.ends))
                self.send_header("Content-Language", reading.language)
                self.end_headers()
                self.wfile.write(reading.audio)
                return
            # Probes and provider model listings never use a book. Waiting
            # for a network service must not lock editing or playback.
            if self.command == "POST" and path in ("/api/story/check", "/api/story/models"):
                return super()._dispatch()
            if self.command == "POST" and path in ("/api/story/outline", "/api/story/arc-plan", "/api/story/arc-suggest"):
                self._origin()
                with work.lock:
                    if self.headers.get("X-AIRead-Book") != work.config["active"]:
                        raise APIError(409, "作品已切换，请重新打开当前作品。")
                    source = work.studio
                # Never block book navigation on an index scan or a provider.
                return self._story(path, parsed.query, source)
            # Switching books and starting jobs share the same active Studio.
            # Avoid holding this lock while serving a potentially large MP3.
            with (work.lock if path.startswith(("/desktop/", "/api/")) else nullcontext()):
                expected_book = self.headers.get("X-AIRead-Book")
                if (self.command in ("POST", "PUT") and expected_book is not None
                        and path.startswith(("/desktop/", "/api/"))
                        and expected_book != work.config["active"]):
                    raise APIError(409, "作品已切换，请重新载入当前作品后再操作。")
                if self.command == "POST" and service.voice_cast.active and path not in (
                    "/desktop/voice-cast/select", "/desktop/voice-cast/stop", "/desktop/open-folder",
                    "/desktop/models/start", "/desktop/models/cancel", "/desktop/reader/cancel", "/api/story/pause",
                    "/api/story/draft",
                ):
                    raise APIError(409, "人物正在试配，请暂停并等待当前台词完成。")
                if (self.command == "POST" and service.reader.active and not work.studio.story.active
                        and path in ("/api/jobs", "/api/story/audition", "/api/voice-review/prepare", "/desktop/batch/start",
                                     "/desktop/comparison/start", "/desktop/voice-cast/start")):
                    raise APIError(409, "正在测试本机情节模型，请在测试完成后配音。")
                if (self.command == "POST" and path in ("/api/story/apply", "/api/story/undo")
                        and (service.comparison.active or service.batch.active)):
                    raise APIError(409, "请先暂停配音或试听，完成后再采用台本。")
                if (self.command == "POST" and service.batch.active and path in
                        ("/api/jobs", "/api/story/audition", "/api/voice-review/prepare", "/desktop/books/import",
                         "/desktop/books/example", "/desktop/books/open", "/desktop/device")):
                    raise APIError(409, "当前正在连续配音，请等本章完成并停止后再操作。")
                if (service.comparison.active and self.command == "POST" and path in
                        ("/api/jobs", "/api/story/audition", "/api/voice-review/prepare", "/desktop/batch/start", "/desktop/books/import",
                         "/desktop/books/example", "/desktop/books/open", "/desktop/device")):
                    raise APIError(409, "请先暂停试听对比，并等待当前片段完成。")
                if not path.startswith("/desktop/"):
                    if self.command == "POST" and path == "/api/jobs":
                        self._origin()
                        args = self._payload()
                        if not isinstance(args, dict):
                            raise APIError(400, "参数格式不正确")
                        if "generationModel" in args:
                            model = work.studio.validate_generation_model(args["generationModel"])
                            if model != "script" and not service.model_ready(model):
                                raise APIError(409, "请先在「本地模型」下载并校验所选模型。")
                        if "modelOverride" in args and not service.model_ready(args["modelOverride"]):
                            raise APIError(409, "请先在「本地模型」下载并校验所选模型。")
                        return self._json(work.studio.create_job(args), 202)
                    return super()._dispatch()
                if self.command == "GET" and path == "/desktop/status":
                    return self._json(service.status())
                if self.command == "GET" and path == "/desktop/voice-cast":
                    return self._json(service.voice_cast.status())
                if self.command == "GET" and path == "/desktop/comparison":
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if "lineIds" in query or "chapterId" in query:
                        ids = query.get("lineIds", [""])
                        line_ids = ids[0].split(",") if len(ids) == 1 else ids
                        return self._json(service.comparison.selection(query.get("chapterId", [""])[0], line_ids))
                    return self._json(service.comparison.selection())
                if self.command != "POST":
                    raise APIError(405, "不支持此操作")
                self._origin()
                if path == "/desktop/books/import":
                    filename = parse_qs(urlsplit(self.path).query).get("name", [""])[0]
                    if not filename or len(filename) > 255:
                        raise APIError(400, "缺少有效书稿文件名")
                    raw = self._body(PACK_LIMIT if filename.lower().endswith(".airead") else IMPORT_LIMIT)
                    work.import_book(raw, filename)
                    service.studio = work.studio
                else:
                    args = self._payload(13 * 1024 * 1024) if path == "/desktop/voice-cast/reference" else self._payload()
                    if not isinstance(args, dict):
                        raise APIError(400, "参数格式不正确")
                    if path.startswith("/desktop/voice-cast/"):
                        action = path.rsplit("/", 1)[1]
                        cast = service.voice_cast
                        book = args.get("bookId")
                        if action != "select" and action != "stop" and (service.batch.active or service.comparison.active or work.busy()):
                            raise APIError(409, "请等待正在进行的配音或试听完成。")
                        if action == "reference":
                            return self._json(prepare_reference(work, args))
                        if action in ("select", "start"):
                            options = dict(chapter_range=args.get("chapterRange"), role_ids=args.get("roleIds"),
                                           only_missing=args.get("onlyMissing", True), samples=args.get("samples"),
                                           reference_ids=args.get("referenceIds"), model=args.get("model"),
                                           role_models=args.get("roleModels"))
                            if not isinstance(options["only_missing"], bool):
                                raise APIError(400, "无效的补配选项。")
                            if action == "select":
                                return self._json(cast.selection(book, **options))
                            cast.start(book, **options)
                        elif action == "adopt":
                            cast.adopt(book, args.get("candidateIds"))
                        elif action == "rollback":
                            cast.rollback(book, args.get("roleId"), args.get("versionId", "original"))
                        elif action == "resume":
                            cast.resume(book)
                        elif action == "stop":
                            cast.stop(book)
                        else:
                            raise APIError(404, "未知的角色操作")
                        return self._json(cast.status())
                    if path == "/desktop/batch/recast":
                        if service.comparison.active or service.batch.active:
                            raise APIError(409, "请先停止已有试听或配音。")
                        service.batch.recast(args.get("bookId"), args.get("roleIds"), args.get("chapterRange"),
                                             generation_model=args.get("generationModel", "script"))
                        return self._json(service.status())
                    if path == "/desktop/storage/pick":
                        window = getattr(service, "window", None)
                        if window is None:
                            raise APIError(409, "请从桌面窗口选择文件夹，也可直接填写路径。")
                        import webview
                        selected = window.create_file_dialog(webview.FileDialog.FOLDER,
                                                             directory=args.get("current") or "")
                        return self._json({"path": selected[0] if selected else None})
                    elif path == "/desktop/storage":
                        work.require_idle()
                        paths = args.get("paths")
                        output_only = (isinstance(args.get("outputDir"), str)
                                       and paths == (work.storage.pending or work.storage.status()["paths"]))
                        if not output_only and (service.batch.active or service.comparison.active
                                or any(getattr(m, "_thread", None) and m._thread.is_alive()
                                       for m in (service.models, service.optional_models, service.reader.assets))
                                or service.reader.active):
                            raise APIError(409, "请等待配音和模型下载校验完成后再修改目录。")
                        work.storage.schedule(paths, output=args.get("outputDir"))
                    elif path == "/desktop/output/open":
                        folder = work.storage.output_directory()
                        folder.mkdir(parents=True, exist_ok=True)
                        os.startfile(folder)
                    elif path == "/desktop/output/export":
                        if args.get("bookId") != work.config["active"]:
                            raise APIError(409, "作品已切换，请重新打开存储设置。")
                        if service.batch.active or service.comparison.active:
                            raise APIError(409, "请等待当前配音结束后再导出。")
                        return self._json(dict(service.status(), outputResult=work.export_finished()))
                    elif path == "/desktop/books/delete":
                        try:
                            delete_book(work, args.get("bookId"), args.get("confirmTitle"),
                                        batch=service.batch, comparison=service.comparison)
                        finally:
                            service.studio = work.studio
                    elif path == "/desktop/device":
                        work.set_device(args.get("device"))
                    elif path in ("/desktop/reader/start", "/desktop/reader/cancel"):
                        if path.endswith("/cancel"):
                            service.reader.assets.cancel()
                        else:
                            if args.get("confirmDownload") is not True:
                                raise APIError(400, "请先确认情节模型的下载大小和来源。")
                            if service.reader.active or work.storage.status().get("pendingRestart"):
                                raise APIError(409, "请等待本机分析结束或重启应用完成目录切换。")
                            service.reader.assets.start(READER_ID)
                    elif path == "/desktop/models/prioritize":
                        service.optional_models.prioritize(args.get("model"))
                    elif path in ("/desktop/models/start", "/desktop/models/cancel"):
                        model = args.get("model", "qwen3")
                        if model not in MODELS:
                            raise APIError(400, "未知模型")
                        manager = service.models if model == "qwen3" else service.optional_models
                        action = manager.start if path.endswith("/start") else manager.cancel
                        result = action() if model == "qwen3" else action(model)
                        if result is False and path.endswith("/start") and model != "qwen3":
                            phase = manager.status()[model]["phase"]
                            if phase not in ("downloading", "verifying", "extracting", "checking", "ready"):
                                raise APIError(409, "本地模型正在校验或安装，请稍后再开始下载。")
                    elif path == "/desktop/comparison/start":
                        if service.batch.active:
                            raise APIError(409, "请先暂停整书配音，再开始对比。")
                        selection = {}
                        if "chapterId" in args or "lineIds" in args:
                            if not isinstance(args.get("lineIds"), list):
                                raise APIError(400, "请选择要试听的台词。")
                            selection = {"chapter_id": args.get("chapterId"), "line_ids": args["lineIds"]}
                        service.comparison.start(args.get("bookId"), args.get("models"), **selection)
                    elif path == "/desktop/comparison/stop":
                        service.comparison.stop(args.get("bookId"))
                    elif path == "/desktop/batch/start":
                        # Absence resumes the checkpoint; JSON null means all chapters.
                        selection = {"chapter_range": args["chapterRange"]} if "chapterRange" in args else {}
                        if "generationModel" in args:
                            selection["generation_model"] = args["generationModel"]
                        service.batch.start(args.get("bookId"), **selection)
                    elif path == "/desktop/batch/stop":
                        service.batch.stop(args.get("bookId"))
                    elif path == "/desktop/open-folder":
                        os.startfile(work.studio.data_dir)
                    elif path == "/desktop/books/open":
                        work.activate(args.get("id"))
                        service.studio = work.studio
                    elif path == "/desktop/books/example":
                        if args.get("bookId") != work.config["active"]:
                            raise APIError(409, "当前作品已切换，请重新载入书库。")
                        work.open_example()
                        service.studio = work.studio
                    else:
                        raise APIError(404, "未知操作")
                return self._json(service.status())
        except (APIError, StoryError) as exc:
            self.close_connection = True
            self._json({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except (TypeError, ValueError, OSError, RuntimeError) as exc:
            self.close_connection = True
            self._json({"error": str(exc)}, 400)


class DesktopServer(Server):
    def __init__(self, work, models, port=0, *, optional_models=None, reader=None):
        self.workspace, self.models = work, models
        self.export_lock = threading.Lock()
        self.optional_models = optional_models if optional_models is not None else OptionalModels(
            getattr(models, "directory", work.home / "models"))
        self.reader = reader or ReaderProfile(ReaderAssets(getattr(models, "directory", work.home / "models")))
        if isinstance(self.reader, ReaderProfile):
            self.reader.voice_busy = self._voice_busy
        self.comparison = Comparison(work, self.model_ready)
        self.voice_cast = VoiceCast(work, self.model_ready)
        self.batch = DesktopBatch(work, models, model_ready=self.model_ready)
        self.secret = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), work.studio, handler_class=DesktopHandler,
                         profiles=Profiles(desktop=True, reader=self.reader, settings=local_settings(work.home)))
        self.netloc = "127.0.0.1:%d" % self.server_port
        self.cookie = "airead_%d" % self.server_port
        html = (self.web_root / "index.html").read_text(encoding="utf-8")
        html = html.replace('<html lang="zh-CN">', '<html lang="zh-CN" data-desktop>')
        html = html.replace("</head>", '<link rel="stylesheet" href="/desktop/desktop.css"/></head>')
        self.index_html = html.encode("utf-8")

    def server_close(self):
        self.reader.close()
        super().server_close()

    def _voice_busy(self):
        with self.workspace.lock:
            return self.voice_cast.active or self.comparison.active or self.batch.active or self.workspace.busy()

    def model_ready(self, model):
        if model == "qwen3":
            return self.models.status()["ready"]
        if model not in MODELS:
            return False
        return self.optional_models.status().get(model, {}).get("ready", False)

    def status(self):
        work = self.workspace
        last_device = work.studio.desktop_renderer.last_device
        books = []
        for book_id, title in work.config["books"].items():
            resume = self.batch.record(book_id)
            detail = work.config.get("bookDetails", {}).get(book_id, {})
            books.append({"id": book_id, "title": title, "active": book_id == work.config["active"],
                          "shortId": book_id[:8] if book_id != "draft" else "draft",
                          "importedAt": detail.get("importedAt", ""), "example": bool(detail.get("example")),
                          "batch": resume})
        return {"storage": work.storage.status(), "pendingBookDeletes": pending_book_deletes(work),
                "models": self.models.status(), "optionalModels": self.optional_models.status(),
                "storyReader": dict(self.reader.assets.status()[READER_ID], active=self.reader.active),
                "comparison": self.comparison.status(), "workdir": str(work.studio.data_dir),
                "device": work.config["device"], "lastDevice": last_device, "active": work.config["active"],
                "deviceNote": getattr(work.studio.desktop_renderer, "device_note", ""),
                "books": books, "activeBook": self.batch.book_summary(),
                "batch": self.batch.status(), "voiceCastActive": self.voice_cast.active,
                "storyActive": work.studio.story.active,
                "busy": self.voice_cast.active or self.comparison.active or self.batch.active or work.busy()}


def start():
    import webview

    home = Path(os.environ.get("AIREAD_DESKTOP_HOME") or Path(os.environ["LOCALAPPDATA"]) / "AIReadStudio").resolve()
    home.mkdir(parents=True, exist_ok=True)
    os.environ["AIREAD_DESKTOP"] = "1"
    os.environ.setdefault("AIREAD_RUNTIME", str(RESOURCES / "desktop" / "runtime" / "payload" / "qwen"))
    os.environ.setdefault("AIREAD_FFMPEG", str(RESOURCES / "desktop" / "media" / "ffmpeg.exe"))
    storage = Storage(home)
    with single_instance(home), storage.locked():
        storage.preserve_legacy_log()
        storage.try_apply_pending()
        storage.paths["logs"].mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=storage.paths["logs"] / "desktop.log", encoding="utf-8", level=logging.INFO)
        os.environ["AIREAD_MODELS"] = str(storage.paths["models"])
        work = Workspace(home, RESOURCES)
        work.storage.error = storage.error
        models = Models(Path(os.environ["AIREAD_MODELS"]))
        # Reuse a loopback port to retain the web editor's per-origin drafts.
        portfile = home / "window-port"
        try:
            port = int(portfile.read_text(encoding="ascii"))
            if not 1024 <= port <= 65535:
                raise ValueError("invalid port")
            service = DesktopServer(work, models, port)
        except (OSError, ValueError):
            service = DesktopServer(work, models)
        os.environ.pop("AIREAD_STORY_KEY", None)
        portfile.write_text(str(service.server_port), encoding="ascii")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
            title = "声间 · 源码预览 · 独立书库" if os.environ.get("AIREAD_PREVIEW") == "1" else "声间 · 有声书工作室"
            window = webview.create_window(title,
                          f"http://{service.netloc}/session/{service.secret}", width=1370, height=890,
                          min_size=(780, 560), background_color="#f6f5f1", text_select=True)
            service.window = window

            def closing():
                if service.voice_cast.active or service.comparison.active or service.batch.active or work.busy():
                    ctypes.windll.user32.MessageBoxW(0, "配音任务正在运行。完成后可以关闭工作室。", "声间", 0x40)
                    return False
                if work.studio.story.active:
                    ctypes.windll.user32.MessageBoxW(0, "请先在「情节制本」暂停。已完成的分段会保留，重开后可继续。", "声间", 0x40)
                    return False
                return True

            window.events.closing += closing
            webview.start(gui="edgechromium", private_mode=False, storage_path=str(storage.paths["browser"]),
                          localization={"windows.fileFilter.allFiles": "所有文件"})
        finally:
            models.cancel()
            service.optional_models.cancel()
            service.shutdown()
            service.server_close()
            thread.join(timeout=3)
            if not work.busy():
                work.studio.close_worker()


def main():
    multiprocessing.freeze_support()
    try:
        start()
    except Exception as error:
        logging.exception("Desktop startup failed")
        message = str(error)
        if "already owns" in message:
            message = "声间已在运行，请切换到已打开的工作室窗口。"
        ctypes.windll.user32.MessageBoxW(0, message, "声间 · 启动提示", 0x30)
        sys.exit(1)


if __name__ == "__main__":
    main()
