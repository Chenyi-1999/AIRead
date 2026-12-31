"""Bounded Chat Completions transport for the editor's opt-in story analysis.

The operator selects a destination, never a manuscript or model response.
Profiles default to memory. An opt-in desktop store is separate from every book and run.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit, urlunsplit

try:
    from .story_usage import observe
except ImportError:
    from story_usage import observe


MAX_RESPONSE = 1024 * 1024
MAX_REQUEST = 128 * 1024
MAX_SECONDS = 150
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class StoryError(ValueError):
    """Only safe, user-facing descriptions. Do not include external error bodies."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def serialize(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _distinct(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("non-finite")


def parse_object(raw):
    """Allow a single JSON Markdown fence but never search for an embedded object."""
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8-sig")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError
        raw = raw.strip()
        fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", raw, re.S | re.I)
        value = json.loads(fenced[1] if fenced else raw, object_pairs_hook=_distinct, parse_constant=_invalid_constant)
        if not isinstance(value, dict):
            raise ValueError
        # Reject lone surrogates even if escaped in the service's JSON.
        serialize(value).encode("utf-8")
        return value
    except (ValueError, UnicodeError, RecursionError, TypeError):
        raise StoryError("分析服务未返回有效的 JSON 对象。请检查模型是否支持结构化输出。", 502) from None


def endpoint_url(raw):
    if (not isinstance(raw, str) or not 1 <= len(raw) <= 512 or not raw.isascii()
            or any(ord(c) < 33 or ord(c) == 127 or c in "\\?#" for c in raw)):
        raise StoryError("请输入完整的 API 地址，不要包含空格、查询参数或密钥。")
    try:
        parts = urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise StoryError("API 地址或端口无效。") from None
    if (not host or host != "::1" and not re.fullmatch(r"[a-zA-Z0-9.-]+", host)
            or not re.fullmatch(r"[a-zA-Z0-9._~/-]*", parts.path)
            or any(component in (".", "..") for component in parts.path.split("/"))
            or "@" in parts.netloc or parts.netloc.endswith(":") or port == 0):
        raise StoryError("请输入服务地址，不要在地址中填写用户名、密钥或特殊路径。")
    if parts.scheme != "https" and not (parts.scheme == "http" and host in LOCAL_HOSTS):
        raise StoryError("远程服务须使用 HTTPS。只有本机 localhost、127.0.0.1 或 [::1] 可用 HTTP。")
    path = parts.path.rstrip("/") or "/v1"
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, "", ""))


@dataclass(frozen=True)
class Profile:
    endpoint: str
    model: str
    key: str = field(default="", repr=False, compare=False)
    json_mode: bool = True
    compact: bool = False

    @classmethod
    def create(cls, endpoint, model, key="", json_mode=True, compact=False):
        url = endpoint_url(endpoint.strip() if isinstance(endpoint, str) else endpoint)
        if (not isinstance(model, str) or not model.strip() or len(model) > 180
                or any(ord(c) < 32 for c in model)):
            raise StoryError("请填写分析服务中已部署的模型名称。")
        try:
            model.encode("utf-8")
        except UnicodeError:
            raise StoryError("模型名称包含无效字符。") from None
        if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{0,4096}", key):
            raise StoryError("API 密钥包含空格、换行或无效字符。")
        if type(json_mode) is not bool or type(compact) is not bool:
            raise StoryError("JSON 模式设置无效。")
        if compact and (not json_mode or urlsplit(url).hostname not in LOCAL_HOSTS):
            raise StoryError("小模型精简模式仅适用于本机支持 JSON Schema 的接口。请启用 JSON 模式。")
        return cls(url, model.strip(), key, json_mode, compact)

    @property
    def signature(self):
        # Changing a model, endpoint or output mode never silently redirects
        # an approved batch. A rotated secret can resume the same destination.
        fields = [self.endpoint, self.model, self.json_mode]
        if self.compact:
            fields.append("compact-v1")
        raw = serialize(fields)
        return hashlib.sha256(raw.encode()).hexdigest()

    def public(self):
        url = urlsplit(self.endpoint)
        return {"configured": True, "destination": f"{url.scheme}://{url.netloc}", "model": self.model,
                "loopback": url.hostname in LOCAL_HOSTS, "hasKey": bool(self.key),
                "jsonMode": self.json_mode, "compact": self.compact, "profileId": self.signature}

    def complete(self, messages, *, timeout=None, schema=None):
        if timeout is None:
            timeout = 480 if self.compact else MAX_SECONDS
        payload = {"model": self.model, "stream": False, "messages": messages}
        if self.compact:
            if not isinstance(schema, dict):
                raise StoryError("精简分析缺少输出格式，未发送本段。")
            payload.update(temperature=0.1, max_tokens=1200, chat_template_kwargs={"enable_thinking": False},
                           response_format={"type": "json_schema", "json_schema": {
                               "name": "airead_script", "strict": True, "schema": schema}})
        elif self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        body = serialize(payload).encode("utf-8")
        if len(body) > MAX_REQUEST:
            raise StoryError("本段上下文超过请求上限。请缩短长句后重新分析。", 413)
        result = self._request(body, timeout)
        observe(result.get("usage"))
        try:
            choices = result["choices"]
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError
            choice = choices[0]
            message = choice["message"]
            content = message["content"]
        except (KeyError, IndexError, TypeError, ValueError):
            raise StoryError("服务返回格式不兼容，请确认使用 Chat Completions 接口。", 502) from None
        if choice.get("finish_reason") == "length":
            raise StoryError("结果被模型截断，请增加输出上限或减小每段句数。", 502)
        if choice.get("finish_reason") not in (None, "stop") or not isinstance(content, str) or not content.strip():
            raise StoryError("没有收到完整的分析结果。请检查服务限制后重试。", 502)
        return parse_object(content)


    def list_models(self):
        """Only return bounded model IDs. Never forward providers' metadata."""
        result = self._request(None, 18)
        entries = result.get("data")
        if not isinstance(entries, list):
            raise StoryError("未收到兼容的模型列表。可以手动填写模型 ID。", 502)
        available = {}
        for entry in entries:
            name = entry.get("id") if isinstance(entry, dict) else None
            if (not isinstance(name, str) or not 1 <= len(name) <= 180 or not name.isprintable()
                    or name != name.strip() or name.startswith(("/", "\\", "~", "."))
                    or any(c in name for c in ("\\", "://", ":/", "?", "#", "<", ">"))
                    or self.key and (self.key == name or len(self.key) >= 5 and self.key in name)):
                continue
            available[name] = None
            if len(available) > 512:
                break
        if not available:
            raise StoryError("服务没有返回可用的模型 ID。请检查模型部署，或手动填写模型别名。", 502)
        return {"models": list(available)[:512], "truncated": len(available) > 512}

    def _request(self, body, timeout):
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Accept-Encoding": "identity", "Connection": "close"}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        parts = urlsplit(self.endpoint)
        transport = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        connection = transport(parts.hostname, parts.port, timeout=timeout)
        deadline = time.monotonic() + timeout
        try:
            # One explicit request. No redirects, retries, environment proxies,
            # callbacks, cookies or tools. A provider may charge per request.
            if body is None:
                path = parts.path.removesuffix("/chat/completions") + "/models"
                connection.request("GET", path, headers=headers)
            else:
                connection.request("POST", parts.path, body=body, headers=headers)
            response = connection.getresponse()
            code = response.status
            if not 200 <= code < 300:
                if code in (401, 403):
                    message = "服务拒绝访问，请检查密钥和模型权限。"
                elif code == 429:
                    message = "分析服务限流或额度不足，请稍后继续并检查服务余额。"
                elif code in (400, 404, 405, 422):
                    message = ("服务不支持列出模型，或地址不正确。也可以手动填写模型 ID。" if body is None else
                               "请检查 API 地址与模型名。服务不支持 JSON 模式时可关闭该选项。")
                elif 300 <= code < 400:
                    message = "为保护密钥和书稿，未跟随重定向。请填写最终服务地址。"
                else:
                    message = "分析服务暂时不可用，请稍后重试。"
                raise StoryError(f"HTTP {code} · {message}", 502)
            length = response.length
            if length is not None and length > MAX_RESPONSE:
                raise StoryError("分析结果超过 1 MiB 上限，请缩小分段。", 502)
            data = bytearray()
            while len(data) <= MAX_RESPONSE:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                chunk = response.read1(min(65536, MAX_RESPONSE + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > MAX_RESPONSE:
                raise StoryError("分析结果超过 1 MiB 上限，请缩小分段。", 502)
            if length is not None and len(data) != length:
                raise StoryError("服务响应提前中断。未接受不完整的结果，请稍后重试。", 502)
        except (TimeoutError, socket.timeout):
            raise StoryError("分析服务响应超时。已完成的分段会保留，可稍后继续。", 504) from None
        except ssl.SSLError:
            raise StoryError("HTTPS 证书或连接校验失败，请检查服务地址和证书。", 502) from None
        except (OSError, http.client.HTTPException):
            raise StoryError("无法连接分析服务。请检查地址、端口和本机模型是否已启动。", 502) from None
        finally:
            connection.close()
        return parse_object(bytes(data))
    def check(self):
        # Never use even a sample sentence from the user's book for a probe.
        probe = [{"role": "user", "content": '只返回这个 JSON 对象 {"ready": true}'}]
        if self.compact:
            value = self.complete(probe, timeout=55, schema={
                "type": "object", "properties": {"ready": {"type": "boolean"}},
                "required": ["ready"], "additionalProperties": False})
        else:
            value = self.complete(probe, timeout=22)
        if value.get("ready") is not True:
            raise StoryError("服务已连接，但没有按要求返回测试 JSON。请更换支持指令的模型。", 502)
        return {"ok": True, "profileId": self.signature}


class Profiles:
    """One per editor server. Network service configuration is operator-only."""

    def __init__(self, *, desktop=False, environ=None, reader=None, settings=None):
        env = os.environ if environ is None else environ
        self._lock = threading.Lock()
        self._probe = threading.Lock()
        self._reader = reader if desktop else None
        self._profile = None
        self._error = ""
        self.editable = desktop and not any(env.get(key) for key in
                                            ("AIREAD_STORY_URL", "AIREAD_STORY_MODEL", "AIREAD_STORY_KEY"))
        self._settings = settings if self.editable else None
        self._remembered = False
        self._connection_id = secrets.token_hex(12)
        if self._settings is not None:
            try:
                saved = self._settings.load()
                if saved is not None:
                    self._profile = self._decode(saved, restoring=True)
                    self._remembered = True
            except StoryError:
                # Keep a damaged or inaccessible file until the user explicitly
                # chooses to forget or replace it. Never downgrade to plaintext.
                self._remembered = True
                self._error = "无法恢复记住的连接。请清除记录或重新保存。"
        if not self.editable and any(env.get(key) for key in
                                     ("AIREAD_STORY_URL", "AIREAD_STORY_MODEL", "AIREAD_STORY_KEY")):
            try:
                self._profile = Profile.create(env.get("AIREAD_STORY_URL"), env.get("AIREAD_STORY_MODEL"),
                                               env.get("AIREAD_STORY_KEY", ""), env.get("AIREAD_STORY_JSON", "1") != "0",
                                               env.get("AIREAD_STORY_COMPACT", "0") == "1")
            except StoryError as error:
                self._error = str(error)

    def public(self):
        with self._lock:
            info = self._profile.public() if self._profile else {"configured": False}
            if self.editable and self._reader is not None:
                info["readerAvailable"] = True
                info["readerReady"] = self._reader.ready
            if self.editable:
                info["connectionId"] = self._connection_id
            if self._settings is not None:
                info.update(canRemember=True, remembered=self._remembered)
            return dict(info, editable=self.editable, error=self._error)

    def _decode(self, data, *, restoring=False):
        if isinstance(data, dict) and data.get("managedReader") is True and len(data) == 1:
            # Startup validation of the model can take minutes. Restoring the
            # selection neither starts a reader nor bypasses its check.
            if self._reader is None or (not restoring and not self._reader.ready):
                raise StoryError("请在本地模型中下载情节模型，等待文件校验完成。", 409)
            return self._reader
        if not isinstance(data, dict) or set(data) - {"endpoint", "model", "key", "jsonMode", "compact"}:
            raise StoryError("分析服务设置格式无效。")
        return Profile.create(data.get("endpoint"), data.get("model"), data.get("key", ""),
                              data.get("jsonMode", True), data.get("compact", False))

    def _encode(self, profile):
        if profile is self._reader:
            return {"managedReader": True}
        return {"endpoint": profile.endpoint, "model": profile.model, "key": profile.key,
                "jsonMode": profile.json_mode, "compact": profile.compact}

    def _existing(self, token):
        if token != self._connection_id or not isinstance(self._profile, Profile):
            raise StoryError("原连接已变更，请重新打开分析服务。", 409)
        return self._profile

    def list_models(self, data):
        # Only an explicit desktop gesture can list models. A request using a
        # stored secret has no destination field, even a matching one.
        if not self.editable:
            raise StoryError("服务由工作室管理员配置，不支持读取模型。", 403)
        if not isinstance(data, dict):
            raise StoryError("请指定连接。")
        if set(data) == {"connectionId"}:
            with self._lock:
                profile = self._existing(data["connectionId"])
        elif "endpoint" in data and not set(data) - {"endpoint", "key"}:
            profile = Profile.create(data["endpoint"], "list-only", data.get("key", ""))
        else:
            raise StoryError("请使用原连接，或完整填写新地址和密钥。")
        if not self._probe.acquire(blocking=False):
            raise StoryError("正在读取服务信息，请稍后再试。", 409)
        try:
            return profile.list_models()
        finally:
            self._probe.release()

    def replace(self, data):
        if not self.editable:
            raise StoryError("服务地址和密钥由启动工作室的管理员配置。", 403)
        if not isinstance(data, dict):
            raise StoryError("分析服务设置格式无效。")
        fields = dict(data)
        remember = fields.pop("remember", False)
        token = fields.pop("connectionId", None)
        if not isinstance(remember, bool) or (remember and self._settings is None):
            raise StoryError("此环境无法记住连接。")
        with self._lock:
            # A profile signature intentionally survives key rotation. Bind
            # persistence edits to this particular in-memory selection instead.
            if (token is not None or self._remembered or not fields) and token != self._connection_id:
                raise StoryError("连接已变化，请重新打开分析服务再保存。", 409)
            if not fields and "remember" in data and self._profile is not None:
                profile = self._profile
            elif fields.get("reuseConnection") is True:
                if set(fields) - {"reuseConnection", "model", "jsonMode", "compact"}:
                    raise StoryError("沿用原连接时不能更改地址或密钥。")
                prior = self._existing(token)
                profile = Profile.create(prior.endpoint, fields.get("model"), prior.key,
                                         fields.get("jsonMode", prior.json_mode), fields.get("compact", prior.compact))
            elif fields.get("clear") is True and len(fields) == 1 and not remember:
                profile = None
            else:
                profile = self._decode(fields)
            if remember:
                self._settings.save(self._encode(profile))
            elif self._remembered:
                self._settings.clear()
            self._remembered = remember
            self._connection_id = secrets.token_hex(12)
            self._error = ""
            self._profile = profile
        return self.public()

    def check(self, signature):
        if not self._probe.acquire(blocking=False):
            raise StoryError("正在测试分析服务，请等待上一次测试完成。", 409)
        try:
            return self.require(signature).check()
        finally:
            self._probe.release()

    def require(self, signature):
        with self._lock:
            profile = self._profile
        if not profile:
            raise StoryError("请先配置分析服务，或选择本机规则。", 409)
        if signature != profile.signature:
            raise StoryError("分析服务已变更，请重新核对发送范围与目的地。", 409)
        if profile is self._reader and not profile.ready:
            raise StoryError("本机情节模型尚未就绪，请在本地模型中查看下载和校验进度。", 409)
        return profile
