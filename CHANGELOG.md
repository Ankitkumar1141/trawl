# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2027-01-01

### Added

- `map_items()`: run a Python callable over a list with a concurrency cap, a per-task timeout,
  retries with backoff, results in input order and one `Report`.
- `run_commands()`: the same over shell commands, with `{}` replaced by the item.
- `trawl xargs`, `trawl fan` and `trawl ui` on the command line.
- `--fail-fast`, `--max-failures`, `--backoff` and a per-stream capture limit, so one bad item fails
  its own task instead of the batch.
- `--json` report and an event stream for progress.
- Zero runtime dependencies.
- Published on PyPI as `trawl-batch`; the import and the command are `trawl`.
