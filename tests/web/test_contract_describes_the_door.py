"""The contract document says of every route what it does, whose it is and who is let in, and what
it says of signing in is what the door does."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from nora.app.api import build_private_door
from nora.domain.api import (
    SESSION_COOKIE_NAME,
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.obs.metrics import Metrics
from nora.people import proof_steps
from nora.people.adapters.provider_sign_in_api import provider_sign_in_steps
from nora.people.adapters.sign_in_api import unavailable_sign_in_steps
from nora.web.v1 import (
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    ReportRoute,
    SignInStep,
    build_contract_document,
    build_door,
)
from nora.web.v1.description import CONTRACT_DESCRIPTIONS
from tests.web.api_names import DESIGN, served_document

SENTENCE = re.compile(r"[A-Z][^.\n]{8,118}\.")
ORIGIN = "https://portal.example"
OPERATOR_TOKEN = "synthetic-operator-token"  # noqa: S105 — synthetic test fixture


class _Thing(BaseModel):
    id: str


async def _list(_request: ReadRequest) -> Read[Page[_Thing]]:
    return Read(outcome=ReadOutcome.OK, payload=Page(items=(), order="id"),
                observed_at=datetime.now(UTC), source="test", scope=Scope(kind=ScopeKind.SELF))


def _things(**said: Any) -> CollectionRoute[_Thing]:
    declared: dict[str, Any] = {
        "contract": ContractName.FILES, "collection": "things", "stable_name": "things",
        "item_type": _Thing, "callers": frozenset({CallerKind.PERSON}), "list_handler": _list,
        "summary": "List the things.", **said}
    return CollectionRoute(**declared)


def _operations(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [(f"{method} {path}", operation) for path, methods in document["paths"].items()
            for method, operation in methods.items()]


def test_every_route_of_the_public_door_says_in_one_sentence_what_it_does() -> None:
    operations = _operations(served_document())
    assert len(operations) > 80
    assert [at for at, o in operations if not SENTENCE.fullmatch(o.get("summary", ""))] == []


@pytest.mark.parametrize("summary", ["", "list things.", "List the things", "One. Two things."])
def test_a_route_that_does_not_say_what_it_does_cannot_be_built(summary: str) -> None:
    with pytest.raises(ValueError, match="needs a summary"):
        _things(summary=summary)
    with pytest.raises(ValueError, match="needs a summary"):
        ReportRoute(contract=ContractName.SYSTEM, collection="things", stable_name="things",
                    body_type=_Thing, take=print, max_body_bytes=1, description="",
                    summary=summary)
    step: SignInStep[Any, Any] = unavailable_sign_in_steps()[0]
    with pytest.raises(ValueError, match="needs a summary"):
        SignInStep(step.step, _Thing, _Thing, 200, step.handler, summary=summary)


def test_every_route_is_filed_under_its_contract_and_each_contract_says_what_it_holds() -> None:
    document = served_document()
    said = {tag["name"]: tag["description"] for tag in document["tags"]}
    filed = {at: o["tags"] for at, o in _operations(document)}
    assert {tag for tags in filed.values() for tag in tags} == set(said)
    for at, operation in _operations(document):
        contract = operation.get("x-nora-contract")
        assert filed[at] == ([contract] if contract else filed[at]) and len(filed[at]) == 1
    assert filed["post /v1/sign-in/code"] == ["sign-in"]
    assert all(SENTENCE.fullmatch(text) for text in said.values())


def test_a_contract_holds_what_the_design_says_it_holds() -> None:
    table = (DESIGN / "contracts.md").read_text().split("| contract | holds |")[1].split("\n\n")[0]
    rows = re.findall(r"^\| `([a-z]+)` \| (.+?) \|", table, re.MULTILINE)
    plain = {name: re.sub(r" \(\[[^]]+\]\([^)]+\)\)|\[([^]]+)\]\([^)]+\)", r"\1", holds)
             for name, holds in rows}
    assert {name.value: said[0].lower() + said[1:].rstrip(".")
            for name, said in CONTRACT_DESCRIPTIONS.items()} == plain


def test_the_document_names_no_host() -> None:
    assert [server["url"] for server in served_document()["servers"]] == ["/"]


async def test_the_public_door_lets_in_exactly_whom_its_document_says(aiohttp_client: Any) -> None:
    async def _nobody(*_args: Any) -> Any:
        raise AssertionError("no step is asked: what is sent is never a step's body")

    def _known(presented: str | None) -> Caller | None:
        return (Caller(kind=CallerKind.PERSON, person_id="p-1", session_id="s-1")
                if presented in ("live", "Bearer live") else None)

    client = await aiohttp_client(build_door(
        routes=(_things(),), identify=_known, identify_cookie=_known,
        record=lambda *_a: None, trace_id=lambda: None,
        sign_in_steps=(*unavailable_sign_in_steps(), *provider_sign_in_steps(_nobody),  # type: ignore[arg-type]
                       *proof_steps(_nobody)),  # type: ignore[arg-type]
        portal_origin=ORIGIN, session_cookie=SESSION_COOKIE_NAME))
    bearer, cookie = {"Authorization": "Bearer live"}, {"Cookie": f"{SESSION_COOKIE_NAME}=live"}
    document = await (await client.get("/v1/contract", headers=bearer)).json()

    schemes = document["components"]["securitySchemes"]
    assert schemes["session"]["in"] == "cookie"
    assert schemes["session"]["name"] == SESSION_COOKIE_NAME
    assert (schemes["client_sign_in"]["type"], schemes["client_sign_in"]["scheme"]) == (
        "http", "bearer")
    sent = {"session": cookie, "client_sign_in": bearer}
    assert len(_operations(document)) == 11
    for at, operation in _operations(document):
        method, path = at.split()
        ways = [name for way in operation.get("security", document["security"]) for name in way]

        async def _refused(headers: dict[str, str], method: str = method, path: str = path) -> bool:
            answer = await client.request(method, path, headers=headers)
            return bool(answer.status == 401)

        assert await _refused({}) is bool(ways), at
        if ways:
            assert {name for name, h in sent.items() if not await _refused(h)} == set(ways), at
            assert await _refused({**bearer, **cookie}), at


async def test_the_private_door_says_which_of_its_callers_each_route_is_for(
    aiohttp_client: Any,
) -> None:
    async def _never(_request: Any) -> Any:
        raise AssertionError("no operation is submitted")

    class _Event(BaseModel):
        id: str
        kind: str

    operations = OperationRoute(
        contract=ContractName.INTAKE, stable_name="events", result_type=_Thing,
        callers=frozenset({CallerKind.SERVICE}), kinds=(OperationKindSpec("event", _Event),),
        submit_handler=_never, get_handler=_never)
    client = await aiohttp_client(build_private_door(
        routes=(_things(callers=frozenset({CallerKind.OPERATOR})),), metrics=Metrics(),
        token=OPERATOR_TOKEN, operations=(operations,)))
    answer = await client.get("/v1/contract", headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"})
    document = await answer.json()
    assert set(document["components"]["securitySchemes"]) == {"operator", "service"}
    security = {at: o.get("security", document["security"]) for at, o in _operations(document)}
    assert security == {
        "get /v1/contract": [{"operator": []}, {"service": []}],
        "get /v1/files/things": [{"operator": []}],
        "post /v1/intake/operations": [{"service": []}],
        "get /v1/intake/operations/{id}": [{"service": []}],
    }


def test_a_route_says_whose_each_kind_is_only_where_they_are_not_all_the_same() -> None:
    async def _never(_request: Any) -> Any:
        raise AssertionError("a document sends nothing")

    class _Body(BaseModel):
        id: str
        kind: str

    def _said(other: CallerKind) -> dict[str, Any]:
        route = OperationRoute(
            contract=ContractName.INTAKE, stable_name="events", result_type=_Thing,
            callers=frozenset({CallerKind.SERVICE}), submit_handler=_never, get_handler=_never,
            kinds=(OperationKindSpec("event", _Body),
                   OperationKindSpec("fix", _Body, callers=frozenset({other}))))
        document = build_contract_document((), operations=(route,))
        said: dict[str, Any] = document["paths"]["/v1/intake/operations"]["post"]
        return said

    apart = _said(CallerKind.OPERATOR)
    assert apart["x-nora-callers"] == ["operator", "service"]
    assert apart["x-nora-kind-callers"] == {"event": ["service"], "fix": ["operator"]}
    assert "x-nora-kind-callers" not in _said(CallerKind.SERVICE)
