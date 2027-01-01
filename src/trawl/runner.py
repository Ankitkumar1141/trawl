"""The fan-out engine: bounded concurrency, timeouts, retries, ordered results."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Event:
    """One line of progress, emitted as work happens."""

    event: str
    index: int
    attempt: int = 1
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"event": self.event, "index": self.index, "attempt": self.attempt}
        if self.error:
            data["error"] = self.error
        return data


@dataclass
class Outcome:
    """What happened to one item."""

    index: int
    item: Any
    ok: bool
    value: Any = None
    error: dict[str, str] | None = None
    attempts: int = 0
    duration_ms: float = 0.0

    def to_dict(self, include_value: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "index": self.index,
            "ok": self.ok,
            "attempts": self.attempts,
            "duration_ms": self.duration_ms,
        }
        if include_value:
            data["item"] = self.item
            data["value"] = self.value
        if self.error:
            data["error"] = self.error
        return data


class AggregateError(RuntimeError):
    """Raised by :meth:`Report.raise_if_failed` with every failure attached."""

    def __init__(self, outcomes: Sequence[Outcome]) -> None:
        self.outcomes = list(outcomes)
        first = self.outcomes[0]
        detail = first.error or {}
        super().__init__(
            f"{len(self.outcomes)} of the batch failed; first: item {first.index} raised "
            f"{detail.get('type', 'error')}: {detail.get('message', '')}"
        )


@dataclass
class Report:
    """The result of one batch."""

    outcomes: list[Outcome] = field(default_factory=list)
    duration_ms: float = 0.0
    concurrency: int = 1
    stopped_early: bool = False

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def failures(self) -> list[Outcome]:
        return [outcome for outcome in self.outcomes if not outcome.ok]

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def values(self) -> list[Any]:
        return [outcome.value for outcome in self.outcomes]

    def raise_if_failed(self) -> None:
        if self.failures:
            raise AggregateError(self.failures)

    def to_dict(self, include_values: bool = True) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "total": self.total,
            "succeeded": self.total - len(self.failures),
            "failed": len(self.failures),
            "duration_ms": self.duration_ms,
            "concurrency": self.concurrency,
            "stopped_early": self.stopped_early,
            "outcomes": [outcome.to_dict(include_values) for outcome in self.outcomes],
        }


class _AttemptTimeout(TimeoutError):
    """An attempt passed its timeout and we stopped waiting for it."""


def _call_with_timeout(fn: Callable[[Any], Any], item: Any, timeout: float | None) -> Any:
    """Run ``fn(item)`` and stop waiting after ``timeout`` seconds.

    Python cannot kill a thread, so a timed-out attempt keeps running in the
    background until it returns. It is reported as failed and its result is
    discarded; use a timeout only where giving up on the answer is acceptable.
    """
    if timeout is None:
        return fn(item)

    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn(item)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            box["error"] = exc

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise _AttemptTimeout(f"attempt exceeded {timeout}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def map_items(
    fn: Callable[[Any], Any],
    items: Iterable[Any],
    *,
    concurrency: int = 8,
    timeout: float | None = None,
    retries: int = 0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    backoff: float = 0.0,
    fail_fast: bool = False,
    max_failures: int | None = None,
    on_event: Callable[[Event], None] | None = None,
) -> Report:
    """Apply ``fn`` to every item with at most ``concurrency`` in flight.

    ``retries`` counts extra attempts after the first. ``backoff`` is a fixed
    number of seconds per attempt number (attempt 2 waits ``backoff``, attempt 3
    waits ``2 * backoff``) so a run stays reproducible.
    """
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    if retries < 0:
        raise ValueError("retries cannot be negative")

    work = list(items)
    outcomes: list[Outcome] = [None] * len(work)  # type: ignore[list-item]
    stop = threading.Event()
    failures = 0
    lock = threading.Lock()

    def emit(event: Event) -> None:
        if on_event is not None:
            on_event(event)

    def run_one(index: int, item: Any) -> None:
        nonlocal failures
        started = time.perf_counter()
        attempts = 0
        error: dict[str, str] | None = None
        value: Any = None
        ok = False
        while attempts <= retries:
            if stop.is_set():
                if attempts == 0:
                    error = {"type": "Skipped", "message": "not run: the batch stopped early"}
                break
            attempts += 1
            emit(Event("start", index, attempts))
            try:
                value = _call_with_timeout(fn, item, timeout)
                ok = True
                error = None
                break
            except BaseException as exc:  # noqa: BLE001 - recorded per item
                error = {"type": type(exc).__name__, "message": str(exc)}
                emit(
                    Event(
                        "retry" if attempts <= retries else "fail",
                        index,
                        attempts,
                        error["message"],
                    )
                )
                if not isinstance(exc, retry_on):
                    break
                if attempts <= retries and backoff:
                    time.sleep(backoff * attempts)
        outcome = Outcome(
            index=index,
            item=item,
            ok=ok,
            value=value if ok else None,
            error=error,
            attempts=attempts,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )
        outcomes[index] = outcome
        emit(Event("finish", index, attempts, None if ok else (error or {}).get("message")))
        if not ok:
            with lock:
                failures += 1
                reached_limit = max_failures is not None and failures >= max_failures
            if fail_fast or reached_limit:
                stop.set()

    started = time.perf_counter()
    if work:
        with ThreadPoolExecutor(max_workers=min(concurrency, len(work))) as pool:
            futures = [pool.submit(run_one, index, item) for index, item in enumerate(work)]
            for future in futures:
                future.result()
    duration_ms = round((time.perf_counter() - started) * 1000, 3)

    stopped_early = stop.is_set() or any(outcome is None for outcome in outcomes)
    if stopped_early:
        for index, outcome in enumerate(outcomes):
            if outcome is None:
                outcomes[index] = Outcome(
                    index=index,
                    item=work[index],
                    ok=False,
                    error={"type": "Skipped", "message": "not run: the batch stopped early"},
                    attempts=0,
                )
    return Report(
        outcomes=list(outcomes),
        duration_ms=duration_ms,
        concurrency=concurrency,
        stopped_early=stopped_early,
    )


def run_commands(
    commands: Iterable[Sequence[str]],
    *,
    concurrency: int = 4,
    timeout: float | None = None,
    capture_limit: int = 4000,
    retries: int = 0,
    fail_fast: bool = False,
    max_failures: int | None = None,
    on_event: Callable[[Event], None] | None = None,
) -> Report:
    """Run argv lists in parallel and report exit codes, stdout and stderr.

    A non-zero exit is a failed item, not an exception: the captured output stays
    on the outcome so the report says why it failed.
    """
    import subprocess

    def run(command: Sequence[str]) -> dict[str, Any]:
        argv = list(command)
        completed = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
        return {
            "command": argv,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-capture_limit:],
            "stderr": completed.stderr[-capture_limit:],
        }

    report = map_items(
        run,
        commands,
        concurrency=concurrency,
        retries=retries,
        fail_fast=fail_fast,
        max_failures=max_failures,
        on_event=on_event,
    )
    for outcome in report.outcomes:
        if outcome.ok and isinstance(outcome.value, dict) and outcome.value.get("returncode") != 0:
            outcome.ok = False
            command = " ".join(outcome.value["command"])
            outcome.error = {
                "type": "CommandFailed",
                "message": f"exited {outcome.value['returncode']}: {command}",
            }
    return report
