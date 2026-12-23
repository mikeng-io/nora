"""`POST /v1/system/page-faults` through the real public door: the web app's crash reports are taken
from anyone signed in, in one closed shape, and what becomes of them is never told."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from nora.app.api import build_public_door
from nora.app.page_faults_api import page_faults_route
from nora.domain.api import SESSION_COOKIE_NAME
from tests.web.test_management_reach_api import _h, _seeded

PATH = "/v1/system/page-faults"
ORIGIN = "https://portal.example"
FAULT: dict[str, Any] = {
    "kind": "TypeError", "caught_by": "drawing", "page": "/people/$id", "release": "7.21.54",
    "browser": "firefox", "browser_version": 146, "language": "zh-Hant-HK", "online": True,
    "frames": [{"file": "/assets/index-Z9y8X7w6.js", "line": 12, "column": 3456},
               {"file": "/assets/PersonPage-a1_2.c3.js", "line": 1, "column": 200}],
}


class _Sender:
    """Stands for what passes them on; it may be told to fail."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fails = False

    def send(self, fault: dict[str, Any]) -> None:
        if self.fails:
            raise RuntimeError("generated failure at https://key@sentry.example/1")
        self.sent.append(fault)


@pytest.fixture
def sender() -> _Sender:
    return _Sender()


async def _door(tmp_path: Any, aiohttp_client: Any, sender: Any) -> Any:
    world = await _seeded(tmp_path)
    return await aiohttp_client(build_public_door(
        routes=(), metrics=world.metrics, bindings=world.bindings, sessions=world.sessions,
        portal_origin=ORIGIN, reports=(page_faults_route(sender),)))


@pytest.fixture
async def door(tmp_path: Any, aiohttp_client: Any, sender: _Sender) -> Any:
    return await _door(tmp_path, aiohttp_client, sender)


async def test_a_well_formed_report_is_passed_on_as_it_is_and_answered_with_nothing(
    door: Any, sender: _Sender,
) -> None:
    response = await door.post(PATH, json=FAULT, headers=_h("carol"))  # carol manages nothing

    assert (response.status, await response.read()) == (204, b"")
    assert sender.sent == [FAULT]


async def test_the_answer_is_the_same_while_they_are_not_passed_on(
    tmp_path: Any, aiohttp_client: Any,
) -> None:
    door = await _door(tmp_path, aiohttp_client, None)

    response = await door.post(PATH, json=FAULT, headers=_h("carol"))

    assert (response.status, await response.read()) == (204, b"")


async def test_a_fault_in_passing_on_is_not_the_callers_and_is_logged_without_its_words(
    door: Any, sender: _Sender, caplog: pytest.LogCaptureFixture,
) -> None:
    sender.fails = True

    response = await door.post(PATH, json=FAULT, headers=_h("carol"))

    assert response.status == 204
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert said == ["api report not taken: page_faults error=RuntimeError"]


async def test_nobody_who_is_not_signed_in_reports_anything(door: Any, sender: _Sender) -> None:
    assert (await door.post(PATH, json=FAULT)).status == 401
    assert (await door.post(PATH, json=FAULT, headers=_h("nobody"))).status == 401
    assert sender.sent == []


@pytest.mark.parametrize(("origin", "status"), [
    ({"Origin": ORIGIN}, 204), ({"Origin": "https://other.example"}, 403), ({}, 403)],
    ids=["the portal", "another site", "none named"])
async def test_a_browser_session_reports_only_from_the_portals_own_pages(
    door: Any, sender: _Sender, origin: dict[str, str], status: int,
) -> None:
    cookie = {"Cookie": f"{SESSION_COOKIE_NAME}=token-carol"}

    response = await door.post(PATH, json=FAULT, headers={**cookie, **origin})

    assert response.status == status
    assert len(sender.sent) == (1 if status == 204 else 0)


def _with(**changed: Any) -> dict[str, Any]:
    return {**FAULT, **changed}


def _frame(**changed: Any) -> dict[str, Any]:
    return _with(frames=[{**FAULT["frames"][0], **changed}])


@pytest.mark.parametrize("fault", [
    _with(browser="another", browser_version=None), _with(page=""), _with(page="/"),
    _with(page="/$unit/past-days"), _with(frames=[]), _with(online=False),
    _with(frames=[{"file": f"/assets/{'a' * 80}.js", "line": 999_999, "column": 9_999_999}] * 30),
], ids=["another browser", "no page", "the first page", "two parts", "no place", "offline",
        "the largest"])
async def test_every_value_the_lists_allow_is_taken(
    door: Any, sender: _Sender, fault: dict[str, Any],
) -> None:
    assert (await door.post(PATH, json=fault, headers=_h("carol"))).status == 204
    assert sender.sent == [fault]


WORDS = "generated-words-of-somebody"


@pytest.mark.parametrize("fault", [
    _with(message=WORDS), _with(kind=WORDS), _with(caught_by=WORDS), _with(page=f"/{WORDS}1"),
    _with(page="/people/7f3a"), _with(page="/people/"), _with(page="/" + "a" * 60),
    _with(page="/people\n"), _with(release="7.21"), _with(release="7.21.٣"),
    _with(browser="netscape"), _with(browser_version=None), _with(browser_version=1000),
    _with(browser_version="146"), _with(browser="another"), _with(language="en-GB"),
    _with(online="true"), _with(online=1), _with(frames=[FAULT["frames"][0]] * 31),
    _frame(file=f"https://other.example/assets/{WORDS}.js"), _frame(file="/assets/../x/y.js"),
    _frame(file=f"/assets/{'a' * 81}.js"), _frame(file="/assets/index.js?words"),
    _frame(line=1_000_000), _frame(line=-1), _frame(column=10_000_000), _frame(function=WORDS),
    {k: v for k, v in FAULT.items() if k != "release"}, [], WORDS,
])
async def test_anything_else_is_refused_without_repeating_it(
    door: Any, sender: _Sender, fault: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="nora")

    response = await door.post(PATH, json=fault, headers=_h("carol"))

    assert (response.status, await response.json()) == (400, {"error": "bad_request"})
    assert sender.sent == [] and WORDS not in caplog.text


@pytest.mark.parametrize(("query", "sent"), [
    ("?words=planted", {"json": FAULT}),
    ("", {"data": b"no gzip at all", "headers": {"Content-Encoding": "gzip"}}),
], ids=["a query", "a corrupt gzip"])
async def test_a_query_or_a_body_that_cannot_be_read_is_a_bad_request(
    door: Any, sender: _Sender, query: str, sent: dict[str, Any],
) -> None:
    headers = {**_h("carol"), **sent.get("headers", {})}

    response = await door.post(PATH + query, **{**sent, "headers": headers})

    assert (response.status, await response.json()) == (400, {"error": "bad_request"})
    assert sender.sent == []


async def test_a_body_past_the_bound_is_refused_unread(door: Any, sender: _Sender) -> None:
    response = await door.post(PATH, data=b" " * 8193, headers=_h("carol"))

    assert response.status == 413 and sender.sent == []
