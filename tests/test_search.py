import json
import secrets
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import aiohttp
import pytest
from click.testing import CliRunner

import datasette_desearch as plugin


@pytest.fixture
def api(monkeypatch):
    state = SimpleNamespace(
        status=200,
        body=b'{"results":[]}',
        headers={},
        before_response=lambda: None,
        allow_body=threading.Event(),
        requests=[],
        key="dsr_" + secrets.token_urlsafe(24),
    )
    state.allow_body.set()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = self.rfile.read(int(self.headers["Content-Length"]))
            state.requests.append(
                (
                    self.path,
                    self.headers["Authorization"] == state.key,
                    json.loads(request),
                )
            )
            state.before_response()
            self.send_response(state.status)
            for name, value in state.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(state.body)))
            self.end_headers()
            if state.allow_body.wait(3):
                self.wfile.write(state.body)

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        monkeypatch.setenv("DESEARCH_API_KEY", state.key)
        monkeypatch.setattr(
            plugin, "SEARCH_URL", f"http://127.0.0.1:{server.server_port}/search"
        )
        try:
            yield state
        finally:
            state.allow_body.set()
            server.shutdown()
            thread.join()


def invoke(path, query="SQLite documentation"):
    return CliRunner().invoke(plugin.desearch, [query, "--output", str(path)])


def read_results(path):
    with closing(sqlite3.connect(path)) as database:
        return database.execute(
            "SELECT rank, title, url, highlights FROM results ORDER BY rank"
        ).fetchall()


def test_ranked_results_and_optional_highlights(api, tmp_path):
    api.body = json.dumps(
        {
            "results": [
                {
                    "title": "WAL's documentation",
                    "url": "https://sqlite.org/wal.html",
                    "highlights": ["é and 中文", "Second passage"],
                },
                {"title": "SQLite", "url": "http://sqlite.org"},
                {"title": "", "url": "https://example.org", "highlights": None},
                {
                    "title": "Empty passages",
                    "url": "https://example.org/empty",
                    "highlights": [],
                },
            ]
        }
    ).encode()
    output = tmp_path / "results.db"
    result = invoke(output, " SQLite documentation ")
    assert result.exit_code == 0
    assert api.requests == [
        (
            "/search",
            True,
            {"query": "SQLite documentation", "count": 10, "highlights": True},
        )
    ]
    rows = read_results(output)
    assert rows[0][:3] == (1, "WAL's documentation", "https://sqlite.org/wal.html")
    assert json.loads(rows[0][3]) == ["é and 中文", "Second passage"]
    assert rows[1:] == [
        (2, "SQLite", "http://sqlite.org", None),
        (3, "", "https://example.org", None),
        (4, "Empty passages", "https://example.org/empty", "[]"),
    ]
    assert list(tmp_path.iterdir()) == [output]


def test_no_results(api, tmp_path):
    output = tmp_path / "results.db"
    result = invoke(output)
    assert result.exit_code == 0
    assert "Saved 0 result(s)" in result.output
    assert read_results(output) == []
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("query", "message"), [(" \t", "nonblank"), ("a" * 2001, "2,000")]
)
def test_invalid_query_avoids_api(api, tmp_path, query, message):
    result = invoke(tmp_path / "results.db", query)
    assert result.exit_code != 0
    assert message in result.output
    assert not api.requests
    assert not list(tmp_path.iterdir())


def test_missing_key_without_terminal(api, tmp_path, monkeypatch):
    monkeypatch.delenv("DESEARCH_API_KEY")
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert "Set DESEARCH_API_KEY" in result.output
    assert not api.requests
    assert not list(tmp_path.iterdir())


def test_existing_sqlite_file_is_unchanged(api, tmp_path):
    output = tmp_path / "results.db"
    plugin.write_database(output, [(1, "Original", "https://example.org", None)])
    before = output.read_bytes()
    result = invoke(output)
    assert result.exit_code != 0
    assert "output already exists" in result.output
    assert output.read_bytes() == before
    assert not api.requests


def test_dangling_symlink_is_preserved(api, tmp_path):
    output = tmp_path / "results.db"
    output.symlink_to("missing")
    result = invoke(output)
    assert result.exit_code != 0
    assert output.is_symlink()
    assert not api.requests


def test_concurrent_output_is_preserved(api, tmp_path):
    output = tmp_path / "results.db"

    def other_writer():
        output.write_bytes(b"Created by another process")

    api.before_response = other_writer
    result = invoke(output)
    assert result.exit_code != 0
    assert "output already exists" in result.output
    assert output.read_bytes() == b"Created by another process"
    assert list(tmp_path.iterdir()) == [output]
    assert len(api.requests) == 1


def test_missing_output_parent_avoids_api(api, tmp_path):
    result = invoke(tmp_path / "missing" / "results.db")
    assert result.exit_code != 0
    assert "Could not write" in result.output
    assert not api.requests
    assert not list(tmp_path.iterdir())


def test_write_failure_removes_staged_database(api, tmp_path, monkeypatch):
    def fail_write(path, rows):
        path.write_bytes(b"partial")
        raise sqlite3.OperationalError

    monkeypatch.setattr(plugin, "write_database", fail_write)
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert "Could not write" in result.output
    assert not list(tmp_path.iterdir())
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    "body",
    [
        b"not JSON",
        b"[]",
        b'{"results": null}',
        b'{"results":[42]}',
        b'{"results":[{"url":"https://example.org"}]}',
        b'{"results":[{"title":"bad","url":"javascript:alert(1)"}]}',
        b'{"results":[{"title":"bad","url":"https://example.org:bad"}]}',
        b'{"results":[{"title":"bad","url":"https://user@example.org/"}]}',
        b'{"results":[{"title":"bad","url":"https://example.org","highlights":[4]}]}',
        rb'{"results":[{"title":"\ud800","url":"https://example.org"}]}',
        json.dumps({"results": [{}] * 11}).encode(),
    ],
)
def test_malformed_payload_fails_without_output(api, tmp_path, body):
    api.body = body
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert "invalid search response" in result.output
    assert not list(tmp_path.iterdir())
    assert len(api.requests) == 1


def test_oversize_response_fails_without_output(api, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "MAX_RESPONSE_BYTES", 8)
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert "size limit" in result.output
    assert not list(tmp_path.iterdir())
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (302, "HTTP 302"),
        (400, "HTTP 400"),
        (401, "refused access"),
        (403, "refused access"),
        (422, "HTTP 422"),
        (429, "rate-limited"),
        (503, "HTTP 503"),
    ],
)
def test_http_failures_are_sanitized_and_never_retried(
    api, tmp_path, caplog, status, message
):
    api.status = status
    api.body = json.dumps({"detail": api.key}).encode()
    api.headers = {"Location": plugin.SEARCH_URL, "X-Echo": api.key}
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert message in result.output
    if api.key in result.output or api.key in caplog.text:
        pytest.fail("The canary was present in command output or logs.")
    assert not list(tmp_path.iterdir())
    assert len(api.requests) == 1
    assert api.requests[0][1]


def test_key_echo_in_success_response_is_not_persisted(api, tmp_path, caplog):
    api.body = json.dumps(
        {
            "results": [
                {
                    "title": "SQLite",
                    "url": "https://example.org",
                    "highlights": [api.key],
                }
            ]
        }
    ).encode()
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert "invalid search response" in result.output
    if api.key in result.output or api.key in caplog.text:
        pytest.fail("The canary was present in command output or logs.")
    assert not list(tmp_path.iterdir())
    assert len(api.requests) == 1


def test_timeout_covers_reading_response_body(api, tmp_path, monkeypatch):
    api.allow_body.clear()
    monkeypatch.setattr(plugin, "TIMEOUT", aiohttp.ClientTimeout(total=0.15))
    result = invoke(tmp_path / "results.db")
    assert result.exit_code != 0
    assert "timed out" in result.output
    assert not list(tmp_path.iterdir())
    assert len(api.requests) == 1
