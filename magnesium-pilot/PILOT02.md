# Magnesium Pilot 02

Pilot 02 measures short answers about Magento Open Source 2.4.8, Hyvä, Tailwind 4 and Alpine 3. Each of 50 questions is asked twice in a separate disposable Hermes session, giving 100 scheduled trials. Each assisted trial adds one fixed note. The notes include examples and direct hints. This exercise measures use of supplied context. No external retrieval, weight training, live store or code execution is involved.

## Question bank

| IDs | Topic |
| --- | --- |
| Q01–05 | Magento architecture |
| Q06–10 | Dependency injection and plugins |
| Q11–15 | Database schema and patches |
| Q16–20 | Hyvä development |
| Q21–25 | Tailwind CSS and Alpine.js |
| Q26–30 | Cache management |
| Q31–35 | Checkout and order processing |
| Q36–40 | REST and GraphQL |
| Q41–45 | Security and permissions |
| Q46–50 | Debugging and fault correction |

[View all questions and notes](pilot02.json). Odd-numbered pairs start with baseline. Even-numbered pairs start with assistance. This balances first position across the run. Each question always gets the same base instruction and prompt. The relay rebuilds the exact current user message, omitting system text and tools. The grader stays outside the project. Avoid opening the question bank or prior reports in the supervising session before a run.

## Run locally

Use a clean snapshot with Python 3.10+ on Linux and the same Hermes and local Ollama prerequisites as [Pilot 01](CONTROLLER.md). The controller verifies the installed local tag qwen4:35b-a3b. Use one idle machine, one run name and one operator. The outer operator must avoid other inference while the test is running. If local edits exist, extract the reviewed commit with git archive into a fresh directory and run the commands there.

```bash
python3 -B magnesium-pilot/pilot02.py --check
python3 -B magnesium-pilot/pilot02.py --run first-02
```

The check is optional and sends no model question. It checks the bank, CLI help and local model listing. A normal run also does these checks. Supply --hermes with an absolute path if selecting a specific installed CLI. Do not edit Hermes profiles or trigger model downloads.

The display prints progress, a final summary and the report path. Use the same Linux account for these controls in a second terminal.

```bash
python3 -B magnesium-pilot/pilot02.py --status first-02
python3 -B magnesium-pilot/pilot02.py --pause
python3 -B magnesium-pilot/pilot02.py --stop
```

Pause lets the current response finish. Stop interrupts it and can leave one missing observation. Ctrl+C is an emergency stop. To run in chunks, add --batch 10 to the run command. The number counts new trials. Resume after a pause by repeating --run first-02. A completed name never regenerates answers. Start a separate experiment with a new name only when deliberately repeating the whole assessment.

## Failure policy and evidence

- One local request per trial, temperature 0, requested output limit 4,096 tokens and 360 seconds per attempt. Up to three starts before generation. Two identical consecutive startup failures halt the run. The run budget is four active hours across invocations, subject to cleanup time.
- A truncated, empty or timed-out response is missing. Two consecutive missing trials halt the run. A wrong model, repeated request, CLI/provider mismatch or other protocol failure stops the run. Review stopped runs before resuming. A crash during a trial leaves that trial unconfirmed. Resume skips it and preserves the missing observation. Never silently substitute a fresh answer.
- Each trial checks the model digest. Resuming requires the same prompt plan, settings, executable path and model digest. The model context is observed after each response when available. The controller does not change it or supervise every process on the host.
- Private checkpoints are written before and after each trial at ~/.local/state/magnesium-quiz/controller/pilot02/NAME.json. They include provider answer text, timing, usage when returned, and evidence of failures. Prompt and response fingerprints help detect accidental mismatches. They are not tamper-proof attestations.
- Only complete means 100 captures. It has no accuracy threshold. Treat UNKNOWN or an incorrect but clean answer as an attempt. An incomplete report has missing observations. Compare only matched pairs and report coverage separately. The answer field is plain text encoded once by the report writer. Give the original file to an independent grader. Do not ask the tested model to transcribe, repair or mark the answers.
- Keep reports, private marking keys, customer data and site code out of this repository. Scores alone cannot establish practical developer qualification. Validate real modules in a disposable Magento store.

## Reference material

The questions and scenarios are original. Relevant primary references include the [Magento 2.4.8 source](https://github.com/magento/magento2/tree/2.4.8), [quote REST routes](https://github.com/magento/magento2/blob/2.4.8/app/code/Magento/Quote/etc/webapi.xml), [cart GraphQL schema](https://github.com/magento/magento2/blob/2.4.8/app/code/Magento/QuoteGraphQl/etc/schema.graphqls), [Adobe plugin guide](https://developer.adobe.com/commerce/php/development/components/plugins), [Hyvä view models](https://docs.hyva.io/hyva-themes/writing-code/working-with-view-models/index.html), [Hyvä section data](https://docs.hyva.io/hyva-themes/writing-code/working-with-sectiondata.html), [Tailwind source detection](https://tailwindcss.com/docs/detecting-classes-in-source-files), [Alpine listeners](https://alpinejs.dev/directives/on) and [Alpine next tick](https://alpinejs.dev/magics/nextTick).
