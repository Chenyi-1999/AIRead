"""Browser regressions for publication metadata, save races, and numbered chapters."""
import copy
import functools
import json
from pathlib import Path
import threading
from http.server import SimpleHTTPRequestHandler

from playwright.sync_api import sync_playwright, expect

if not __package__:  # Support running this browser fixture directly.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from studio.local_http import LocalHTTPServer


WEB = Path(__file__).resolve().parents[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def run():
    server = LocalHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(WEB)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    state = json.loads((WEB.parent / "seed.json").read_text(encoding="utf-8"))
    state.update(chapterId="ls-0208", libraryId="novel", chapter="第两百零八章", rev=5,
                 models=[{"id":"q4", "label":"Breeze · Q4", "available":True}],
                 lines=[{"id":"line-a", "role":"narrator", "text":"第一句", "direction":""},
                        {"id":"line-b", "role":"narrator", "text":"第二句", "direction":""}],
                 preview={"jobId":"older", "url":"/audio/older.mp3", "stale":False, "rev":1},
                 jobs=[{"id":"missing", "kind":"chapter", "chapterId":"ls-0208", "status":"done", "url":"/audio/missing.mp3", "createdAt":"2026-11-13T02:00:00Z"},
                       {"id":"older", "kind":"chapter", "chapterId":"ls-0208", "status":"done", "url":"/audio/older.mp3", "createdAt":"2026-11-13T01:00:00Z"}])
    library = {"id":"novel", "title":state["title"], "activeChapterId":"ls-0208", "chapters":[
        {"id":"ls-0000", "name":"序", "chapterNumber":0, "audioStatus":"ungenerated"},
        {"id":"ls-0208", "name":"第两百零八章", "chapterNumber":208, "audioStatus":"generated", "preview":copy.deepcopy(state["preview"])},
        {"id":"ls-0209", "name":"第两百零九章", "chapterNumber":209, "audioStatus":"generated", "preview":{"url":"/audio/other.mp3", "stale":False}}]}
    hold_library_once = False
    hold_state_once = False
    pending_library = []
    pending_state = []
    requests = []
    errors = []

    def route_api(route):
        nonlocal hold_library_once, hold_state_once
        request = route.request
        path = request.url.split(origin)[-1]
        requests.append((request.method, path))
        if path == "/api/state" and request.method == "GET":
            if hold_state_once:
                hold_state_once = False
                pending_state.append((route, copy.deepcopy(state)))
            else:
                route.fulfill(json=state)
        elif path == "/api/state" and request.method == "PUT":
            payload = request.post_data_json
            assert payload["rev"] == state["rev"]
            state.update(payload)
            state["rev"] += 1
            state["preview"]["stale"] = True
            for chapter in library["chapters"]:
                if chapter.get("preview"):
                    chapter["preview"]["stale"] = True
            route.fulfill(json=state)
        elif path == "/api/library":
            if hold_library_once:
                hold_library_once = False
                pending_library.append((route, copy.deepcopy(library)))
            else:
                route.fulfill(json=library)
        elif path == "/api/jobs":
            route.fulfill(json={"jobs":state["jobs"]})
        elif path in ("/api/jobs/older/cues", "/api/jobs/newer/cues"):
            job_id = path.split("/")[3]
            line_id = "line-a" if job_id == "older" else "line-b"
            route.fulfill(json={"jobId":job_id, "chapterId":"ls-0208", "url":f"/audio/{job_id}.mp3",
                                "cues":[{"lineId":line_id, "start":0, "end":1}]})
        else:
            route.fulfill(status=404, json={"error":"unexpected request"})

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width":1440, "height":1080})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/**", route_api)
            page.goto(origin)
            expect(page.locator("#save-status")).to_have_text("已保存")
            expect(page.locator("#preview-state")).to_have_text("可试听")
            expect(page.locator('[data-line="line-a"] .line-listen')).to_have_count(1)
            assert ("GET", "/api/jobs/missing/cues") not in requests

            # Actual chapter numbers work with Chinese titles and a prefatory catalog row.
            page.locator("#catalog-open").click()
            page.locator("#chapter-search").fill("208")
            expect(page.locator(".catalog-chapter")).to_have_count(1)
            expect(page.locator(".catalog-chapter")).to_have_attribute("data-chapter-id", "ls-0208")
            expect(page.locator(".catalog-number")).to_have_text("208")
            page.locator('[aria-label="关闭章节目录"]').click()

            # Unchanged idle polls reuse the state response's jobs without rebuilding controls.
            page.locator('[data-view="jobs"]').click()
            page.wait_for_timeout(100)
            job_card = page.locator('.job-card').first.element_handle()
            chapter_option = page.locator('#chapter-select option').first.element_handle()
            before = len(requests)
            page.wait_for_timeout(7200)
            polled = requests[before:]
            assert ("GET", "/api/state") in polled
            assert ("GET", "/api/jobs") not in polled
            assert ("GET", "/api/library") not in polled
            assert page.locator('.job-card').first.evaluate('(element, old) => element === old', job_card)
            assert page.locator('#chapter-select option').first.evaluate('(element, old) => element === old', chapter_option)

            # Both unchanged and changed directory refreshes preserve keyboard chapter focus.
            page.locator('#catalog-open').click()
            page.wait_for_timeout(100)
            chapter_button = page.locator('[data-chapter-id="ls-0209"]')
            chapter_button.focus()
            chapter_node = chapter_button.element_handle()
            before = len(requests)
            page.evaluate('window.dispatchEvent(new Event("focus"))')
            page.wait_for_timeout(150)
            assert ("GET", "/api/library") in requests[before:]
            assert chapter_button.evaluate('(element, old) => element === old', chapter_node)
            expect(chapter_button).to_be_focused()
            library['chapters'][2]['preview']['stale'] = True
            page.evaluate('window.dispatchEvent(new Event("focus"))')
            expect(chapter_button).to_contain_text('有历史音频')
            expect(chapter_button).to_be_focused()
            page.locator('[aria-label="关闭章节目录"]').click()

            # An older directory response cannot undo metadata returned after a cast save.
            hold_library_once = True
            page.locator('[data-view="jobs"]').click()
            page.locator('#refresh-jobs').click()
            page.wait_for_timeout(150)
            assert pending_library
            page.locator('[data-view="script"]').click()
            page.locator('[data-role-field="voice"]').fill("保存后已调整的人物音色")
            page.locator("#save-button").click()
            expect(page.locator("#save-status")).to_have_text("已保存")
            expect(page.locator("#preview-state")).to_have_text("上次版本")
            old_route, old_payload = pending_library.pop()
            old_route.fulfill(json=old_payload)
            page.locator("#catalog-open").click()
            expect(page.locator('[data-chapter-id="ls-0208"]')).to_contain_text("有历史音频")
            expect(page.locator('[data-chapter-id="ls-0209"]')).to_contain_text("有历史音频")
            page.locator('[aria-label="关闭章节目录"]').click()

            # A state read started before saving cannot restore its old playback status.
            state["preview"]["stale"] = False
            hold_state_once = True
            page.locator('[data-view="jobs"]').click()
            page.wait_for_timeout(150)
            assert pending_state
            page.locator('[data-view="script"]').click()
            page.locator(".line-text").first.fill("保存期间保留的台词")
            page.locator("#save-button").click()
            expect(page.locator("#save-status")).to_have_text("已保存")
            old_route, old_payload = pending_state.pop()
            old_route.fulfill(json=old_payload)
            expect(page.locator("#preview-state")).to_have_text("上次版本")

            # Polling switches to another terminal's current publication without changing text.
            state["preview"] = {"jobId":"newer", "url":"/audio/newer.mp3", "stale":False, "rev":1}
            state["jobs"].insert(0, {"id":"newer", "kind":"chapter", "chapterId":"ls-0208", "status":"done", "url":"/audio/newer.mp3", "createdAt":"2026-11-13T03:00:00Z"})
            page.locator('[data-view="jobs"]').click()
            expect(page.locator("#preview-download")).to_have_attribute("href", origin + "/audio/newer.mp3")
            expect(page.locator("#preview-state")).to_have_text("可试听")
            page.locator('[data-view="script"]').click()
            expect(page.locator('[data-line="line-a"] .line-listen')).to_have_count(0)
            expect(page.locator('[data-line="line-b"] .line-listen')).to_have_count(1)
            expect(page.locator(".line-text").first).to_have_value("保存期间保留的台词")

            # A deleted newest artifact falls back to the authoritative playable older job.
            state["preview"] = {"jobId":"older", "url":"/audio/older.mp3", "stale":None}
            page.locator('[data-view="jobs"]').click()
            expect(page.locator("#preview-download")).to_have_attribute("href", origin + "/audio/older.mp3")
            expect(page.locator("#preview-state")).to_have_text("版本待核对")
            page.locator('[data-view="script"]').click()
            expect(page.locator('[data-line="line-a"] .line-listen')).to_have_count(1)
            expect(page.locator('[data-line="line-b"] .line-listen')).to_have_count(0)
            state["preview"] = None
            page.locator('[data-view="jobs"]').click()
            expect(page.locator("#preview-play")).to_be_disabled()
            page.locator('[data-view="script"]').click()
            expect(page.locator(".line-listen")).to_have_count(0)
            assert not errors, errors
            browser.close()
        print("PASS: numbered Chinese titles, single-request idle polling without DOM replacement, keyboard catalog focus retention, cast-save directory freshness, late directory/state isolation, explicit stale states, remote publication refresh, playable fallback cues, missing artifact removal, and editor retention")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run()
