"""Project access-code sign-in for the HTTPS reverse proxy, including Bearer API access."""

import collections
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CONFIG = json.loads(Path(os.environ["AIREAD_AUTH"]).read_text())
KEY = bytes.fromhex(CONFIG["session_key"])
TTL = 30 * 86400
READER_TTL = 3600
READER_PATH = re.compile(
    r"(?:/api/v1/library/chapters(?:/[A-Za-z0-9_-]+)?|/api/jobs/[0-9a-f]{32}/cues"
    r"|/audio/(?:[0-9a-f]{32}|demo|voices/[A-Za-z0-9_-]+(?:/[0-9a-f]+)?)\.mp3)"
)
attempts = collections.defaultdict(collections.deque)


def code_ok(value):
    return hmac.compare_digest(hashlib.sha256(value.encode()).hexdigest(), CONFIG["code_sha256"])


def token():
    payload = f"{int(time.time()) + TTL}.{secrets.token_hex(16)}"
    return payload + "." + hmac.new(KEY, payload.encode(), "sha256").hexdigest()


def signed(value):
    try:
        end, nonce, mac = value.split(".")
        return int(time.time()) < int(end) <= int(time.time()) + TTL + 1 and hmac.compare_digest(
            mac, hmac.new(KEY, (end + "." + nonce).encode(), "sha256").hexdigest())
    except (ValueError, TypeError):
        return False


def reader_token():
    payload = f"reader.{int(time.time()) + READER_TTL}.{secrets.token_hex(16)}"
    return payload + "." + hmac.new(KEY, payload.encode(), "sha256").hexdigest()


def reader_authorized(value, uri, method):
    if method not in ("GET", "HEAD") or not READER_PATH.fullmatch(uri.partition("?")[0]):
        return False
    match = re.fullmatch(r"(reader\.([0-9]{1,12})\.[0-9a-f]{32})\.([0-9a-f]{64})", value)
    if not match or not int(time.time()) < int(match[2]) <= int(time.time()) + READER_TTL + 1:
        return False
    return hmac.compare_digest(match[3], hmac.new(KEY, match[1].encode(), "sha256").hexdigest())


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>登录 · 声间工作室</title>
<style>*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f0eef5;color:#252925;font-family:system-ui,"Microsoft YaHei",sans-serif;padding:24px}main{width:min(100%,440px);background:#fffefa;border:1px solid #d4d1c7;padding:38px;border-radius:18px;box-shadow:0 16px 60px #423b2010}.mark{display:inline-flex;align-items:center;gap:3px;height:42px;padding:0 9px;background:#7160c7;border-radius:10px}.mark i{width:3px;border-radius:4px;background:#fff3e3}h1{font:600 34px/1.3 Georgia,"Songti SC","SimSun",serif;margin:24px 0 8px}p{color:#64665e;font-size:14px;line-height:1.7}label{display:block;font-weight:600;font-size:14px;margin:28px 0 8px}input,button{width:100%;font:inherit;border-radius:8px;min-height:46px;padding:0 14px}input{border:1px solid #a4a599;background:#fff}button{border:0;cursor:pointer;background:#302b51;color:#fff;margin-top:16px;font-weight:600}input:focus-visible,button:focus-visible{outline:3px solid #8875cb;outline-offset:3px}.error{color:#a52e1f;margin-bottom:0}</style>
<main><span aria-hidden="true" class="mark"><i style="height:11px"></i><i style="height:22px"></i><i style="height:30px"></i><i style="height:16px"></i><i style="height:9px"></i></span><h1>声间工作室</h1><p>输入工作室访问码，继续编辑书稿与试听角色。</p><form action="/login" method="post"><label for="code">工作室访问码</label><input id="code" name="code" type="password" autocomplete="current-password" required autofocus maxlength="160"><button>进入工作室</button></form>MESSAGE</main></html>"""


class Gate(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *_):
        pass

    def send(self, status, body=b"", content_type="text/plain; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def page(self, status=200, error=""):
        message = f'<p role="alert" class="error">{html.escape(error)}</p>' if error else ""
        self.send(status, PAGE.replace("MESSAGE", message).encode(), "text/html; charset=utf-8")

    def json_response(self, status, payload):
        self.send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/login":
            return self.page()
        if path != "/verify":
            return self.send(404)
        auth = self.headers.get("Authorization", "")
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except (ValueError, CookieError):
            pass
        entry = cookies.get("__Host-airead")
        uri = self.headers.get("X-Forwarded-Uri", "")
        method = self.headers.get("X-Forwarded-Method", "")
        if entry and signed(entry.value):
            return self.send(200)
        if auth.startswith("Bearer "):
            value = auth[7:]
            if code_ok(value) or reader_authorized(value, uri, method):
                return self.send(200)
        if uri.startswith(("/api/", "/audio/")):
            return self.send(401, '{"error":"请先登录工作室。"}'.encode(), "application/json")
        self.send(303, headers=[("Location", "/login")])

    do_HEAD = do_GET

    def do_POST(self):
        if urlsplit(self.path).path != "/login":
            return self.send(404)
        origin = self.headers.get("Origin")
        if origin and (urlsplit(origin).scheme != "https" or urlsplit(origin).netloc != self.headers.get("Host")):
            return self.send(403)
        json_login = self.headers.get_content_type() == "application/json"
        def reject(status, message):
            if json_login:
                return self.json_response(status, {"error": message})
            return self.page(status, message)

        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return reject(400, "无法读取登录请求。")
        if not 0 < size <= 1024:
            return reject(413, "登录请求大小无效。")
        addr = self.headers.get("X-Forwarded-For", "unknown").split(",")[-1].strip()
        now = time.monotonic()
        if len(attempts) > 2048:
            for old in list(attempts):
                if not attempts[old] or attempts[old][-1] < now - 300:
                    attempts.pop(old)
        bucket = attempts[addr]
        while bucket and bucket[0] < now - 300:
            bucket.popleft()
        if len(bucket) >= 10:
            return reject(429, "尝试次数过多，请五分钟后再试。")
        raw = self.rfile.read(size)
        if json_login:
            try:
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("code"), str):
                    raise ValueError
                value = data["code"].strip()
                value.encode("utf-8")
            except (ValueError, RecursionError):
                return reject(400, "需要以 JSON 提交字符串字段 code。")
        else:
            value = parse_qs(raw.decode("utf-8", "replace")).get("code", [""])[0].strip()
        if not code_ok(value):
            bucket.append(now)
            return reject(401, "访问码不正确，请重新输入。")
        attempts.pop(addr, None)
        if json_login:
            return self.json_response(200, {"accessToken": reader_token(), "tokenType": "Bearer",
                                            "expiresIn": READER_TTL, "scope": "library:read"})
        self.send(303, headers=[("Location", "/"), ("Set-Cookie", f"__Host-airead={token()}; Path=/; Max-Age={TTL}; Secure; HttpOnly; SameSite=Lax")])


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 18649), Gate).serve_forever()
