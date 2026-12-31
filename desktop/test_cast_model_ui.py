"""Browser regression for per-role and batch model selection."""
import threading
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

if not __package__:  # Support running this browser fixture directly.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.local_http import LocalHTTPServer

from desktop.test_comparison_ui import Handler


def test_cast_model_selection():
    server = LocalHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    roles = [dict(id=key, name=name, text="我们先到这里看看。", chapterId="ch-20", lineId=f"line-{key}",
                  signature=f"signature-{key}", referenceId=None, ready=True)
             for key, name in (("narrator", "旁白"), ("hero", "力追远"))]
    states = {}
    calls = []

    def state_for(book):
        return states.setdefault(book, dict(bookId=book, active=False, phase="idle", candidates=[], adoptions={}, history=[]))

    def route_cast(route):
        request = route.request
        body = request.post_data_json or {} if request.method == "POST" else {}
        book = body.get("bookId") or request.headers["x-airead-book"]
        state = state_for(book)
        action = request.url.rsplit("/", 1)[-1]
        calls.append((book, action, body))
        if action == "select":
            chapter_range = body.get("chapterRange") or {}
            selected_roles = roles[1:] if chapter_range.get("startChapterId") == "ch-30" else roles[:1] if chapter_range.get("startChapterId") == "ch-40" else roles
            route.fulfill(json={**state, "roles": [{**role, "adoption": state["adoptions"].get(role["id"])} for role in selected_roles]})
        elif action == "start":
            for role in roles:
                if role["id"] in body["roleIds"]:
                    model = body["roleModels"].get(role["id"], body["model"])
                    state["candidates"].append({**role, "id": f"candidate-{len(state['candidates'])}",
                                                "roleId": role["id"], "model": model, "status": "done", "url": "/sample.wav"})
            state["phase"] = "done"
            route.fulfill(json=state)
        elif action == "adopt":
            for candidate in state["candidates"]:
                if candidate["id"] in body["candidateIds"]:
                    state["adoptions"][candidate["roleId"]] = dict(candidateId=candidate["id"], model=candidate["model"])
            route.fulfill(json=state)
        elif action == "rollback":
            state["adoptions"].pop(body["roleId"], None)
            route.fulfill(json=state)
        else:
            route.fulfill(json=state)

    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/desktop/desktop.css">
    <body style="margin:20px"><button data-view="roles">角色声线</button>
    <select id="model-select"><option value="qwen3">Qwen3</option><option value="cosyvoice3">CosyVoice3</option></select>
    <main id="roles-view"><div id="roles-grid"></div></main>
    <script type="module">
      import {mountCast} from '/desktop/cast.js';
      let book='first', blocked=false, chapter='ch-20', selectedRange={startChapterId:'ch-20',endChapterId:'ch-25'};
      document.querySelector('[data-view="roles"]').onclick=()=>{document.querySelector('#roles-view').hidden=false;};
      const cast=mountCast({save:async()=>true,ask:async()=>true,getBookId:()=>book,getModel:()=>'qwen3',
        getModels:()=>[{id:'qwen3',label:'Qwen3-TTS',ready:true},{id:'cosyvoice3',label:'CosyVoice3',ready:true},
          {id:'indextts2',label:'IndexTTS2',ready:true},{id:'voxcpm1',label:'VoxCPM 0.5B',ready:false}],
        getRange:mode=>mode==='all'?null:mode==='chapter'?{startChapterId:chapter,endChapterId:chapter}:selectedRange,
        getSelectedSample:()=>({chapterId:chapter,lineIds:['line-hero']}),
        busy:()=>blocked,refresh:async()=>cast.update({})});
      window.switchBook=async id=>{book=id;await cast.update({});};
      window.blockCast=async value=>{blocked=value;await cast.update({});};
      window.tickCast=()=>cast.update({});
      window.hideCast=()=>{document.querySelector('#roles-view').hidden=true;};
      window.setChapter=id=>{chapter=id;};
      window.setRange=(start,end)=>{selectedRange={startChapterId:start,endChapterId:end};};
      await cast.update({});
    </script></body></html>"""
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1200, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/fixture", lambda route: route.fulfill(body=html, content_type="text/html"))
            page.route("**/desktop/voice-cast**", route_cast)
            page.route("**/sample.wav", lambda route: route.fulfill(body=b"", content_type="audio/wav"))
            page.goto(origin + "/fixture")
            expect(page.locator(".desktop-cast-role")).to_have_count(2)
            expect(page.locator('#cast-model option[value="voxcpm1"]')).to_be_disabled()
            hero = page.locator('[data-role-id="hero"]')
            narrator = page.locator('[data-role-id="narrator"]')
            narrator.locator("[data-cast-select]").uncheck()
            page.locator("#cast-missing").check()
            page.evaluate("tickCast()")
            expect(narrator.locator("[data-cast-select]")).not_to_be_checked()
            narrator.locator("[data-role-model]").select_option("indextts2")
            page.evaluate("tickCast()")
            expect(hero.locator("[data-cast-select]")).to_be_checked()
            expect(narrator.locator("[data-cast-select]")).not_to_be_checked()
            page.locator("#cast-model").select_option("cosyvoice3")
            page.evaluate("tickCast()")
            expect(narrator.locator("[data-cast-select]")).not_to_be_checked()
            page.locator("#cast-check-none").click()
            page.locator("#cast-refresh").click()
            expect(page.locator("[data-cast-select]:checked")).to_have_count(0)
            hero.locator("[data-sample]").click()
            expect(page.locator("[data-cast-select]:checked")).to_have_count(0)
            page.locator("#cast-missing").uncheck()
            page.evaluate("tickCast()")
            page.locator("#cast-check-all").click()
            page.locator("#cast-start").click()
            expect(page.locator(".desktop-cast-audio audio")).to_have_count(2)
            payload = [body for _, action, body in calls if action == "start"][-1]
            assert payload["roleIds"] == ["narrator", "hero"]
            assert payload["model"] == "cosyvoice3"
            assert payload["roleModels"] == {"narrator": "indextts2"}
            page.locator("#cast-adopt-all").click()
            expect(narrator.locator(".desktop-cast-role-model")).to_contain_text("当前声线 · IndexTTS2")
            expect(hero.locator(".desktop-cast-role-model")).to_contain_text("当前声线 · CosyVoice3")
            page.locator("#cast-check-none").click()
            hero.locator("[data-role-model]").select_option("qwen3")
            hero.locator("[data-role-start]").click()
            expect(hero.locator("[data-adopt]")).to_be_enabled()
            payload = [body for _, action, body in calls if action == "start"][-1]
            assert payload["roleIds"] == ["hero"]
            assert payload["roleModels"] == {"hero": "qwen3"}
            assert payload["onlyMissing"] is False
            hero.locator("[data-adopt]").click()
            expect(hero.locator(".desktop-cast-role-model")).to_contain_text("当前声线 · Qwen3-TTS")
            page.locator("#cast-refresh").click()
            hero.locator("[data-rollback]").click()
            expect(hero.locator(".desktop-cast-role-model")).to_contain_text("当前声线 · 台本原声线")
            page.locator("#model-select").select_option("cosyvoice3")
            expect(hero.locator("[data-role-model]")).to_have_value("qwen3")
            page.evaluate("blockCast(true)")
            expect(hero.locator("[data-role-start]")).to_be_disabled()
            expect(hero.locator("[data-role-model]")).to_be_disabled()
            page.evaluate("blockCast(false)")
            expect(hero.locator("[data-role-start]")).to_be_enabled()
            artifacts = Path(os.environ.get("AIREAD_UI_ARTIFACTS") or Path("D:/A_GPT/AIRead-Desktop-QA/model-selection-ui"))
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / "cast-desktop.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(artifacts / "cast-mobile.png"), full_page=True)
            page.locator("#cast-scope").select_option("chapter")
            page.evaluate("tickCast()")
            expect(page.locator("[data-cast-select]:checked")).to_have_count(2)
            page.evaluate("hideCast();setChapter('ch-30')")
            page.locator('[data-view="roles"]').click()
            expect(page.locator(".desktop-cast-role")).to_have_count(1)
            expect(hero.locator("[data-cast-select]")).to_be_checked()
            last_selection = [body for _, action, body in calls if action == "select"][-1]
            assert last_selection["chapterRange"] == {"startChapterId": "ch-30", "endChapterId": "ch-30"}
            assert last_selection["samples"] == {}, "Samples from the previous scope must be discarded"
            page.locator("#cast-scope").select_option("range")
            page.evaluate("tickCast()")
            expect(page.locator(".desktop-cast-role")).to_have_count(2)
            page.evaluate("hideCast();setRange('ch-40','ch-45')")
            page.locator('[data-view="roles"]').click()
            expect(page.locator(".desktop-cast-role")).to_have_count(1)
            expect(narrator.locator("[data-cast-select]")).to_be_checked()
            page.locator("#cast-start").click()
            payload = [body for _, action, body in calls if action == "start"][-1]
            assert payload["roleIds"] == ["narrator"]
            assert payload["chapterRange"] == {"startChapterId": "ch-40", "endChapterId": "ch-45"}
            page.locator("#cast-scope").select_option("all")
            page.evaluate("tickCast()")
            page.evaluate("switchBook('second')")
            expect(hero.locator("[data-role-model]")).to_have_value("")
            expect(page.locator("#cast-model")).to_have_value("qwen3")
            expect(hero.locator("[data-adopt]")).to_be_disabled()
            assert calls[-1][0] == "second"
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
