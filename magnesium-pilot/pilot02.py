#!/usr/bin/env python3
"""Pilot 02. Paired short answers, local Qwen4, separate grading."""
import argparse
from collections import Counter
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import sys
import time

import controller as ctl

BANK = Path(__file__).with_suffix(".json")
MODES = ("baseline", "assisted")
HOURS = 4
INSTRUCTION = (
    "Magento Open Source 2.4.8. Use Hyvä, Tailwind CSS 4 or Alpine 3 only where specified. "
    "Answer the single question below. No tools. Return just the requested value on one plain "
    "text line. No JSON, Markdown, quotes around the answer or explanation. Use literal PHP "
    "namespace separators with no leading backslash. For methods give the name without "
    "parentheses unless an expression is requested. If uncertain, answer UNKNOWN.\n"
)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def plan():
    rows = json.loads(BANK.read_text(encoding="utf-8"))
    if (not isinstance(rows, list) or len(rows) != 50 or
            any(not isinstance(r, dict) or set(r) != {"id", "category", "question", "note"}
                or not all(isinstance(v, str) and v.strip() for v in r.values())
                or r["id"] != f"Q{i:02}" for i, r in enumerate(rows, 1)) or
            len({r["question"] for r in rows}) != 50 or
            sorted(Counter(r["category"] for r in rows).values()) != [5] * 10):
        raise ctl.Stop("invalid_question_bank")
    jobs = []
    for i, row in enumerate(rows):
        base = INSTRUCTION + row["question"]
        for mode in MODES if i % 2 == 0 else MODES[::-1]:
            prompt = base + ("\nReference note\n" + row["note"] if mode == "assisted" else "")
            jobs.append((row["id"], row["category"], mode, prompt))
    return jobs


def signature(jobs):
    return sha(json.dumps(jobs, ensure_ascii=False, separators=(",", ":")))


def summary(data):
    groups = {}
    for mode in MODES:
        good = [t for t in data["trials"] if t["mode"] == mode and t["status"] == "captured"]
        usage = [t["usage"] for t in good if t.get("usage")]
        groups[mode] = {
            "captured": len(good),
            "seconds": round(sum(t["seconds"] for t in good), 3),
            "context_after": sorted({t["context_after"] for t in good if t.get("context_after")}),
            "tokens": {k: sum(u[k] for u in usage) if good and len(usage) == len(good)
                       and all(k in u for u in usage) else None
                       for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
        }
    return {"run": data["run"], "status": data["status"], "reason": data.get("reason"),
            "tag": data["tag"], "digest": data.get("digest"), "elapsed": data["elapsed"],
            "scheduled": 100, "recorded": len(data["trials"]), **groups}


def initial(name, jobs):
    return {"experiment": "magnesium-pilot-02-v1", "run": name,
            "plan_sha256": signature(jobs), "tag": ctl.TAG, "max_tokens": ctl.LIMIT,
            "temperature": 0, "started_unix": time.time(), "elapsed": 0,
            "status": "starting", "probes": [], "trials": []}


def verify(data, name, jobs):
    for key, expected in initial(name, jobs).items():
        if key in ("experiment", "run", "plan_sha256", "tag", "temperature", "max_tokens"):
            if data.get(key) != expected:
                raise ctl.Stop("checkpoint_mismatch_" + key)
    trials = data["trials"]
    if len(trials) > len(jobs) or (trials and not data.get("digest")):
        raise ctl.Stop("invalid_checkpoint")
    for i, (row, (qid, category, mode, prompt)) in enumerate(zip(trials, jobs)):
        if (row["id"], row["category"], row["mode"], row["prompt_sha256"]) != (
                qid, category, mode, sha(prompt)):
            raise ctl.Stop("checkpoint_order_or_prompt_changed")
        if row["status"] == "captured":
            if not row["answer"].strip() or sha(row["answer"]) != row["answer_sha256"]:
                raise ctl.Stop("checkpoint_answer_changed")
        elif row["status"] == "running" and i == len(trials) - 1:
            # A hard crash leaves the billing/generation state unknown. Never replay it.
            row.update(status="missing", reason="interrupted_in_flight")
        elif row["status"] != "missing":
            raise ctl.Stop("invalid_trial_status")


def collect(cli, root, deadline, row, prompt, digest, save):
    previous = None
    for attempt in range(1, ctl.MAX_ATTEMPTS + 1):
        ctl.guard(root, deadline)
        if ctl.model_digest() != digest:
            raise ctl.Stop("model_changed")
        row["attempt"] = attempt
        save()
        answer = ctl.attempt(cli, prompt, root, deadline, row, validator=lambda s: bool(s.strip()))
        if answer is not None:
            if ctl.model_digest() != digest:
                raise ctl.Stop("model_changed")
            row.update(status="captured", answer=answer, answer_sha256=sha(answer),
                       context_after=ctl.active_context())
            save()
            return
        failure = (row["exit"], row["diagnostic"])
        row["startup_failures"].append({"exit": row["exit"], "diagnostic": row["diagnostic"]})
        if failure == previous:
            raise ctl.Stop("repeated_startup_failure")
        previous = failure
    raise ctl.Stop("startup_attempt_limit")


def execute(args, jobs, root, data, save):
    deadline = time.monotonic() + HOURS * 3600 - data["elapsed"]
    ctl.guard(root, deadline)
    cli = ctl.select_cli(args.hermes, root, deadline, data, save)
    digest = ctl.model_digest()
    if data.get("digest", digest) != digest or data.get("cli", cli) != cli:
        raise ctl.Stop("model_or_cli_changed")
    data.update(cli=cli, digest=digest, status="running")
    save()
    if args.check:
        return "ready"
    trials = data["trials"]
    offset = len(trials)
    for qid, category, mode, prompt in jobs[offset:]:
        ctl.guard(root, deadline)
        if (root / "PAUSE02").exists() or len(trials) - offset >= args.batch:
            return "paused"
        row = {"id": qid, "category": category, "mode": mode, "status": "running",
               "startup_failures": [], "prompt_sha256": sha(prompt)}
        trials.append(row)
        print(f"{len(trials)}/100 {qid} {mode}", flush=True)
        try:
            collect(cli, root, deadline, row, prompt, digest, save)
        except ctl.Stop as exc:
            # Preserve a single failed observation without requesting a replacement.
            if str(exc) not in ("truncated", "invalid_answer_shape", "attempt_timeout"):
                raise
            row.update(status="missing", reason=str(exc))
            save()
            if len(trials) > 1 and trials[-2]["status"] == "missing":
                raise ctl.Stop("consecutive_missing_trials") from exc
    return "complete" if all(t["status"] == "captured" for t in trials) else "incomplete"


def session(args, jobs, root, path):
    if not args.check and path.exists():
        data = json.loads(path.read_text())
        verify(data, args.run, jobs)
        if len(data["trials"]) == len(jobs):
            data["status"] = ("complete" if all(t["status"] == "captured" for t in data["trials"])
                              else "incomplete")
            ctl.checkpoint(path, data)
            return data
    else:
        data = initial(args.run, jobs)
    started, prior = time.monotonic(), data["elapsed"]
    data.pop("reason", None)

    def save():
        data["elapsed"] = round(prior + time.monotonic() - started, 3)
        if not args.check:
            ctl.checkpoint(path, data)

    try:
        ctl.enable_reaping()
        data["status"] = execute(args, jobs, root, data, save)
    except (ctl.Stop, OSError, ValueError, TypeError, KeyError, AttributeError,
            RuntimeError, http.client.HTTPException) as exc:
        reason = str(exc) if isinstance(exc, ctl.Stop) else type(exc).__name__
        data.update(status="stopped", reason=reason)
        if data["trials"] and data["trials"][-1]["status"] == "running":
            data["trials"][-1].update(status="missing", reason=reason)
    save()
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--run", metavar="NAME", help="Start or resume this named run")
    action.add_argument("--status", metavar="NAME", help="Summarise the saved checkpoint")
    action.add_argument("--check", action="store_true", help="Validate bank, Hermes and model only")
    action.add_argument("--pause", action="store_true", help="Pause after the current trial")
    action.add_argument("--stop", action="store_true", help="Interrupt the active Pilot 02 run")
    parser.add_argument("--batch", type=int, default=100, help="Pause after this many new trials")
    parser.add_argument("--hermes", metavar="PATH", help="Use only this installed Hermes executable")
    args = parser.parse_args()
    name = args.run if args.run is not None else args.status if args.status is not None else "check"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name) or not 1 <= args.batch <= 100:
        parser.error("Use a simple name and a batch size of 1 to 100")
    root = ctl.state_root()
    folder = root / "pilot02"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (name + ".json")
    if args.status:
        print(json.dumps(summary(json.loads(path.read_text())), indent=2))
        return 0
    marker = root / "ACTIVE02"
    pause = root / "PAUSE02"
    stop = root / "STOP"
    with (root / "controller.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if (args.stop or args.pause) and marker.exists() and Path("/proc", marker.read_text()).is_dir():
                (stop if args.stop else pause).touch()
                print("Stop requested" if args.stop else "Pause requested")
                return 0
            raise ctl.Stop("controller_busy")
        if args.stop or args.pause:
            print("Pilot 02 is idle")
            return 0
        jobs = plan()
        stop.unlink(missing_ok=True)
        pause.unlink(missing_ok=True)
        marker.write_text(str(os.getpid()))
        try:
            if not args.check:
                print("Report:", path, flush=True)
            data = session(args, jobs, root, path)
            print(json.dumps(summary(data), indent=2), flush=True)
            return int(data["status"] not in ("complete", "ready", "paused"))
        finally:
            marker.unlink(missing_ok=True)


def start():
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, ctl.interrupted)
    try:
        return main()
    except (ctl.Stop, OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit("STOP " + (str(exc) if isinstance(exc, ctl.Stop) else type(exc).__name__))


if __name__ == "__main__":
    sys.exit(start())
