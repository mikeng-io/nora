"""An operation may say whom its client acts for, and is refused when somebody else is signed in
(`docs/design/api/conventions.md#operations`)."""

from __future__ import annotations

from typing import Any

import pytest

from nora.domain.api import Caller, CallerKind
from nora.web.v1 import build_contract_document, build_door
from tests.web.test_fresh_proof_v1 import OPERATIONS, probe_route

_BODY = {"id": "op-1", "kind": "plain"}


async def _no_proof(_caller: Caller) -> None:
    return None


async def _door(aiohttp_client: Any) -> tuple[Any, list[str], list[tuple[str, str, str]]]:
    applied: list[str] = []
    recorded: list[tuple[str, str, str]] = []
    app = build_door(
        routes=(), identify=lambda _auth: Caller(CallerKind.PERSON, person_id="ada"),
        record=lambda *_: None, trace_id=lambda: None,
        operations=(probe_route(_no_proof, applied),),
        record_operation=lambda *row: recorded.append(row),
    )
    return await aiohttp_client(app), applied, recorded


@pytest.mark.parametrize("named", [["ben"], [""], ["ada", "ben"]])
@pytest.mark.parametrize("body", [_BODY, {"not": "an operation"}])
async def test_an_operation_for_somebody_else_is_refused_before_it_is_read(
    aiohttp_client: Any, named: list[str], body: dict[str, str],
) -> None:
    client, applied, recorded = await _door(aiohttp_client)
    resp = await client.post(
        OPERATIONS, json=body, headers=[("Nora-Person", person) for person in named],
    )
    assert (resp.status, await resp.json()) == (403, {"error": "different_person"})
    assert applied == [] and recorded == []


@pytest.mark.parametrize("headers", [{"Nora-Person": "ada"}, {}])
async def test_an_operation_for_the_signed_in_person_or_for_nobody_named_goes_through(
    aiohttp_client: Any, headers: dict[str, str],
) -> None:
    client, applied, _ = await _door(aiohttp_client)
    resp = await client.post(OPERATIONS, json=_BODY, headers=headers)
    assert resp.status == 200 and applied == ["plain"]


def test_the_contract_document_declares_the_header_and_its_refusal() -> None:
    document = build_contract_document((), operations=(probe_route(_no_proof, []),))
    submit = document["paths"][OPERATIONS]["post"]
    assert [(p["name"], p["in"], p["required"]) for p in submit["parameters"]] == [
        ("Nora-Person", "header", False)]
    refused = submit["responses"]["403"]["content"]["application/json"]["schema"]
    assert "different_person" in refused["properties"]["error"]["enum"]
