"""Browser regression checks against an isolated mock API; never renders audio.

Run: python studio/web/tests/ui_smoke.py
Tool requirement: Python playwright and an installed Chrome browser.
"""

import copy
import functools
import json
import os
from pathlib import Path
import threading
from http.server import SimpleHTTPRequestHandler

from playwright.sync_api import sync_playwright, expect

if not __package__:  # Support running this browser fixture directly.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from studio.local_http import LocalHTTPServer


WEB = Path(__file__).resolve().parents[1]
ARTIFACTS = Path(os.environ.get("AIREAD_UI_ARTIFACTS") or WEB / "tests" / "artifacts")
SEED = json.loads((WEB.parent / "seed.json").read_text(encoding="utf-8"))


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def run():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    handler = functools.partial(QuietHandler, directory=str(WEB))
    server = LocalHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    mock = copy.deepcopy(SEED)
    mock.update(models=[{"id": "q4", "label": "Breeze · Q4", "available": True},
                        {"id": "q8", "label": "Breeze · Q8", "available": True}], jobs=[])
    conflict = False
    hold_save = False
    pending_save = None
    requests = []
    errors = []

    def route_api(route):
        nonlocal mock, pending_save
        request = route.request
        path = request.url.split(url)[-1]
        requests.append((request.method, path))
        if path == "/api/state" and request.method == "GET":
            route.fulfill(json=mock)
        elif path == "/api/state" and request.method == "PUT":
            if conflict:
                route.fulfill(status=409, json={"error": "revision conflict"})
            elif hold_save:
                pending_save = route
            else:
                payload = request.post_data_json
                assert payload["rev"] == mock["rev"], "save must send current revision"
                mock.update(payload)
                mock["rev"] += 1
                route.fulfill(json=mock)
        elif path == "/api/jobs" and request.method == "GET":
            route.fulfill(json={"jobs": mock["jobs"]})
        elif path == "/api/jobs" and request.method == "POST":
            payload = request.post_data_json
            assert payload["rev"] == mock["rev"]
            mock["jobs"].append({"id": "test-job", "kind": payload["kind"],
                                 "lineId": payload.get("lineId"), "status": "queued",
                                 "progress": 0, "total": 1, "label": "等待生成",
                                 "createdAt": "2026-11-11T00:00:00+08:00"})
            route.fulfill(status=202, json={"id": "test-job"})
        elif path.startswith("/api/import"):
            route.fulfill(json={"title": "测试导入", "chapters": [
                {"name": "第一章", "text": "旁白：第一章内容"},
                {"name": "第二章", "text": "白真真：第二章内容\n未标注的旁白"}]})
        else:
            route.fulfill(status=404, json={"error": "unexpected request"})

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1080})
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/**", route_api)
            demo_audio = next(WEB.parents[1].glob("*试听.mp3"), None)
            if demo_audio:
                page.route("**/audio/**", lambda route: route.fulfill(
                    path=str(demo_audio), content_type="audio/mpeg"))
            page.goto(url)
            expect(page.locator(".script-line")).to_have_count(len(SEED["lines"]))
            expect(page.locator("#save-status")).to_have_text("已保存")
            page.screenshot(path=str(ARTIFACTS / "desktop.png"), full_page=True)
            if demo_audio and SEED.get("preview"):
                page.locator("#preview-play").click()
                page.wait_for_function("document.querySelector('#audio-player').currentTime > 0")
                page.locator("#preview-play").click()
                assert page.locator("#preview-download").get_attribute("href").endswith("/audio/demo.mp3")

            # Edits typed while an older snapshot is in flight must stay dirty.
            hold_save = True
            page.locator(".line-text").first.fill("发送中的旧文本")
            page.locator("#save-button").click()
            page.wait_for_timeout(60)
            assert pending_save is not None
            page.locator(".line-text").first.fill("保存途中继续编辑的新文本")
            mock.update(pending_save.request.post_data_json)
            mock["rev"] += 1
            pending_save.fulfill(json=mock)
            expect(page.locator("#save-status")).to_have_text("有未保存修改")
            expect(page.locator(".line-text").first).to_have_value("保存途中继续编辑的新文本")
            hold_save = False
            page.locator("#save-button").click()
            expect(page.locator("#save-status")).to_have_text("已保存")
            assert mock["lines"][0]["text"] == "保存途中继续编辑的新文本"

            # Editing and revision-aware save.
            page.locator(".line-text").first.fill("回归测试台词")
            expect(page.locator("#save-status")).to_have_text("有未保存修改")
            page.locator("#save-button").click()
            expect(page.locator("#save-status")).to_have_text("已保存")
            assert mock["lines"][0]["text"] == "回归测试台词"

            # Server conflicts retain the current draft until an explicit reload.
            conflict = True
            page.locator(".line-text").first.fill("冲突时保留我的编辑")
            page.locator("#save-button").click()
            expect(page.locator("#notice-text")).to_contain_text("保存冲突")
            expect(page.locator(".line-text").first).to_have_value("冲突时保留我的编辑")
            page.locator("#notice-action").click()
            expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#confirm-no").click()
            expect(page.locator(".line-text").first).to_have_value("冲突时保留我的编辑")
            conflict = False
            page.locator("#save-button").click()
            expect(page.locator("#save-status")).to_have_text("已保存")

            # Role creation and referenced-role deletion leave valid line references.
            page.locator("#add-role").click()
            expect(page.locator("#book-role-dialog")).to_be_visible()
            page.locator('[data-role-field="name"]').fill("测试角色")
            page.locator('[data-role-field="name"]').press("Tab")
            page.locator("#close-book-role").click()
            expect(page.locator("#book-role-dialog")).not_to_be_visible()
            page.locator(".speaker-picker select").first.select_option(label="测试角色")
            page.locator("#remove-role").click()
            page.locator("#confirm-yes").click()
            expect(page.locator(".speaker-picker select").first).to_have_value("narrator")

            # Imports require choosing a chapter and consciously confirming replacement.
            page.locator("#import-open").click()
            page.locator("#import-file").set_input_files({"name": "book.txt", "mimeType": "text/plain", "buffer": b"test"})
            expect(page.locator("#import-chapter-wrap")).to_be_visible()
            page.locator("#import-chapter").select_option("1")
            page.locator("#import-apply").click()
            expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#confirm-yes").click()
            expect(page.locator(".script-line")).to_have_count(2)
            expect(page.locator(".speaker-picker select").first).to_have_value("bai")
            expect(page.locator(".speaker-picker select").nth(1)).to_have_value("narrator")
            expect(page.locator("#sidebar-title")).to_have_text("测试导入")

            # Generation saves first, sends the resulting revision, and queued jobs have no fake links.
            page.locator('.line-generate').first.click()
            expect(page.locator("#toast")).to_contain_text("本句已加入")
            page.locator('[data-view="jobs"]').click()
            expect(page.locator(".job-card")).to_have_count(1)
            expect(page.locator(".job-actions")).to_have_count(0)
            expect(page.locator(".job-measurements")).to_have_count(0)
            assert requests.index(("POST", "/api/jobs")) > requests.index(("PUT", "/api/state"))

            # Empty unrelated rows do not block a single valid line generation.
            page.locator('[data-view="script"]').click()
            page.locator("#add-line").click()
            page.locator('.line-generate').first.click()
            expect(page.locator("#toast")).to_contain_text("本句已加入")

            # A completed-job refresh updates audio only, never unsaved script text.
            page.locator(".line-text").first.fill("轮询期间的新编辑")
            mock["jobs"][0].update(status="done", url="/audio/demo.mp3", duration=31,
                                    elapsed=38, peakMemoryMiB=3368.96)
            page.locator('[data-view="jobs"]').click()
            expect(page.locator(".job-actions").first).to_be_visible()
            expect(page.locator(".job-measurements").first).to_have_text("耗时 38 秒 · 峰值 RSS 3.29 GiB")
            page.locator('[data-view="script"]').click()
            expect(page.locator(".line-text").first).to_have_value("轮询期间的新编辑")

            # Capture the default published script at mobile size, not test fixture edits.
            mock = copy.deepcopy(SEED)
            mock.update(models=[{"id": "q8", "label": "Breeze · Q8", "available": True}], jobs=[])

            # Narrow screen: no horizontal page overflow; dialogs and controls remain usable.
            mobile_context = browser.new_context(viewport={"width": 375, "height": 812})
            mobile = mobile_context.new_page()
            mobile.on("pageerror", lambda error: errors.append(str(error)))
            mobile.route("**/api/**", route_api)
            mobile.goto(url)
            expect(mobile.locator(".script-line")).to_have_count(len(SEED["lines"]))
            overflow = mobile.evaluate("document.documentElement.scrollWidth > innerWidth")
            assert not overflow, "mobile layout must not overflow horizontally"
            mobile.screenshot(path=str(ARTIFACTS / "mobile.png"), full_page=True)
            mobile.emulate_media(reduced_motion="reduce")
            mobile.locator("#import-open").click()
            expect(mobile.locator("#import-dialog")).to_be_visible()
            mobile.keyboard.press("Escape")
            expect(mobile.locator("#import-dialog")).not_to_be_visible()

            offline = browser.new_context(viewport={"width": 768, "height": 1024}).new_page()
            offline.route("**/api/**", lambda route: route.fulfill(status=503, json={"error": "测试离线"}))
            offline.goto(url)
            expect(offline.locator("#notice-text")).to_contain_text("无法连接工作室")
            offline.locator("#add-line").click()
            offline.locator(".line-text").first.fill("离线草稿仍可编辑")
            expect(offline.locator("#save-status")).to_have_text("有未保存修改")
            expect(offline.locator("#save-button")).to_be_disabled()

            assert not errors, errors
            browser.close()
        print("PASS: real MP3 playback, in-flight save retention, edit/save, conflict retention, role deletion, chapter import, generation revision, queued links, empty-row isolation, polling draft retention, offline editing, desktop/mobile layout, reduced motion, and console checks")
        print(f"Screenshots: {ARTIFACTS}")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run()
