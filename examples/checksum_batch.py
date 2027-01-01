"""Checksum a directory of files in parallel and print the report.

    python examples/checksum_batch.py examples
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from trawl import map_items


def checksum(path: str) -> str:
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return digest[:12]


def main(root: str) -> int:
    files = [str(path) for path in sorted(Path(root).rglob("*")) if path.is_file()]
    report = map_items(checksum, files, concurrency=4, retries=1)
    for outcome in report.outcomes:
        state = outcome.value if outcome.ok else (outcome.error or {}).get("message", "failed")
        print(f"{state}  {outcome.item}")
    done = report.total - len(report.failures)
    print(f"{done}/{report.total} in {report.duration_ms:.0f} ms")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
