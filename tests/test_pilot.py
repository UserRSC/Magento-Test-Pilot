"""Simulated service tests. No model, private data or remote connection required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "magnesium-pilot"))
import check_theme
import run


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_GET(self):
        if self.path != "/api/tags":
            return self.send_error(404)
        self.reply({"models": [{"name": "demo:local"}, {"name": "demo:cloud"}]})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(payload)
        self.reply({"choices": [{"message": {"role": "assistant", "content": "fixture"}}]})


CLIENT = """#!/usr/bin/env python3
import json, os, sys
from urllib.request import Request, urlopen
if "--help" in sys.argv:
    print("--safe-mode --quiet --max-turns --base-url --provider --api-key --model --query")
    sys.exit(0)
def value(flag):
    return sys.argv[sys.argv.index(flag)+1]
assert "--safe-mode" in sys.argv and value("--provider") == "custom"
assert os.getcwd() == os.environ["HOME"]
assert os.environ["HERMES_HOME"] == os.getcwd() + "/hermes"
assert "TEST_SENTINEL" not in os.environ
data = {"model": value("--model"), "tools": [{"type": "function"}],
        "messages": [{"role":"user", "content": value("--query")}]}
req = Request(value("--base-url") + "/chat/completions", data=json.dumps(data).encode(),
              headers={"Authorization":"Bearer " + value("--api-key")})
with urlopen(req, timeout=10) as response:
    print(json.load(response)["choices"][0]["message"]["content"])
"""


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cli = self.root / "hermes"
        self.cli.write_text(CLIENT)
        self.cli.chmod(0o700)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        self.server.calls = []
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def invoke(self, *extra):
        env = {"HERMES_HOME": str(self.root / ".hermes"), "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
               "HOME": str(self.root), "TEST_SENTINEL": "not forwarded"}
        with patch.dict(os.environ, env), patch.object(run, "OLLAMA_PORT", self.server.server_port), \
             patch.object(sys, "argv", ["run.py", "--model", "demo:local", *extra]), \
             redirect_stdout(StringIO()):
            run.main()

    def test_baseline_and_assisted_are_separate(self):
        self.invoke()
        self.assertEqual(len(self.server.calls), 2)
        baseline, assisted = self.server.calls
        for call in self.server.calls:
            self.assertNotIn("tools", call)
            self.assertEqual(call["model"], "demo:local")
        first = baseline["messages"][0]["content"]
        self.assertNotIn(run.NOTES, first)
        self.assertEqual(assisted["messages"][0]["content"], first + run.NOTES)
        reports = list(self.root.rglob("run-*.json"))
        self.assertEqual(len(reports), 1)
        report = json.loads(reports[0].read_text())
        self.assertEqual(set(report["trials"]), {"baseline", "assisted"})
        self.assertTrue(all(t["answer"] == "fixture" for t in report["trials"].values()))
        self.assertFalse((self.root / ".hermes").exists())

    def test_preflight_does_not_generate(self):
        self.invoke("--check")
        self.assertEqual(self.server.calls, [])
        self.assertFalse(list(self.root.rglob("run-*.json")))

    def test_remote_or_missing_tag_refused(self):
        for name in ["demo:cloud", "missing:local"]:
            with self.assertRaisesRegex(RuntimeError, "local-only"):
                self.invoke("--model", name)
        self.assertEqual(self.server.calls, [])

    def test_broken_home_launcher_uses_installed_entry_point_for_both_rounds(self):
        entry = self.root / ".hermes/hermes-agent/venv/bin/hermes"
        entry.parent.mkdir(parents=True)
        entry.write_text(CLIENT)
        entry.chmod(0o700)
        self.cli.write_text('#!/bin/sh\nexec "$HOME/.hermes/hermes-agent/venv/bin/hermes" "$@"\n')
        self.invoke()
        self.assertEqual(len(self.server.calls), 2)
        self.assertEqual(list((self.root / ".hermes").iterdir()), [entry.parents[2]])

    def test_failed_help_is_not_a_missing_flag_or_secret_dump(self):
        self.cli.write_text("#!/bin/sh\necho 'No such file: private-value --query' >&2\nexit 127\n")
        with self.assertRaisesRegex(RuntimeError, "exit 127.*file or interpreter missing") as err:
            self.invoke()
        self.assertNotIn("private-value", str(err.exception))
        self.assertNotIn("--safe-mode", str(err.exception))
        self.assertEqual(self.server.calls, [])

    def test_empty_help_stops_before_inference(self):
        self.cli.write_text("#!/bin/sh\nexit 0\n")
        with self.assertRaisesRegex(RuntimeError, "no usable help"):
            self.invoke()
        self.assertEqual(self.server.calls, [])

    def test_missing_cli_options_stop_before_inference(self):
        self.cli.write_text("#!/bin/sh\necho '--quiet --max-turns --base-url --provider --api-key --model --query-file'\n")
        with self.assertRaisesRegex(RuntimeError, "does not list --safe-mode, --query"):
            self.invoke()
        self.assertEqual(self.server.calls, [])

    def test_explicit_cli_and_formatted_stderr_help(self):
        other = self.root / "another hermes"
        other.write_text("#!/bin/sh\nprintf '\\033[1m--safe-\\033[0mmode --quiet --max-turns "
                         "--base-url --provider --api-key --model --query\\n' >&2\n")
        other.chmod(0o700)
        self.cli.write_text("#!/bin/sh\nexit 1\n")
        self.invoke("--check", "--hermes", str(other))
        self.assertEqual(self.server.calls, [])

    def test_bad_explicit_path_never_uses_path_fallback(self):
        with self.assertRaisesRegex(RuntimeError, "No executable"):
            self.invoke("--hermes", str(self.root / "unknown"))
        self.assertEqual(self.server.calls, [])

    def test_timeout_does_not_echo_prompt_or_relay_token(self):
        with patch.object(run.subprocess, "run", side_effect=run.subprocess.TimeoutExpired("sensitive", 600)):
            with self.assertRaisesRegex(RuntimeError, "timed out") as err:
                run.trial("hermes", "demo:local", "baseline")
        self.assertNotIn("sensitive", str(err.exception))
        self.assertEqual(self.server.calls, [])


class ThemeTests(unittest.TestCase):
    def test_missing_input_and_mismatched_lock_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            manifest = {"dependencies": {"tailwindcss": "^4.0.1"}, "scripts": {
                "generate": "npx hyva-sources && npx hyva-tokens",
                "prebuild": "npm run generate",
                "build": "tailwindcss --minify -o ../css/styles.css -i tailwind-source.css"
            }}
            (folder / "package.json").write_text(json.dumps(manifest))
            lock = folder / "package-lock.json"
            lock.write_text("{}")
            self.assertEqual(list(check_theme.inspect(folder).values()).count(False), 2)
            lock.write_text(json.dumps({"packages": {"": {"dependencies": manifest["dependencies"]}}}))
            (folder / "tailwind-source.css").touch()
            self.assertTrue(all(check_theme.inspect(folder).values()))
