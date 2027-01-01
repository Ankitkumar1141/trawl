"""trawl - bounded, deterministic fan-out for batch jobs.

    from trawl import map_items

    report = map_items(fetch, urls, concurrency=8, timeout=10, retries=2)
    for outcome in report.outcomes:
        if outcome.ok:
            save(outcome.item, outcome.value)

Results come back in input order however the work finishes, every attempt is
counted, and one report says what happened.
"""

from .runner import (
    AggregateError,
    Event,
    Outcome,
    Report,
    map_items,
    run_commands,
)

__version__ = "1.0.0"

__all__ = [
    "AggregateError",
    "Event",
    "Outcome",
    "Report",
    "map_items",
    "run_commands",
    "__version__",
]
