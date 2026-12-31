"""Browser check for the desktop-only per-line delivery control."""
import copy
import json
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
import threading

from playwright.sync_api import sync_playwright, expect

if not __package__:  # Support running this browser fixture directly.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from studio.local_http import LocalHTTPServer


WEB = Path(__file__).resolve().parents[1]
SEED = json.loads((WEB.parent / "seed.json").read_text(encoding="utf-8"))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            body = (WEB / "index.html").read_text(encoding="utf-8").replace(
                '<html lang="zh-CN">', '<html lang="zh-CN" data-desktop="">').encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if self.path == "/api/state":
            raw = json.dumps(STATE, ensure_ascii=False).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
            return
        if self.path.startswith("/api/library"):
            raw = b'{"chapters":[]}'
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
            return
        return super().do_GET()

    def do_PUT(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        SAVED.append(payload)
        STATE.update(payload, rev=STATE["rev"] + 1)
        raw = json.dumps(STATE, ensure_ascii=False).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)


def run():
    global STATE, SAVED
    STATE = copy.deepcopy(SEED)
    STATE.update(title="节奏控制", chapter="第一章", model="qwen3", chapterId=None, libraryId=None,
                 lines=[{"id": "line-1", "role": STATE["roles"][0]["id"], "text": "向前走。", "direction": ""}],
                 models=[{"id": "qwen3", "label": "Qwen3", "available": True}], jobs=[], voiceReview={"roles": []})
    SAVED = []
    server = LocalHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin)
            select = page.get_by_role("combobox", name="第1句演绎节奏")
            expect(select).to_have_value("auto")
            assert select.locator("option").all_text_contents() == ["跟随场景", "常规", "对峙", "交锋", "急令", "转折", "收势"]
            expect(page.locator("#delivery-note")).to_be_visible()
            expect(page.locator("#delivery-note")).to_contain_text("不会朗读选项名称")
            select.focus()
            for _ in range(4):
                page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            expect(select).to_have_value("urgent")
            page.get_by_role("button", name="保存").click()
            expect(page.locator("#save-status")).to_have_text("已保存")
            assert SAVED[-1]["lines"][0]["delivery"] == "urgent"
            expect(page.locator(".script-line")).to_have_count(1)
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run()
