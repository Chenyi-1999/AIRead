"""Loopback integration checks with an isolated mock transcription process."""

import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from .control import ControlServer, OPERATOR_TOKEN, READ_TOKEN, request
from .supervisor import Supervisor


WORKER = """
import json
import os
import time
from pathlib import Path

status = Path(os.environ["AIREAD_ASR_STATUS_FILE"])
update = status.with_suffix(".tmp")
update.write_text(json.dumps({
    "runId": os.environ["AIREAD_ASR_RUN_ID"], "phase": "running",
    "completed": 2, "total": 5, "text": "private transcript"
}), encoding="utf-8")
update.replace(status)
print("sample log " + "x" * 16400, flush=True)
print("credentials_in_child=" + str(any(key in os.environ for key in (
    "AIREAD_ASR_READ_TOKEN", "AIREAD_ASR_OPERATOR_TOKEN"
))), flush=True)
for _ in range(240):
    if Path("finish").exists():
        raise SystemExit(7)
    time.sleep(.05)
raise SystemExit(9)
"""


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.script = self.root / "worker.py"
        self.script.write_text(WORKER, encoding="utf-8")
        self.keys = (secrets.token_hex(32), secrets.token_hex(32))
        self.environ = patch.dict(os.environ, dict(zip((READ_TOKEN, OPERATOR_TOKEN), self.keys)))
        self.environ.start()
        self.addCleanup(self.environ.stop)

    def start_controller(self, *, recovery=True, logs=True):
        self.supervisor = Supervisor([sys.executable, "-u", str(self.script)], self.root,
                                     self.root / "state", recovery,
                                     recovery_cooldown=0, logs_enabled=logs)
        self.server = ControlServer(0, self.supervisor, *self.keys, logs)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_controller)

    def stop_controller(self):
        try:
            (self.root / "finish").touch()
            if request(self.port, "status", self.keys[0])[1]["phase"] == "running":
                self.wait_for("exited")
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(2)
            self.supervisor.close()

    def wait_for(self, phase, *, heartbeat=False):
        for _ in range(100):
            _, data = request(self.port, "status", self.keys[0])
            if data["phase"] == phase and (not heartbeat or data["heartbeat"]):
                return data
            time.sleep(.04)
        self.fail(f"Worker did not reach {phase}: {data}")

    def test_start_observe_and_retry_finished_worker(self):
        self.start_controller()
        self.assertEqual(request(self.port, "status", self.keys[0])[1]["phase"], "never_started")
        code, created = request(self.port, "recover", self.keys[1])
        self.assertEqual(code, 202)
        run_id = created["runId"]
        live = self.wait_for("running", heartbeat=True)
        self.assertEqual(live["runId"], run_id)
        self.assertEqual(live["heartbeat"]["completed"], 2)
        self.assertEqual(live["heartbeat"]["total"], 5)
        self.assertNotIn("private transcript", json.dumps(live))
        self.assertEqual(request(self.port, "recover", self.keys[1], run_id=run_id)[0], 409)
        for _ in range(100):
            code, log = request(self.port, "logs", self.keys[0], limit=64)
            if "credentials_in_child=" in log["text"]:
                break
            time.sleep(.04)
        self.assertEqual(code, 200)
        self.assertIn("credentials_in_child=False", log["text"])
        self.assertTrue(log["truncated"])
        self.assertLessEqual(len(log["text"].encode()), 64)
        self.assertGreater(live["freeBytes"], 0)
        (self.root / "finish").touch()
        finished = self.wait_for("exited")
        self.assertEqual(finished["exitCode"], 7)
        self.assertEqual(finished["heartbeat"]["completed"], 2)
        (self.root / "finish").unlink()
        code, restarted = request(self.port, "recover", self.keys[1], run_id=run_id)
        self.assertEqual(code, 202)
        self.assertNotEqual(restarted["runId"], run_id)
        self.assertEqual(request(self.port, "recover", self.keys[1], run_id=run_id)[0], 409)

    def test_concurrent_recover_requests_start_one_worker(self):
        self.start_controller()
        with ThreadPoolExecutor(max_workers=2) as clients:
            results = list(clients.map(lambda _: request(self.port, "recover", self.keys[1]), range(2)))
        self.assertEqual(sorted(code for code, _ in results), [202, 409])
        self.assertEqual(self.wait_for("running")["runId"], next(data["runId"] for code, data in results if code == 202))

    def test_permissions_payload_and_log_opt_in(self):
        self.start_controller(logs=False)
        self.assertEqual(request(self.port, "status", secrets.token_hex(32))[0], 401)
        self.assertEqual(request(self.port, "recover", self.keys[0])[0], 403)
        self.assertEqual(request(self.port, "logs", self.keys[0])[0], 403)
        extra = json.dumps({"expectedRunId": None, "command": ["other.exe"]}).encode()
        req = Request(f"http://127.0.0.1:{self.port}/v1/recover", data=extra, headers={
            "Authorization": f"Bearer {self.keys[1]}",
            "Content-Type": "application/json",
        })
        with self.assertRaises(HTTPError) as error:
            urlopen(req)
        with error.exception as response:
            self.assertEqual(response.code, 400)
        self.assertEqual(request(self.port, "status", self.keys[0])[1]["phase"], "never_started")

    def test_local_start_with_recovery_disabled(self):
        self.start_controller(recovery=False, logs=False)
        self.assertEqual(request(self.port, "recover", self.keys[1])[0], 403)
        self.supervisor.start_local()
        self.wait_for("running", heartbeat=True)
        self.assertFalse((self.root / "state" / "worker.log").exists())

    def test_previous_running_record_blocks_recovery_after_controller_restart(self):
        state = self.root / "state"
        state.mkdir()
        run_id = secrets.token_hex(16)
        (state / "run.json").write_text(json.dumps({
            "runId": run_id, "phase": "running", "started": time.time(),
        }), encoding="utf-8")
        self.start_controller()
        _, current = request(self.port, "status", self.keys[0])
        self.assertEqual(current["phase"], "unknown")
        self.assertEqual(current["runId"], run_id)
        self.assertEqual(request(self.port, "recover", self.keys[1], run_id=run_id),
                         (409, {"error": "worker_state_unknown"}))
        self.assertFalse((state / "worker.log").exists())


if __name__ == "__main__":
    unittest.main()
