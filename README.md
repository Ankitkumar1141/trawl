# trawl

Run a batch of tasks with a concurrency cap, per-task timeouts and retries, and
get the results back in input order with one report that says what happened.

```python
from trawl import map_items

report = map_items(fetch, urls, concurrency=8, timeout=10, retries=2)
for outcome in report.outcomes:
    if outcome.ok:
        save(outcome.item, outcome.value)
```

```console
$ trawl xargs --input files.txt --concurrency 8 --report report.json -- sha256sum {}
7/7 ok in 412 ms
```

`xargs` fires every line at once; `GNU parallel` needs its own syntax and gives
you output on stdout. `trawl` is the small version for code and scripts that need
the answers as data: bounded concurrency, a timeout per task, retries that count,
results in the order you passed them in, and a JSON report you can attach to a
build or diff between runs.

## Install

```console
pip install -e ".[dev]"
```

Python 3.10+. No runtime dependencies.

## Library

```python
from trawl import map_items

def fetch(url):
    ...  # network call

report = map_items(
    fetch,
    urls,
    concurrency=8,          # at most eight in flight
    timeout=10.0,           # seconds per attempt
    retries=2,              # two extra attempts after the first
    retry_on=(TimeoutError, OSError),
    backoff=0.5,            # attempt 2 waits 0.5s, attempt 3 waits 1.0s
    max_failures=5,         # stop scheduling after five failures
)

print(report.total, len(report.failures), report.duration_ms)
report.raise_if_failed()    # AggregateError carrying every failure
```

`report.outcomes[i]` always belongs to `items[i]`, whatever order the work
finished in. Each outcome carries `ok`, `value`, `error`, `attempts` and
`duration_ms`.

Shell commands:

```python
from trawl import run_commands

report = run_commands(
    [["git", "fetch", "--all"], ["pytest", "-q"]],
    concurrency=2,
    timeout=120,
)
for outcome in report.failures:
    print(outcome.value["stderr"])
```

A non-zero exit is a failed item, not an exception: the captured stdout, stderr
and exit code stay on the outcome, so the report tells you why it failed.

## CLI

```console
trawl xargs --input items.txt --concurrency 8 --retries 1 -- sh -c 'process {}'
trawl xargs --input - --json -- curl -sfO {}      # items from stdin, report on stdout
trawl fan   --function mymodule.work --input items.json --concurrency 4
```

Every `{}` in the command is replaced with the item, and the command runs without
a shell, so quoting in your items cannot turn into extra arguments.

| flag | meaning |
| --- | --- |
| `--concurrency N` | how many tasks may be in flight |
| `--timeout S` | seconds per command, after which the item fails |
| `--retries N` | extra attempts per item |
| `--fail-fast` | stop starting new work after the first failure |
| `--max-failures N` | stop starting new work after N failures |
| `--report PATH` | write the JSON report |
| `--events PATH` | write progress events as JSON lines |
| `--json` | print the report on stdout |

Exit code is 0 when every item succeeded and 1 when any failed, so it drops
straight into CI.

The report:

```json
{
  "ok": false,
  "total": 2,
  "succeeded": 1,
  "failed": 1,
  "duration_ms": 213.4,
  "concurrency": 2,
  "stopped_early": false,
  "outcomes": [
    {"index": 0, "ok": true, "attempts": 1, "duration_ms": 104.2,
     "item": "a.txt", "value": {"returncode": 0, "stdout": "...", "stderr": ""}},
    {"index": 1, "ok": false, "attempts": 1, "duration_ms": 109.1,
     "item": "b.txt", "value": {"returncode": 3, "stdout": "", "stderr": "..."},
     "error": {"type": "CommandFailed", "message": "exited 3: sha256sum b.txt"}}
  ]
}
```

## What a timeout means

A task that passes its timeout is reported failed and its result is thrown away.
It does not stop running: Python cannot kill a thread, and this library does not
pretend otherwise. Use timeouts where abandoning the answer is fine (an HTTP
request you will retry), not where the side effect must stop. For commands,
`run_commands` passes the timeout to `subprocess`, which does kill the child.

## What it does not do

- No process isolation, no distributed workers, no persistence between runs. One
  process, threads, one report.
- No scheduling by priority or dependency graph: items are independent, in the
  order you pass them.
- Backoff is fixed per attempt, not randomised, so a run is reproducible. Add
  jitter yourself if you need it.

## Layout

```
src/trawl/runner.py   map_items, run_commands, Report, Outcome
src/trawl/cli.py      xargs and fan subcommands
tests/                ordering, concurrency cap, retries, timeouts, CLI
examples/             a small batch job that runs offline
```

## Licence

MIT. See [LICENSE](LICENSE).
