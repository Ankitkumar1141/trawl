"""The fan-out engine: bounded concurrency, timeouts, retries, ordered results."""

from __future__ import annotations

import math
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

    @property
    def skipped(self) -> bool:
        """Only unattempted items can be marked skipped by the runner."""
        return not self.ok and self.attempts == 0 and (self.error or {}).get("type") == "Skipped"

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

    def __init__(self, outcomes: Sequence[Outcome], *, skipped: int = 0) -> None:
        if not outcomes:
            raise ValueError("AggregateError requires at least one failed outcome")
        self.outcomes = list(outcomes)
        first = self.outcomes[0]
        note = f" {skipped} skipped (not run);" if skipped else ""
        detail = first.error or {}
        super().__init__(
            f"{len(self.outcomes)} of the batch failed;{note} first: item {first.index} raised "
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
        return [outcome for outcome in self.outcomes if not outcome.ok and not outcome.skipped]

    @property
    def skipped(self) -> list[Outcome]:
        return [outcome for outcome in self.outcomes if outcome.skipped]

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def values(self) -> list[Any]:
        return [outcome.value for outcome in self.outcomes]

    def raise_if_failed(self) -> None:
        if failures := self.failures:
            raise AggregateError(failures, skipped=len(self.skipped))

    def to_dict(self, include_values: bool = True) -> dict[str, Any]:
        """Count successful, failed and skipped items as disjoint groups."""
        failed = len(self.failures)
        skipped = len(self.skipped)
        return {
            "ok": failed == 0,
            "total": self.total,
            "succeeded": self.total - failed - skipped,
            "failed": failed,
            "skipped": skipped,
            "duration_ms": self.duration_ms,
            "concurrency": self.concurrency,
            "stopped_early": self.stopped_early,
            "outcomes": [outcome.to_dict(include_values) for outcome in self.outcomes],
        }


class _AttemptTimeout(TimeoutError):
    """An attempt passed its timeout and we stopped waiting for it."""


class _OutcomeFailure(RuntimeError):
    """Internal failure that carries a structured outcome value back to the report."""

    def __init__(self, value: Any, error_type: str, message: str) -> None:
        super().__init__(message)
        self.value = value
        self.error_type = error_type
        self.message = message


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
    if not math.isfinite(backoff) or backoff < 0:
        raise ValueError("backoff must be a finite non-negative number")
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("timeout must be a positive finite number")
    if max_failures is not None and max_failures < 1:
        raise ValueError("max_failures must be at least 1")

    work = list(items)
    outcomes: list[Outcome | None] = [None] * len(work)
    stop = threading.Event()
    failures = 0
    lock = threading.Lock()
    event_lock = threading.Lock()

    def emit(event: Event) -> None:
        if on_event is not None:
            with event_lock:
                on_event(event)

    def run_one(index: int, item: Any) -> None:
        nonlocal failures
        started = time.perf_counter()
        attempts = 0
        error: dict[str, str] | None = None
        value: Any = None
        ok = False
        skipped = False
        while attempts <= retries:
            if stop.is_set():
                if attempts == 0:
                    skipped = True
                    error = {"type": "Skipped", "message": "not run: the batch stopped early"}
                break
            attempts += 1
            emit(Event("start", index, attempts))
            try:
                value = _call_with_timeout(fn, item, timeout)
                ok = True
                error = None
                break
            except BaseException as exc:  # noqa: BLE001 - recorded per item unless fatal
                if not isinstance(exc, Exception) and not isinstance(exc, retry_on):
                    raise
                if isinstance(exc, _OutcomeFailure):
                    value = exc.value
                    error = {"type": exc.error_type, "message": exc.message}
                else:
                    value = None
                    error = {"type": type(exc).__name__, "message": str(exc)}
                will_retry = (
                    isinstance(exc, retry_on) and attempts <= retries and not stop.is_set()
                )
                emit(
                    Event(
                        "retry" if will_retry else "fail",
                        index,
                        attempts,
                        error["message"],
                    )
                )
                if not will_retry:
                    break
                if backoff:
                    stop.wait(backoff * attempts)
        outcome = Outcome(
            index=index,
            item=item,
            ok=ok,
            value=value,
            error=error,
            attempts=attempts,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )
        outcomes[index] = outcome
        emit(Event("finish", index, attempts, None if ok else (error or {}).get("message")))
        if not ok and not skipped:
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
    final_outcomes: list[Outcome] = []
    for index, outcome in enumerate(outcomes):
        if outcome is None:
            final_outcomes.append(
                Outcome(
                    index=index,
                    item=work[index],
                    ok=False,
                    error={"type": "Skipped", "message": "not run: the batch stopped early"},
                    attempts=0,
                )
            )
        else:
            final_outcomes.append(outcome)
    return Report(
        outcomes=final_outcomes,
        duration_ms=duration_ms,
        concurrency=concurrency,
        stopped_early=stopped_early,
    )


def _capture_output(stream: str, data: str | bytes | None, limit: int) -> dict[str, Any]:
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else (data or "")
    return {
        stream: text[-limit:] if limit else "",
        f"{stream}_chars": len(text),
        f"{stream}_truncated": len(text) > limit,
    }


def run_commands(
    commands: Iterable[Sequence[str]],
    *,
    concurrency: int = 4,
    timeout: float | None = None,
    capture_limit: int = 4000,
    retries: int = 0,
    backoff: float = 0.0,
    fail_fast: bool = False,
    max_failures: int | None = None,
    on_event: Callable[[Event], None] | None = None,
) -> Report:
    """Run argv lists in parallel and report exit codes, stdout and stderr.

    A non-zero exit is a failed item, not an exception: the captured output stays
    on the outcome so the report says why it failed. Failures trigger retries,
    backoff, ``fail_fast``, ``max_failures`` and progress events just like
    exceptions in :func:`map_items`.
    """
    import subprocess

    if capture_limit < 0:
        raise ValueError("capture_limit cannot be negative")
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("timeout must be a positive finite number")

    def run(command: Sequence[str]) -> dict[str, Any]:
        argv = list(command)
        if not argv:
            raise ValueError("command must not be empty")
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            result = {
                "command": argv,
                "returncode": None,
                **_capture_output("stdout", exc.stdout, capture_limit),
                **_capture_output("stderr", exc.stderr, capture_limit),
            }
            raise _OutcomeFailure(
                result,
                "TimeoutExpired",
                f"timed out after {timeout}s: {' '.join(argv)}",
            ) from exc

        result = {
            "command": argv,
            "returncode": completed.returncode,
            **_capture_output("stdout", completed.stdout, capture_limit),
            **_capture_output("stderr", completed.stderr, capture_limit),
        }
        if completed.returncode != 0:
            raise _OutcomeFailure(
                result,
                "CommandFailed",
                f"exited {completed.returncode}: {' '.join(argv)}",
            )
        return result

    return map_items(
        run,
        commands,
        concurrency=concurrency,
        retries=retries,
        backoff=backoff,
        fail_fast=fail_fast,
        max_failures=max_failures,
        on_event=on_event,
    )
