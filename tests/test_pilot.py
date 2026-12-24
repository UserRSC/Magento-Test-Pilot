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
        env = {"PATH": str(self.root) + os.pathsep + os.environ["PATH"],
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

    def test_missing_cli_options_stop_before_inference(self):
        self.cli.write_text("#!/bin/sh\necho 'old CLI'\n")
        with self.assertRaisesRegex(RuntimeError, "Incompatible"):
            self.invoke()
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
