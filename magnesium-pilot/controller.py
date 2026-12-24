#!/usr/bin/env python3
"""Run the two Pilot 01 tasks once using isolated Hermes sessions and local Qwen4."""
import argparse
import ctypes
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time

import run
from quiz_relay import Exchange, LIMIT, TAG, LOOPBACK, listen

TOTAL = 900
TRIAL = 360
PROBE = 25
MAX_ATTEMPTS = 3
NO_PROGRESS = 2
FIELDS = {"vm_interface", "tag_interface", "tag_method", "php_return", "layout_key",
          "install", "build", "hook", "css"}
MARKER = "Magento practice task v1\n"


class Stop(Exception):
    pass


def interrupted(*_):
    raise Stop("interrupted")


def state_root():
    return Path.home() / ".local/state/magnesium-quiz/controller"


def checkpoint(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as out:
        json.dump(data, out, indent=2)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    tmp.replace(path)


def guard(root, deadline):
    if (root / "STOP").exists():
        raise Stop("stop_requested")
    if time.monotonic() >= deadline:
        raise Stop("overall_deadline")


def candidates(override):
    if override:
        yield from run.hermes_candidates(override)
        return
    # The normal shim can depend on the real profile. Prefer a managed CLI
    # already on PATH, then the currently selected install, never a stale glob.
    managed = []
    for folder in os.get_exec_path():
        entry = Path(folder) / "hermes"
        if entry.is_absolute() and entry.match("*/installs/*/environments/*/venv/bin/hermes"):
            managed.append(entry)
    home = Path.home() / ".hermes"
    checkout = (home / "hermes-agent").resolve()
    key = hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    install = home / "installs" / key
    try:
        facts = json.loads((install / "facts.json").read_text(encoding="utf-8-sig"))
        env = Path(facts["packages"]["venv"]["environment"]).resolve()
        if env.is_relative_to((install / "environments").resolve()):
            managed.append(env / "bin/hermes")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass
    for path in managed:
        if path.is_file() and os.access(path, os.X_OK):
            yield str(path)
    yield from run.hermes_candidates(None)


def environment(tmp):
    profile = Path(tmp) / ".hermes"
    profile.mkdir(mode=0o700)
    env = {"HOME": tmp, "HERMES_HOME": str(profile), "TMPDIR": tmp,
           "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "NO_COLOR": "1",
           "TERM": "dumb", "COLUMNS": "200", "HERMES_DISABLE_LAZY_INSTALLS": "1",
           "NO_PROXY": "localhost,127.0.0.1,::1",
           "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"}
    for key in ("USER", "LOGNAME", "HERMES_RUNTIME_DIR"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def enable_reaping():
    # Linux subreaper. Detached gateways are reparented to this dedicated
    # controller on CLI exit, without searching other users' processes.
    pr_set_child_subreaper = 36
    if ctypes.CDLL(None).prctl(pr_set_child_subreaper, 1, 0, 0, 0) != 0:
        raise Stop("cannot_supervise_detached_children")


def reap_children():
    # Called only after waiting for the CLI. This process owns no other jobs.
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    for _ in range(30):
        if children.exists():
            pids = children.read_text().split()
        else:
            # Some Linux kernels omit the optional per-task children file.
            pids = []
            for stat in Path("/proc").glob("[0-9]*/stat"):
                try:
                    fields = stat.read_bytes().rsplit(b")", 1)[1].split()
                    if int(fields[1]) == os.getpid():
                        pids.append(stat.parent.name)
                except (OSError, IndexError, ValueError):
                    continue
        if not pids:
            return
        for pid in map(int, pids):
            try:
                if os.waitpid(pid, os.WNOHANG)[0] == 0:
                    os.kill(pid, signal.SIGTERM if _ < 15 else signal.SIGKILL)
            except (ProcessLookupError, ChildProcessError):
                pass
        time.sleep(0.05)
    raise Stop("child_cleanup_incomplete")


def invoke(cmd, tmp, root, deadline, timeout, exchange=None):
    end = time.monotonic() + timeout
    guard(root, deadline)
    with tempfile.TemporaryFile(dir=tmp) as stdout, tempfile.TemporaryFile(dir=tmp) as stderr:
        proc = subprocess.Popen(cmd, cwd=tmp, env=environment(tmp), stdin=subprocess.DEVNULL,
                                stdout=stdout, stderr=stderr, start_new_session=True)
        try:
            while proc.poll() is None:
                guard(root, deadline)
                if time.monotonic() >= end:
                    raise Stop("attempt_timeout")
                if exchange and exchange.error:
                    raise Stop(exchange.error)
                if max(os.fstat(f.fileno()).st_size for f in (stdout, stderr)) > 1_000_000:
                    raise Stop("cli_output_limit")
                time.sleep(0.08)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=1)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    proc.kill()
                    proc.wait()
            reap_children()
        for f in (stdout, stderr):
            f.seek(0)
        return (proc.returncode, stdout.read(1_000_000).decode(errors="replace"),
                stderr.read(1_000_000).decode(errors="replace"))


def select_cli(override, root, deadline, report, save):
    seen = set()
    for cli in candidates(override):
        key = Path(cli).resolve()
        if key in seen:
            continue
        seen.add(key)
        try:
            with tempfile.TemporaryDirectory(prefix="mg-check-", dir="/tmp") as tmp:
                code, out, err = invoke([cli, "chat", "--help"], tmp, root, deadline, PROBE)
            help_text = run.ANSI.sub("", out + "\n" + err)
            missing = sorted(set(run.REQUIRED) - set(re.findall(r"(?<![\w-])--[\w-]+", help_text)))
            if code == 0 and not missing:
                return cli
            if "no dependency environment is committed" in help_text:
                hint = "Hermes launcher cannot locate installed dependencies"
            else:
                hint = run.failure_hint(help_text) if code else "missing flags " + ", ".join(missing)
        except OSError as exc:
            hint = type(exc).__name__
        report["probes"].append({"cli": cli, "issue": hint})
        save()
        if len(seen) >= MAX_ATTEMPTS:
            break
    raise Stop("no_compatible_hermes")


def model_digest():
    rows = [m for m in run.local_get("/api/tags")["models"] if m.get("name") == TAG]
    if len(rows) != 1 or not rows[0].get("digest") or any(
            rows[0].get(k) for k in ("remote_host", "remote_model")):
        raise Stop("required_local_qwen4_missing_or_remote")
    return rows[0]["digest"]


def active_context():
    # Observational only. Another client may have evicted this model by now.
    try:
        for row in run.local_get("/api/ps")["models"]:
            if row.get("name") == TAG and type(row.get("context_length")) is int:
                return row["context_length"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        pass
    return None


def validate(answer):
    # Shape only. Never repair, mark or reroll an incorrect model answer.
    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError
        return dict(pairs)
    try:
        obj = json.loads(answer, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return False
    return isinstance(obj, dict) and obj.keys() == FIELDS and all(isinstance(v, str) for v in obj.values())


def attempt(cli, prompt, root, deadline, entry, validator=validate):
    exchange = Exchange(prompt, run.OLLAMA_PORT, TRIAL)
    server = listen(exchange)
    start = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="mg-quiz-", dir="/tmp") as tmp:
            cmd = [cli, "chat", "--safe-mode", "--quiet", "--max-turns", "1",
                   "--provider", "custom", "--base-url", f"http://{LOOPBACK}:{server.server_port}/v1",
                   "--api-key", exchange.token, "--model", TAG, "--query", prompt]
            code, output, err = invoke(cmd, tmp, root, deadline, TRIAL, exchange)
            entry["exit"] = code
            if exchange.claimed and not exchange.finished.wait(1):
                raise Stop("incomplete_exchange")
            if exchange.error:
                raise Stop(exchange.error)
            if not exchange.claimed:
                entry["diagnostic"] = ("gateway profile parked" if "profile_parked" in err
                                       else run.failure_hint(err))
                return None
            if code or exchange.metrics["http"] != [200] or exchange.metrics["finish"] != "stop":
                raise Stop("unclean_response")
            answer = "".join(exchange.answer)
            if output.strip() != answer.strip():
                raise Stop("cli_provider_mismatch")
            if not validator(answer):
                raise Stop("invalid_answer_shape")
            return answer
    finally:
        exchange.close()
        server.shutdown()
        server.server_close()
        if exchange.claimed:
            exchange.finished.wait(0.5)
        entry.update(exchange.metrics)
        entry["seconds"] = round(time.monotonic() - start, 3)


def execute(args, root, data, save):
    deadline = time.monotonic() + TOTAL
    guard(root, deadline)
    cli = select_cli(args.hermes, root, deadline, data, save)
    data["cli"] = cli
    data["digest"] = model_digest()
    save()
    if args.check:
        return "ready"
    for mode in ("baseline", "assisted"):
        prompt = MARKER + run.TASK + (run.NOTES if mode == "assisted" else "")
        failures = set()
        stagnant = 0
        for n in range(1, MAX_ATTEMPTS + 1):
            guard(root, deadline)
            if model_digest() != data["digest"]:
                raise Stop("model_changed")
            entry = {"mode": mode, "attempt": n, "status": "running",
                     "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}
            data["attempts"].append(entry)
            save()
            print(mode, "attempt", n, flush=True)
            answer = attempt(cli, prompt, root, deadline, entry)
            guard(root, deadline)
            if answer is not None:
                if model_digest() != data["digest"]:
                    raise Stop("model_changed")
                entry["context_after"] = active_context()
                entry["status"] = "captured"
                data["trials"][mode] = {**entry, "answer": answer}
                save()
                guard(root, deadline)
                break
            entry["status"] = "no_inference"
            save()
            fingerprint = (entry["exit"], entry["diagnostic"])
            stagnant = stagnant + 1 if fingerprint in failures else 1
            failures.add(fingerprint)
            if stagnant >= NO_PROGRESS:
                raise Stop("repeated_startup_failure")
        else:
            raise Stop("startup_attempt_limit")
    return "complete"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    exclusive = parser.add_mutually_exclusive_group()
    exclusive.add_argument("--check", action="store_true", help="Probe only, no generation")
    exclusive.add_argument("--stop", action="store_true", help="Stop the active controller")
    parser.add_argument("--hermes", metavar="PATH", help="Select only this Hermes CLI")
    args = parser.parse_args()
    root = state_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "controller.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if args.stop:
                (root / "STOP").touch()
                print("Stop requested")
                return 0
            sys.exit("STOP: controller already running")
        if args.stop:
            print("No active controller")
            return 0
        (root / "STOP").unlink(missing_ok=True)
        path = root / ("run-" + secrets.token_hex(8) + ".json")
        start = time.monotonic()
        data = {"experiment": "magento-quiz-v1", "controller": 1, "tag": TAG,
                "temperature": 0, "max_tokens": LIMIT, "status": "running",
                "started_unix": time.time(), "probes": [], "attempts": [], "trials": {}}

        def save():
            data["elapsed"] = round(time.monotonic() - start, 3)
            checkpoint(path, data)

        save()
        print("Report:", path, flush=True)
        try:
            enable_reaping()
            data["status"] = execute(args, root, data, save)
        except (Stop, OSError, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError, http.client.HTTPException) as exc:
            data["status"] = "stopped"
            data["reason"] = str(exc) if isinstance(exc, Stop) else type(exc).__name__
            if data["attempts"] and data["attempts"][-1]["status"] == "running":
                data["attempts"][-1]["status"] = "stopped"
        save()
        print(json.dumps(data, indent=2), flush=True)
        return int(data["status"] == "stopped")


def start():
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupted)
    return main()


if __name__ == "__main__":
    sys.exit(start())
