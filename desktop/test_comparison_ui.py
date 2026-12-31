"""Focused browser regression for model downloads and comparison listening."""
from http.server import SimpleHTTPRequestHandler
import json
import os
from pathlib import Path
import threading

from playwright.sync_api import sync_playwright, expect

if not __package__:  # Support running this browser fixture directly.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.local_http import LocalHTTPServer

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
    server = LocalHTTPServer(("127.0.0.1", 0), Handler)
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
    anchors = {"bookId":"book-a", "chapterId":"ch-1", "chapter":"第一章", "signature":"sig-current", "lines":[{"id":"line-1", "roleId":"narrator", "roleName":"旁白", "text":"当前编辑正文。", "ready":True}]}
    status = {"models": {"phase": "ready", "ready": True, "progress": 1, "downloaded_bytes": 1_000_000,
                         "total_bytes": 1_000_000, "files": []},
              "optionalModels": {
                  "indextts2": {"ready": True, "phase": "ready", "message": "", "total": 200, "done": 200},
                  "indextts25": {"ready": False, "phase": "missing", "message": "", "total": 300, "done": 0},
                  "cosyvoice3": {"ready": True, "phase": "ready", "message": "", "total": 400, "done": 400}},
              "device": "auto", "workdir": "C:\\Test", "active": "book-a", "books": [{"id": "book-a", "title": "对比试听测试"}, {"id":"book-b","title":"可删除台本"}],
              "activeBook": {"id": "book-a", "title": "对比试听测试", "totalChapters": 2, "completedChapters": 0, "pendingChapters": 2},
              "busy": False, "batch": {"bookId": "book-a", "phase": "idle", "active": False, "total": 2}, "comparison": None}
    status["models"].update(ready=False,phase="missing")
    status["storage"] = {"paths": {"workspace":"D:/Books", "models":"D:/Models", "browser":"D:/Browser", "logs":"D:/Logs"}, "pendingPaths": None, "pendingRestart": False}
    cast = {"bookId":"book-a","active":False,"phase":"idle","candidates":[],"adoptions":{},"history":[]}
    cast_roles = [{"id":"narrator","name":"旁白","text":"当前编辑正文。","chapterId":"ch-1","lineId":"line-1","referenceUrl":"/reference.wav","referenceId":None,"signature":"role-signature"}]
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
        elif request.method == "GET" and path == "/desktop/voice-cast":
            route.fulfill(json=cast)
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
                assert body == {"bookId": "book-a", "models": ["cosyvoice3"], "chapterId":"ch-1", "lineIds":["line-1"]}
                assert request.headers.get("x-airead-book") == "book-a"
                status["comparison"] = {"bookId": "book-a", "chapterId": "ch-1", "lineIds":["line-1"], "signature": "sig-current", "phase": "done",
                                        "message": "试听已完成", "runs": [
                    {"lineId": line["id"], "model": model, "status": "done", "url": f"/audio/{line['id']}-{model}.mp3"}
                    for line in anchors["lines"] for model in body["models"]]}
                route.fulfill(json=status)
            elif path == "/desktop/voice-cast/select":
                route.fulfill(json={**cast,"roles":cast_roles})
            elif path == "/desktop/voice-cast/start":
                assert body["roleIds"] == ["narrator"]
                assert body["model"] == "cosyvoice3"
                cast.update(phase="done",candidates=[{"id":"candidate-one","roleId":"narrator","roleName":"旁白","model":"cosyvoice3","status":"done","url":"/candidate.wav","chapterId":"ch-1","lineId":"line-1","referenceId":None,"signature":"role-signature"}])
                route.fulfill(json=cast)
            elif path == "/desktop/voice-cast/adopt":
                assert body["candidateIds"] == ["candidate-one"]
                cast["adoptions"]["narrator"] = {"candidateId":"candidate-one","model":"cosyvoice3"}
                route.fulfill(json=cast)
            elif path == "/desktop/voice-cast/rollback":
                cast["adoptions"] = {}
                route.fulfill(json=cast)
            elif path == "/desktop/voice-cast/reference":
                assert body["design"] == "清楚的成年旁白"
                route.fulfill(json={"referenceId":"reference-one","roleId":"narrator","text":"参考句"})
            elif path == "/desktop/batch/recast":
                assert body["roleIds"] == ["narrator"]
                route.fulfill(json=status)
            elif path == "/desktop/storage/pick":
                route.fulfill(json={"path":"D:/CustomModels"})
            elif path == "/desktop/storage":
                status["storage"].update(pendingPaths=body["paths"],pendingRestart=True)
                route.fulfill(json=status)
            elif path == "/desktop/books/delete":
                assert body == {"bookId":"book-b","confirmTitle":"可删除台本"}
                status["books"] = [book for book in status["books"] if book["id"] != "book-b"]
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
            page.locator("#desktop-comparison").wait_for(timeout=20000)
            if not page.locator("#desktop-comparison").count():
                raise AssertionError(f"desktop overlay missing; page errors: {errors}; notice: {page.locator('#notice-text').inner_text()}")
            expect(page.locator("#desktop-comparison")).to_be_visible()
            expect(page.locator("#desktop-comparison-start")).to_be_disabled()
            expect(page.locator("#desktop-comparison-model-list")).to_have_count(0)
            page.locator("#desktop-models-open").click()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model")).to_have_count(5)
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="IndexTTS2.5").get_by_role("button").click()
            expect(page.locator("#desktop-optional-model-list")).to_contain_text("正在下载")
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="IndexTTS2.5").get_by_role("button").click()
            expect(page.locator("#desktop-optional-model-list")).to_contain_text("已暂停")
            page.locator("#desktop-models [data-desktop-close]").first.click()
            page.locator("#model-select").select_option("cosyvoice3")
            page.locator(".line-text").first.focus()
            expect(page.locator("#desktop-comparison-chapter")).to_contain_text("CosyVoice3")
            page.locator("#desktop-comparison-start").click()
            expect(page.locator("#desktop-comparison-lines audio")).to_have_count(1)
            assert ("/desktop/comparison/start", {"bookId":"book-a", "models":["cosyvoice3"], "chapterId":"ch-1", "lineIds":["line-1"]}) in requests
            assert not any(path == "/api/library/open" for _, path in api_requests)
            page.locator("#desktop-storage-open").click()
            expect(page.locator("#desktop-path-models")).to_have_value("D:/Models")
            page.locator('[data-pick-path="models"]').click()
            expect(page.locator("#desktop-path-models")).to_have_value("D:/CustomModels")
            page.locator("#desktop-storage-save").click()
            expect(page.locator("#desktop-storage-pending")).to_contain_text("重新启动")
            assert status["storage"]["pendingPaths"]["models"] == "D:/CustomModels"
            page.locator("#desktop-storage [data-desktop-close]").first.click()
            page.locator("#desktop-books-open").click()
            page.locator('.desktop-book-list li').filter(has_text="可删除台本").get_by_role("button", name="删除作品《可删除台本》").click()
            expect(page.locator("#confirm-message")).to_contain_text("台本、人物参考音")
            page.locator("#confirm-yes").click()
            expect(page.locator('.desktop-book-list')).not_to_contain_text("可删除台本")
            page.locator("#desktop-books [data-desktop-close]").first.click()
            page.locator('[data-view="roles"]').click()
            expect(page.locator('#desktop-cast')).to_be_hidden()
            page.locator('#cast-studio-open').click()
            page.locator('#cast-refresh').click()
            expect(page.locator('.desktop-cast-role')).to_have_count(1)
            page.locator('[data-sample]').click()
            assert any(path == '/desktop/voice-cast/select' and body.get('samples') == {'narrator':{'chapterId':'ch-1','lineId':'line-1'}} for path,body in requests)
            page.locator('#cast-start').click()
            expect(page.locator('.desktop-cast-audio audio')).to_have_count(2)
            page.locator('#cast-model').select_option('indextts2')
            expect(page.locator('[data-adopt]')).to_be_disabled()
            expect(page.locator('#cast-adopt-all')).to_be_disabled()
            page.locator('#cast-model').select_option('cosyvoice3')
            page.locator('#cast-missing').uncheck()
            page.locator('#cast-refresh').click()
            expect(page.locator('[data-adopt]')).to_be_enabled()
            page.locator('[data-adopt]').click()
            expect(page.locator('.desktop-cast-role-heading')).to_contain_text('已采用候选')
            page.locator('[data-rollback]').click()
            expect(page.locator('[data-rollback]')).to_be_disabled()
            page.locator('summary').filter(has_text='重新选角').click()
            page.locator('[data-reference-design]').fill('清楚的成年旁白')
            page.locator('[data-reference-save]').click()
            expect(page.locator('#cast-status')).to_contain_text('已调整')
            expect(page.locator('[data-adopt]')).to_be_disabled()
            expect(page.locator('#cast-adopt-all')).to_be_disabled()
            page.locator('#cast-refresh').click()
            expect(page.locator('[data-adopt]')).to_be_disabled()
            expect(page.locator('#cast-adopt-all')).to_be_disabled()
            assert any(path == '/desktop/voice-cast/select' and body.get('referenceIds') == {'narrator':'reference-one'} for path,body in requests)
            page.locator('#cast-recast').click()
            page.locator('#confirm-yes').click()
            page.wait_for_timeout(300)
            assert ('/desktop/batch/recast', {'bookId':'book-a','roleIds':['narrator'],'chapterRange':None}) in requests
            page.set_viewport_size({"width":390,"height":844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            artifacts = Path(os.environ.get("AIREAD_UI_ARTIFACTS") or Path('D:/A_GPT/AIRead-Desktop-QA/unified-workbench-ui'))
            artifacts.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(artifacts/'roles-mobile.png'),full_page=True)
            page.set_viewport_size({"width":1440,"height":1000})
            page.screenshot(path=str(artifacts/'roles-desktop.png'),full_page=True)
            page.locator('[data-view="script"]').click()
            page.screenshot(path=str(artifacts/'script-desktop.png'),full_page=True)
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
