"""Local-browser regression for installed-book navigation; all APIs are isolated mocks."""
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
    origin = f"http://127.0.0.1:{server.server_port}"
    library = {"id": "novel", "title": "没钱修什么仙", "activeChapterId": "chapter-1", "chapters": [
        {"id": f"chapter-{i}", "name": f"第{i}章 · 章节目录测试", "charCount": 6000,
         "audioStatus": "generated" if i in (1, 208) else "ungenerated",
         "preview": {"url": "/audio/demo.mp3", "stale": i == 208} if i in (1, 208) else None}
        for i in range(1, 435)]}
    models = [{"id": "zipvoice", "label": "声线复用 · CPU", "available": True},
              {"id": "q8", "label": "Breeze · Q8", "available": True},
              {"id": "q4", "label": "Breeze · Q4", "available": True}]
    def chapter(number):
        value = copy.deepcopy(SEED)
        value.update(chapterId=f"chapter-{number}", libraryId="novel", chapter=f"第{number}章 · 章节目录测试",
                     model="zipvoice", models=models, jobs=[], rev=number,
                     roleSamples={"narrator": "/audio/voices/narrator.mp3"})
        if number == 3:
            value["lines"] = []
        else:
            value["lines"] = [{"id": f"shared-{i}", "role": "narrator", "text": f"第{number}章第{i + 1}句，完整章节台词。", "direction": "沉稳叙述，留出自然停顿。"} for i in range(300)]
            role = "chu" if number == 2 else "bai"
            for index in (9, 11):
                value["lines"][index]["role"] = role
        value["preview"] = {"url": "/audio/chapter-1.mp3", "duration": 31, "rev": 1} if number == 1 else None
        return value
    current = chapter(1)
    states = {"chapter-1": copy.deepcopy(current)}
    save_conflict = False
    open_conflict = False
    hold_open = False
    pending_open = None
    hold_state = False
    pending_state = None
    requests = []
    errors = []
    def route_api(route):
        nonlocal current, pending_open, pending_state
        path = route.request.url.split(origin)[-1]
        method = route.request.method
        requests.append((method, path))
        if path == "/api/state" and method == "GET":
            if hold_state:
                pending_state = route
            else:
                route.fulfill(json=current)
        elif path == "/api/state" and method == "PUT":
            if save_conflict:
                route.fulfill(status=409, json={"error": "revision conflict"})
            else:
                payload = route.request.post_data_json
                assert payload["rev"] == current["rev"]
                assert payload["chapterId"] == current["chapterId"]
                current.update(payload)
                current["rev"] += 1
                states[current["chapterId"]] = copy.deepcopy(current)
                route.fulfill(json=current)
        elif path == "/api/library":
            route.fulfill(json=library)
        elif path == "/api/library/open":
            if open_conflict:
                route.fulfill(status=409, json={"error": "revision conflict"})
            elif hold_open:
                pending_open = route
            else:
                finish_open(route)
        elif path == "/api/jobs/cued/cues":
            route.fulfill(json={"jobId":"cued", "chapterId":"chapter-2", "url":"/audio/demo.mp3", "cues":[
                {"lineId":"shared-0", "start":0.1, "end":0.3},
                {"lineId":"shared-0", "start":0.3, "end":0.6}]})
        elif path == "/api/jobs":
            route.fulfill(json={"jobs": current["jobs"]})
        else:
            route.fulfill(status=404, json={"error": "unexpected request"})
    def finish_open(route):
        nonlocal current
        payload = route.request.post_data_json
        assert payload["rev"] == current["rev"]
        target = payload["chapterId"]
        rev = current["rev"] + 1
        roles = copy.deepcopy(current["roles"])
        current = copy.deepcopy(states.get(target) or chapter(int(target.split("-")[-1])))
        current["roles"] = roles
        current["rev"] = rev
        if current["preview"]:
            current["preview"]["rev"] = rev
        library["activeChapterId"] = target
        route.fulfill(json=current)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1080})
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/**", route_api)
            demo_audio = next(WEB.parents[1].glob("*试听.mp3"), None)
            if demo_audio:
                page.route("**/audio/**", lambda route: route.fulfill(path=str(demo_audio), content_type="audio/mpeg"))
            page.goto(origin)
            expect(page.locator(".script-line")).to_have_count(300)
            expect(page.locator("#nav-role-count")).to_have_text("3")
            expect(page.locator("#role-tabs .role-tab")).to_have_count(3)
            expect(page.locator("#role-tabs [data-role='']")).to_have_text("全部")
            expect(page.locator("#dialogue-role option")).to_have_count(3)
            expect(page.locator("#dialogue-role option[value='chu']")).to_have_count(0)
            assert page.locator("#role-tabs [data-role='chu']").count() == 0
            assert page.locator(".speaker-picker select").first.locator("option[value='chu']").count() == 1
            expect(page.locator("#chapter-select option")).to_have_count(434)
            expect(page.locator("#chapter-position")).to_have_text("1 / 434")
            expect(page.locator("#chapter-previous")).to_be_disabled()
            expect(page.locator("#model-select option")).to_have_count(3)
            expect(page.locator("#model-help")).to_contain_text("复用角色参考音")
            expect(page.locator("#role-sample")).to_be_visible()
            if demo_audio:
                page.locator("#role-sample").click()
                page.wait_for_function("document.querySelector('#audio-player').currentTime > 0")
                assert page.locator("#audio-player").get_attribute("src").endswith("/audio/voices/narrator.mp3")
                page.locator("#role-sample").click()
                assert page.locator("#audio-player").evaluate("audio => audio.paused")
            expect(page.locator("#preview-play")).to_be_enabled()
            page.screenshot(path=str(ARTIFACTS / "library-desktop.png"))

            # Chapter state and text search compose, including old playable audio and empty results.
            page.locator('[data-open-status="generated"]').click()
            expect(page.locator('.catalog-chapter')).to_have_count(2)
            expect(page.locator('[data-chapter-id="chapter-208"]')).to_contain_text("有历史音频")
            page.locator('#chapter-search').fill("208")
            expect(page.locator('.catalog-chapter')).to_have_count(1)
            page.locator('[data-audio-status="ungenerated"]').click()
            expect(page.locator('.catalog-chapter')).to_have_count(0)
            expect(page.locator('#catalog-list')).to_contain_text("没有符合条件")
            page.locator('#chapter-search').fill("")
            expect(page.locator('.catalog-chapter')).to_have_count(432)
            page.keyboard.press("Escape")

            # A filtered view keeps original line numbers and saves the complete chapter.
            page.locator("#role-tabs [data-role='bai']").click()
            expect(page.locator("#dialogue-role")).to_have_value("bai")
            expect(page.locator('.script-line')).to_have_count(2)
            expect(page.locator('.line-number')).to_have_text(['10', '12'])

            # Role selection composes with an independent text filter.
            page.locator('#script-search').fill('第1章第12句')
            expect(page.locator('.script-line')).to_have_count(1)
            page.locator('#dialogue-role').select_option('narrator')
            expect(page.locator('#script-search')).to_have_value('第1章第12句')
            expect(page.locator('.script-line')).to_have_count(0)
            page.locator('#dialogue-role').select_option('bai')
            expect(page.locator('.script-line')).to_have_count(1)
            page.locator('#script-search').fill('')
            expect(page.locator('.script-line')).to_have_count(2)
            page.locator("[data-line='shared-11'] .line-text").fill('人物筛选中修改第十二句')
            page.locator('#save-button').click()
            expect(page.locator('#save-status')).to_have_text('已保存')
            assert len(current['lines']) == 300
            assert current['lines'][11]['text'] == '人物筛选中修改第十二句'
            assert current['lines'][0]['text'] == '第1章第1句，完整章节台词。'
            # Clicking All clears both filters, including a stale line search.
            page.locator('#script-search').fill('不存在的对白')
            expect(page.locator('.script-line')).to_have_count(0)
            page.locator("#role-tabs [data-role='']").click()
            expect(page.locator('#dialogue-role')).to_have_value('')
            expect(page.locator('#script-search')).to_have_value('')
            expect(page.locator('#role-tabs [data-role=""]')).to_have_attribute('aria-pressed', 'true')
            expect(page.locator('.script-line')).to_have_count(300)

            page.locator('[data-view="roles"]').click()
            page.locator('[data-show-dialogue="bai"]').click()
            expect(page.locator('#dialogue-role')).to_have_value('bai')
            expect(page.locator('.script-line')).to_have_count(2)
            page.screenshot(path=str(ARTIFACTS / "dialogue-desktop.png"))
            page.locator('.speaker-picker select').first.select_option('narrator')
            expect(page.locator('.script-line')).to_have_count(1)
            expect(page.locator('.line-number')).to_have_text('12')
            page.locator('#script-search').fill('不存在的对白')
            expect(page.locator('.script-line')).to_have_count(0)
            expect(page.locator('#script-lines')).to_contain_text('当前筛选下没有台词')
            page.locator('#clear-script-filters').click()
            expect(page.locator('.script-line')).to_have_count(300)

            # Search line numbers and directions; a 300-line chapter remains editable.
            page.locator("#script-search").fill("300")
            expect(page.locator(".script-line")).to_have_count(1)
            page.locator(".direction-input").fill("压低声音，先迟疑再坚定。")
            page.locator("#script-search").fill("先迟疑")
            expect(page.locator(".script-line")).to_have_count(1)
            expect(page.locator(".line-number")).to_have_text("300")
            page.locator("#script-search").fill("")
            expect(page.locator(".script-line")).to_have_count(300)

            # Assigning a full-book speaker adds it to this chapter's voice tabs.
            page.locator(".speaker-picker select").first.select_option("chu")
            expect(page.locator("#role-tabs .role-tab")).to_have_count(4)
            expect(page.locator("#role-tabs [data-role='chu']")).to_be_visible()
            expect(page.locator("#dialogue-role option[value='chu']")).to_have_count(1)
            expect(page.locator("#nav-role-count")).to_have_text("3")
            page.locator(".speaker-picker select").first.select_option("narrator")
            expect(page.locator("#role-tabs .role-tab")).to_have_count(3)
            expect(page.locator("#dialogue-role option[value='chu']")).to_have_count(0)

            # Editing or adding a book-wide voice leaves the current script alone.
            original_line_count = page.locator(".script-line").count()
            page.locator('[data-view="roles"]').click()
            expect(page.locator("#roles-grid .role-card")).to_have_count(3)
            page.locator("#roles-grid [data-edit-role='chu']").click()
            expect(page.locator("#book-role-dialog")).to_be_visible()
            page.locator("#role-editor [data-role-field='voice']").fill("全书人物编辑，尚未加入当前章。")
            page.locator("#close-book-role").click()
            expect(page.locator("#roles-view")).to_be_visible()
            expect(page.locator("#roles-grid .role-card")).to_have_count(3)
            expect(page.locator(".script-line")).to_have_count(original_line_count)
            page.locator("#add-role-page").click()
            expect(page.locator("#book-role-dialog")).to_be_visible()
            page.locator("#role-editor [data-role-field='name']").fill("全书待用角色")
            page.locator("#close-book-role").click()
            expect(page.locator("#nav-role-count")).to_have_text("4")
            page.locator('[data-view="script"]').click()
            expect(page.locator("#role-tabs .role-tab")).to_have_count(3)
            expect(page.locator("#dialogue-role option")).to_have_count(3)
            expect(page.locator(".speaker-picker select").first.locator("option")).to_have_count(4)
            expect(page.locator(".script-line")).to_have_count(original_line_count)
            page.locator("#save-button").click()
            expect(page.locator("#save-status")).to_have_text("已保存")

            # Failed automatic save blocks open and retains both text and current selection.
            save_conflict = True
            page.locator(".line-text").first.fill("切章冲突仍保留的台词")
            page.locator("#chapter-select").select_option("chapter-2")
            expect(page.locator("#notice-text")).to_contain_text("保存冲突")
            expect(page.locator("#chapter-select")).to_have_value("chapter-1")
            expect(page.locator(".line-text").first).to_have_value("切章冲突仍保留的台词")
            assert ("POST", "/api/library/open") not in requests
            save_conflict = False

            # Successful switching saves edits, freezes the workspace, and clears obsolete audio.
            hold_open = True
            page.locator("#chapter-next").click()
            page.wait_for_timeout(100)
            assert pending_open is not None
            assert page.locator("#workspace").evaluate("element => element.inert")
            expect(page.locator("#chapter-select")).to_be_disabled()
            assert current["lines"][0]["text"] == "切章冲突仍保留的台词"
            assert current["lines"][-1]["direction"] == "压低声音，先迟疑再坚定。"
            finish_open(pending_open)
            hold_open = False
            expect(page.locator("#chapter-select")).to_have_value("chapter-2")
            expect(page.locator("#role-tabs .role-tab")).to_have_count(3)
            expect(page.locator("#role-tabs [data-role='chu']")).to_be_visible()
            expect(page.locator("#role-tabs [data-role='bai']")).to_have_count(0)
            expect(page.locator("#dialogue-role option[value='bai']")).to_have_count(0)
            expect(page.locator("#nav-role-count")).to_have_text("4")
            expect(page.locator("#preview-play")).to_be_disabled()
            expect(page.locator("#preview-download")).not_to_be_visible()
            expect(page.locator(".line-text").first).to_have_value("第2章第1句，完整章节台词。")
            assert not page.locator("#workspace").evaluate("element => element.inert")

            # Old chapter line IDs may collide, but its recordings never attach here.
            current["jobs"] = [{"id": "old-recording", "chapterId": "chapter-1", "kind": "line", "lineId": "shared-0", "status": "done", "url": "/audio/old.mp3", "chapter": "第1章", "createdAt": "2026-11-11T00:00:00+08:00"}]
            page.locator('[data-view="jobs"]').click()
            expect(page.locator(".job-card")).to_have_count(1)
            expect(page.locator(".job-main")).to_contain_text("第1章")
            page.locator('[data-view="script"]').click()
            expect(page.locator(".line-listen")).to_have_count(0)

            # Completed chapter timing cues permit instant per-line replay with no new generation.
            current["jobs"].append({"id":"cued", "chapterId":"chapter-2", "kind":"chapter", "status":"done", "url":"/audio/demo.mp3", "createdAt":"2026-11-11T01:00:00+08:00"})
            current["preview"] = {"jobId":"cued", "url":"/audio/demo.mp3", "duration":31, "stale":False}
            page.locator('[data-view="jobs"]').click()
            expect(page.locator(".job-card")).to_have_count(2)
            page.locator('[data-view="script"]').click()
            expect(page.locator(".line-listen")).to_have_count(1)
            field = page.locator(".line-text").first.element_handle()
            page.locator(".direction-input").first.fill("回听前保留的编辑")
            expect(page.locator(".line-listen").first).to_be_visible()
            if demo_audio:
                page.locator(".line-listen").first.click()
                page.wait_for_function("document.querySelector('#audio-player').currentTime > .1")
                page.wait_for_function("document.querySelector('#audio-player').paused && document.querySelector('#audio-player').currentTime >= .6")
                assert page.locator("#audio-player").evaluate("audio => audio.currentTime < 1.2")
            assert page.locator(".line-text").first.evaluate("(element, original) => element === original", field)
            assert ("POST", "/api/jobs") not in requests

            # Empty chapters have no chapter voice tabs, while the global cast
            # remains available for assigning a speaker after adding a line.
            page.locator("#chapter-select").select_option("chapter-3")
            expect(page.locator("#chapter-select")).to_have_value("chapter-3")
            expect(page.locator(".script-line")).to_have_count(0)
            expect(page.locator("#role-tabs .role-tab")).to_have_count(1)
            expect(page.locator("#role-tabs [data-role='']")).to_have_text("全部")
            expect(page.locator("#nav-role-count")).to_have_text("4")
            expect(page.locator("#dialogue-role option")).to_have_count(1)
            expect(page.locator(".speaker-picker")).to_have_count(0)
            page.locator("#add-line").click()
            expect(page.locator("#role-tabs .role-tab")).to_have_count(2)
            expect(page.locator("#dialogue-role option")).to_have_count(2)
            expect(page.locator(".speaker-picker select").first.locator("option")).to_have_count(4)
            page.locator("#chapter-select").select_option("chapter-2")
            expect(page.locator("#role-tabs .role-tab")).to_have_count(3)
            expect(page.locator("#role-tabs [data-role='chu']")).to_be_visible()
            expect(page.locator("#dialogue-role option[value='bai']")).to_have_count(0)

            # Open revision failures do not throw away the chapter or restored saved edits.
            open_conflict = True
            page.locator("#chapter-previous").click()
            expect(page.locator("#notice-text")).to_contain_text("切换冲突")
            expect(page.locator("#chapter-select")).to_have_value("chapter-2")
            open_conflict = False
            page.locator("#chapter-previous").click()
            expect(page.locator("#chapter-select")).to_have_value("chapter-1")
            expect(page.locator(".line-text").first).to_have_value("切章冲突仍保留的台词")
            expect(page.locator("#preview-play")).to_be_enabled()

            # Chapter-specific drafts remain isolated, including explicit recovery on return.
            page.evaluate("""roles => {
                const draft = {chapterId: 'chapter-2', rev: 2, title: '没钱修什么仙', chapter: '第2章 · 章节目录测试', model: 'zipvoice', roles, lines: [{id:'offline',role:'narrator',text:'第二章离线草稿',direction:'轻声'}], savedAt:Date.now()};
                localStorage.setItem('shengjian-draft:novel:chapter-2', JSON.stringify(draft));
            }""", copy.deepcopy(current["roles"]))
            page.locator("#chapter-next").click()
            expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#confirm-yes").click()
            expect(page.locator(".line-text").first).to_have_value("第二章离线草稿")
            expect(page.locator("#save-status")).to_have_text("有未保存修改")
            page.locator("#chapter-previous").click()
            expect(page.locator("#chapter-select")).to_have_value("chapter-1")
            expect(page.locator(".line-text").first).to_have_value("切章冲突仍保留的台词")

            # Searchable catalog supports keyboard navigation and numbered chapter choice.
            page.locator("#catalog-open").click()
            page.locator("#chapter-search").fill("434")
            expect(page.locator(".catalog-chapter")).to_have_count(1)
            page.locator('.catalog-chapter').focus()
            page.keyboard.press("Enter")
            expect(page.locator("#chapter-position")).to_have_text("434 / 434")
            expect(page.locator("#chapter-next")).to_be_disabled()

            # A late state poll from a previous chapter cannot replace the new chapter preview.
            hold_state = True
            page.locator('[data-view="jobs"]').click()
            page.wait_for_timeout(100)
            assert pending_state is not None
            late_state = copy.deepcopy(current)
            late_state["jobs"] = [{"id":"late", "status":"done", "kind":"chapter", "url":"/audio/old.mp3"}]
            page.locator("#chapter-previous").click()
            expect(page.locator("#chapter-position")).to_have_text("433 / 434")
            pending_state.fulfill(json=late_state)
            hold_state = False
            expect(page.locator("#preview-play")).to_be_disabled()
            expect(page.locator("#listen-title")).to_have_text("第433章 · 章节目录测试")

            # Narrow-screen evidence with the full catalog and hundreds of editable rows.
            page.set_viewport_size({"width": 375, "height": 812})
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
            page.screenshot(path=str(ARTIFACTS / "library-mobile.png"))
            expect(page.locator(".script-line")).to_have_count(300)
            expect(page.locator("#dialogue-role option[value='bai']")).to_have_count(1)
            expect(page.locator("#role-tabs [data-role='bai']")).to_be_visible()
            page.locator("#role-tabs [data-role='bai']").click()
            expect(page.locator('#dialogue-role')).to_have_value('bai')
            expect(page.locator('.script-line')).to_have_count(2)
            page.locator('.script-filters').scroll_into_view_if_needed()
            page.screenshot(path=str(ARTIFACTS / "dialogue-mobile.png"))
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
            page.locator("#role-tabs [data-role='']").click()
            expect(page.locator('#dialogue-role')).to_have_value('')
            expect(page.locator('#script-search')).to_have_value('')
            expect(page.locator('.script-line')).to_have_count(300)
            page.locator("#catalog-open").click()
            expect(page.locator("#catalog-dialog")).to_be_visible()
            page.locator('[data-audio-status="generated"]').click()
            expect(page.locator('.catalog-chapter')).to_have_count(2)
            assert not page.evaluate("document.querySelector('#catalog-dialog').scrollWidth > document.querySelector('#catalog-dialog').clientWidth")
            page.screenshot(path=str(ARTIFACTS / "library-catalog-mobile.png"))
            page.keyboard.press("Escape")
            expect(page.locator("#catalog-dialog")).not_to_be_visible()

            # Reassigning the only remaining line for a speaker returns to All.
            page.locator("#chapter-select").select_option("chapter-1")
            expect(page.locator("#chapter-select")).to_have_value("chapter-1")
            page.locator("#role-tabs [data-role='bai']").click()
            expect(page.locator(".script-line")).to_have_count(1)
            expect(page.locator("#dialogue-role")).to_have_value("bai")
            page.locator(".speaker-picker select").select_option("narrator")
            expect(page.locator("#dialogue-role")).to_have_value("")
            expect(page.locator("#script-search")).to_have_value("")
            expect(page.locator(".script-line")).to_have_count(300)
            expect(page.locator("#role-tabs [data-role='bai']")).to_have_count(0)
            expect(page.locator("#dialogue-role option[value='bai']")).to_have_count(0)
            assert not errors, errors
            browser.close()
        print("PASS: 434-chapter navigation, generated/ungenerated and text filters, full-book role navigation with chapter-only voice tabs, unused-role editing and creation, role reassignment and refresh, empty chapters, role filtering with original line numbers and complete chapter save, role cards, 300 editable rows, auto-save, conflict retention, frozen switch, chapter-scoped drafts, previews/history isolation, late polling, chapter cue playback, backend models/samples, keyboard catalog, desktop/mobile, no browser errors")
    finally:
        server.shutdown()
        server.server_close()

if __name__ == "__main__":
    run()
