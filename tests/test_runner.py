import sys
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


def test_retry_on_limits_which_errors_are_retried_and_emits_fail():
    attempts = {"n": 0}
    events: list[Event] = []

    def boom(_):
        attempts["n"] += 1
        raise ValueError("nope")

    report = map_items(boom, ["a"], retries=3, retry_on=(OSError,), on_event=events.append)
    assert not report.ok
    assert attempts["n"] == 1
    assert [event.event for event in events] == ["start", "fail", "finish"]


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
    assert report.skipped
    assert report.to_dict()["skipped"] == len(report.skipped)


def test_max_failures_stops_the_batch_without_counting_skipped():
    def task(value):
        raise RuntimeError(f"failed {value}")

    report = map_items(task, list(range(10)), concurrency=1, max_failures=2)
    assert len(report.failures) == 2
    assert len(report.skipped) == 8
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


def test_aggregate_error_rejects_empty_list():
    with pytest.raises(ValueError):
        AggregateError([])


def test_report_serialises_without_values_on_request():
    report = map_items(lambda value: value, [1, 2], concurrency=2)
    payload = report.to_dict(include_values=False)
    assert payload["total"] == 2 and payload["failed"] == 0 and payload["skipped"] == 0
    assert "value" not in payload["outcomes"][0]
    assert report.to_dict()["outcomes"][0]["value"] == 1


def test_events_describe_each_attempt():
    seen: list[Event] = []
    map_items(lambda value: value, [1], concurrency=1, on_event=seen.append)
    assert [event.event for event in seen] == ["start", "finish"]
    assert seen[0].to_dict() == {"event": "start", "index": 0, "attempt": 1}


def test_invalid_options_are_rejected():
    with pytest.raises(ValueError):
        map_items(lambda value: value, [1], concurrency=0)
    with pytest.raises(ValueError):
        map_items(lambda value: value, [1], retries=-1)
    with pytest.raises(ValueError):
        map_items(lambda value: value, [1], timeout=0)
    with pytest.raises(ValueError):
        map_items(lambda value: value, [1], backoff=-0.1)
    with pytest.raises(ValueError):
        map_items(lambda value: value, [1], max_failures=0)
    with pytest.raises(ValueError):
        run_commands([["echo"]], capture_limit=-1)


def test_run_commands_reports_exit_codes_and_output():
    commands = [
        [sys.executable, "-c", "print('one')"],
        [sys.executable, "-c", "import sys; sys.exit(3)"],
    ]
    report = run_commands(commands, concurrency=2)
    assert not report.ok
    assert report.outcomes[0].value["stdout"].strip() == "one"
    assert report.outcomes[1].error["type"] == "CommandFailed"
    assert report.outcomes[1].value["returncode"] == 3


def test_run_commands_fail_fast_and_retries_on_non_zero_exit(tmp_path):
    marker = tmp_path / "tries.txt"
    flaky = (
        "from pathlib import Path; import sys; "
        f"p = Path({str(marker)!r}); "
        "n = int(p.read_text()) if p.exists() else 0; "
        "p.write_text(str(n + 1)); "
        "sys.exit(0 if n == 1 else 2)"
    )
    events: list[Event] = []
    report = run_commands([[sys.executable, "-c", flaky]], retries=2, on_event=events.append)
    assert report.ok
    assert report.outcomes[0].attempts == 2
    assert [e.event for e in events] == ["start", "retry", "start", "finish"]

    fail_cmds = [[sys.executable, "-c", "import sys; sys.exit(1)"]] * 4
    stopped = run_commands(fail_cmds, concurrency=1, fail_fast=True)
    assert stopped.stopped_early
    assert len(stopped.skipped) == 3


def test_run_commands_capture_limit_zero():
    report = run_commands([[sys.executable, "-c", "print('abcdef')"]], capture_limit=0)
    assert report.ok
    assert report.outcomes[0].value["stdout"] == ""


def test_run_commands_timeout_preserves_error_type():
    report = run_commands(
        [[sys.executable, "-c", "import time; time.sleep(2)"]],
        timeout=0.05,
    )
    assert not report.ok
    assert report.outcomes[0].error["type"] == "TimeoutExpired"


def test_run_commands_handles_a_missing_binary():
    report = run_commands([["definitely-not-a-binary"]], concurrency=1)
    assert not report.ok
    assert report.outcomes[0].error["type"] in {"FileNotFoundError", "PermissionError"}


def test_on_event_is_serialized_across_threads():
    active = 0
    overlaps = 0

    def handler(_):
        nonlocal active, overlaps
        active += 1
        if active > 1:
            overlaps += 1
        time.sleep(0.002)
        active -= 1

    map_items(lambda x: x, range(8), concurrency=4, on_event=handler)
    assert overlaps == 0


def test_fail_fast_separates_failures_from_skipped_items():
    def task(value):
        if value == 1:
            raise RuntimeError("broken")
        return value

    report = map_items(task, range(4), concurrency=1, fail_fast=True)
    assert [o.index for o in report.failures] == [1]
    assert [o.index for o in report.skipped] == [2, 3]
    data = report.to_dict()
    assert (data["succeeded"], data["failed"], data["skipped"]) == (1, 1, 2)
    with pytest.raises(AggregateError, match="2 skipped") as caught:
        report.raise_if_failed()
    assert caught.value.outcomes == report.failures


def test_user_exception_named_skipped_is_an_attempted_failure():
    class Skipped(Exception):
        pass

    def task(value):
        raise Skipped("attempted")

    report = map_items(task, [1])
    assert report.failures == report.outcomes
    assert not report.skipped


@pytest.mark.parametrize("limit", [0, 3, 6, 10])
@pytest.mark.parametrize("exit_code", [0, 3])
def test_run_commands_reports_capture_truncation(limit, exit_code):
    script = (
        "import sys; sys.stdout.write('abcdef'); sys.stderr.write('xy'); "
        f"sys.exit({exit_code})"
    )
    report = run_commands([[sys.executable, "-c", script]], capture_limit=limit)
    value = report.outcomes[0].value
    for stream, full in (("stdout", "abcdef"), ("stderr", "xy")):
        assert value[stream] == (full[-limit:] if limit else "")
        assert value[f"{stream}_chars"] == len(full)
        assert value[f"{stream}_truncated"] is (len(full) > limit)


def test_run_commands_reports_partial_timeout_truncation():
    script = "import sys,time; sys.stdout.write('abcdef'); sys.stdout.flush(); time.sleep(5)"
    report = run_commands(
        [[sys.executable, "-c", script]],
        capture_limit=3,
        timeout=0.5,
    )
    outcome = report.outcomes[0]
    assert outcome.error["type"] == "TimeoutExpired"
    assert outcome.value["stdout"] == "def"
    assert outcome.value["stdout_chars"] == 6
    assert outcome.value["stdout_truncated"] is True
    assert outcome.value["stderr_chars"] == 0
    assert outcome.value["stderr_truncated"] is False
