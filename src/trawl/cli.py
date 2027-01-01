"""trawl command line: fan out a command over a list of items."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .runner import Event, Report, map_items, run_commands


def read_items(path: str) -> list[str]:
    if path == "-":
        return [line.rstrip("\n") for line in sys.stdin if line.strip()]
    return [
        line.rstrip("\n")
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def substitute(template: Sequence[str], item: str) -> list[str]:
    """Replace every ``{}`` in the template with the item, without a shell."""
    return [part.replace("{}", item) for part in template]


def progress_printer(stream=sys.stderr):
    def emit(event: Event) -> None:
        if event.event == "finish":
            state = "ok" if not event.error else f"failed: {event.error}"
            print(f"[{event.index}] {state}", file=stream, flush=True)
        elif event.event == "retry":
            print(
                f"[{event.index}] attempt {event.attempt} failed, retrying", file=stream, flush=True
            )

    return emit


def write_events(path: str):
    handle = Path(path).open("w", encoding="utf-8")

    def emit(event: Event) -> None:
        handle.write(json.dumps(event.to_dict()) + "\n")
        handle.flush()

    return handle, emit


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trawl", description="Run a command over a list of items, with a bounded fan-out."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    xargs = sub.add_parser("xargs", help="run a command once per item")
    xargs.add_argument("--input", required=True, help="file with one item per line, or - for stdin")
    xargs.add_argument("--concurrency", type=int, default=4)
    xargs.add_argument("--timeout", type=float, default=None, help="seconds per command")
    xargs.add_argument("--retries", type=int, default=0)
    xargs.add_argument("--fail-fast", action="store_true")
    xargs.add_argument("--max-failures", type=int, default=None)
    xargs.add_argument("--report", default=None, help="write the JSON report here")
    xargs.add_argument("--events", default=None, help="write progress events as JSON lines here")
    xargs.add_argument("--quiet", action="store_true")
    xargs.add_argument("--json", action="store_true", help="print the report on stdout")
    xargs.add_argument(
        "command", nargs=argparse.REMAINDER, help="command to run, {} is replaced by the item"
    )

    fan = sub.add_parser("fan", help="call a python function over a JSON list of items")
    fan.add_argument("--function", required=True, help="importable path, such as mymodule.work")
    fan.add_argument("--input", required=True, help="JSON file holding a list, or - for stdin")
    fan.add_argument("--concurrency", type=int, default=4)
    fan.add_argument("--timeout", type=float, default=None)
    fan.add_argument("--retries", type=int, default=0)
    fan.add_argument("--json", action="store_true")
    return parser


def _cmd_xargs(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("trawl: pass the command after --", file=sys.stderr)
        return 2
    items = read_items(args.input)
    commands = [substitute(command, item) for item in items]

    handle = None
    on_event = None
    if args.events:
        handle, on_event = write_events(args.events)
    elif not args.quiet:
        on_event = progress_printer()

    try:
        report = run_commands(
            commands,
            concurrency=args.concurrency,
            timeout=args.timeout,
            retries=args.retries,
            fail_fast=args.fail_fast,
            max_failures=args.max_failures,
            on_event=on_event,
        )
    finally:
        if handle is not None:
            handle.close()
    return _finish(report, args)


def _cmd_fan(args: argparse.Namespace) -> int:
    import importlib

    module_name, _, attribute = args.function.rpartition(".")
    if not module_name:
        print("trawl: --function needs module.attribute", file=sys.stderr)
        return 2
    function = getattr(importlib.import_module(module_name), attribute)

    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
    items = json.loads(raw)
    report = map_items(
        function,
        items,
        concurrency=args.concurrency,
        timeout=args.timeout,
        retries=args.retries,
        on_event=None if args.json else progress_printer(),
    )
    return _finish(report, args)


def _finish(report: Report, args: argparse.Namespace) -> int:
    payload = report.to_dict()
    report_path = getattr(args, "report", None)
    if report_path:
        Path(report_path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        done = report.total - len(report.failures)
        print(f"{done}/{report.total} ok in {report.duration_ms:.0f} ms", file=sys.stderr)
        for outcome in report.failures:
            detail = outcome.error or {}
            print(
                f"  [{outcome.index}] {detail.get('type', 'error')}: {detail.get('message', '')}",
                file=sys.stderr,
            )
    return 0 if report.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return _cmd_xargs(args) if args.subcommand == "xargs" else _cmd_fan(args)


if __name__ == "__main__":
    raise SystemExit(main())
