"""Loopback-only browser regression for the desktop overlay and draft safety."""
import copy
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
ARTIFACTS = Path(os.environ.get("AIREAD_UI_ARTIFACTS") or Path("D:/A_GPT/AIRead-Desktop-QA/workflow-20261115"))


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


def run():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    server = LocalHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    role = {"id": "narrator", "name": "旁白", "voice": "清楚自然", "traits": "平静",
            "gender": "男", "speed": 1, "gain": 0, "pause": 200, "seed": 42, "color": "#7160c7"}
    def state(book):
        return {"rev": 1, "title": {"first": "第一部", "second": "第二部", "imported": "导入整本书", "imported-package": "导入台本包"}.get(book, '自由剧本'), "chapter": "第一章",
                "model": "qwen3", "roles": [copy.deepcopy(role)],
                "lines": [{"id": "line-1", "role": "narrator", "text": f"{book}的原始正文。", "direction": ""}],
                "models": [{"id": "qwen3", "label": "Qwen3", "available": True},
                           {"id": "q8", "label": "旧模型", "available": False}],
                "jobs": [], "preview": None, "chapterId": "ch-1", "libraryId": book}
    status = {"models": {"phase": "missing", "ready": False, "progress": 0, "downloaded_bytes": 0,
              "total_bytes": 1000000000, "current_file": "", "error": "", "source": "本地测试源",
              "files": [{"name": "Qwen3-base.gguf", "size": 1000000000, "downloaded_bytes": 0, "verified": False}]},
              "device": "auto", "lastDevice": None, "workdir": "D:\\作品\\声间工作室",
              "active": "first", "books": [{"id": "first", "title": "第一部", "shortId": "first001"}, {"id": "second", "title": "第二部", "shortId": "second02"}], "busy": False,
              "batch": {"bookId": "first", "phase": "idle", "active": False, "total": 2}}
    current = state("first")
    completed_by_book = {"first": 0, "second": 1}
    requests, errors, navigations = [], [], []
    catalog_overrides, batches_by_book, batch_payloads = {}, {}, []
    save_conflict = False
    load_failure = False
    device_failure = False
    package_failure = False
    silent_chapters = 0

    def desktop_status():
        completed = completed_by_book.get(status['active'], 0)
        total = len(catalog_overrides.get(status['active'], [])) or 2
        status['activeBook'] = {'id': status['active'], 'title': current['title'], 'totalChapters': total,
                                'completedChapters': completed, 'pendingChapters': total - completed - silent_chapters,
                                'currentChapterId': current['chapterId'], 'currentChapter': current['chapter'],
                                'nextChapterId': 'ch-2' if completed else 'ch-1',
                                'nextChapter': '第二章' if completed else '第一章'}
        return status

    def route_api(route):
        nonlocal current
        request = route.request
        path = request.url.removeprefix(origin).split('?', 1)[0]
        requests.append((request.method, path))
        if path == "/api/state" and request.method == "GET":
            route.fulfill(status=503, json={"error": "暂时读取失败"}) if load_failure else route.fulfill(json=current)
        elif path == "/api/state" and request.method == "PUT":
            if save_conflict:
                route.fulfill(status=409, json={"error": "保存冲突"})
            else:
                current.update(request.post_data_json)
                current["rev"] += 1
                route.fulfill(json=current)
        elif path == "/api/library":
            route.fulfill(json={"id": status["active"], "title": current["title"], "activeChapterId": current["chapterId"],
                               "chapters": catalog_overrides.get(status['active'], [{"id": "ch-1", "name": "第一章", "chapterNumber": 1, "charCount": 20, 'audioStatus': 'generated' if completed_by_book.get(status['active'], 0) > 0 else 'ungenerated'}, {"id": "ch-2", "name": "第二章", "chapterNumber": 2, "charCount": 30, 'audioStatus': 'generated' if completed_by_book.get(status['active'], 0) > 1 else 'ungenerated'}])})
        elif path == "/api/library/open":
            current.update(chapterId=request.post_data_json['chapterId'], chapter='第二章', rev=current['rev'] + 1)
            current['voiceReview'] = {'libraryId': status['active'], 'chapterId': current['chapterId'], 'model': 'qwen3',
                                      'roles': [{'roleId': 'narrator', 'name': '旁白', 'status': 'confirmed'}], 'pendingCount': 0}
            route.fulfill(json=current)
        elif path.startswith('/api/voice-review'):
            route.fulfill(json=current['voiceReview'])
        elif path == "/api/jobs":
            route.fulfill(json={"jobs": []})
        else:
            route.fulfill(status=404, json={"error": "测试未配置接口"})

    def route_desktop(route):
        nonlocal current
        request = route.request
        path = request.url.removeprefix(origin)
        if request.method == "GET" and path != "/desktop/status":
            route.continue_()
            return
        requests.append((request.method, path))
        if path == "/desktop/models/start":
            status["models"].update(phase="downloading", progress=.25, downloaded_bytes=250000000, current_file="Qwen3-base.gguf")
            status["models"]["files"][0]["downloaded_bytes"] = 250000000
        elif path == "/desktop/models/cancel":
            status["models"]["phase"] = "cancelled"
        elif path == "/desktop/device":
            if device_failure:
                route.fulfill(status=409, json={"error": "生成期间不能切换设备"})
                return
            status["device"] = request.post_data_json["device"]
        elif path == "/desktop/books/open":
            batches_by_book[status['active']] = copy.deepcopy(status['batch'])
            status["active"] = request.post_data_json["id"]
            current = state(status["active"])
            status['batch'] = copy.deepcopy(batches_by_book.get(status['active'], {'bookId': status['active'], 'phase': 'idle', 'active': False, 'total': 2}))
        elif path == '/desktop/batch/start':
            payload = request.post_data_json
            batch_payloads.append(payload)
            assert payload['bookId'] == status['active']
            assert request.headers.get('x-airead-book') == status['active']
            if 'chapterRange' in payload:
                status['batch']['chapterRange'] = payload['chapterRange']
                status['batch'].pop('rangeRecoveryRequired', None)
            if 'generationModel' in payload:
                status['batch']['generationModel'] = payload['generationModel']
            status['batch'].update(phase='running', active=True, error='')
            status['busy'] = True
        elif path == '/desktop/batch/stop':
            assert request.post_data_json == {'bookId': status['active']}
            status['batch'].update(phase='stopped', active=False)
            status['busy'] = False
        elif path.startswith("/desktop/books/import?"):
            filename = path.split("name=", 1)[-1]
            if package_failure:
                route.fulfill(status=422, json={"error": "台本包版本不受支持"})
                return
            assert request.post_data_buffer
            status["active"] = "imported-package" if filename.endswith(".airead") else "imported"
            status["books"].append({"id": status["active"], "title": "导入台本包" if filename.endswith(".airead") else "导入整本书", 'shortId': status['active'][:8]})
            current = state(status["active"])
            status['batch'] = {'bookId': status['active'], 'phase': 'idle', 'active': False, 'total': 2}
        route.fulfill(json=desktop_status())

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1100})
            page = context.new_page()
            # Keep desktop status ahead of the catalogue to exercise initial
            # mount/reload publication rather than relying on fetch timing.
            page.add_init_script("""(() => {
              const originalFetch = window.fetch.bind(window);
              window.fetch = async (...args) => {
                const response = await originalFetch(...args);
                if (/^\\/api\\/library(?:\\?|$)/.test(String(args[0])))
                  await new Promise(resolve => setTimeout(resolve, 180));
                return response;
              };
            })();""")
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("framenavigated", lambda frame: navigations.append(frame.url) if frame == page.main_frame else None)
            page.route("**/api/**", route_api)
            page.route("**/desktop/**", route_desktop)
            page.goto(origin)
            expect(page.locator("#desktop-active-book")).to_have_text("第一部")
            expect(page.locator("#desktop-models")).not_to_be_visible()
            page.locator("#desktop-models-open").click()
            expect(page.locator("#desktop-models")).to_be_visible()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").locator(".desktop-subtle")).to_contain_text("未安装")
            expect(page.locator("#desktop-models-title")).to_have_text("本地模型")
            expect(page.locator(".desktop-optional-models h3")).to_have_text("配音模型")
            expect(page.locator("#model-select option")).to_have_count(1)
            expect(page.locator("#model-help")).to_contain_text("使用本机 Qwen3-TTS 合成")
            expect(page.locator("#footer-model")).to_have_text("Qwen3-TTS · 本机配音")
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.closest('dialog')?.id === 'desktop-models'")
            page.screenshot(path=str(ARTIFACTS / "models-desktop.png"), full_page=True)
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").get_by_role("button").click()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").locator("progress")).to_have_js_property("value", 250000000)
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").get_by_role("button").click()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").locator(".desktop-subtle")).to_contain_text("已暂停")
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").get_by_role("button")).to_have_text("继续下载")
            page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").get_by_role("button").click()
            status["models"].update(phase="verifying", progress=1)
            page.locator("#desktop-model-refresh").click()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").locator(".desktop-subtle")).to_contain_text("正在校验")
            status["models"].update(phase="ready", ready=True, progress=1, downloaded_bytes=1000000000)
            status["models"]["files"][0].update(verified=True, downloaded_bytes=1000000000)
            status["lastDevice"] = "CPU"
            page.locator("#desktop-model-refresh").click()
            expect(page.locator("#desktop-optional-model-list .desktop-optional-model").filter(has_text="Qwen3-TTS").get_by_role("button")).to_be_disabled()
            expect(page.locator("#desktop-last-device")).to_contain_text("CPU")
            page.locator("#desktop-device").select_option("cpu")
            expect(page.locator("#desktop-device")).to_have_value("cpu")
            page.wait_for_function("!document.querySelector('#desktop-device').disabled")
            device_failure = True
            page.locator("#desktop-device").select_option("cuda")
            expect(page.locator("#desktop-model-error")).to_contain_text("生成期间不能切换设备")
            device_failure = False
            page.keyboard.press("Escape")
            expect(page.locator("#desktop-models")).not_to_be_visible()
            expect(page.locator('#desktop-active-book')).to_have_text('第一部')
            expect(page.locator("#desktop-batch-toggle")).to_have_attribute("aria-expanded", "false")
            page.locator("#desktop-batch-toggle").click()
            expect(page.locator('#desktop-batch-start')).to_have_text('开始整书配音')
            expect(page.locator('#desktop-range-start option')).to_have_count(1)
            expect(page.locator('#desktop-range-end option')).to_have_count(1)
            assert page.locator('#desktop-batch-start').evaluate("el => !el.closest('dialog')")
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            page.locator('#desktop-batch-stop').click()
            expect(page.locator('#desktop-batch-start')).to_have_text('继续本书配音')
            page.screenshot(path=str(ARTIFACTS / 'book-workspace-desktop.png'), full_page=True)
            status["busy"] = True
            page.locator("#desktop-books-open").click()
            expect(page.locator("#desktop-book-import")).to_be_disabled()
            expect(page.locator("#desktop-package-import")).to_be_disabled()
            page.keyboard.press("Escape")
            status["busy"] = False
            page.locator("#desktop-models-open").click()
            expect(page.locator("#desktop-device")).not_to_be_disabled()
            page.keyboard.press("Escape")

            page.locator(".line-text").first.fill("切书前必须保存这段修改。")
            page.locator("#desktop-books-open").click()
            before = len(requests)
            page.locator('[data-book-id="second"]').click()
            expect(page.locator("#desktop-books")).not_to_be_visible()
            expect(page.locator(".line-text").first).to_have_value("second的原始正文。")
            expect(page.locator('#desktop-active-book')).to_have_text('第二部')
            expect(page.locator('#desktop-book-summary')).to_have_text('已完成 1 / 2 章 · 1 章待生成')
            expect(page.locator('#desktop-batch-start')).to_have_text('继续本书配音')
            mutation_requests = [row for row in requests[before:] if row[0] in ("PUT", "POST")]
            assert mutation_requests[:2] == [("PUT", "/api/state"), ("POST", "/desktop/books/open")]
            assert len(navigations) == 1, "switching must not reload the document"
            expect(page.locator("#chapter-select option")).to_have_count(2)
            page.screenshot(path=str(ARTIFACTS / "workspace-desktop.png"), full_page=True)

            page.locator(".line-text").first.fill("保存冲突时必须保留的稿件。")
            save_conflict = True
            page.locator("#desktop-books-open").click()
            before = len(requests)
            page.locator('[data-book-id="first"]').click()
            expect(page.locator("#desktop-books-error")).to_contain_text("当前编辑尚未保存")
            assert ("POST", "/desktop/books/open") not in requests[before:]
            expect(page.locator(".line-text").first).to_have_value("保存冲突时必须保留的稿件。")
            save_conflict = False
            load_failure = True
            page.locator('[data-book-id="first"]').click()
            expect(page.locator("#desktop-reload-book")).to_be_visible()
            expect(page.locator("#desktop-books-error")).to_contain_text("作品已切换")
            page.keyboard.press("Escape")
            expect(page.locator("#desktop-books")).to_be_visible()
            before = len(requests)
            page.keyboard.press("Control+s")
            assert ("PUT", "/api/state") not in requests[before:], "unloaded workspace must block the save shortcut"
            load_failure = False
            page.locator("#desktop-reload-book").click()
            expect(page.locator("#desktop-books")).not_to_be_visible()
            expect(page.locator(".line-text").first).to_have_value("first的原始正文。")

            page.locator("#desktop-books-open").click()
            page.screenshot(path=str(ARTIFACTS / "import-options-desktop.png"), full_page=True)
            before = len(requests)
            page.evaluate("""() => {
              const file = new File(['x'], 'too-large.txt', {type: 'text/plain'});
              Object.defineProperty(file, 'size', {value: 32 * 1024 * 1024 + 1});
              const transfer = new DataTransfer(); transfer.items.add(file);
              const input = document.querySelector('#desktop-book-file'); input.files = transfer.files;
              input.dispatchEvent(new Event('change', {bubbles: true}));
            }""")
            expect(page.locator("#desktop-books-error")).to_contain_text("32 MiB")
            assert not any(method == "POST" and path.startswith("/desktop/books/import?") for method, path in requests[before:])
            page.locator("#desktop-book-file").set_input_files({"name": "whole-book.txt", "mimeType": "text/plain", "buffer": b"whole book content"})
            expect(page.locator("#desktop-books")).not_to_be_visible()
            expect(page.locator(".line-text").first).to_have_value("imported的原始正文。")
            page.locator('[data-view="roles"]').click()
            expect(page.locator("#roles-view")).to_be_visible()
            page.locator("#desktop-books-open").click()
            before = len(requests)
            page.evaluate("""() => {
              const file = new File(['x'], 'too-large.airead', {type: 'application/octet-stream'});
              Object.defineProperty(file, 'size', {value: 256 * 1024 * 1024 + 1});
              const transfer = new DataTransfer(); transfer.items.add(file);
              const input = document.querySelector('#desktop-package-file'); input.files = transfer.files;
              input.dispatchEvent(new Event('change', {bubbles: true}));
            }""")
            expect(page.locator("#desktop-books-error")).to_contain_text("256 MiB")
            assert not any(method == "POST" and path.startswith("/desktop/books/import?") for method, path in requests[before:])
            page.locator("#desktop-package-file").set_input_files({"name": "episode.airead", "mimeType": "application/octet-stream", "buffer": b"script package"})
            expect(page.locator("#desktop-books")).not_to_be_visible()
            expect(page.locator(".line-text").first).to_have_value("imported-package的原始正文。")
            expect(page.locator("#script-view")).to_be_visible()
            expect(page.locator("#roles-view")).to_be_hidden()
            expect(page.locator("#desktop-announcement")).to_contain_text("独立副本")
            expect(page.locator("#desktop-announcement")).to_contain_text("已打开第一章")
            expect(page.locator("#chapter-select option")).to_have_count(2)
            page.locator(".line-text").first.fill("包导入失败时保留的草稿。")
            package_failure = True
            page.locator("#desktop-books-open").click()
            page.locator("#desktop-package-file").set_input_files({"name": "invalid.airead", "mimeType": "application/octet-stream", "buffer": b"bad package"})
            expect(page.locator("#desktop-books-error")).to_contain_text("台本包版本不受支持")
            expect(page.locator(".line-text").first).to_have_value("包导入失败时保留的草稿。")
            expect(page.locator("#desktop-books")).to_be_visible()
            package_failure = False
            page.locator("#desktop-open-folder").click()
            page.wait_for_function("!document.querySelector('#desktop-book-import').disabled")
            assert ("POST", "/desktop/open-folder") in requests
            expect(page.locator("#desktop-book-count")).to_have_text("4 部")
            page.screenshot(path=str(ARTIFACTS / "books-desktop.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            page.screenshot(path=str(ARTIFACTS / "import-options-mobile.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile page overflow"
            assert page.locator("#desktop-books").evaluate("el => el.scrollWidth <= el.clientWidth"), "mobile dialog overflow"
            page.keyboard.press("Escape")
            page.screenshot(path=str(ARTIFACTS / "books-mobile.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile page overflow"
            assert page.locator("#desktop-books").evaluate("el => el.scrollWidth <= el.clientWidth"), "mobile dialog overflow"
            page.keyboard.press("Escape")
            page.locator("#desktop-models-open").click()
            page.screenshot(path=str(ARTIFACTS / "models-mobile.png"), full_page=True)
            assert page.locator("#desktop-models").evaluate("el => el.scrollWidth <= el.clientWidth")
            page.keyboard.press("Escape")
            page.screenshot(path=str(ARTIFACTS / "workspace-mobile.png"), full_page=True)
            expect(page.locator("#desktop-models-open")).to_be_in_viewport()
            # A batch can be paused on a different chapter; return to the exact
            # chapter, then resume once its voices are confirmed in the workbench.
            status['batch'] = {'phase': 'voiceReview', 'active': False, 'bookId': status['active'],
                               'currentChapterId': 'ch-2', 'currentChapter': '第二章', 'processed': 1, 'total': 2}
            page.locator('#desktop-books-open').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-review')).to_be_visible()
            page.wait_for_function("!document.querySelector('#desktop-announcement').classList.contains('visible')")
            expect(page.locator('#desktop-announcement')).to_have_css('opacity', '0')
            page.locator('#desktop-active-book').click()
            page.screenshot(path=str(ARTIFACTS / 'book-workspace-mobile.png'), full_page=True)
            page.locator('#desktop-batch-review').click()
            expect(page.locator('#voice-review-dialog')).to_be_visible()
            expect(page.locator('#chapter-select')).to_have_value('ch-2')
            resume = page.locator('#voice-review-continue')
            expect(resume).to_contain_text('继续本书配音')
            resume.click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert ('POST', '/desktop/batch/start') in requests
            page.locator('#desktop-batch-stop').click()
            completed_by_book[status['active']] = 2
            current['preview'] = {'title': '第二章', 'url': '/audio/workflow-final.mp3', 'stale': False}
            status['batch'].update(phase='done')
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-heading')).to_have_text('本书配音已完成')
            assert page.locator('[data-open-status="generated"] strong').inner_text().startswith('2')
            assert page.locator('#preview-play').is_enabled()
            expect(page.locator('#desktop-batch-start')).not_to_be_visible()
            completed_by_book[status['active']] = 1
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-start')).to_have_text('继续本书配音')
            expect(page.locator('#desktop-batch-start')).to_be_enabled()
            expect(page.locator('#desktop-batch-phase')).to_have_text('已暂停')
            silent_chapters = 1
            status['batch'].update(phase='voiceReview')
            status['books'].append({'id': 'same-title-copy', 'title': current['title'], 'shortId': 'another1'})
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-review')).not_to_be_visible()
            expect(page.locator('#desktop-book-summary')).to_have_text('已完成 1 / 1 章 · 0 章待生成 · 1 章无需配音')
            expect(page.locator('#desktop-book-copy')).to_contain_text(status['active'][:8])
            page.wait_for_function("!document.querySelector('#desktop-announcement').classList.contains('visible')")
            expect(page.locator('#desktop-announcement')).to_have_css('opacity', '0')
            page.locator('#desktop-active-book').click()
            page.screenshot(path=str(ARTIFACTS / 'book-finished-mobile.png'), full_page=True)
            overflow = page.evaluate("""() => [...document.querySelectorAll('body *')].filter(el => {
              const box = el.getBoundingClientRect(); return box.width > 0 && box.right > innerWidth + 1;
            }).map(el => ({id: el.id, tag: el.tagName, cls: el.className, right: el.getBoundingClientRect().right})).slice(0, 12)""")
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), overflow
            # The actual chapter number differs from its catalogue position: a
            # preface precedes an excerpt beginning at 49, with opaque stable IDs.
            silent_chapters = 0
            status['optionalModels'] = {'cosyvoice3': {'ready': True, 'phase': 'ready'}}
            completed_by_book['first'] = 1
            catalog_overrides['first'] = [{'id': 'preface', 'name': '序', 'chapterNumber': None, 'audioStatus': 'ungenerated'}] + [
                {'id': f'opaque-{number + 100}', 'name': f'第{number}章 原书标题{number}', 'chapterNumber': number,
                 'hasSpeech': True, 'audioStatus': 'generated' if number == 50 else 'ungenerated'} for number in range(49, 82)]
            catalog_overrides['second'] = [
                {'id': f'excerpt-{number}', 'name': f'第{number}章 后卷标题', 'chapterNumber': number, 'audioStatus': 'ungenerated'}
                for number in range(390, 393)]
            page.locator('#desktop-books-open').click()
            page.locator('[data-book-id="first"]').click()
            expect(page.locator('#desktop-books')).not_to_be_visible()
            if not page.locator("#desktop-batch-mode").is_visible():
                page.locator("#desktop-batch-toggle").click()
            page.locator('#desktop-batch-mode').select_option('range')
            page.locator('#desktop-range-start-search').fill('50')
            page.locator('#desktop-range-end-search').fill('80')
            expect(page.locator('#desktop-range-start')).to_have_value('opaque-150')
            expect(page.locator('#desktop-range-end')).to_have_value('opaque-180')
            expect(page.locator('#desktop-range-summary')).to_contain_text('共 31 章（含首尾）')
            expect(page.locator('#desktop-range-summary')).to_contain_text('1 章已有成品')
            expect(page.locator('#desktop-batch-model')).to_have_value('script')
            expect(page.locator('#desktop-batch-model option[value="voxcpm1"]')).to_be_disabled()
            page.locator('#desktop-batch-model').select_option('cosyvoice3')
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first', 'generationModel': 'cosyvoice3', 'chapterRange': {'startChapterId': 'opaque-150', 'endChapterId': 'opaque-180'}}
            expect(page.locator('#desktop-batch-model')).to_be_disabled()
            expect(page.locator('#desktop-batch-mode')).to_be_disabled()
            page.locator('#desktop-batch-stop').click()
            expect(page.locator('#desktop-batch-detail')).to_contain_text('继续会保留所选范围')
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first'}, 'resume must retain saved range'
            page.locator('#desktop-batch-stop').click()
            # A fresh page restores the persisted server range, not list offsets.
            page.reload()
            expect(page.locator('#desktop-range-start')).to_have_value('opaque-150')
            expect(page.locator('#desktop-range-end')).to_have_value('opaque-180')
            expect(page.locator('#desktop-batch-model')).to_have_value('cosyvoice3')
            # A canonical scope changed outside this view must update controls
            # even when the book, catalogue and selection mode are unchanged.
            for start in ('opaque-149', 'opaque-150'):
                status['batch']['chapterRange']['startChapterId'] = start
                page.locator('#desktop-models-open').click()
                page.locator('#desktop-model-refresh').click()
                page.keyboard.press('Escape')
                expect(page.locator('#desktop-range-start')).to_have_value(start)
            status['batch'].update(phase='voiceReview', currentChapterId='opaque-180', currentChapter='第80章 原书标题80')
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            page.locator('#desktop-batch-review').click()
            expect(page.locator('#voice-review-dialog')).to_be_visible()
            expect(page.locator('#voice-review-continue')).to_contain_text('继续所选章节配音')
            page.locator('#voice-review-continue').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first'}, 'voice confirmation must resume the same range'
            page.locator('#desktop-batch-stop').click()
            for chapter in catalog_overrides['first']:
                if chapter.get('chapterNumber') is not None and 50 <= chapter['chapterNumber'] <= 80:
                    chapter['audioStatus'] = 'generated'
            completed_by_book['first'] = 31
            # The old MP3s still exist while a role update is paused.
            status['batch'].update(phase='stopped', recastRoleIds=['narrator'], total=2, completed=1)
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-heading')).to_have_text('更新角色配音')
            expect(page.locator('#desktop-batch-start')).to_have_text('继续更新角色配音')
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first'}
            page.locator('#desktop-batch-stop').click()
            status['batch'].update(phase='done', processed=31, total=31, skippedGenerated=1, skippedEmpty=0)
            status['batch'].pop('recastRoleIds')
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-heading')).to_have_text('所选范围配音已完成')
            expect(page.locator('#desktop-batch-mode')).to_be_enabled()
            # Completion is based on retained audio, not a stale done flag.
            catalog_overrides['first'][12]['audioStatus'] = 'ungenerated'
            completed_by_book['first'] = 30
            page.locator('#desktop-models-open').click()
            page.locator('#desktop-model-refresh').click()
            page.keyboard.press('Escape')
            expect(page.locator('#desktop-batch-start')).to_be_enabled()
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first'}
            page.locator('#desktop-batch-stop').click()
            page.locator('#desktop-batch-mode').select_option('single')
            page.locator('#desktop-batch-model').select_option('script')
            page.locator('#desktop-range-start-search').fill('81')
            expect(page.locator('#desktop-range-end-field')).to_be_hidden()
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1]['chapterRange'] == {'startChapterId': 'opaque-181', 'endChapterId': 'opaque-181'}
            assert batch_payloads[-1]['generationModel'] == 'script'
            page.locator('#desktop-batch-stop').click()
            page.locator('#desktop-batch-mode').select_option('all')
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first', 'chapterRange': None}
            page.locator('#desktop-batch-stop').click()
            page.locator('#desktop-batch-mode').select_option('range')
            page.locator('#desktop-range-start-search').fill('80')
            page.locator('#desktop-range-end-search').fill('50')
            expect(page.locator('#desktop-batch-start')).to_be_disabled()
            expect(page.locator('#desktop-range-summary')).to_contain_text('结束章节须在起始章节之后')
            # Unsubmitted per-book drafts must neither disappear nor leak to a
            # second excerpt whose first real chapter number is 390.
            page.locator('#desktop-batch-model').select_option('cosyvoice3')
            page.locator('#desktop-books-open').click()
            page.locator('[data-book-id="second"]').click()
            expect(page.locator('#desktop-books')).not_to_be_visible()
            expect(page.locator('#desktop-batch-mode')).to_have_value('all')
            expect(page.locator('#desktop-batch-model')).to_have_value('script')
            expect(page.locator('#desktop-batch-toggle')).to_have_attribute('aria-expanded', 'false')
            page.locator('#desktop-batch-toggle').click()
            page.locator('#desktop-batch-mode').select_option('range')
            page.locator('#desktop-range-start-search').fill('50')
            expect(page.locator('#desktop-range-start')).to_have_value('')
            expect(page.locator('#desktop-range-start option')).to_have_count(1)
            expect(page.locator('#desktop-batch-start')).to_be_disabled()
            page.locator('#desktop-range-start-search').fill('390')
            page.locator('#desktop-range-end-search').fill('后卷标题')
            page.locator('#desktop-range-end').select_option('excerpt-392')
            expect(page.locator('#desktop-range-summary')).to_contain_text('共 3 章（含首尾）')
            expect(page.locator('#desktop-announcement')).to_be_visible()
            assert page.locator('#desktop-announcement').evaluate("""el => {
              const rect = el.getBoundingClientRect()
              return rect.top >= document.querySelector('.desktop-book-context').getBoundingClientRect().bottom &&
                     rect.bottom <= document.querySelector('#desktop-batch').getBoundingClientRect().top
            }"""), 'book status overlaps production controls on mobile'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'range controls overflow narrow screen'
            page.screenshot(path=str(ARTIFACTS / 'range-mobile.png'), full_page=True)
            page.locator('#desktop-books-open').click()
            page.locator('[data-book-id="first"]').click()
            expect(page.locator('#desktop-books')).not_to_be_visible()
            expect(page.locator('#desktop-range-start')).to_have_value('opaque-180')
            expect(page.locator('#desktop-range-end')).to_have_value('opaque-150')
            expect(page.locator('#desktop-batch-model')).to_have_value('cosyvoice3')
            page.reload()
            expect(page.locator('#desktop-range-start')).to_have_value('opaque-180')
            expect(page.locator('#desktop-range-end')).to_have_value('opaque-150')
            # Corrupt persisted scope must require a new explicit choice, never
            # silently resume as the whole book.
            page.evaluate('localStorage.clear()')
            status['batch'].update(chapterRange=None, rangeRecoveryRequired=True, phase='paused')
            page.reload()
            expect(page.locator('#desktop-batch-toggle')).to_have_attribute('aria-expanded', 'true')
            expect(page.locator('#desktop-batch-mode')).to_have_value('')
            expect(page.locator('#desktop-range-summary')).to_contain_text('上次范围记录无法恢复')
            expect(page.locator('#desktop-batch-start')).to_be_disabled()
            page.locator('#desktop-batch-mode').select_option('all')
            page.locator('#desktop-batch-start').click()
            expect(page.locator('#desktop-batch-stop')).to_be_visible()
            assert batch_payloads[-1] == {'bookId': 'first', 'chapterRange': None}
            assert not errors, errors
            context.close()
            browser.close()
        print("Desktop UI regression passed: existing desktop workflows; true chapter ranges, inclusive IDs, single/whole switching, resume/voice/restart, deleted output, per-book drafts, corrupt-range recovery, narrow layout.")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run()
