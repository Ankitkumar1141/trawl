# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.2] - 2027-01-01

### Changed

- Publishing is now a version tag and nothing else. Pushing a tag like `v1.0.2` runs
  `.github/workflows/release.yml`, which checks the tag against the version in `pyproject.toml`,
  runs ruff and the test suite, builds the sdist and wheel, and uploads with PyPI trusted
  publishing over OIDC. No API token is stored in the repository or in its secrets. A push to
  main never publishes, and a tag that does not match the manifest fails the workflow instead of
  uploading something mislabelled.

## [1.0.1] - 2027-01-01

### Changed

- The README that ships on PyPI now opens with the measured speedup (100 tasks of 0.2 s: 20.3 s at
  concurrency 1, 2.7 s at 8) and gives `pip install trawl-batch` as the install line instead of the
  development install from a clone. No code changed.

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
