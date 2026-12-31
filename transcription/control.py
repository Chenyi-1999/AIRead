"""Loopback HTTP API and CLI for observing a configured transcription worker."""

import argparse
import hmac
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .supervisor import ControlError, Supervisor

HOST = "127.0.0.1"
PORT = 18649
READ_TOKEN = "AIREAD_ASR_READ_TOKEN"
OPERATOR_TOKEN = "AIREAD_ASR_OPERATOR_TOKEN"
TOKEN = re.compile(r"[a-f0-9]{64}")
RUN_ID = re.compile(r"[a-f0-9]{32}")


@dataclass(frozen=True)
class Settings:
    command: list[str]
    cwd: Path
    state_dir: Path
    logs_enabled: bool
    recovery_enabled: bool

    @classmethod
    def load(cls, path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        required = {"command", "cwd", "stateDir"}
        optional = {"logsEnabled", "recoveryEnabled"}
        if (not isinstance(data, dict) or not required <= data.keys()
                or data.keys() - required - optional):
            raise ValueError("配置字段应为 command、cwd、stateDir，可选 logsEnabled、recoveryEnabled。")
        if any(key in data and not isinstance(data[key], bool) for key in optional):
            raise ValueError("日志与恢复开关须为布尔值。")
        args = data["command"]
        if (not isinstance(args, list) or not args
                or not all(isinstance(arg, str) and "\0" not in arg for arg in args)):
            raise ValueError("command 应为可执行程序路径与参数组成的字符串数组。")
        executable = Path(args[0])
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError("command 第一项须为本机可执行程序的绝对路径。")
        dirs = []
        for key in ("cwd", "stateDir"):
            if not isinstance(data[key], str) or not Path(data[key]).is_absolute():
                raise ValueError(f"{key} 须为本机目录的绝对路径。")
            dirs.append(Path(data[key]))
        if not dirs[0].is_dir() or (dirs[1].exists() and not dirs[1].is_dir()):
            raise ValueError("工作目录必须存在，状态目录必须为目录。")
        return cls(args, *dirs, data.get("logsEnabled", False), data.get("recoveryEnabled", False))


def read_token(name, required=True):
    value = os.environ.get(name, "")
    if not value and not required:
        return None
    if not TOKEN.fullmatch(value):
        raise ValueError(f"请通过环境变量 {name} 设置 64 位小写十六进制令牌。")
    return value


class ControlServer(ThreadingHTTPServer):
    def __init__(self, port, worker, read_key, operator_key, logs_enabled):
        self.worker = worker
        self.read_key = read_key
        self.operator_key = operator_key
        self.logs_enabled = logs_enabled
        super().__init__((HOST, port), ControlHandler)


class ControlHandler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_args):
        pass

    def reply(self, status, data):
        content = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def authorize(self, operator=False):
        values = self.headers.get_all("Authorization", [])
        token = values[0].removeprefix("Bearer ") if len(values) == 1 and values[0].startswith("Bearer ") else ""
        if not TOKEN.fullmatch(token):
            raise ControlError(401, "unauthorized")
        is_read = hmac.compare_digest(self.server.read_key, token)
        is_operator = bool(self.server.operator_key and hmac.compare_digest(self.server.operator_key, token))
        if not (is_read or is_operator):
            raise ControlError(401, "unauthorized")
        if operator and not is_operator:
            raise ControlError(403, "operator_required")

    def do_GET(self):
        try:
            self.authorize()
            if self.path == "/v1/status":
                result = self.server.worker.status()
            else:
                result = self.logs_request()
        except ValueError:
            return self.reply(400, {"error": "invalid_request"})
        except ControlError as error:
            return self.reply(error.status, {"error": error.code})
        except OSError:
            return self.reply(503, {"error": "worker_state_unavailable"})
        self.reply(200, result)

    def logs_request(self):
        query = urlsplit(self.path)
        if query.path != "/v1/logs" or query.netloc or query.scheme or query.fragment:
            raise ControlError(404, "not_found")
        if not self.server.logs_enabled:
            raise ControlError(403, "logs_disabled")
        options = parse_qs(query.query, keep_blank_values=True, max_num_fields=1)
        size = options.get("bytes", ["8192"])
        if options.keys() - {"bytes"} or len(size) != 1 or not re.fullmatch(r"[1-9][0-9]{0,4}", size[0]):
            raise ControlError(400, "invalid_log_limit")
        return self.server.worker.logs(int(size[0]))

    def do_POST(self):
        if self.path != "/v1/recover":
            return self.reply(404, {"error": "not_found"})
        code, status = "recovery_started", 202
        try:
            self.authorize(operator=True)
            value = self.recover_request()
            result = self.server.worker.recover(value)
        except ControlError as error:
            code, status = error.code, error.status
            result = {"error": code}
        except OSError:
            code, status = "worker_state_unavailable", 503
            result = {"error": code}
        event = {"at": datetime.now(timezone.utc).isoformat(), "action": "recover", "outcome": code,
                 "status": status}
        if status == 202:
            event["runId"] = result["runId"]
        print(json.dumps(event), file=sys.stderr, flush=True)
        self.reply(status, result)

    def recover_request(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,2}", lengths[0])
                or int(lengths[0]) > 256 or self.headers.get("Transfer-Encoding") is not None):
            raise ControlError(400, "invalid_body_length")
        if self.headers.get_content_type() != "application/json":
            raise ControlError(415, "json_required")
        try:
            data = json.loads(self.rfile.read(int(lengths[0])))
        except (ValueError, RecursionError) as error:
            raise ControlError(400, "invalid_json") from error
        if not isinstance(data, dict) or data.keys() != {"expectedRunId"}:
            raise ControlError(400, "invalid_recovery_request")
        run_id = data["expectedRunId"]
        if run_id is not None and (not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id)):
            raise ControlError(400, "invalid_run_id")
        return run_id


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(port, action, token, *, limit=8192, run_id=None):
    path = f"/v1/{action}"
    body = None
    if action == "recover":
        body = json.dumps({"expectedRunId": run_id}).encode("utf-8")
    if action == "logs":
        path += f"?bytes={limit}"
    header = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        response = opener.open(Request(f"http://{HOST}:{port}{path}", data=body, headers=header), timeout=8)
    except HTTPError as error:
        response = error
    with response:
        return response.code, json.loads(response.read(512 * 1024))


def serve(args):
    settings = Settings.load(args.config)
    read_key = read_token(READ_TOKEN)
    operator_key = read_token(OPERATOR_TOKEN, required=settings.recovery_enabled)
    if operator_key == read_key:
        raise ValueError("查看令牌和恢复令牌须不同。")
    worker = Supervisor(settings.command, settings.cwd, settings.state_dir, settings.recovery_enabled,
                        logs_enabled=settings.logs_enabled)
    try:
        with ControlServer(args.port, worker, read_key, operator_key, settings.logs_enabled) as server:
            if args.start_worker:
                worker.start_local()
            print(f"转录控制 API 已监听 http://{HOST}:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        worker.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="转录进程控制 API")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("serve", "status", "logs", "recover"):
        item = sub.add_parser(action)
        item.add_argument("--port", type=int, default=PORT)
        if action == "serve":
            item.add_argument("--config", type=Path, required=True)
            item.add_argument("--start-worker", action="store_true", help="启动本机配置的转录进程")
        elif action == "logs":
            item.add_argument("--bytes", type=int, default=8192, dest="limit")
        elif action == "recover":
            item.add_argument("--run-id", required=True, help="status 返回的 runId，首次启动时使用 none")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1 到 65535 之间。")
    try:
        if args.action == "serve":
            serve(args)
            return 0
        operator = args.action == "recover"
        run_id = args.run_id if operator and args.run_id != "none" else None
        if run_id is not None and not RUN_ID.fullmatch(run_id):
            parser.error("请填写 status 返回的 runId，首次启动时使用 none。")
        code, data = request(args.port, args.action, read_token(OPERATOR_TOKEN if operator else READ_TOKEN),
                             limit=getattr(args, "limit", 8192), run_id=run_id)
        rendered = json.dumps(data, ensure_ascii=False, indent=2)
        print(rendered.encode(sys.stdout.encoding or "utf-8", errors="backslashreplace")
              .decode(sys.stdout.encoding or "utf-8"))
        return 0 if 200 <= code < 300 else 1
    except ControlError as error:
        print(error.code, file=sys.stderr)
        return 1
    except (OSError, ValueError, URLError) as error:
        print(f"转录控制操作失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
