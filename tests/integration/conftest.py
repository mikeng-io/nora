"""The fixtures that integration tests share."""

import http.server
import threading
from collections.abc import Iterator

import pytest

from tests.integration.harness import build_handler


@pytest.fixture
async def harness(tmp_path, monkeypatch, clean_pg_url):
    # `clean_pg_url` restores a module Postgres database to its migrated baseline
    # and exports it as DATABASE_URL — the composition root and the harness read
    # it from there. A "restart" (simulate_restart) reuses the same DATABASE_URL,
    # so the record survives exactly as a real process exit would leave it.
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built: list = []
    h = await build_handler(tmp_path, register=built.append)
    yield h
    for built_h in built:
        await built_h.aclose()


@pytest.fixture
async def harness_factory(tmp_path, monkeypatch, clean_pg_url):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built: list = []

    async def factory(**kwargs):
        return await build_handler(tmp_path, register=built.append, **kwargs)

    yield factory
    # Every Harness reachable from a test lands in `built`: build_handler registers
    # the one it constructs, and simulate_restart passes the parent's own `_register`
    # (this same `built.append`) to the replacement it builds — so a chain of restarts
    # is covered too, not just the first Harness a test gets back.
    for h in built:
        await h.aclose()


class _Refuses(http.server.BaseHTTPRequestHandler):
    """Discord's answer to a made-up token, whatever is asked."""

    def do_GET(self) -> None:
        said = b'{"message": "401: Unauthorized", "code": 0}'
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *_args: object) -> None: ...


@pytest.fixture
def refusing_discord() -> Iterator[str]:
    """Where Discord is for an entry: the real one, or a name server on the way to it, would decide
    how long the entry takes to connect and to stop."""
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Refuses) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/api/v10"
        server.shutdown()
