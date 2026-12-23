"""What the door sends Sentry of a page fault, byte for byte, and what it does when Sentry is slow.
A local HTTP server stands for Sentry, so the SDK's real transport is what is measured."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import sentry_sdk
from aiohttp import web

from nora.app.page_faults_api import page_fault_sender
from nora.obs.page_faults import WAITING, PageFaultSender, open_page_faults
from tests.builders import override_config
from tests.integration.public_door_world import door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]

FAULT: dict[str, Any] = {
    "kind": "TypeError", "caught_by": "drawing", "page": "/people/$id", "release": "7.21.54",
    "browser": "firefox", "browser_version": 146, "language": "zh-Hant-HK", "online": False,
    "frames": [{"file": "/assets/index-Z9y8X7w6.js", "line": 12, "column": 3456},
               {"file": "/assets/PersonPage-a1B2c3D4.js", "line": 1, "column": 200}],
}


class _Sentry:
    """Takes envelopes; while `answers` is not set it keeps each request waiting."""

    def __init__(self) -> None:
        self.requests: list[tuple[dict[str, str], bytes]] = []
        self.arrived: asyncio.Queue[None] = asyncio.Queue()
        self.answers = asyncio.Event()
        self.answers.set()
        self.dsn = ""

    async def take(self, request: web.Request) -> web.Response:
        body = await request.read()  # aiohttp has undone the compression it knows
        if body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        self.requests.append((dict(request.headers), body))
        self.arrived.put_nowait(None)
        await self.answers.wait()
        return web.json_response({})

    async def next(self) -> None:
        async with asyncio.timeout(10):
            await self.arrived.get()


@asynccontextmanager
async def _sentry() -> AsyncIterator[_Sentry]:
    sentry, app = _Sentry(), web.Application()
    app.router.add_post("/api/7/envelope/", sentry.take)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    sentry.dsn = f"http://generatedkey@127.0.0.1:{runner.addresses[0][1]}/7"
    try:
        yield sentry
    finally:
        sentry.answers.set()
        await runner.cleanup()


def _open(sentry: _Sentry, environment: str = "generated") -> PageFaultSender:
    sender = open_page_faults(enabled=True, errors_enabled=True, dsn=sentry.dsn,
                              environment=environment)
    assert sender is not None
    return sender


async def test_only_the_reports_own_words_leave(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process has a person, a breadcrumb, a trace and a host name to give away."""
    monkeypatch.setenv("SENTRY_RELEASE", "generated-release-of-the-host")
    async with _sentry() as sentry:
        with sentry_sdk.isolation_scope() as scope:
            scope.set_user({"id": "generated-person", "ip_address": "203.0.113.9"})
            scope.set_tag("generated-tag", "generated-value")
            scope.add_breadcrumb(message="generated-breadcrumb")
            logging.getLogger("nora.test").error("generated-log-line")
            sender = _open(sentry)
            sender.send(FAULT)
            await sentry.next()
        await sender.aclose()

    [(headers, body)] = sentry.requests
    first, item, event, *rest = body.split(b"\n")
    assert not b"".join(rest)
    told = json.loads(event)
    assert json.loads(first).keys() == {"event_id", "sent_at"}
    assert json.loads(item).keys() == {"type", "content_type", "length"}
    assert told.pop("event_id") == json.loads(first)["event_id"] and told.pop("timestamp")
    assert told == {
        "platform": "javascript", "level": "error", "environment": "generated",
        "release": "7.21.54",
        "exception": {"values": [{"type": "TypeError", "stacktrace": {"frames": [
            {"filename": "/assets/index-Z9y8X7w6.js", "lineno": 12, "colno": 3456, "in_app": True},
            {"filename": "/assets/PersonPage-a1B2c3D4.js", "lineno": 1, "colno": 200,
             "in_app": True}]}}]},
        "tags": {"caught_by": "drawing", "page": "/people/$id", "browser": "firefox",
                 "browser_version": "146", "language": "zh-Hant-HK", "online": "false"},
        "sdk": {"name": "nora.page_faults", "version": "1", "settings": {"infer_ip": "never"}},
    }
    everything = body + json.dumps(headers).encode()
    for secret in (b"generated-", b"203.0.113.9", socket.gethostname().encode()):
        assert secret not in everything
    # The HTTP library sends `Accept` on some machines only; nothing beyond these may go.
    assert set(headers) <= {"Host", "Accept", "Accept-Encoding", "Content-Length", "Content-Type",
                            "Content-Encoding", "User-Agent", "X-Sentry-Auth"}


async def test_it_switches_on_no_error_reporting_for_the_process() -> None:
    async with _sentry() as sentry:
        sender = _open(sentry)
        assert not sentry_sdk.get_client().is_active()
        logging.getLogger("nora.test").error("an error of the door's own")
        try:
            raise RuntimeError("generated")
        except RuntimeError:
            assert sentry_sdk.capture_exception() is None
        sender.send(FAULT)  # the positive control: this one does arrive
        await sentry.next()
        await sender.aclose()

    assert len(sentry.requests) == 1


async def test_a_flood_while_sentry_hangs_waits_for_nothing_and_keeps_a_bounded_number() -> None:
    async with _sentry() as sentry:
        sentry.answers.clear()
        sender = _open(sentry)
        sender.send(FAULT)
        await sentry.next()  # the one being sent hangs
        for _ in range(WAITING * 4):
            sender.send(FAULT)
        assert len(sentry.requests) == 1

        sentry.answers.set()
        for _ in range(WAITING):
            await sentry.next()
        await sender.aclose()

    assert len(sentry.requests) == 1 + WAITING


async def test_a_stop_does_not_wait_for_a_sentry_that_hangs() -> None:
    async with _sentry() as sentry:
        sentry.answers.clear()
        sender = _open(sentry)
        sender.send(FAULT)
        await sentry.next()

        async with asyncio.timeout(15):  # Sentry never answers, and the SDK gives a request 30 s
            await sender.aclose()

        sender.send(FAULT)  # after the stop it is dropped, never an error


@pytest.mark.parametrize(("errors", "dsn", "passed_on"), [
    ({}, True, False), ({"enabled": True}, True, False), ({"page_faults": True}, True, False),
    ({"enabled": True, "page_faults": True}, False, False),
    ({"enabled": True, "page_faults": True}, True, True),
], ids=["as shipped", "only errors", "only page faults", "no address", "both"])
async def test_both_switches_and_an_address_are_needed(
    example_config: Any, errors: dict[str, bool], dsn: bool, passed_on: bool,
) -> None:
    cfg = override_config(
        example_config, {f"obs.errors.{name}": value for name, value in errors.items()})
    cfg._credentials = {"SENTRY_DSN": "https://key@sentry.invalid/1"} if dsn else {}

    sender = page_fault_sender(cfg)

    assert (sender is not None) is passed_on
    if sender is not None:
        await sender.aclose()


def test_an_address_that_is_none_costs_the_reports_and_is_not_repeated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert open_page_faults(enabled=True, errors_enabled=True, dsn="generated-secret") is None
    assert "page faults are not passed on" in caplog.text
    assert "generated-secret" not in caplog.text


async def test_the_door_passes_a_signed_in_persons_report_on_and_says_nobodys_name(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with _sentry() as sentry:
        monkeypatch.setenv("SENTRY_DSN", sentry.dsn)
        cfg = override_config(door_config(example_config, tmp_path, ory), {
            "obs.errors.enabled": True, "obs.errors.page_faults": True})
        async with door_world(cfg, clean_pg_url) as world:
            async with world.http.post(f"{world.base}/v1/system/page-faults", json=FAULT,
                                       headers=world.headers) as answer:
                assert answer.status == 204
            await sentry.next()
            assert not sentry_sdk.get_client().is_active()

    [(_, body)] = sentry.requests
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for secret in (world.person, world.token, "generatedkey"):
        assert secret not in logged
    assert world.person.encode() not in body and world.token.encode() not in body
