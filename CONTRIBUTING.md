# Contributing

Thanks for looking. Small, focused changes are easiest to review.

## Setup

```console
git clone https://github.com/Tuhin-SnapD/trawl.git
cd trawl
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

## Before you open a pull request

```console
ruff check .
pytest
```

Both run in CI on Python 3.10 through 3.13. Concurrency bugs are easy to write
and hard to see: a change to the runner should come with a test that fails
without it.

## What belongs here

- fixes to ordering, the concurrency cap, retries, timeouts or the report;
- CLI flags people actually reach for;
- documentation fixes, especially anything that would have confused you.

Out of scope for now: process pools, distributed workers and a persistent queue.
The point of this library is that it fits in one process and one report.
