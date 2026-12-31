"""Isolated browser coverage for hearing and approving voices before production."""
import copy
import functools
import io
import json
import os
from pathlib import Path
import threading
import wave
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
    server = LocalHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(WEB)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    roles = []
    for number in range(8):
        role = copy.deepcopy(SEED["roles"][0])
        role.update(id=f"role-{number}", name="旁白" if not number else f"人物{number}")
        roles.append(role)
    current = copy.deepcopy(SEED)
    current.update(title="新书声线确认", libraryId="review-book", chapterId="ch-100", chapter="第100章",
                   model="q4", models=[{"id": "q4", "label": "测试模型", "available": True}],
                   roles=roles, lines=[], jobs=[], roleSamples={}, rev=1, preview=None)
    reviews = [{"roleId": role["id"], "name": role["name"], "identity": role["id"],
                "status": "missing", "sampleToken": None, "sampleUrl": None} for role in roles]
    prepare_requests = []
    production_requests = []
    confirmation_requests = []
    errors = []
    prepare_failure = False
    confirm_failure = False
    state_read_failure = False
    review_read_failure = False
    sample_generation = 0
    library = {"id": "review-book", "title": current["title"], "activeChapterId": "ch-100",
               "chapters": [{"id": f"ch-{number}", "name": f"第{number}章", "audioStatus": "ungenerated"}
                            for number in (100, 101)]}
    audio_bytes = io.BytesIO()
    with wave.open(audio_bytes, "wb") as sample:
        sample.setnchannels(1)
        sample.setsampwidth(2)
        sample.setframerate(16000)
        sample.writeframes(b"\x00\x00" * 24000)

    def refresh_review():
        cast = reviews[:7 if current["chapterId"] == "ch-100" else 8]
        current["voiceReview"] = {"libraryId": current["libraryId"], "chapterId": current["chapterId"],
                                  "model": current["model"], "roles": copy.deepcopy(cast),
                                  "pendingCount": sum(row["status"] != "confirmed" for row in cast)}
        current["lines"] = [{"id": f"line-{i}", "role": role["roleId"], "text": f"这是{role['name']}的台词。",
                             "direction": "自然说话"} for i, role in enumerate(cast)]

    refresh_review()

    def route_api(route):
        nonlocal sample_generation
        path = route.request.url.split(origin)[-1]
        method = route.request.method
        payload = route.request.post_data_json if method in ("POST", "PUT") else None
        if path == "/api/state" and method == "GET":
            if state_read_failure:
                route.fulfill(status=503, json={"error": "状态服务暂时不可用"})
                return
            route.fulfill(json=current)
        elif path == "/api/state" and method == "PUT":
            old_roles = current["roles"]
            current.update(payload)
            current["rev"] += 1
            for old, new in zip(old_roles, current["roles"]):
                if old["voice"] != new["voice"]:
                    row = next(row for row in reviews if row["roleId"] == new["id"])
                    row.update(status="missing", sampleToken=None, sampleUrl=None)
            refresh_review()
            route.fulfill(json=current)
        elif path == "/api/library":
            route.fulfill(json=library)
        elif path == "/api/library/open":
            current.update(chapterId=payload["chapterId"], chapter=f"第{payload['chapterId'][3:]}章", rev=current["rev"] + 1)
            library["activeChapterId"] = current["chapterId"]
            refresh_review()
            route.fulfill(json=current)
        elif path.startswith("/api/voice-review?") and method == "GET":
            if review_read_failure:
                route.fulfill(status=503, json={"error": "声线状态暂时不可用"})
                return
            route.fulfill(json=current["voiceReview"])
        elif path == "/api/voice-review/prepare":
            if prepare_failure:
                route.fulfill(status=503, json={"error": "试音引擎暂时不可用"})
                return
            selected = payload.get("roleIds")
            missing = [row for row in current["voiceReview"]["roles"] if row["status"] == "missing"
                       and (selected is None or row["roleId"] in selected)]
            prepare_requests.append([row["roleId"] for row in missing])
            sample_generation += 1
            for row in missing:
                stored = next(item for item in reviews if item["roleId"] == row["roleId"])
                token = f"{stored['roleId']}-{sample_generation}"
                stored.update(status="ready", sampleToken=token, sampleUrl=f"/audio/review/{token}.wav")
            refresh_review()
            route.fulfill(json={"id": None, "voiceReview": current["voiceReview"]})
        elif path == "/api/voice-review/confirm":
            assert payload['libraryId'] == current['libraryId']
            selected = payload.get('samples', [payload])
            confirmation_requests.append(selected)
            rows = [next(item for item in reviews if item['roleId'] == sample['roleId']) for sample in selected]
            assert all(sample['sampleToken'] == row['sampleToken'] for sample, row in zip(selected, rows))
            if confirm_failure:
                row = rows[0]
                row["sampleToken"] += "-changed"
                row["sampleUrl"] = f"/audio/review/{row['sampleToken']}.wav"
                refresh_review()
                route.fulfill(status=409, json={"error": "声线试听已变更，请重新试听后确认", "voiceReview": current["voiceReview"]})
                return
            for row in rows:
                row['status'] = 'confirmed'
            refresh_review()
            route.fulfill(json=current)
        elif path == "/api/jobs" and method == "POST":
            production_requests.append(payload)
            route.fulfill(json={"id": f"production-{len(production_requests)}"})
        else:
            route.fulfill(status=404, json={"error": f"Unexpected {method} {path}"})

    def directly_confirm(page, role_id):
        card = page.locator(f'[data-review-role="{role_id}"]')
        button = card.locator("[data-confirm-voice]")
        expect(button).to_be_enabled()
        button.click()
        expect(card.locator(".voice-review-status")).to_have_text("已确认")

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1080})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/**", route_api)
            page.route("**/audio/**", lambda route: route.fulfill(body=audio_bytes.getvalue(), content_type="audio/wav"))
            page.goto(origin)
            expect(page.locator(".script-line")).to_have_count(7)
            page.locator("#generate-chapter").click()
            expect(page.locator("#voice-review-dialog")).to_be_visible()
            expect(page.locator("#voice-review-list audio")).to_have_count(7)
            assert len(production_requests) == 0
            expect(page.locator("#voice-review-continue")).to_be_enabled()
            expect(page.locator("#voice-review-summary")).to_contain_text(current['title'])
            expect(page.locator('[data-confirm-voice="role-0"]')).to_be_enabled()
            page.locator('[data-review-role="role-0"] audio').evaluate("async player => { player.muted=true; await player.play(); player.pause(); }")
            assert page.locator('[data-review-role="role-0"] audio').evaluate('player => player.currentTime < player.duration')
            page.screenshot(path=str(ARTIFACTS / "voice-review-desktop.png"))
            page.locator("#voice-review-continue").click()
            expect(page.locator("#voice-review-dialog")).not_to_be_visible()
            page.wait_for_function("document.querySelector('#toast').textContent.includes('本章已加入')")
            assert len(production_requests) == 1
            assert len(confirmation_requests)==1 and len(confirmation_requests[0])==7
            assert prepare_requests == [[f"role-{i}" for i in range(7)]]

            page.locator("#chapter-next").click()
            expect(page.locator(".script-line")).to_have_count(8)
            page.locator("#generate-chapter").click()
            expect(page.locator("#voice-review-list audio")).to_have_count(8)
            expect(page.locator("#voice-review-summary")).to_contain_text("1 位待确认")
            assert prepare_requests[-1] == ["role-7"]
            assert len(production_requests) == 1
            page.set_viewport_size({"width": 390, "height": 844})
            page.screenshot(path=str(ARTIFACTS / "voice-review-mobile.png"))
            assert page.locator("#voice-review-dialog").evaluate("element => element.scrollWidth <= element.clientWidth + 1")
            page.locator("#voice-review-continue").click()
            page.wait_for_function("document.querySelector('#toast').textContent.includes('本章已加入')")
            assert len(production_requests) == 2
            assert [s['roleId'] for s in confirmation_requests[-1]]==['role-7']

            page.set_viewport_size({"width": 1440, "height": 1080})
            page.locator("#role-tabs [data-role='role-0']").click()
            page.locator('[data-role-field="voice"]').fill("新的温暖男声")
            current["jobs"] = [{"id": "other-chapter-voices", "kind": "voices", "status": "queued",
                                "chapterId": "ch-100", "model": "q4", "progress": 0, "total": 1}]
            prepare_failure = True
            page.locator(".line-generate").first.click()
            expect(page.locator("#voice-review-error")).to_contain_text("样音准备失败")
            expect(page.locator("#voice-review-prepare")).to_be_enabled()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.locator("#nav-job-count")).to_have_text("1")
            expect(page.locator("#voice-review-prepare")).to_be_enabled()
            assert len(production_requests) == 2
            prepare_failure = False
            page.locator("#voice-review-prepare").click()
            expect(page.locator("#voice-review-list audio")).to_have_count(1)
            assert prepare_requests[-1] == ["role-0"]
            confirm_failure = True
            card = page.locator('[data-review-role="role-0"]')
            expect(card.locator("[data-confirm-voice]")).to_be_enabled()
            card.locator("[data-confirm-voice]").click()
            expect(page.locator("#voice-review-error")).to_contain_text("声线试听已变更")
            expect(card.locator("[data-confirm-voice]")).to_be_enabled()
            confirm_failure = False
            directly_confirm(page, "role-0")
            page.locator("#voice-review-continue").click()
            page.wait_for_function("document.querySelector('#toast').textContent.includes('本句已加入')")
            assert len(production_requests) == 3
            assert production_requests[-1]["kind"] == "line"

            state_read_failure = True
            review_read_failure = True
            page.locator("#review-chapter-voices").click()
            expect(page.locator("#voice-review-error")).to_contain_text("无法读取声线状态")
            expect(page.locator("#voice-review-continue")).to_be_disabled()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.locator("#voice-review-error")).to_contain_text("声线状态暂时无法核对")
            expect(page.locator("#voice-review-continue")).to_be_disabled()
            assert len(production_requests) == 3
            state_read_failure = False
            review_read_failure = False
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.locator("#voice-review-continue")).to_be_enabled()
            expect(page.locator("#voice-review-error")).not_to_be_visible()
            page.locator("#voice-review-continue").click()
            # A pause belongs to a role in the script but uses no reference voice.
            reviews[0].update(status="missing", sampleToken=None, sampleUrl=None)
            refresh_review()
            current["lines"].append({"id": "pause", "role": "role-0", "text": "……", "direction": ""})
            page.reload()
            page.locator('[data-line="pause"] .line-generate').click()
            page.wait_for_function("document.querySelector('#toast').textContent.includes('本句已加入')")
            assert production_requests[-1].get('lineId') == 'pause'
            expect(page.locator('#voice-review-dialog')).not_to_be_visible()
            # An available role can be confirmed while another is still missing.
            reviews[0].update(status='ready', sampleToken='ready-subset', sampleUrl='/audio/review/ready-subset.wav')
            reviews[1].update(status='missing', sampleToken=None, sampleUrl=None)
            refresh_review()
            page.reload()
            prepare_failure = True
            page.locator('#review-chapter-voices').click()
            expect(page.locator('#voice-review-continue')).to_be_disabled()
            expect(page.locator('#voice-review-confirm-all')).to_be_enabled()
            before = len(production_requests)
            page.locator('#voice-review-confirm-all').click()
            expect(page.locator('#voice-review-summary')).to_contain_text('1 位待确认')
            assert reviews[0]['status']=='confirmed' and reviews[1]['status']=='missing'
            assert len(production_requests)==before
            expect(page.locator('#voice-review-continue')).to_be_disabled()
            prepare_failure = False
            page.locator('#voice-review-prepare').click()
            expect(page.locator('#voice-review-continue')).to_be_enabled()
            page.locator('#voice-review-continue').click()
            expect(page.locator('#voice-review-dialog')).not_to_be_visible()
            assert not errors, errors
            browser.close()
            print("PASS voice review UI: optional audition, one-click seven-role confirm and generate, next chapter one new role, stale rejection, retry, unrelated job isolation, network recovery, single-line and pause gates, desktop/mobile screenshots")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run()
