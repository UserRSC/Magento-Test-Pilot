"""Offline controller tests with real child processes and simulated loopback services."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PILOT = Path(__file__).resolve().parents[1] / "magnesium-pilot"
sys.path.insert(0, str(PILOT))
import controller
from quiz_relay import TAG, LIMIT

ANSWER = json.dumps(dict.fromkeys(sorted(controller.FIELDS), "fixture"))


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/api/ps":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"models":[{"name":TAG,"context_length":32768}]}).encode())
            return
        assert self.path == "/api/tags"
        self.send_response(200)
        self.end_headers()
        row = {"name": TAG, "digest": "fixture-v1"}
        if self.server.mode == "remote":
            row["remote_host"] = "example.invalid"
        if self.server.mode == "changed" and self.server.calls:
            row["digest"] = "fixture-v2"
        self.wfile.write(json.dumps({"models": [row]}).encode())

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(payload)
        mode = self.server.mode
        if mode == "http_error":
            return self.send_error(503)
        self.send_response(200)
        self.end_headers()
        content = ANSWER if mode != "invalid" else '{"partial":"text"}'
        truncated = mode == "length" or (mode == "second_fails" and len(self.server.calls) == 2)
        finish = "length" if truncated else "stop"
        usage = {"prompt_tokens": 300, "completion_tokens": 123, "total_tokens": 423}
        if payload["stream"]:
            frames = [
                {"choices": [{"delta": {"content": content[:50]}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": content[50:]}, "finish_reason": finish}]},
                {"choices": [], "usage": usage}]
            for frame in frames:
                self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            if mode != "partial_stream":
                self.wfile.write(b"data: [DONE]\n\n")
        else:
            self.wfile.write(json.dumps({"model": TAG, "usage": usage, "choices": [
                {"message": {"content": content}, "finish_reason": finish}]}).encode())


CLI = r'''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys, time, urllib.request
folder = pathlib.Path(__file__).parent
mode = (folder / "mode").read_text()
home = pathlib.Path.home()
assert home == pathlib.Path.cwd()
assert os.environ["HERMES_HOME"] == str(home / ".hermes")
assert "SENTINEL" not in os.environ
if "--help" in sys.argv:
    print("--quiet --query --model --api-key --max-turns --safe-mode --provider --base-url")
    sys.exit(0)
with (folder / "calls").open("a") as f:
    print(home, file=f)
if mode == "startup":
    sys.exit("No such file: private-value")
if mode == "varying":
    sys.exit(len((folder / "calls").read_text().splitlines()))
if mode in ("timeout", "wait"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    (folder / "child").write_text(str(child.pid))
    time.sleep(30)
def value(k):
    return sys.argv[sys.argv.index(k)+1]
assert value("--max-turns") == "1" and "--safe-mode" in sys.argv
assert value("--provider") == "custom"
prompt = value("--query").rstrip()
if mode == "wrong_task":
    prompt = "different"
stream = mode in ("stream", "partial_stream")
model = value("--model") if mode != "wrong_model" else "other"
data = {"model": model, "messages": [{"role": "system", "content": "not for the model"},
        {"role":"user","content":prompt}], "tools":["discard"], "stream":stream}
req = urllib.request.Request(value("--base-url") + "/chat/completions",
    data=json.dumps(data).encode(), headers={"Authorization":"Bearer " + value("--api-key")})
for i in range(2 if mode == "repeat" else 1):
    with urllib.request.urlopen(req, timeout=5) as response:
        if stream:
            answer = ""
            for line in response:
                if line.startswith(b"data: {"):
                    for item in json.loads(line[6:])["choices"]:
                        answer += item["delta"]["content"]
        else:
            answer = json.load(response)["choices"][0]["message"]["content"]
    print("changed" if mode == "mismatch" else answer)
if mode == "exit1":
    sys.exit(1)
'''

# Patch only host port and timers inside a dedicated process for each test.
EXEC = """import run, controller, sys
run.OLLAMA_PORT=int(sys.argv.pop(1))
sys.argv[0]='controller.py'
controller.TRIAL = 2
sys.exit(controller.start())
"""


class ControllerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cli = self.home / ".hermes/installs/example/environments/current/venv/bin/hermes"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text(CLI)
        self.cli.chmod(0o700)
        broken = self.home / "hermes"
        broken.write_text("#!/bin/sh\nexit 1\n")
        broken.chmod(0o700)
        self.provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        threading.Thread(target=self.provider.serve_forever, args=(0.05,), daemon=True).start()

    def launch(self, mode, *args):
        self.provider.mode = mode
        self.provider.calls = []
        (self.cli.parent / "mode").write_text(mode)
        env = {"PATH": os.pathsep.join([str(self.home),str(self.cli.parent),os.environ["PATH"]]),
               "HOME": str(self.home), "SENTINEL": "unused"}
        return subprocess.Popen([sys.executable, "-B", "-c", EXEC, str(self.provider.server_port), *args],
                                cwd=PILOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def result(self, proc, expected):
        out, err = proc.communicate(timeout=12)
        self.assertEqual(proc.returncode, int(expected == "stopped"), (out, err))
        report = Path(out.splitlines()[0].removeprefix("Report: "))
        self.assertEqual(report.stat().st_mode & 0o777, 0o600)
        data = json.loads(report.read_text())
        self.assertEqual(data["status"], expected, (out, err))
        self.assertNotIn("private-value", out + err)
        return data

    def test_preflight(self):
        data = self.result(self.launch("ok", "--check"), "ready")
        self.assertEqual(data["cli"], str(self.cli))
        self.assertFalse(self.provider.calls)
        self.assertFalse((self.cli.parent / "calls").exists())

    def test_only_the_task_is_forwarded(self):
        for mode in ("stream", "plain"):
            data = self.result(self.launch(mode), "complete")
            self.assertEqual(len(self.provider.calls), 2)
            for phase, payload in zip(("baseline", "assisted"), self.provider.calls):
                t = data["trials"][phase]
                self.assertEqual(t["answer"], ANSWER)
                self.assertEqual(t["context_after"], 32768)
                self.assertEqual(t["usage"]["completion_tokens"], 123)
                self.assertEqual(t["finish"], "stop")
                self.assertEqual(t["http"], [200])
                self.assertNotIn("tools", payload)
                self.assertEqual(payload["model"], TAG)
                self.assertEqual(payload["max_tokens"], LIMIT)
                self.assertEqual(payload["temperature"], 0)
                expected = controller.MARKER + controller.run.TASK
                if phase == "assisted":
                    expected += controller.run.NOTES
                self.assertEqual(payload["messages"], [{"role":"user","content":expected}])
        homes = (self.cli.parent / "calls").read_text().splitlines()
        self.assertEqual(len(set(homes)), 4)
        self.assertFalse(any(Path(p).exists() for p in homes))

    def test_stop_on_bad_evidence(self):
        for mode, reason, count in [
            ("wrong_task","wrong_task",0), ("wrong_model","wrong_model",0),
            ("remote","required_local_qwen4_missing_or_remote",0),
            ("changed","model_changed",1), ("repeat","extra_request",1),
            ("invalid","invalid_answer_shape",1), ("length","truncated",1),
            ("mismatch","cli_provider_mismatch",1), ("exit1","unclean_response",1),
            ("http_error","provider_http_error",1), ("partial_stream","incomplete_stream",1),
        ]:
            with self.subTest(mode=mode):
                data = self.result(self.launch(mode), "stopped")
                self.assertEqual(data["reason"], reason)
                self.assertFalse(data["trials"])
                self.assertEqual(len(self.provider.calls), count)

    def test_assisted_failure_keeps_baseline(self):
        data = self.result(self.launch("second_fails"), "stopped")
        self.assertEqual(data["reason"], "truncated")
        self.assertEqual(list(data["trials"]), ["baseline"])
        self.assertEqual(data["trials"]["baseline"]["answer"], ANSWER)
        self.assertEqual(len(data["attempts"]), 2)

    def test_duplicate_keys_are_not_a_valid_answer(self):
        self.assertFalse(controller.validate('{"install":"shadow",' + ANSWER[1:]))

    def test_startup_limits(self):
        data = self.result(self.launch("startup"), "stopped")
        self.assertEqual(data["reason"], "repeated_startup_failure")
        self.assertEqual(len(data["attempts"]), 2)
        (self.cli.parent / "calls").unlink()
        data = self.result(self.launch("varying"), "stopped")
        self.assertEqual(data["reason"], "startup_attempt_limit")
        self.assertEqual(len(data["attempts"]), 3)
        self.assertFalse(self.provider.calls)

    def test_timeout_cleans_detached_child(self):
        data = self.result(self.launch("timeout"), "stopped")
        self.assertEqual(data["reason"], "attempt_timeout")
        pid = (self.cli.parent / "child").read_text()
        self.assertFalse(Path("/proc",pid).exists())

    def test_stop_and_lock(self):
        proc = self.launch("wait")
        for _ in range(100):
            if (self.cli.parent / "child").exists():
                break
            time.sleep(0.01)
        contender = self.launch("wait")
        self.assertIn("already running", contender.communicate(timeout=4)[1])
        other = self.launch("wait", "--stop")
        self.assertIn("Stop requested", other.communicate(timeout=4)[0])
        self.assertEqual(self.result(proc, "stopped")["reason"], "stop_requested")
        pid = (self.cli.parent / "child").read_text()
        self.assertFalse(Path("/proc",pid).exists())
