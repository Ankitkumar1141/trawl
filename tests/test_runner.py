import threading
import time

import pytest

from trawl import AggregateError, Event, map_items, run_commands


def test_results_come_back_in_input_order():
    def slow(value):
        time.sleep(0.01 * (5 - value))
        return value * 10

    report = map_items(slow, [4, 3, 2, 1, 0], concurrency=5)
    assert report.ok
    assert report.values == [40, 30, 20, 10, 0]
    assert [outcome.index for outcome in report.outcomes] == [0, 1, 2, 3, 4]


def test_concurrency_cap_is_respected():
    state = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def task(_):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.03)
        with lock:
            state["now"] -= 1
        return True

    map_items(task, list(range(12)), concurrency=3)
    assert state["peak"] <= 3


def test_retries_until_success_and_counts_attempts():
    attempts = {"n": 0}

    def flaky(_):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ConnectionError("upstream closed")
        return "done"

    report = map_items(flaky, ["a"], retries=3)
    assert report.ok
    assert report.outcomes[0].attempts == 3
    assert report.outcomes[0].value == "done"


def test_failure_without_retries_keeps_the_exception():
    def boom(_):
        raise ValueError("bad input")

    report = map_items(boom, ["a"], retries=0)
    assert not report.ok
    assert report.outcomes[0].error == {"type": "ValueError", "message": "bad input"}
    assert report.outcomes[0].attempts == 1


def test_retry_on_limits_which_errors_are_retried():
    attempts = {"n": 0}

    def boom(_):
        attempts["n"] += 1
        raise ValueError("nope")

    report = map_items(boom, ["a"], retries=3, retry_on=(OSError,))
    assert not report.ok
    assert attempts["n"] == 1


def test_timeout_stops_waiting_and_marks_the_item_failed():
    def slow(_):
        time.sleep(0.4)
        return "late"

    started = time.perf_counter()
    report = map_items(slow, ["a"], timeout=0.05)
    elapsed = time.perf_counter() - started
    assert not report.ok
    assert "AttemptTimeout" in report.outcomes[0].error["type"]
    assert elapsed < 0.35


def test_fail_fast_marks_the_rest_as_skipped():
    def task(value):
        if value == 1:
            raise RuntimeError("stop here")
        time.sleep(0.05)
        return value

    report = map_items(task, [0, 1, 2, 3, 4, 5], concurrency=2, fail_fast=True)
    assert report.stopped_early
    assert not report.ok
    skipped = [
        outcome for outcome in report.outcomes if (outcome.error or {}).get("type") == "Skipped"
    ]
    assert skipped


def test_max_failures_stops_the_batch():
    def task(value):
        raise RuntimeError(f"failed {value}")

    report = map_items(task, list(range(10)), concurrency=1, max_failures=2)
    assert len(report.failures) >= 2
    assert report.stopped_early


def test_raise_if_failed_collects_every_failure():
    def task(value):
        if value % 2:
            raise ValueError(f"odd {value}")
        return value

    report = map_items(task, [1, 2, 3], concurrency=2)
    with pytest.raises(AggregateError) as caught:
        report.raise_if_failed()
    assert len(caught.value.outcomes) == 2


def test_report_serialises_without_values_on_request():
    report = map_items(lambda value: value, [1, 2], concurrency=2)
    payload = report.to_dict(include_values=False)
    assert payload["total"] == 2 and payload["failed"] == 0
    assert "value" not in payload["outcomes"][0]
    assert report.to_dict()["outcomes"][0]["value"] == 1


def test_events_describe_each_attempt():
    seen: list[Event] = []
    map_items(lambda value: value, [1], concurrency=1, on_event=seen.append)
    assert [event.event for event in seen] == ["start", "finish"]
    assert seen[0].to_dict() == {"event": "start", "index": 0, "attempt": 1}


def test_invalid_concurrency_is_rejected():
    with pytest.raises(ValueError):
        map_items(lambda value: value, [1], concurrency=0)


def test_run_commands_reports_exit_codes_and_output():
    commands = [["sh", "-c", "echo one"], ["sh", "-c", "exit 3"]]
    report = run_commands(commands, concurrency=2)
    assert not report.ok
    assert report.outcomes[0].value["stdout"].strip() == "one"
    assert report.outcomes[1].error["type"] == "CommandFailed"
    assert report.outcomes[1].value["returncode"] == 3


def test_run_commands_handles_a_missing_binary():
    report = run_commands([["definitely-not-a-binary"]], concurrency=1)
    assert not report.ok
    assert report.outcomes[0].error["type"] in {"FileNotFoundError", "PermissionError"}
