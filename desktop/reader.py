"""Optional desktop novel reader, separate from the voice model catalog.

The only executable and model paths come from verified manifest entries.
A job owns one private, CPU-only loopback process and drops it on exit.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
import weakref

from desktop.optional_models import OptionalModels, _safe
from studio.child_lifetime import guard_child as _guard_child
from studio.device_policy import reading_policy
from studio.story_provider import Profile, StoryError


MODEL_ID = "qwen3_17b"
NAME = "Qwen3 1.7B · CPU"


class ReaderAssets(OptionalModels):
    _instances = weakref.WeakValueDictionary()
    _model_ids = (MODEL_ID,)
    _folder = "reading"
    _manifest_name = "reading_manifest.json"
    _description = "Qwen 官方权重优先使用魔搭，Hugging Face 备用。GitHub 提供 llama.cpp CPU 运行库"
    _install_message = "正在安装本机分析运行库"

    def paths(self):
        if not self.status()[MODEL_ID]["ready"]:
            raise StoryError("本机情节模型还未通过校验。请在本地模型中下载或校验。", 409)
        runtime = self.manifest["runtime"]
        try:
            folder = _safe(self.directory, runtime["directory"])
            executable = _safe(folder, runtime["executable"])
            # llama.cpp discovers optional processor-specific libraries near
            # the executable. Do not let unlisted plugins participate.
            expected = {os.path.normcase(str(path)) for path, _ in self._runtime_files()}
            for path in executable.parent.iterdir():
                if path.suffix.lower() in (".dll", ".exe") and os.path.normcase(str(path)) not in expected:
                    raise StoryError("本机分析运行库中有清单外的程序文件，未启动。请重新选择干净的模型目录。", 409)
            return executable, self._model_path(MODEL_ID)
        except OSError:
            raise StoryError("无法读取已校验的情节模型目录，请重新检查存储设置。", 409) from None


def _child_env(folder, key):
    # In particular, never forward provider keys, proxy settings, MCP
    # configuration or LLAMA_ARG_* overrides from the parent.
    allow = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "OS", "TEMP", "TMP", "NUMBER_OF_PROCESSORS",
             "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "LOCALAPPDATA", "USERPROFILE"}
    env = {name: value for name, value in os.environ.items() if name.upper() in allow}
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    env.update(LLAMA_API_KEY=key, HF_HUB_OFFLINE="1", PATH=os.pathsep.join([str(folder), str(windows / "System32")]))
    return env


def _arguments(executable, model, port, alias):
    threads = reading_policy()["threads"]
    return [str(executable), "--model", str(model), "--alias", alias,
            "--host", "127.0.0.1", "--port", str(port), "--offline", "--no-webui",
            "--no-mmproj", "--no-slots", "--reasoning", "off", "--no-warmup",
            "--ctx-size", "6144", "--parallel", "1", "--threads", str(threads),
            "--threads-batch", str(threads), "--n-gpu-layers", "0", "--log-disable"]


def _port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _ready(port, alias, key):
    # Require the unique process alias before a single manuscript byte
    # leaves the editor. A generic 200 response on a reused port is not enough.
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        client.request("GET", "/v1/models", headers={"Authorization": "Bearer " + key, "Connection": "close"})
        response = client.getresponse()
        if response.status != 200:
            return False
        models = json.loads(response.read(64 * 1024))["data"]
        return any(item.get("id") == alias for item in models)
    except (ValueError, KeyError, AttributeError, TypeError, OSError, http.client.HTTPException):
        return False
    finally:
        client.close()


def _terminate(process):
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=4)
    except OSError:
        if process.poll() is None:
            raise


class _Session:
    def __init__(self, owner):
        self.owner = owner
        self.process = self.guard = self.profile = None

    def close(self):
        try:
            _terminate(self.process)
        finally:
            if self.guard is not None:
                self.guard()
                self.guard = None

    def suspend(self):
        """Release the model between verified parts. A new part reopens it."""
        self.close()
        self.process = self.profile = None

    def connection(self):
        if self.profile is not None:
            if self.process.poll() is not None:
                raise StoryError("本机情节模型已退出，请检查可用内存后继续。", 503)
            return self.profile
        if os.name != "nt":
            raise StoryError("内置情节模型仅支持 Windows x64。其他设备可连接本机分析服务。")
        executable, weights = self.owner.assets.paths()
        port, key = _port(), secrets.token_hex(32)
        alias = "airead-" + secrets.token_hex(16)
        try:
            self.process = subprocess.Popen(
                _arguments(executable, weights, port, alias),
                cwd=str(executable.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=_child_env(executable.parent, key),
                creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
            self.guard = _guard_child(self.process)
        except OSError:
            raise StoryError("无法启动本机分析运行库，请检查系统兼容性和模型目录。", 503) from None
        deadline = time.monotonic() + 95
        while time.monotonic() < deadline and self.process.poll() is None:
            if self.owner.closing.is_set():
                break
            if _ready(port, alias, key) and self.process.poll() is None:
                self.profile = Profile.create(f"http://127.0.0.1:{port}/v1", alias, key, compact=True)
                return self.profile
            time.sleep(.18)
        raise StoryError("本机模型加载失败。请释放内存，或改用本机初分。", 503)

    def complete(self, messages, *, schema):
        return self.connection().complete(messages, schema=schema)


class ReaderProfile:
    """Stable selection across runs; the ephemeral endpoint is never saved."""
    model = NAME
    compact = True
    managed = True
    policy = staticmethod(reading_policy)

    def __init__(self, assets):
        self.assets = assets
        self._lock = threading.Lock()
        self._current = None
        self.closing = threading.Event()
        self.voice_busy = None
        stamps = [assets.manifest["models"][MODEL_ID]["file"]["sha256"]]
        stamps.extend(asset["sha256"] for asset in assets.manifest["runtime"]["archives"])
        self.signature = hashlib.sha256(("reader-compact-v1/" + "/".join(stamps)).encode()).hexdigest()

    @property
    def active(self):
        return self._lock.locked()

    @property
    def ready(self):
        return self.assets.status()[MODEL_ID]["ready"]

    def public(self):
        return {"configured": True, "destination": "本机内置分析", "model": self.model,
                "loopback": True, "hasKey": False, "jsonMode": True, "compact": True,
                "managedReader": True, "profileId": self.signature}

    @contextmanager
    def session(self):
        if not self._lock.acquire(blocking=False):
            raise StoryError("本机情节模型正在使用，请等待当前任务结束。", 409)
        try:
            if self.closing.is_set():
                raise StoryError("本机情节模型正在关闭。", 409)
            current = self._current = _Session(self)
            try:
                yield current
            finally:
                current.close()
        finally:
            self._current = None
            self._lock.release()

    def check(self):
        with self.session() as session:
            if self.voice_busy and self.voice_busy() and self.policy()["serializeVoice"]:
                raise StoryError("本机正在配音，请在本轮配音结束后测试情节模型。", 409)
            session.connection().check()
            return {"ok": True, "profileId": self.signature}

    def close(self):
        self.closing.set()
        current = self._current
        if current is not None:
            _terminate(current.process)
        self.assets.cancel()

