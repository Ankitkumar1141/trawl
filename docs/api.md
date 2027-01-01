# API

Everything public is exported from `trawl`. There are no runtime dependencies.

## Running a function over items

```python
from trawl import map_items

report = map_items(fetch, urls, concurrency=8, timeout=10, retries=2)
for outcome in report.outcomes:
    if outcome.ok:
        save(outcome.item, outcome.value)
```

| Argument | Meaning |
| --- | --- |
| `items` | Any iterable. Results keep this order whatever order the work finishes in. |
| `concurrency` | Maximum tasks in flight at once. |
| `timeout` | Seconds per attempt, not per task. |
| `retries` | Extra attempts after a failure, with `backoff` between them. |
| `fail_fast` | Stop scheduling new tasks after the first failure. |
| `max_failures` | Stop after this many failures. |
| `on_event` | Called with an `Event` as tasks start, finish or retry. |

`map_items` returns a `Report`:

| Field | Meaning |
| --- | --- |
| `outcomes` | One `Outcome` per item, in input order: `item`, `ok`, `value`, `error`, `attempts`, `duration_ms`. |
| `ok` | True when every item succeeded. |
| `failures` | The outcomes that did not. |
| `duration_ms` | Wall time for the whole batch. |

If you want the exception rather than the report, `AggregateError` collects every failure and raises
once.

## Running shell commands

```python
from trawl import run_commands

report = run_commands(["curl", "-sO", "{}"], urls, concurrency=8, timeout=30)
```

`{}` in the command is replaced by the item. Standard output and standard error are captured per
attempt, trimmed to the capture limit, and kept on the outcome.

## CLI

```console
trawl xargs --input items.txt --concurrency 8 --timeout 30 -- command with {}
trawl fan --function mymodule.work --input items.json --json
trawl ui [--report report.json]
```

`--input -` reads items from standard input. `--json` writes the whole report to standard output.
