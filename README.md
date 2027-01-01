<div align="center">

# trawl

**Fan-out is the difference between a batch job that takes twenty minutes and one that takes two and a half, and the results still come back in input order.** In the repo's own benchmark, 100 tasks of 0.2 s each went from **20.3 s at concurrency 1 to 2.7 s at concurrency 8** (about 7.5x), same machine, same command.

```console
pip install trawl-batch
trawl xargs --input urls.txt --concurrency 8 --timeout 30 -- curl -sO {}
```

**Bounded parallel fan-out for batch jobs — with per-task timeouts, reproducible retries, ordered results, a structured JSON report, and an interactive web UI.**

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab?logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/runtime%20deps-0-2dd4bf)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)
![Version](https://img.shields.io/badge/version-1.0.0-14b8a6)

[Interactive UI](#interactive-ui) &middot; [Install](#install) &middot; [Python API](#python-api) &middot; [CLI Reference](#cli-reference) &middot; [Report & Event Schemas](#report--event-schemas) &middot; [Development](#development)

</div>

---

![trawl interactive live runner showing a completed batch with concurrency timeline and ordered outcomes](https://raw.githubusercontent.com/Tuhin-SnapD/trawl/main/docs/ui-runner.png)

`xargs` fires every line at once. `GNU parallel` brings its own syntax and streams raw stdout. **`trawl`** is the small, dependency-free tool for code, scripts, and CI pipelines that need answers as **structured data**:

- **Bounded concurrency** — guarantees at most `N` tasks are in flight using `ThreadPoolExecutor`.
- **Per-attempt timeouts** — stops waiting on slow callables; kills child processes in `run_commands`.
- **Reproducible retries & backoff** — fixed linear backoff (`attempt × backoff`) with `retry_on` filtering and interruptible waits.
- **Deterministic input order** — `report.outcomes[i]` always corresponds to `items[i]`, regardless of completion order.
- **Early stopping** — `fail_fast` and `max_failures` halt queued work and mark unstarted items as `Skipped`.
- **Thread-safe event stream** — serialized `start`, `retry`, `fail`, and `finish` events for live progress or JSONL logs.
- **Interactive web UI** — launch `trawl ui` to inspect the pipeline and stream real `trawl.map_items()` runs over SSE.

---

## Interactive UI

Run the built-in, zero-dependency web UI locally:

```console
trawl ui
```

It binds to `http://127.0.0.1:8765/` by default (no external services, no npm build, no runtime dependencies) and gives you:

- **Pipeline walkthrough** — clickable architecture diagram tied directly to `src/trawl/runner.py`.
- **Live runner (SSE)** — executes real `trawl.map_items()` runs across safe built-in scenarios (`flaky_api`, `out_of_order`, `fail_fast`, and real SHA-256 `checksums`) with live concurrency Gantt bars, peak in-flight metrics, filterable JSONL events, and downloadable JSON reports.
- **Live code generator** — copies the exact Python API, `trawl xargs`, or `trawl fan` command matching your current sliders.
- **Dark & light themes** — with strict Content Security Policy headers and zero arbitrary command execution over HTTP.

![trawl UI overview showing hero, core guarantees, and clickable execution pipeline diagram](https://raw.githubusercontent.com/Tuhin-SnapD/trawl/main/docs/ui-overview.png)

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Interface to bind |
| `--port` | `8765` | Port to bind |
| `--no-open` | `false` | Do not open a browser tab automatically |

---

## A run it actually did

`github-maintenance` collects health for every eligible repository in its inventory: Actions status,
open alerts, dependency state, one small burst of API calls per repository. It did that in a list
comprehension, so a slow repository held up every one after it and a single exception threw away the
whole collection.

The collector now maps the inventory through `map_items` — four at a time, one retry each, 120
seconds per repository, results in inventory order:

```console
$ python scripts/collect_health.py --concurrency 1
Collected health for 17 of 17 public repositories in 26385 ms at concurrency 1
$ python scripts/collect_health.py --concurrency 4
Collected health for 17 of 17 public repositories in 7964 ms at concurrency 4
```

Same inventory, same payload: the two runs produced identical records for all 17 repositories, in the
same order, differing only in each repository's `last_health_check` timestamp. 26.4 s became 8.0 s,
which is what you get when the work is waiting on HTTP rather than on a CPU.

The part that mattered more than the time: a repository that fails is now named in the run log and
the rest still land, and the run refuses to publish only when more than half of them failed. Before,
the first exception was the end of the run.

What it does not do: threads, not processes. This batch is I/O-bound, which is the case `trawl` is
built for; a batch that is bound by Python's CPU will not speed up this way, and the report will
still be the reason to use it.

## Install

Requires **Python 3.10+**. No runtime dependencies.

```console
pip install -e ".[dev]"
```

Run from a fresh clone:

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

```bash
# macOS / Linux
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

---

## Quick Start

### Python

```python
from trawl import map_items

report = map_items(
    fetch,
    urls,
    concurrency=8,
    timeout=10.0,
    retries=2,
    backoff=0.5,
)

for outcome in report.outcomes:
    if outcome.ok:
        save(outcome.item, outcome.value)
```

### CLI

```console
$ trawl xargs --input files.txt --concurrency 8 --retries 1 --report report.json -- sha256sum {}
7/7 ok in 412 ms
```

```console
$ trawl xargs --input - --concurrency 4 --json -- curl -sfS {} < urls.txt
```

```console
$ trawl fan --function mymodule.work --input items.json --concurrency 4 --report report.json
```

---

## Comparison

| Capability | `xargs` | `GNU parallel` | **`trawl`** |
| --- | --- | --- | --- |
| Bounded concurrency | `-P N` | `-j N` | Yes (`concurrency`) |
| Per-attempt timeout | No | `--timeout` | Yes (`timeout`) |
| Retries + linear backoff | No | Basic | Reproducible (`retries`, `backoff`) |
| Input-ordered JSON report | No | No | Built in (`report.json` / `--json`) |
| Early stop + skip tracking | No | Limited | `--fail-fast` / `--max-failures` |
| Live progress JSONL stream | No | No | Built in (`--events`) |
| Shell-injection-safe `{}` | Quoting traps | Shell parsing | No shell (direct argv) |
| Interactive explainer UI | No | No | Built in (`trawl ui`) |

---

## Python API

### `map_items`

```python
from trawl import map_items

report = map_items(
    fetch,
    urls,
    concurrency=8,                    # max tasks in flight (>= 1)
    timeout=10.0,                     # positive finite seconds per attempt, or None
    retries=2,                        # extra attempts after the first (>= 0)
    retry_on=(TimeoutError, OSError), # only retry matching exceptions
    backoff=0.5,                      # attempt 2 waits 0.5s, attempt 3 waits 1.0s
    fail_fast=False,                  # stop starting new work after first failure
    max_failures=5,                   # stop starting new work after N non-skipped failures
    on_event=callback,                # thread-safe Event callback (serialized via lock)
)

print(report.total, len(report.failures), len(report.skipped), report.duration_ms)
report.raise_if_failed()              # raises AggregateError carrying every failure
```

- `report.outcomes[i]` always belongs to `items[i]`, whatever order the work finished in.
- Each `Outcome` carries `index`, `item`, `ok`, `value`, `error`, `attempts`, and `duration_ms`.
- `report.to_dict(include_values=False)` drops `item` and `value` fields for compact CI summaries.
- `KeyboardInterrupt` and `SystemExit` propagate instead of being swallowed (unless explicitly listed in `retry_on`).
- Backoff waits use `threading.Event.wait()`, so `fail_fast` and `max_failures` wake retrying workers immediately.

### `run_commands`

```python
from trawl import run_commands

report = run_commands(
    [["git", "fetch", "--all"], ["pytest", "-q"]],
    concurrency=2,
    timeout=120,
    capture_limit=4000,   # trailing characters kept per stdout/stderr stream (0 drops output)
    retries=1,
    backoff=0.5,
    fail_fast=False,
    max_failures=None,
    on_event=None,
)

for outcome in report.failures:
    print(outcome.error["type"], outcome.value["stderr"])
```

- Non-zero exit codes are recorded as `CommandFailed` outcomes with `command`, `returncode`, `stdout`, and `stderr` preserved on `outcome.value`.
- Each captured stream includes `stdout_chars` / `stderr_chars` (decoded characters before trimming) and `stdout_truncated` / `stderr_truncated` (whether any characters were discarded), including on timeout.
- Failures from non-zero exits trigger `retries`, `backoff`, `fail_fast`, `max_failures`, and `retry`/`fail`/`finish` progress events identically to exceptions in `map_items`.
- `TimeoutExpired` kills the child process via `subprocess.run` and preserves any captured partial output.
- Subprocess output is decoded with `encoding="utf-8", errors="replace"` for consistent cross-platform behavior on Windows, macOS, and Linux.

---

## CLI Reference

```console
trawl --version
trawl xargs --input <path|-> [options] -- <command> [args...]
trawl fan   --function <module.attr> --input <path|-> [options]
trawl ui    [--host 127.0.0.1] [--port 8765] [--no-open]
```

Every `{}` in the `xargs` command template is replaced with the item directly in argv without invoking a shell, so spaces and quotes in items cannot become extra arguments or shell injections. Line endings (`\n` and `\r\n`) are stripped cleanly on all platforms.

### Shared flags (`xargs` and `fan`)

| Flag | Default | Meaning |
| --- | --- | --- |
| `--concurrency N` | `4` | Maximum tasks in flight |
| `--timeout S` | `None` | Seconds per attempt |
| `--retries N` | `0` | Extra attempts per item |
| `--backoff S` | `0.0` | Linear backoff multiplier (attempt `n` waits `n * backoff`) |
| `--fail-fast` | `false` | Stop starting new work after the first failure |
| `--max-failures N` | `None` | Stop starting new work after `N` failures |
| `--report PATH` | `None` | Write the JSON report (creates parent directories) |
| `--events PATH` | `None` | Write progress events as JSONL (creates parent directories) |
| `--quiet` | `false` | Suppress progress lines on stderr |
| `--json` | `false` | Print the JSON report on stdout |

### Subcommand-specific flags

| Subcommand | Flag | Default | Meaning |
| --- | --- | --- | --- |
| `xargs` | `--input PATH` | required | Text file with one item per line, or `-` for stdin |
| `xargs` | `--capture-limit N` | `4000` | Maximum trailing chars kept per stdout/stderr stream |
| `fan` | `--function PATH` | required | Importable callable `module.attribute` (adds cwd to `sys.path`) |
| `fan` | `--input PATH` | required | JSON file containing a list, or `-` for stdin |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Every item succeeded |
| `1` | One or more items failed (including timeouts and skipped items) |
| `2` | Invalid CLI usage, bad input file/JSON, invalid option value, or unimportable function |

---

## Report & Event Schemas

### JSON Report (`Report.to_dict()`)

```json
{
  "ok": false,
  "total": 3,
  "succeeded": 1,
  "failed": 2,
  "skipped": 1,
  "duration_ms": 213.4,
  "concurrency": 2,
  "stopped_early": true,
  "outcomes": [
    {
      "index": 0,
      "ok": true,
      "attempts": 1,
      "duration_ms": 104.2,
      "item": ["sha256sum", "a.txt"],
      "value": {
        "command": ["sha256sum", "a.txt"],
        "returncode": 0,
        "stdout": "...",
        "stderr": ""
      }
    },
    {
      "index": 1,
      "ok": false,
      "attempts": 1,
      "duration_ms": 109.1,
      "item": ["sha256sum", "b.txt"],
      "value": {
        "command": ["sha256sum", "b.txt"],
        "returncode": 3,
        "stdout": "",
        "stderr": "permission denied"
      },
      "error": {
        "type": "CommandFailed",
        "message": "exited 3: sha256sum b.txt"
      }
    },
    {
      "index": 2,
      "ok": false,
      "attempts": 0,
      "duration_ms": 0.0,
      "item": ["sha256sum", "c.txt"],
      "value": null,
      "error": {
        "type": "Skipped",
        "message": "not run: the batch stopped early"
      }
    }
  ]
}
```

> Non-JSON-native return values from `trawl fan` are serialized safely using `default=str`.

### Progress Events (`--events events.jsonl`)

```json
{"event": "start", "index": 0, "attempt": 1}
{"event": "retry", "index": 0, "attempt": 1, "error": "exited 2: ..."}
{"event": "start", "index": 0, "attempt": 2}
{"event": "finish", "index": 0, "attempt": 2}
```

- `event` is one of `start`, `retry`, `fail`, or `finish`.
- `retry` is emitted only when another attempt will actually execute (matches `retry_on`, attempts remain, and batch has not stopped early).
- `finish` is emitted once per item, even when skipped (`attempt: 0`).

---

## Guarantees & Trade-offs

### What a timeout means

- In **`map_items`**, a timed-out attempt is reported failed (`_AttemptTimeout`) and its return value is discarded. Because Python cannot forcefully kill a thread, the background call keeps running until it returns. Use timeouts where abandoning the answer is safe (e.g., an idempotent HTTP request), not where a side effect must halt immediately.
- In **`run_commands`**, `timeout` is passed directly to `subprocess.run`, which **kills the child process**.

### What `trawl` intentionally does not do

- No process pools, distributed workers, or persistent queues — one process, threads, one report.
- No priority scheduling or dependency DAGs — items are independent, in the order you supply.
- No randomized jitter on backoff — backoff is linear (`attempt × backoff`) so runs stay reproducible.

### UI security posture

- Binds to `127.0.0.1` by default.
- Never executes arbitrary shell commands or user-supplied Python code over HTTP — the live runner executes only the four built-in safe scenarios.
- Enforces `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a `64 KiB` request body limit, strict input validation, and a cap on concurrent active SSE runs.

---

## Project Layout

```text
src/trawl/
  __init__.py         public exports & version
  __main__.py         python -m trawl entry point
  runner.py           map_items, run_commands, Report, Outcome, Event, AggregateError
  cli.py              xargs, fan, and ui subcommands
  ui.py               zero-dependency ThreadingHTTPServer + SSE live runner
  ui_assets/          index.html, styles.css, app.js (no build step)
examples/
  checksum_batch.py   offline parallel SHA-256 example
tests/
  test_runner.py      ordering, concurrency cap, retries, timeouts, events, errors
  test_cli.py         cross-platform CLI tests (uses sys.executable)
  test_ui.py          UI assets, security headers, SSE streaming, validation
docs/
  ui-runner.png       live runner screenshot
  ui-overview.png     overview & pipeline screenshot
```

---

## Development

```console
ruff check .
pytest
python examples/checksum_batch.py examples
```

CI runs `ruff check .` and `pytest` across Python 3.10 through 3.13. The test suite runs cleanly on Windows, macOS, and Linux.

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

## License

MIT. See [LICENSE](https://github.com/Tuhin-SnapD/trawl/blob/main/LICENSE).
