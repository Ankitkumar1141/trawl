import json
import subprocess
import sys
from pathlib import Path


def run(*args, cwd, stdin_text=None):
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "PYTHONPATH": str(Path(cwd) / "src")}
    return subprocess.run(
        [sys.executable, "-m", "trawl", *args],
        cwd=cwd,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
    )


def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    for item in Path("src/trawl").glob("*.py"):
        (root / "src" / "trawl").mkdir(exist_ok=True)
        (root / "src" / "trawl" / item.name).write_text(item.read_text())
    return root


def test_xargs_runs_the_command_once_per_item(tmp_path):
    root = project(tmp_path)
    items = tmp_path / "items.txt"
    items.write_text("alpha\nbeta\ngamma\n")
    report = tmp_path / "report.json"

    result = run(
        "xargs",
        "--input",
        str(items),
        "--concurrency",
        "2",
        "--report",
        str(report),
        "--json",
        "--",
        "sh",
        "-c",
        "echo {}",
        cwd=root,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(report.read_text())
    assert payload["total"] == 3 and payload["ok"]
    assert [outcome["value"]["stdout"].strip() for outcome in payload["outcomes"]] == [
        "alpha",
        "beta",
        "gamma",
    ]


def test_xargs_exits_non_zero_when_an_item_fails(tmp_path):
    root = project(tmp_path)
    items = tmp_path / "items.txt"
    items.write_text("ok\nbad\n")

    result = run(
        "xargs", "--input", str(items), "--json", "--", "sh", "-c", "test {} = ok", cwd=root
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["failed"] == 1
    assert payload["outcomes"][1]["error"]["type"] == "CommandFailed"


def test_xargs_reads_stdin_and_substitutes_in_every_argument(tmp_path):
    root = project(tmp_path)
    result = run(
        "xargs",
        "--input",
        "-",
        "--json",
        "--",
        "printf",
        "%s-%s",
        "{}",
        "{}",
        cwd=root,
        stdin_text="a\nb\n",
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert [outcome["value"]["stdout"] for outcome in payload["outcomes"]] == ["a-a", "b-b"]


def test_events_file_records_every_transition(tmp_path):
    root = project(tmp_path)
    items = tmp_path / "items.txt"
    items.write_text("a\n")
    events = tmp_path / "events.jsonl"
    run("xargs", "--input", str(items), "--events", str(events), "--", "true", "{}", cwd=root)
    lines = [json.loads(line) for line in events.read_text().splitlines()]
    assert [line["event"] for line in lines] == ["start", "finish"]


def test_fan_calls_a_python_function(tmp_path):
    root = project(tmp_path)
    (root / "work.py").write_text("def double(value):\n    return value * 2\n")
    payload = tmp_path / "items.json"
    payload.write_text(json.dumps([1, 2, 3]))
    result = run(
        "fan",
        "--function",
        "work.double",
        "--input",
        str(payload),
        "--json",
        "--concurrency",
        "2",
        cwd=root,
    )
    assert result.returncode == 0, result.stderr
    assert [outcome["value"] for outcome in json.loads(result.stdout)["outcomes"]] == [2, 4, 6]
