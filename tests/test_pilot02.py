"""Pilot 02 tests. Full paired schedule over simulated Hermes and Ollama."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

from test_controller import ANSWER, CLI, PILOT, Provider
import pilot02 as pilot

EXEC = """import run, sys, pilot02
run.OLLAMA_PORT=int(sys.argv.pop(1))
sys.exit(pilot02.start())
"""


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cli = self.home / "hermes"
        self.cli.write_text(CLI)
        self.cli.chmod(0o700)
        self.provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        self.provider.mode = "stream"
        self.provider.calls = []
        threading.Thread(target=self.provider.serve_forever, args=(0.05,), daemon=True).start()
        self.folder = self.home / ".local/state/magnesium-quiz/controller/pilot02"
        self.file = self.folder / "demo.json"

    def launch(self, *args):
        (self.home / "mode").write_text(self.provider.mode)
        env = {"HOME":str(self.home), "PATH":str(self.home)+os.pathsep+os.environ["PATH"]}
        return subprocess.Popen([sys.executable, "-B", "-c", EXEC, str(self.provider.server_port), *args],
                                cwd=PILOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def finish(self, proc, code=0):
        out, err = proc.communicate(timeout=90)
        self.assertEqual(proc.returncode, code, (out, err))
        self.assertNotIn(ANSWER, out)
        return out + err

    def test_full_pairing_isolation_and_resume(self):
        self.assertIn("ready", self.finish(self.launch("--check")))
        self.assertFalse(self.provider.calls)
        self.assertFalse(self.file.exists())
        self.assertIn("paused", self.finish(self.launch("--run", "demo", "--batch", "3")))
        self.assertEqual(len(self.provider.calls), 3)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        first = json.loads(self.file.read_text())["trials"]
        self.assertIn("complete", self.finish(self.launch("--run", "demo")))
        data = json.loads(self.file.read_text())
        self.assertEqual(data["status"], "complete")
        self.assertEqual(data["trials"][:3], first)
        self.assertEqual(len(self.provider.calls), 100)
        self.assertEqual(len(set((self.home / "calls").read_text().splitlines())), 100)
        bank = json.loads(pilot.BANK.read_text())
        self.assertEqual(len(bank), 50)
        self.assertEqual(len(set(q["category"] for q in bank)), 10)
        for i, q in enumerate(bank):
            for j in range(2):
                mode = "baseline" if i % 2 == j else "assisted"
                row = data["trials"][i*2+j]
                self.assertEqual((row["id"],row["mode"]),(q["id"],mode))
                self.assertEqual(row["answer"], ANSWER)
                request = self.provider.calls[i*2+j]
                self.assertEqual(request["model"], "qwen4:35b-a3b")
                content = pilot.INSTRUCTION + q["question"]
                if mode == "assisted":
                    content += "\nReference note\n" + q["note"]
                self.assertEqual(request["messages"], [{"role":"user","content":content}])
        self.assertEqual(pilot.summary(data)["assisted"]["tokens"]["total_tokens"], 50 * 423)
        self.assertIn("complete", self.finish(self.launch("--run", "demo")))
        self.assertEqual(len(self.provider.calls), 100)

    def test_pause_and_status(self):
        proc = self.launch("--run","demo")
        for _ in range(100):
            if self.provider.calls:
                break
            time.sleep(0.02)
        self.assertIn("Pause requested",self.finish(self.launch("--pause")))
        self.assertIn("paused",self.finish(proc))
        self.assertIn("paused",self.finish(self.launch("--status","demo")))
        self.assertLess(len(self.provider.calls), 100)

    def test_incomplete_and_stop_budget(self):
        self.provider.mode = "length"
        self.assertIn("consecutive_missing_trials",self.finish(self.launch("--run","demo"),1))
        self.assertEqual(len(self.provider.calls),2)
        self.assertEqual([r["status"] for r in json.loads(self.file.read_text())["trials"]],
                         ["missing","missing"])

    def test_no_replay_and_reject_changes(self):
        self.finish(self.launch("--run","demo","--batch","1"))
        data = json.loads(self.file.read_text())
        for key in ["digest", "plan_sha256"]:
            self.file.write_text(json.dumps({**data,key:"other"}))
            self.finish(self.launch("--run","demo","--batch","1"),1)
            self.assertEqual(len(self.provider.calls),1)
        data["trials"][0]["answer"] = "edited"
        self.file.write_text(json.dumps(data))
        self.assertIn("checkpoint_answer_changed",self.finish(self.launch("--run","demo"),1))
        self.assertEqual(len(self.provider.calls),1)

    def test_manual_stop(self):
        self.provider.mode = "wait"
        proc = self.launch("--run","demo")
        for _ in range(100):
            if (self.home / "child").exists():
                break
            time.sleep(0.02)
        self.assertIn("Stop requested", self.finish(self.launch("--stop")))
        self.assertIn("stop_requested",self.finish(proc,1))
        self.assertFalse(self.provider.calls)

    def test_hard_interrupt_does_not_repeat_uncertain_generation(self):
        self.finish(self.launch("--run","demo","--batch","1"))
        data = json.loads(self.file.read_text())
        data["trials"][0]["status"] = "running"
        self.file.write_text(json.dumps(data))
        self.finish(self.launch("--run","demo","--batch","1"))
        trials = json.loads(self.file.read_text())["trials"]
        self.assertEqual(trials[0]["reason"],"interrupted_in_flight")
        self.assertEqual(trials[1]["mode"],"assisted")
        self.assertEqual(len(self.provider.calls),2)
