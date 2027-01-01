import json
import threading
import urllib.error
import urllib.request

import pytest

from trawl.ui import create_server


@pytest.fixture
def ui_url():
    server = create_server("127.0.0.1", 0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for chunk in raw.split("\n\n"):
        if not chunk.strip():
            continue
        name = "message"
        data_lines: list[str] = []
        for line in chunk.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((name, json.loads("\n".join(data_lines))))
    return events


def test_ui_serves_assets_with_security_headers(ui_url):
    for path, expected in [
        ("/", "text/html"),
        ("/styles.css", "text/css"),
        ("/app.js", "application/javascript"),
    ]:
        with urllib.request.urlopen(f"{ui_url}{path}", timeout=5) as resp:
            assert resp.status == 200
            assert expected in resp.headers["Content-Type"]
            assert resp.headers["X-Content-Type-Options"] == "nosniff"
            assert resp.headers["X-Frame-Options"] == "DENY"
            assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
            assert resp.read()


@pytest.mark.parametrize("path", ["/", "/styles.css", "/app.js", "/api/meta"])
def test_ui_head_matches_get_without_body(ui_url, path):
    with urllib.request.urlopen(f"{ui_url}{path}", timeout=5) as got:
        expected = got.read()
        get_type = got.headers["Content-Type"]
    head = urllib.request.Request(f"{ui_url}{path}", method="HEAD")
    with urllib.request.urlopen(head, timeout=5) as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"] == get_type
        assert int(resp.headers["Content-Length"]) == len(expected)
        assert resp.read() == b""


def test_ui_head_unknown_path_is_404(ui_url):
    head = urllib.request.Request(f"{ui_url}/nope", method="HEAD")
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(head, timeout=5)
    assert err.value.code == 404


def test_ui_meta_endpoint(ui_url):
    with urllib.request.urlopen(f"{ui_url}/api/meta", timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    assert data["name"] == "trawl"
    preset_ids = {preset["id"] for preset in data["presets"]}
    assert {"flaky_api", "out_of_order", "fail_fast", "checksums"} == preset_ids


def test_ui_run_streams_sse_and_preserves_order(ui_url):
    body = json.dumps(
        {
            "preset": "out_of_order",
            "items": ["a", "b", "c"],
            "concurrency": 3,
            "timeout": 2.0,
            "retries": 0,
            "backoff": 0.0,
            "fail_fast": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{ui_url}/api/run",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        assert "text/event-stream" in resp.headers["Content-Type"]
        raw = resp.read().decode("utf-8")

    parsed = _parse_sse(raw)
    names = [name for name, _ in parsed]
    assert names[0] == "meta"
    assert "report" in names
    assert names[-1] == "done"

    report = dict(parsed)["report"]
    assert report["ok"] is True
    assert [outcome["item"] for outcome in report["outcomes"]] == ["a", "b", "c"]
    assert report["peak_in_flight"] <= 3


def test_ui_run_rejects_invalid_requests(ui_url):
    req = urllib.request.Request(
        f"{ui_url}/api/run",
        data=json.dumps({"preset": "does_not_exist"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(req, timeout=5)
    assert caught.value.code == 400


def test_idle_stream_sends_heartbeats_before_report(ui_url, monkeypatch):
    from trawl import ui

    release = threading.Event()
    original = ui.map_items

    def paused_batch(*args, **kwargs):
        release.wait(timeout=3)
        return original(*args, **kwargs)

    monkeypatch.setattr(ui, "map_items", paused_batch)
    monkeypatch.setattr(ui, "SSE_HEARTBEAT_SECONDS", 0.02)
    req = urllib.request.Request(
        f"{ui_url}/api/run",
        data=json.dumps({"preset": "checksums", "items": ["a"]}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        try:
            assert resp.readline() == b"event: meta\n"
            assert resp.readline().startswith(b"data: ")
            assert resp.readline() == b"\n"
            for _ in range(2):
                assert resp.readline() == b": keep-alive\n"
                assert resp.readline() == b"\n"
        finally:
            release.set()
        events = _parse_sse(resp.read().decode())
    assert [name for name, _ in events[-2:]] == ["report", "done"]
    assert events[-2][1]["ok"] is True
