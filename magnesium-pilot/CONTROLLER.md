# Magnesium execution controller

Use this for the controlled Qwen4 repeat of Pilot 01. The controller owns the sequence, limits and evidence. Hermes runs each question in a fresh session. An outer operator can start the command and wait. It does not need to troubleshoot or open earlier results.

## Run on the local Linux host

Use Python 3.10+, Hermes Agent with the required safe-mode chat options, and an existing local Ollama installation serving `qwen4:35b-a3b` on 127.0.0.1 port 11434. Run as the user who owns the install. The full command includes preflight.

```bash
python3 -B magnesium-pilot/controller.py
```

Use `--check` for CLI and local tag discovery without generating an answer. Use `--hermes /absolute/path/to/hermes` to select one executable exclusively. Discovery prefers a managed venv already on PATH, then checks the installed environment recorded by Hermes and the standard launchers. Each probe and trial uses a private temporary home under /tmp with its own .hermes directory.

Press Ctrl+C to interrupt. Another terminal under the same user can request a stop from any checkout containing this controller.

```bash
python3 -B magnesium-pilot/controller.py --stop
```

The controller allows one active run per user. It uses Linux child supervision to clean up its own workers, including detached gateway children. It does not stop the existing Ollama service. Stopping the client cannot guarantee when the server releases GPU resources.

## Limits and interpretation

- One baseline followed by one assisted trial. Both use the original quiz. Only the second receives the worked example.
- One accepted generation per round. The authenticated loopback adapter checks the model and task, then constructs one user message from the fixed quiz. It discards other prompt material and tool definitions. Temperature is 0 and the requested output budget is 4,096 tokens. No model fallback or context override.
- Up to three CLI probes of 25 seconds each. Up to three starts per round only if no generation was sent. Two consecutive failures with the same exit and diagnostic stop the run. Each trial attempt has a 360-second limit. The overall deadline is 900 seconds, with brief extra time possible for cleanup or local status calls.
- Stop on timeout, a duplicate generation request, truncation, a changed model digest, an invalid response, or a mismatch between the CLI and provider text after trimming outer whitespace. A wrong answer with valid structure is retained. The controller never grades, repairs or executes answers.
- `ready` means preflight passed. `complete` requires both responses. `stopped` means review the reason and attempts before any new run. A fresh run uses a separate report. Never combine partial trials across runs.
- Reports are private JSON files in `~/.local/state/magnesium-quiz/controller/`. The path prints at startup. Atomic checkpoints retain completed responses. A report left as `running` after a hard kill is incomplete. Missing usage or context stays unknown. The context field is an observation after each response.
- This measures the local question-answering route under a deterministic supervisor. It does not prove model exclusivity in the outer operator session or across the host. Temporary homes and proxy settings do not create an OS sandbox. No Magento installation is exercised.

## Run from a checkout with local edits

Use a clean snapshot of the reviewed commit. This leaves the working tree, index and current branch alone. Replace REV with the reviewed commit ID. The snapshot contains only the pilot directory.

```bash
set -euo pipefail
git fetch --no-tags origin main
scratch=$(mktemp -d)
git archive REV magnesium-pilot | tar -x -C "$scratch"
python3 -B "$scratch/magnesium-pilot/controller.py"
```

No local edits are included. Keep the scratch path until the run ends if a second terminal needs to issue `--stop`. Only share the printed result after reviewing it locally.
