"""The public door asks fresh proof before an operation kind that needs it
(`docs/design/web/sign-in.md#fresh-proof`), and never before ending one's own session."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from nora.app.api import public_operations
from nora.config_identity import ManagedOryConfig
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    FreshProofStep,
    MissingProof,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    ProofWay,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import OperationKindSpec, OperationRoute, build_contract_document, build_door

OPERATIONS = "/v1/management/operations"
_SELF = Scope(kind=ScopeKind.SELF)
_ADA = Caller(CallerKind.PERSON, person_id="ada", session_id="sess-ada")
BY_CODE = MissingProof(FreshProofStep.SIGN_IN, (ProofWay.CODE,))


class ProbeOperation(BaseModel):
    """An act that needs fresh proof, standing in for the kinds still to come."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    kind: Literal["probe"]


class PlainOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    kind: Literal["plain"]


class ProbeItem(BaseModel):
    id: str


def probe_route(
    fresh_proof: Callable[[Caller], Awaitable[MissingProof | None]] | None,
    applied: list[str],
) -> OperationRoute:
    """A `management` route with one kind needing fresh proof and one that does not."""

    async def _submit(request: OperationRequest) -> OperationAnswer[ProbeItem]:
        applied.append(request.payload.kind)
        return OperationAnswer(
            outcome=OperationOutcome.COMPLETE, payload=ProbeItem(id=request.payload.id),
            observed_at=datetime.now(UTC), source="probe", scope=_SELF,
        )

    async def _get(request: ReadRequest) -> Read[ProbeItem]:
        del request
        return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None,
                    observed_at=datetime.now(UTC), source="probe", scope=_SELF)

    return OperationRoute(
        contract=ContractName.MANAGEMENT,
        stable_name="probe_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(OperationKindSpec("probe", ProbeOperation, fresh_proof=True),
               OperationKindSpec("plain", PlainOperation)),
        result_type=ProbeItem,
        submit_handler=_submit,
        get_handler=_get,
        fresh_proof=fresh_proof,
    )


async def _door(
    aiohttp_client: Any, answer: MissingProof | Exception | None,
) -> tuple[Any, list[str], list[tuple[str, str, str]], list[Caller]]:
    applied: list[str] = []
    recorded: list[tuple[str, str, str]] = []
    asked: list[Caller] = []

    async def _check(caller: Caller) -> MissingProof | None:
        asked.append(caller)
        if isinstance(answer, Exception):
            raise answer
        return answer

    app = build_door(
        routes=(), identify=lambda _auth: _ADA, record=lambda *_: None, trace_id=lambda: None,
        operations=(probe_route(_check, applied),),
        record_operation=lambda *row: recorded.append(row),
    )
    return await aiohttp_client(app), applied, recorded, asked


@pytest.mark.parametrize("missing", [BY_CODE, MissingProof(
    FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY, ProofWay.SECOND_FACTOR))])
async def test_an_act_needing_fresh_proof_without_it_is_refused_naming_every_step_that_would_do(
    aiohttp_client: Any, missing: MissingProof,
) -> None:
    client, applied, recorded, asked = await _door(aiohttp_client, missing)
    resp = await client.post(OPERATIONS, json={"id": str(uuid4()), "kind": "probe"})
    assert resp.status == 403
    assert await resp.json() == {
        "error": "fresh_proof_required", "step": missing.step.value,
        "steps": [way.value for way in missing.steps]}
    assert applied == [] and asked == [_ADA]
    assert recorded == [("management", "probe", "denied")]


async def test_a_fresh_proof_lets_the_act_through(aiohttp_client: Any) -> None:
    client, applied, recorded, _ = await _door(aiohttp_client, None)
    resp = await client.post(OPERATIONS, json={"id": "op-1", "kind": "probe"})
    assert resp.status == 200 and (await resp.json())["outcome"] == "complete"
    assert applied == ["probe"] and recorded == [("management", "probe", "complete")]


async def test_a_check_that_cannot_be_made_is_unavailable_and_applies_nothing(
    aiohttp_client: Any,
) -> None:
    client, applied, recorded, _ = await _door(aiohttp_client, RuntimeError("kratos down"))
    resp = await client.post(OPERATIONS, json={"id": "op-1", "kind": "probe"})
    assert resp.status == 503 and (await resp.json())["outcome"] == "unavailable"
    assert applied == [] and recorded == [("management", "probe", "unavailable")]


async def test_a_kind_that_needs_no_fresh_proof_never_asks(aiohttp_client: Any) -> None:
    client, applied, _, asked = await _door(aiohttp_client, BY_CODE)
    resp = await client.post(OPERATIONS, json={"id": "op-1", "kind": "plain"})
    assert resp.status == 200 and applied == ["plain"] and asked == []


def test_a_kind_needing_fresh_proof_cannot_be_declared_without_the_check() -> None:
    with pytest.raises(ValueError, match="fresh proof"):
        probe_route(None, [])


def test_every_management_kind_needs_fresh_proof_but_those_that_give_nothing(
) -> None:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    doc = build_contract_document(
        (), operations=public_operations(
            bindings=bindings, sessions=sessions, statements=FakeStatementRecord(),
            fresh_proof_seconds=300))
    submit = doc["paths"][OPERATIONS]["post"]
    exempt = set(submit["x-nora-operation-kinds"]) - set(submit["x-nora-fresh-proof"])
    assert exempt == {"end_session", "turn_off_recognition", "turn_off_social_reading",
                      "acknowledge_recognition", "profile"}
    assert {"turn_on_recognition", "turn_on_social_reading", "add_proof", "remove_proof"} <= set(
        submit["x-nora-fresh-proof"])
    refused = submit["responses"]["403"]["content"]["application/json"]["schema"]
    assert refused["properties"]["step"]["enum"] == ["second_factor", "sign_in"]
    named = refused["properties"]["steps"]
    assert named["items"]["enum"] == ["code", "passkey", "second_factor", "host_code"]
    assert "Nothing was recorded" in named["description"]


def test_the_window_comes_from_configuration_with_a_safe_default() -> None:
    assert ManagedOryConfig().fresh_proof_seconds == 300
    for unsafe in (0, 29, 901):
        with pytest.raises(ValueError):
            ManagedOryConfig(fresh_proof_seconds=unsafe)
    assert timedelta(seconds=ManagedOryConfig().fresh_proof_seconds) <= timedelta(minutes=15)
    with pytest.raises(ValueError, match="fresh_proof_seconds"):  # never a silent default
        public_operations(bindings=FakeBindingStore(), sessions=FakeSessionAuthority())
