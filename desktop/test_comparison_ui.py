"""Focused browser regression for model downloads and comparison listening."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "studio/web"


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            body = (WEB / "index.html").read_text(encoding="utf-8")
            body = body.replace('<html lang="zh-CN">', '<html lang="zh-CN" data-desktop>')
            body = body.replace('</head>', '<link rel="stylesheet" href="/desktop/desktop.css"></head>')
            encoded = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            return
        target = ROOT / "desktop/web" / path.removeprefix("/desktop/") if path.startswith("/desktop/") else WEB / path.lstrip("/")
        if not target.is_file():
            self.send_error(404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(str(target)))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_comparison_and_optional_model_ui():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    role = {"id": "narrator", "name": "旁白", "voice": "清楚自然", "traits": "克制", "gender": "男",
            "speed": 1, "gain": 0, "pause": 200, "seed": 7, "color": "#7160c7"}
    state = {"rev": 1, "title": "对比试听测试", "chapter": "当前第一章", "chapterId": "ch-1", "libraryId": "book-a",
             "model": "qwen3", "roles": [role], "lines": [{"id": "line-1", "role": "narrator", "text": "当前编辑正文。", "direction": ""}],
             "models": [{"id": "qwen3", "label": "Qwen3-TTS", "available": True},
                        {"id": "indextts2", "label": "IndexTTS2", "available": True},
                        {"id": "indextts25", "label": "IndexTTS2.5", "available": False},
                        {"id": "cosyvoice3", "label": "CosyVoice3", "available": True}], "jobs": [], "preview": None}
    anchors = {"bookId": "book-a", "chapterId": "ls-0390", "chapter": "第390章", "signature": "sig-current", "lines": [
        {"id": "ls390-249", "roleId": "liuyumei", "roleName": "柳玉梅", "text": "我来替你守着。", "direction": "压低声音", "label": "柳玉梅", "ready": True},
        {"id": "ls390-240", "roleId": "lizhuiyuan", "roleName": "李追远", "text": "现在不能回头。", "direction": "自语", "label": "危局自语", "ready": True},
        {"id": "ls390-044", "roleId": "narrator", "roleName": "旁白", "text": "刀光从门边掠过。", "direction": "交锋", "label": "男旁白交锋", "ready": True}]}
    status = {"models": {"phase": "ready", "ready": True, "progress": 1, "downloaded_bytes": 1_000_000,
                         "total_bytes": 1_000_000, "files": []},
              "optionalModels": {
                  "indextts2": {"ready": True, "phase": "ready", "message": "", "total": 200, "done": 200},
                  "indextts25": {"ready": False, "phase": "missing", "message": "", "total": 300, "done": 0},
                  "cosyvoice3": {"ready": True, "phase": "ready", "message": "", "total": 400, "done": 400}},
              "device": "auto", "workdir": "C:\\Test", "active": "book-a", "books": [{"id": "book-a", "title": "对比试听测试"}],
              "activeBook": {"id": "book-a", "title": "对比试听测试", "totalChapters": 2, "completedChapters": 0, "pendingChapters": 2},
              "busy": False, "batch": {"bookId": "book-a", "phase": "idle", "active": False, "total": 2}, "comparison": None}
    requests = []
    api_requests = []

    def route_api(route):
        request = route.request
        path = request.url.removeprefix(origin).split("?", 1)[0]
        api_requests.append((request.method, path))
        if path == "/api/state" and request.method == "GET":
            route.fulfill(json=state)
        elif path == "/api/state" and request.method == "PUT":
            state.update(request.post_data_json)
            state["rev"] += 1
            route.fulfill(json=state)
        elif path == "/api/library":
            route.fulfill(json={"id": "book-a", "title": "对比试听测试", "activeChapterId": "ch-1",
                                "chapters": [{"id": "ch-1", "name": "第一章", "chapterNumber": 1, "charCount": 20, "audioStatus": "ungenerated"},
                                             {"id": "ch-2", "name": "第二章", "chapterNumber": 2, "charCount": 30, "audioStatus": "ungenerated"}]})
        elif path == "/api/jobs":
            route.fulfill(json={"jobs": []})
        else:
            route.fulfill(status=404, json={"error": "unexpected API"})

    def route_desktop(route):
        request = route.request
        path = request.url.removeprefix(origin).split("?", 1)[0]
        if request.method == "GET" and path == "/desktop/status":
            route.fulfill(json=status)
        elif request.method == "GET" and path == "/desktop/comparison":
            route.fulfill(json=anchors)
        elif request.method == "POST":
            body = request.post_data_json or {}
            requests.append((path, body))
            if path in ("/desktop/models/start", "/desktop/models/cancel"):
                model = body.get("model")
                assert model in ("indextts2", "indextts25", "cosyvoice3")
                status["optionalModels"][model].update(ready=False, phase="downloading" if path.endswith("start") else "cancelled", done=100)
                route.fulfill(json=status)
            elif path == "/desktop/comparison/start":
                assert body == {"bookId": "book-a", "models": ["qwen3", "indextts2"]}
                assert request.headers.get("x-airead-book") == "book-a"
                status["comparison"] = {"bookId": "book-a", "chapterId": "ls-0390", "signature": "sig-current", "phase": "done",
                                        "message": "试听已完成", "runs": [
                    {"lineId": line["id"], "model": model, "status": "done", "url": f"/audio/{line['id']}-{model}.mp3"}
                    for line in anchors["lines"] for model in body["models"]]}
                route.fulfill(json=status)
            else:
                route.fulfill(status=404, json={"error": "unexpected desktop action"})
        else:
            route.continue_()

    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1200, "height": 1100})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/**", route_api)
            page.route("**/desktop/**", route_desktop)
            page.goto(origin)
            page.wait_for_timeout(500)
            if not page.locator("#desktop-comparison").count():
                raise AssertionError(f"desktop overlay missing; page errors: {errors}; script loaded: {page.locator('body').inner_text()[:300]}")
            expect(page.locator("#desktop-comparison")).to_be_visible()
            expect(page.locator("#desktop-comparison-lines .desktop-comparison-line")).to_have_count(3)
            expect(page.locator("#desktop-comparison-chapter")).to_contain_text("第390章")
            expect(page.locator("#desktop-comparison-model-list input:checked")).to_have_count(3)
            expect(page.locator("#desktop-comparison-model-list input[value=indextts25]")).to_be_disabled()
            expect(page.locator("#model-select option[value=indextts2]")).to_be_enabled()
            page.locator("#desktop-models-open").click()
            expect(page.locator("#desktop-models")).to_be_visible()
            expect(page.locator("#desktop-optional-model-list")).to_contain_text("IndexTTS2.5")
            assert "当前编辑正文" not in page.locator("#desktop-comparison-lines").inner_text()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model")).to_have_count(3)
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="IndexTTS2.5").get_by_role("button").click()
            expect(page.locator("#desktop-optional-model-list")).to_contain_text("正在下载")
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="IndexTTS2.5").get_by_role("button").click()
            expect(page.locator("#desktop-optional-model-list")).to_contain_text("已暂停")
            assert ("/desktop/models/start", {"model": "indextts25"}) in requests
            assert ("/desktop/models/cancel", {"model": "indextts25"}) in requests
            page.locator("#desktop-models [data-desktop-close]").first.click()
            # Generate a subset. The display and audio controls stay in the
            # comparison card; no chapter navigation or playback selection is involved.
            page.locator("#desktop-comparison-model-list input[value=qwen3]").uncheck()
            page.locator("#desktop-comparison-model-list input[value=indextts2]").uncheck()
            page.locator("#desktop-comparison-model-list input[value=cosyvoice3]").uncheck()
            expect(page.locator("#desktop-comparison-start")).to_be_disabled()
            page.locator("#desktop-comparison-model-list input[value=qwen3]").check()
            page.locator("#desktop-comparison-model-list input[value=indextts2]").check()
            page.locator("#desktop-comparison-model-list input[value=indextts2]").focus()
            assert page.evaluate("document.activeElement.value") == "indextts2"
            page.locator("#desktop-comparison-start").click()
            expect(page.locator("#desktop-comparison-status")).to_contain_text("试听已完成")
            expect(page.locator("#desktop-comparison-lines audio")).to_have_count(6)
            page.evaluate("window.comparisonAudioBeforeReload = document.querySelector('#desktop-comparison-lines audio')")
            assert ("/desktop/comparison/start", {"bookId": "book-a", "models": ["qwen3", "indextts2"]}) in requests
            assert not any(path == "/api/library/open" for _, path in api_requests)
            assert state["chapterId"] == "ch-1"
            page.locator("#desktop-comparison-reload").click()
            expect(page.locator("#desktop-comparison-lines audio")).to_have_count(6)
            expect(page.locator("#desktop-comparison-status")).to_contain_text("试听已完成")
            assert page.evaluate("window.comparisonAudioBeforeReload === document.querySelector('#desktop-comparison-lines audio')")
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
