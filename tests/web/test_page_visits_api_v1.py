"""What the web app's pages tell of their visits, through the real public door: a page and the
door's own work for it make one trace, and nobody can choose or join a trace of Nora's."""

from __future__ import annotations

from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door
from nora.app.page_visits_api import page_visits_route
from nora.config import TracingConfig
from nora.domain.api import SESSION_COOKIE_NAME
from nora.obs import bootstrap
from nora.testing.session_authority import FakeSessionAuthority
from nora.web.v1 import PageTraces
from tests.web.test_management_reach_api import _seeded

PATH = "/v1/system/page-visits"
READ = "/v1/contract"
ORIGIN = "https://portal.example"
NAMED, PAGE, FIRST, SECOND, THIRD = "ab" * 16, "a1" * 8, "b2" * 8, "c3" * 8, "d4" * 8
OF_THE_PORTAL = {"Sec-Fetch-Site": "same-origin"}


def _request(span: str, start: float, end: float | None, **changed: Any) -> dict[str, Any]:
    return {"span": span, "method": "GET", "route": "/v1/contract", "start_seconds": start,
            "answered_seconds": end, "end_seconds": end, "ended": "answered", "status": 200,
            **changed}


VISIT: dict[str, Any] = {
    "page": "/threads/$id", "release": "7.21.54", "span": PAGE, "ended": "settled",
    "length_seconds": 0.9, "sent_seconds": 1.4, "drawn_seconds": 0.31, "more": 0,
    "load": {"html_seconds": 0.08, "script_seconds": 0.25, "paint_seconds": 0.28},
    "requests": [
        _request(FIRST, 0.3, 0.5, answered_seconds=0.45),
        _request(SECOND, 0.52, 0.8, route="/v1/graph/threads/{id}", status=404),
        _request(THIRD, 0.3, None, route="/v1/graph/claims", ended="failed", status=None)],
}


def _cookie(person: str, span: str = FIRST, **headers: str) -> dict[str, str]:
    return {"Cookie": f"{SESSION_COOKIE_NAME}=token-{person}", **OF_THE_PORTAL,
            "traceparent": f"00-{NAMED}-{span}-01", **headers}


class _Door:
    """The door over fakes, and the spans that left its process."""

    def __init__(self, http: Any, provider: Any, left: InMemorySpanExporter,
                 sessions: FakeSessionAuthority) -> None:
        self._http, self._provider, self._left, self.sessions = http, provider, left, sessions

    async def read(self, headers: dict[str, str]) -> Any:
        """Make one read and answer the door's own span of it."""
        self._left.clear()
        await (await self._http.get(READ, headers=headers)).read()
        (span,) = self.spans()
        return span

    async def tell(self, visit: Any = VISIT, **how: Any) -> int:
        return (await self._http.post(PATH, json=visit, **how)).status

    def spans(self) -> list[Any]:
        assert self._provider.force_flush()
        return list(self._left.get_finished_spans())


@pytest.fixture
async def opened(
    tmp_path: Any, aiohttp_client: Any, registered_trace_providers: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    left = InMemorySpanExporter()
    monkeypatch.setattr(bootstrap, "span_exporter", lambda *_, **__: left)
    bootstrap.start_tracing(
        TracingConfig(enabled=True, exporter="console", endpoint=""), service_name="public-door",
        service_version="", environment="generated", credentials={}, strangers_call=True)
    (provider,) = registered_trace_providers
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)

    async def _open(*, enabled: bool = True) -> _Door:
        world = await _seeded(tmp_path)
        traces = PageTraces(portal_origin=ORIGIN, session_cookie=SESSION_COOKIE_NAME)
        return _Door(await aiohttp_client(build_public_door(
            routes=(), metrics=world.metrics, bindings=world.bindings, sessions=world.sessions,
            portal_origin=ORIGIN, reports=(page_visits_route(enabled=enabled),),
            traces=traces if enabled else None)), provider, left, world.sessions)

    return _open


async def test_a_page_and_the_doors_work_for_it_make_one_trace(opened: Any) -> None:
    door = await opened()
    await door.read(_cookie("carol"))  # until then the door has not seen her signed in
    ours = await door.read(_cookie("carol"))
    assert await door.tell(headers=_cookie("carol", PAGE)) == 204

    spans = door.spans()
    assert {f"{s.context.trace_id:032x}" for s in spans} == {f"{ours.context.trace_id:032x}"}
    portal = [s for s in spans if s.resource.attributes["service.name"] == "portal"]
    page, html, script, first, second, third = portal
    assert [(s.name, s.parent and f"{s.parent.span_id:016x}") for s in portal] == [
        ("page /threads/$id", None), ("load html", PAGE), ("load script", PAGE),
        ("GET /v1/contract", PAGE), ("GET /v1/graph/threads/{id}", PAGE),
        ("GET /v1/graph/claims", PAGE)]
    # The door's span of a request stands under the page's span of the same request.
    assert (ours.name, ours.parent.span_id) == ("GET /v1/contract", first.context.span_id)
    assert [(s.end_time - s.start_time) // 1_000_000 for s in portal] == [
        900, 80, 170, 200, 280, 600]
    assert (first.start_time - page.start_time) // 1_000_000 == 300
    # Placed by when the report came in, 1.4 s after the visit began.
    (report,) = [s for s in spans if s.name == f"POST {PATH}"]
    assert report.start_time - page.start_time == 1_400_000_000
    assert dict(page.attributes) == {
        "nora.page.pattern": "/threads/$id", "nora.page.ended": "settled",
        "nora.page.first_load": True, "nora.page.requests": 3, "nora.page.steps": 2,
        "nora.page.drawn_ms": 310, "nora.page.first_data_ms": 500,
        "nora.page.first_paint_ms": 280, "nora.page.html_ms": 80, "nora.page.script_ms": 250}
    assert dict(second.attributes) == {
        "http.method": "GET", "http.route": "/v1/graph/threads/{id}", "http.status_code": 404,
        "nora.page.request": "answered", "nora.page.wait_ms": 280, "nora.page.step": 2,
        "nora.page.waited_for": "/v1/contract"}
    assert first.attributes["nora.page.wait_ms"] == 150
    assert "http.status_code" not in third.attributes
    assert [s.status.is_ok for s in (first, second, third)] == [True, False, False]
    assert (page.resource.attributes["service.version"],
            page.resource.attributes["deployment.environment"]) == ("7.21.54", "generated")
    assert html.end_time == script.start_time


async def test_no_caller_names_the_trace_or_finds_another_persons(opened: Any) -> None:
    door = await opened()
    for person in ("carol", "bob"):
        await door.read(_cookie(person))
    carols, again, bobs = [(await door.read(_cookie(person))).context.trace_id
                           for person in ("carol", "carol", "bob")]
    other = await door.read(_cookie("carol", traceparent=f"00-{'cd' * 16}-{FIRST}-01"))

    assert carols == again
    # One's own trace id, which an answer tells, leads back to it no more than any other.
    back = await door.read(_cookie("carol", traceparent=f"00-{carols:032x}-{FIRST}-01"))
    assert len({carols, bobs, other.context.trace_id, back.context.trace_id,
                int(NAMED, 16)}) == 5


@pytest.mark.parametrize("headers", [
    {"traceparent": f"00-{NAMED}-{FIRST}-01", **OF_THE_PORTAL},
    _cookie("nobody"),
    _cookie("carol", **{"Sec-Fetch-Site": "cross-site"}),
    _cookie("carol", Origin="https://other.example"),
    {k: v for k, v in _cookie("carol").items() if k != "Sec-Fetch-Site"},
    {**_cookie("carol"), "Authorization": "Bearer token-carol"},
    _cookie("carol", traceparent=f"00-{NAMED}-{FIRST}-00"),
    _cookie("carol", traceparent=f"01-{NAMED}-{FIRST}-01"),
    _cookie("carol", traceparent=f"00-{NAMED}-{'0' * 16}-01"),
    _cookie("carol", traceparent=f"00-{NAMED}-{FIRST}-01-planted"),
    _cookie("carol", traceparent="planted"),
], ids=["no session", "an unknown session", "another site", "another origin", "no proof of origin",
        "a token as well", "not recorded", "another version", "no span", "more than it holds",
        "no trace at all"])
async def test_any_other_request_has_a_trace_of_its_own(
    opened: Any, headers: dict[str, str],
) -> None:
    door = await opened()
    await door.read(_cookie("carol"))
    assert (await door.read(_cookie("carol"))).parent is not None  # what the rest is held against

    one, two = await door.read(headers), await door.read(headers)

    assert one.parent is None and two.parent is None
    assert one.context.trace_id != two.context.trace_id
    assert "planted" not in one.to_json()


async def test_a_session_that_ended_joins_nothing_from_its_first_refusal_on(opened: Any) -> None:
    door = await opened()
    await door.read(_cookie("carol"))
    assert (await door.read(_cookie("carol"))).parent is not None

    door.sessions.end("sess-carol")
    refused = await door.read(_cookie("carol"))
    after = await door.read(_cookie("carol"))

    assert [s.attributes["http.status_code"] for s in (refused, after)] == [401, 401]
    assert after.parent is None


async def test_switched_off_nothing_is_joined_or_kept_and_the_answer_is_the_same(
    opened: Any,
) -> None:
    door = await opened(enabled=False)
    await door.read(_cookie("carol"))
    assert (await door.read(_cookie("carol"))).parent is None

    assert await door.tell(headers=_cookie("carol", PAGE)) == 204
    assert {s.resource.attributes["service.name"] for s in door.spans()} == {"public-door"}


async def test_a_request_the_page_gave_up_or_left_open_is_no_failure(opened: Any) -> None:
    door = await opened()
    visit = _with(ended="left", requests=[
        _request(FIRST, 0.1, None, ended="dropped", status=None),
        _request(SECOND, 0.1, None, ended="open", status=None),
        _request(THIRD, 0.1, None, ended="failed", status=None)])

    assert await door.tell(visit, headers=_cookie("carol", PAGE)) == 204
    asked = [s for s in door.spans() if s.kind is trace.SpanKind.CLIENT]
    assert [(s.attributes["nora.page.request"], s.status.is_ok) for s in asked] == [
        ("dropped", True), ("open", True), ("failed", False)]


@pytest.mark.parametrize(("headers", "status"), [
    ({}, 401), (_cookie("nobody"), 401),
    (_cookie("carol", **{"Sec-Fetch-Site": "cross-site"}), 403),
], ids=["no session", "an unknown session", "another site"])
async def test_a_stranger_tells_of_no_visit(
    opened: Any, headers: dict[str, str], status: int,
) -> None:
    door = await opened()

    assert await door.tell(headers=headers) == status
    assert {s.resource.attributes["service.name"] for s in door.spans()} == {"public-door"}


def _with(**changed: Any) -> dict[str, Any]:
    return {**VISIT, **changed}


def _asked(**changed: Any) -> dict[str, Any]:
    return _with(requests=[{**VISIT["requests"][0], **changed}])


WORDS = "generated-words-of-somebody"


@pytest.mark.parametrize("visit", [
    _with(message=WORDS), _with(page="/people/7f3a"), _with(page=""), _with(ended=WORDS),
    _with(release="7"), _with(span=WORDS), _with(span="0" * 16), _with(span=FIRST),
    _with(length_seconds=2.0), _with(sent_seconds=601), _with(sent_seconds=-1), _with(more=-1),
    _with(requests=[_request(f"{at + 1:016x}", 0, 1) for at in range(41)]),
    _asked(url=WORDS), _asked(route="/v1/graph/threads/7f3a"), _asked(route=f"/v1/x?q={WORDS}"),
    _asked(route="https://other.example/v1/contract"), _asked(method="PROPFIND"),
    _asked(status=99), _asked(status=None), _asked(ended="open"),
    _asked(start_seconds="0"), _asked(span=FIRST.upper()),
], ids=str)
async def test_a_visit_of_any_other_shape_is_refused_and_leaves_no_span(
    opened: Any, visit: dict[str, Any],
) -> None:
    door = await opened()

    assert await door.tell(visit, headers=_cookie("carol", PAGE)) == 400
    spans = door.spans()
    assert {s.resource.attributes["service.name"] for s in spans} == {"public-door"}
    assert WORDS not in "".join(s.to_json() for s in spans)


async def test_the_longest_visit_is_taken(opened: Any) -> None:
    door = await opened()
    route = "/v1/graph" + "/{longest_name_of_all}" * 4
    longest = _with(requests=[_request(
        f"{at + 1:016x}", 599.999, 599.999, route=route) for at in range(40)],
        sent_seconds=600, length_seconds=599.999, more=9999)

    assert await door.tell(longest, headers=_cookie("carol", PAGE)) == 204
    assert len(door.spans()) == 1 + 1 + 2 + 40
