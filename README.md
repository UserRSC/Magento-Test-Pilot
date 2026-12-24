# Magento Test Pilot

## Pilot 02 · 50 questions across ten topics

[Run the benchmark](magnesium-pilot/PILOT02.md) or [review the question bank](magnesium-pilot/pilot02.json). Pilot 02 schedules 100 local Hermes sessions using Qwen4, with baseline and assisted trials for each question. It saves progress privately and supports pause, stop and resume.

```bash
python3 -B magnesium-pilot/pilot02.py --run first-02
```

## Pilot 01 · Original knowledge test

Pilot 01 is a small Magento Open Source 2.4.8 and Hyvä practice exercise. It checks how a local model answers the same nine questions in two fresh Hermes sessions. The first session receives only a synthetic task. The second receives the same task with a worked example about a different entity.

## Controlled Qwen4 run

Run `python3 -B magnesium-pilot/controller.py` on the local Linux host. The [Magnesium execution controller](magnesium-pilot/CONTROLLER.md) limits retries, isolates the two Hermes sessions and saves a private report. It stops on a second generation request or truncated response. Use the snapshot instructions in that guide if your checkout contains local edits.

## Original runner

Use a Linux machine with Python 3.10+, an installed Hermes Agent CLI, and a local Ollama server listening at 127.0.0.1 on port 11434. The default model is `qwen4:35b-a3b`. To use another installed local model, add `--model NAME` to each Python command.

```bash
git clone https://github.com/UserRSC/Magento-Test-Pilot.git
cd Magento-Test-Pilot
python3 magnesium-pilot/run.py --check
python3 magnesium-pilot/run.py
```

The first Python command checks the CLI options and installed model tag. The second runs the baseline and assisted sessions, allowing up to ten minutes per response. Use Ctrl+C to stop. The runner never executes code returned in an answer.

Each session uses a temporary home, Hermes safe mode and an explicit loopback provider. A temporary adapter checks the model tag and task marker and omits tool definitions. The runner uses an existing model and can consume CPU or GPU time. It does not require a store, a model download, a new service or a GitHub token.

## Update an existing clone

```bash
cd ~/Magento-Test-Pilot && git pull --ff-only && python3 magnesium-pilot/run.py
```

The normal run includes the prerequisite check. A failed check stops before inference.

If a launcher relies on the original home directory, the runner also checks for an installed Hermes entry point under `~/.hermes/hermes-agent/` or the original `$HERMES_HOME/hermes-agent/`. Both the probe and each quiz session still use independent temporary home and profile directories. The runner prints the selected executable. Use `--hermes /absolute/path/to/hermes` to select only one executable.

If the runner reports **no usable help**, compare `type -a hermes`, `hermes --version` and `hermes chat --help` in your normal shell. A failed launch or empty help page cannot establish which options the CLI supports. If it lists specific missing options, check the selected version and executable. The pilot requires safe mode and an explicit local endpoint. It never retries a quiz with a different provider.

## Read the result

The runner prints the path to a JSON report in `~/.local/state/magnesium-quiz/`. That report includes the model tag, digest if available, elapsed time and two answers. Keep reports and independent marking materials outside this public repository. Never upload customer data, site files, credentials or database dumps here.

Compare the two interface names, the cache method and PHP statement, the layout argument, and the four build fields. Verify valid alternatives before scoring. The assisted round demonstrates use of supplied references. High marks alone cannot establish that a model can build or maintain a storefront. Reserve fresh, unseen tasks for qualification.

## Verify the harness

```bash
python3 -m unittest discover -s tests -v
```

These tests use simulated endpoints and disposable fixtures. A passing test run verifies the harness only. It gives no score to a model. No live model responses, grading key or private store code belong here.

For an optional static check against a local Hyvä theme, point the checker at its Tailwind directory.

```bash
python3 magnesium-pilot/check_theme.py /path/to/your/theme/web/tailwind
```

This reads local manifests and checks a specific Tailwind 4 build convention without sending theme files to a model. A different valid configuration may trigger REVIEW. Compilation, browser behaviour and cache invalidation require separate tests on a disposable Magento installation.

## References

- [Hermes CLI options](https://hermesagent.com/docs/reference/cli-commands)
- [Ollama compatibility API](https://docs.ollama.com/api/openai-compatibility)
- [Magento view models](https://developer.adobe.com/commerce/php/development/components/view-models)
- [Hyvä cache tags](https://docs.hyva.io/hyva-themes/advanced-topics/view-model-cache-tags.html)
- [Hyvä CSS build](https://docs.hyva.io/hyva-themes/building-your-theme/deploying-hyva-to-production.html)
