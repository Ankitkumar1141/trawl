"""Built-in, zero-dependency interactive web UI explaining trawl."""

from __future__ import annotations

import hashlib
import json
import math
import queue
import threading
import time
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .runner import Event, map_items

ASSETS_DIR = Path(__file__).parent / "ui_assets"
MAX_BODY_BYTES = 64 * 1024
MAX_ITEMS = 32
MAX_ITEM_LENGTH = 120
MAX_CONCURRENCY = 16
MAX_RETRIES = 5
MAX_BACKOFF = 2.0
MAX_TIMEOUT = 10.0
MAX_ACTIVE_RUNS = 2
SSE_HEARTBEAT_SECONDS = 15

STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


@dataclass(frozen=True)
class Preset:
    id: str
    title: str
    tagline: str
    description: str
    defaults: dict[str, Any]
    items: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "tagline": self.tagline,
            "description": self.description,
            "defaults": self.defaults,
            "items": list(self.items),
        }


PRESETS: dict[str, Preset] = {
    "flaky_api": Preset(
        id="flaky_api",
        title="Flaky API fetch",
        tagline="Retries, backoff & per-task timeouts",
        description=(
            "Simulates HTTP requests with mixed latencies, transient 503 errors that "
            "recover on retry, one slow endpoint that triggers timeout, and one permanent 404."
        ),
        defaults={
            "concurrency": 3,
            "timeout": 0.45,
            "retries": 2,
            "backoff": 0.12,
            "fail_fast": False,
            "max_failures": None,
        },
        items=(
            "/api/users",
            "/api/orders",
            "/api/billing",
            "/api/reports",
            "/api/inventory",
            "/api/health",
            "/api/legacy-404",
            "/api/metrics",
        ),
    ),
    "out_of_order": Preset(
        id="out_of_order",
        title="Out-of-order completion",
        tagline="Deterministic input-order results",
        description=(
            "Item 0 takes longest and later items finish first, proving that "
            "report.outcomes[i] always belongs to items[i]."
        ),
        defaults={
            "concurrency": 4,
            "timeout": 1.5,
            "retries": 0,
            "backoff": 0.0,
            "fail_fast": False,
            "max_failures": None,
        },
        items=(
            "job-0-slowest",
            "job-1-slow",
            "job-2-medium",
            "job-3-quick",
            "job-4-faster",
            "job-5-fastest",
        ),
    ),
    "fail_fast": Preset(
        id="fail_fast",
        title="Fail-fast & skipping",
        tagline="Early stop on first failure",
        description=(
            "Runs a sequence of deployment checks where item 2 fails hard. With "
            "fail_fast or max_failures enabled, queued items are marked Skipped."
        ),
        defaults={
            "concurrency": 2,
            "timeout": 1.0,
            "retries": 0,
            "backoff": 0.0,
            "fail_fast": True,
            "max_failures": None,
        },
        items=(
            "lint",
            "typecheck",
            "migrate-db",
            "unit-tests",
            "build-wheel",
            "smoke-test",
            "publish-artifact",
            "notify-team",
        ),
    ),
    "checksums": Preset(
        id="checksums",
        title="Real SHA-256 batch",
        tagline="Actual hashing like examples/checksum_batch.py",
        description=(
            "Computes real SHA-256 digests in parallel threads (using project files when "
            "matching names exist, or hashing the item text directly)."
        ),
        defaults={
            "concurrency": 4,
            "timeout": 2.0,
            "retries": 1,
            "backoff": 0.05,
            "fail_fast": False,
            "max_failures": None,
        },
        items=(
            "src/trawl/__init__.py",
            "src/trawl/runner.py",
            "src/trawl/cli.py",
            "src/trawl/ui.py",
            "README.md",
            "pyproject.toml",
            "examples/checksum_batch.py",
            "LICENSE",
        ),
    ),
}


def _repo_root() -> Path:
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return Path.cwd()


def _parse_int(
    data: dict[str, Any],
    key: str,
    *,
    default: int | None,
    minimum: int,
    maximum: int,
    allow_none: bool = False,
) -> int | None:
    if key not in data or data[key] is None:
        if allow_none or default is not None:
            return None if (key in data and data[key] is None and allow_none) else default
        raise ValueError(f"{key} is required")
    raw = data[key]
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{key} must be an integer")
    if raw < minimum or raw > maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return raw


def _parse_float(
    data: dict[str, Any],
    key: str,
    *,
    default: float | None,
    minimum: float,
    maximum: float,
    allow_none: bool = False,
) -> float | None:
    if key not in data or data[key] is None:
        if allow_none or default is not None:
            return None if (key in data and data[key] is None and allow_none) else default
        raise ValueError(f"{key} is required")
    raw = data[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{key} must be a number")
    value = float(raw)
    if not math.isfinite(value) or value < minimum or value > maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return value


def _validate_run_request(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("request body must be a JSON object")

    preset_id = raw.get("preset", "flaky_api")
    if not isinstance(preset_id, str) or preset_id not in PRESETS:
        raise ValueError(f"unknown preset: {preset_id!r}")
    preset = PRESETS[preset_id]

    items_raw = raw.get("items")
    if items_raw is None:
        items = list(preset.items)
    else:
        if not isinstance(items_raw, list):
            raise ValueError("items must be a list of strings")
        cleaned: list[str] = []
        for entry in items_raw:
            if not isinstance(entry, str):
                raise ValueError("each item must be a string")
            text = entry.strip()
            if not text:
                continue
            if len(text) > MAX_ITEM_LENGTH:
                raise ValueError(f"each item must be at most {MAX_ITEM_LENGTH} characters")
            cleaned.append(text)
        if not cleaned:
            raise ValueError("provide at least one non-empty item")
        if len(cleaned) > MAX_ITEMS:
            raise ValueError(f"at most {MAX_ITEMS} items are allowed per UI run")
        items = cleaned

    concurrency = _parse_int(
        raw,
        "concurrency",
        default=int(preset.defaults["concurrency"]),
        minimum=1,
        maximum=MAX_CONCURRENCY,
    )
    retries = _parse_int(
        raw,
        "retries",
        default=int(preset.defaults["retries"]),
        minimum=0,
        maximum=MAX_RETRIES,
    )
    timeout = _parse_float(
        raw,
        "timeout",
        default=preset.defaults["timeout"],
        minimum=0.05,
        maximum=MAX_TIMEOUT,
        allow_none=True,
    )
    backoff = _parse_float(
        raw,
        "backoff",
        default=float(preset.defaults["backoff"]),
        minimum=0.0,
        maximum=MAX_BACKOFF,
    )
    max_failures = _parse_int(
        raw,
        "max_failures",
        default=preset.defaults["max_failures"],
        minimum=1,
        maximum=MAX_ITEMS,
        allow_none=True,
    )
    fail_fast = raw.get("fail_fast", preset.defaults["fail_fast"])
    if not isinstance(fail_fast, bool):
        raise ValueError("fail_fast must be a boolean")
    include_values = raw.get("include_values", True)
    if not isinstance(include_values, bool):
        raise ValueError("include_values must be a boolean")

    return {
        "preset": preset_id,
        "items": items,
        "concurrency": concurrency,
        "timeout": timeout,
        "retries": retries,
        "backoff": backoff,
        "fail_fast": fail_fast,
        "max_failures": max_failures,
        "include_values": include_values,
    }


def _make_worker(preset_id: str, items: list[str]):
    """Return a safe, deterministic callable for the chosen UI scenario."""
    attempts_seen: dict[str, int] = {}
    state_lock = threading.Lock()
    total = len(items)
    root = _repo_root().resolve()

    def next_attempt(key: str) -> int:
        with state_lock:
            attempts_seen[key] = attempts_seen.get(key, 0) + 1
            return attempts_seen[key]

    def flaky_api(item: str) -> dict[str, Any]:
        attempt = next_attempt(item)
        digest = hashlib.sha256(item.encode("utf-8")).digest()
        lower = item.lower()

        if "404" in lower or "missing" in lower:
            time.sleep(0.08)
            raise ValueError(f"HTTP 404 Not Found: {item}")

        if "report" in lower or "slow" in lower:
            if attempt == 1:
                time.sleep(0.65)
            else:
                time.sleep(0.14)
            return {"endpoint": item, "status": 200, "bytes": 4096 + digest[0] * 12}

        if "billing" in lower or "flaky" in lower:
            time.sleep(0.11 + (digest[0] % 5) * 0.02)
            if attempt < 2:
                raise ConnectionError(f"HTTP 503 Service Unavailable (attempt {attempt})")
            return {"endpoint": item, "status": 200, "bytes": 1024 + digest[1] * 8}

        if digest[0] % 4 == 0 and attempt == 1:
            time.sleep(0.09)
            raise ConnectionError(f"upstream reset on {item}")

        time.sleep(0.09 + (digest[1] % 6) * 0.03)
        return {"endpoint": item, "status": 200, "bytes": 512 + digest[2] * 10}

    def out_of_order(item: str) -> dict[str, Any]:
        idx = items.index(item)
        delay = round(0.06 + (total - idx - 1) * 0.08, 3)
        time.sleep(delay)
        return {"item": item, "input_index": idx, "simulated_ms": int(delay * 1000)}

    def fail_fast(item: str) -> dict[str, Any]:
        idx = items.index(item)
        lower = item.lower()
        time.sleep(0.12 if idx < 3 else 0.1)
        if "migrate" in lower or "fail" in lower or (idx == min(2, total - 1) and total >= 3):
            raise RuntimeError(f"check failed on {item}")
        return {"check": item, "status": "passed"}

    def checksums(item: str) -> dict[str, Any]:
        time.sleep(0.06 + (len(item) % 5) * 0.02)
        candidate = (root / item).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            candidate = None
        if candidate is not None and candidate.is_file():
            raw = candidate.read_bytes()
            return {
                "source": "file",
                "bytes": len(raw),
                "sha256_12": hashlib.sha256(raw).hexdigest()[:12],
            }
        raw = item.encode("utf-8")
        return {
            "source": "text",
            "bytes": len(raw),
            "sha256_12": hashlib.sha256(raw).hexdigest()[:12],
        }

    workers = {
        "flaky_api": flaky_api,
        "out_of_order": out_of_order,
        "fail_fast": fail_fast,
        "checksums": checksums,
    }
    return workers[preset_id]


def _format_sse(event: str, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, default=str)
    return f"event: {event}\ndata: {data}\n\n".encode()


class _TrawlUIHandler(BaseHTTPRequestHandler):
    server_version = f"trawl/{__version__}"
    protocol_version = "HTTP/1.1"
    run_slots = threading.BoundedSemaphore(MAX_ACTIVE_RUNS)
    head_only = False

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_headers(self, status: int, content_type: str, length: int | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2, default=str).encode("utf-8")
        self._send_headers(status, "application/json; charset=utf-8", len(body))
        if not self.head_only:
            self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        self.head_only = True
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/meta":
            self._send_json(
                HTTPStatus.OK,
                {
                    "name": "trawl",
                    "version": __version__,
                    "presets": [preset.to_dict() for preset in PRESETS.values()],
                    "limits": {
                        "max_items": MAX_ITEMS,
                        "max_item_length": MAX_ITEM_LENGTH,
                        "max_concurrency": MAX_CONCURRENCY,
                        "max_retries": MAX_RETRIES,
                        "max_backoff": MAX_BACKOFF,
                        "max_timeout": MAX_TIMEOUT,
                    },
                },
            )
            return

        if path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            asset = ASSETS_DIR / filename
            if not asset.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "UI asset missing"})
                return
            body = asset.read_bytes()
            self._send_headers(HTTPStatus.OK, content_type, len(body))
            if not self.head_only:
                self.wfile.write(body)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"not found: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/api/run":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"not found: {path}"})
            return

        length_header = self.headers.get("Content-Length")
        try:
            length = int(length_header) if length_header is not None else 0
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            return

        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": f"request body exceeds {MAX_BODY_BYTES} bytes"},
            )
            return

        raw_body = self.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
            config = _validate_run_request(parsed)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if not self.run_slots.acquire(blocking=False):
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"error": "too many concurrent UI runs; wait for the active batch to finish"},
            )
            return

        try:
            self._stream_batch(config)
        finally:
            self.run_slots.release()

    def _stream_batch(self, config: dict[str, Any]) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        self.close_connection = True

        outbox: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()
        started = time.perf_counter()
        metrics_lock = threading.Lock()
        in_flight = 0
        peak_in_flight = 0
        active_attempts: dict[tuple[int, int], float] = {}

        def now_ms() -> float:
            return round((time.perf_counter() - started) * 1000, 1)

        def on_event(event: Event) -> None:
            nonlocal in_flight, peak_in_flight
            elapsed = now_ms()
            payload = event.to_dict()
            payload["elapsed_ms"] = elapsed
            outbox.put(("event", payload))

            with metrics_lock:
                key = (event.index, event.attempt)
                if event.event == "start":
                    in_flight += 1
                    peak_in_flight = max(peak_in_flight, in_flight)
                    active_attempts[key] = elapsed
                    outbox.put(
                        (
                            "span",
                            {
                                "index": event.index,
                                "attempt": event.attempt,
                                "status": "running",
                                "start_ms": elapsed,
                                "end_ms": None,
                                "in_flight": in_flight,
                                "peak_in_flight": peak_in_flight,
                            },
                        )
                    )
                elif event.event in {"retry", "fail"}:
                    in_flight = max(0, in_flight - 1)
                    start_ms = active_attempts.pop(key, elapsed)
                    outbox.put(
                        (
                            "span",
                            {
                                "index": event.index,
                                "attempt": event.attempt,
                                "status": event.event,
                                "start_ms": start_ms,
                                "end_ms": elapsed,
                                "error": event.error,
                                "in_flight": in_flight,
                                "peak_in_flight": peak_in_flight,
                            },
                        )
                    )
                elif event.event == "finish":
                    start_ms = active_attempts.pop(key, None)
                    if start_ms is not None:
                        in_flight = max(0, in_flight - 1)
                        outbox.put(
                            (
                                "span",
                                {
                                    "index": event.index,
                                    "attempt": event.attempt,
                                    "status": "ok" if not event.error else "fail",
                                    "start_ms": start_ms,
                                    "end_ms": elapsed,
                                    "error": event.error,
                                    "in_flight": in_flight,
                                    "peak_in_flight": peak_in_flight,
                                },
                            )
                        )
                    elif event.attempt == 0:
                        outbox.put(
                            (
                                "span",
                                {
                                    "index": event.index,
                                    "attempt": 0,
                                    "status": "skipped",
                                    "start_ms": elapsed,
                                    "end_ms": elapsed,
                                    "error": event.error,
                                    "in_flight": in_flight,
                                    "peak_in_flight": peak_in_flight,
                                },
                            )
                        )

        worker = _make_worker(config["preset"], config["items"])

        def run_job() -> None:
            try:
                report = map_items(
                    worker,
                    config["items"],
                    concurrency=config["concurrency"],
                    timeout=config["timeout"],
                    retries=config["retries"],
                    backoff=config["backoff"],
                    fail_fast=config["fail_fast"],
                    max_failures=config["max_failures"],
                    on_event=on_event,
                )
                payload = report.to_dict(include_values=config["include_values"])
                payload["peak_in_flight"] = peak_in_flight
                outbox.put(("report", payload))
            except Exception as exc:  # noqa: BLE001 - reported over SSE cleanly
                outbox.put(("error", {"error": f"{type(exc).__name__}: {exc}"}))
            finally:
                outbox.put(None)

        outbox.put(
            (
                "meta",
                {
                    "preset": config["preset"],
                    "items": config["items"],
                    "concurrency": config["concurrency"],
                    "timeout": config["timeout"],
                    "retries": config["retries"],
                    "backoff": config["backoff"],
                    "fail_fast": config["fail_fast"],
                    "max_failures": config["max_failures"],
                },
            )
        )
        thread = threading.Thread(target=run_job, daemon=True)
        thread.start()

        try:
            while True:
                try:
                    item = outbox.get(timeout=SSE_HEARTBEAT_SECONDS)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    self.wfile.write(_format_sse("done", {"ok": True}))
                    self.wfile.flush()
                    break
                event_name, payload = item
                self.wfile.write(_format_sse(event_name, payload))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def create_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer for the trawl UI."""
    if not (0 <= port <= 65535):
        raise ValueError("port must be between 0 and 65535")
    return ThreadingHTTPServer((host, port), _TrawlUIHandler)


def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    open_browser: bool = True,
) -> None:
    """Serve the interactive trawl UI until interrupted."""
    server = create_server(host, port)
    bound_host, bound_port = server.server_address[0], server.server_address[1]
    display_host = "127.0.0.1" if bound_host in {"0.0.0.0", ""} else bound_host
    url = f"http://{display_host}:{bound_port}/"
    print(f"trawl UI running at {url} (press Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping trawl UI", flush=True)
    finally:
        server.server_close()
