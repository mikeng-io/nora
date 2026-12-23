"""What Nora's owner of bridge events takes (docs/design/platform/README.md, «Inbound» 4): every
envelope a bridge builds, and nothing whose inner values name another platform, room or sender,
or that she could read but not store. Driven through the route's own submit handler."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from nora.conversation.adapters.bridge_event import (
    BridgeEventOperation,
    bridge_event_operations_route,
)
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationOutcome,
    OperationRequest,
    ServiceRegistration,
)
from nora.domain.media import MediaRef
from nora.platform.bridge.client import BridgeEndpoint, BridgeMediaSource
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id

REAL = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "bridge_envelopes.json")
                  .read_text())


class _Recorded:
    def __init__(self, envelope: Envelope) -> None:
        self.event_id = envelope.event_id
        self.conflict = False


async def _record(envelope: Envelope) -> _Recorded:
    return _Recorded(envelope)


async def _find(_alias: str) -> None:
    return None


ROUTE = bridge_event_operations_route(record=_record, find=_find,
                                      clock=lambda: datetime(2026, 12, 22, tzinfo=UTC))


async def _answer(fields: dict[str, Any]) -> tuple[OperationOutcome, str | None]:
    service = ServiceRegistration(
        name="example-bridge", contracts=frozenset({ContractName.INTAKE}),
        kinds=frozenset({"intake.event"}), sources=frozenset({str(fields.get("platform"))}),
        platform_account=f"{fields.get('platform')}:{fields.get('account_key')}")
    answer = await ROUTE.submit_handler(OperationRequest(
        caller=Caller(kind=CallerKind.SERVICE, service=service),
        payload=BridgeEventOperation(id=str(fields.get("event_id") or "x"), kind="event",
                                     envelope=fields)))
    payload = answer.payload
    return answer.outcome, None if payload is None else payload.reason


@pytest.mark.parametrize("fields", REAL, ids=[f"{f['platform']}-{f['kind']}-{i}"
                                             for i, f in enumerate(REAL)])
async def test_every_envelope_shape_the_bridges_build_is_taken(fields) -> None:
    assert await _answer(fields) == (OperationOutcome.COMPLETE, None)


def _message() -> dict[str, Any]:
    return copy.deepcopy(next(f for f in REAL if f["platform"] == "discord"
                              and f["kind"] == "message"))


def _observed() -> dict[str, Any]:
    return copy.deepcopy(next(f for f in REAL if f["kind"] == "room"))


def _set(fields: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    *parents, last = path.split(".")
    node = fields
    for part in parents:
        node = node[part]
    node[last] = value
    return fields


@pytest.mark.parametrize(("base", "path", "value"), [
    (_message, "message.platform", "signal"),
    (_message, "message.conversation_id", "another-room"),
    (_message, "message.conversation_type", "dm"),
    (_message, "message.sender_id", "another-sender"),
    (_message, "message.sender_name", "Someone Else"),
    (_message, "message.quote", {"quoted_ts": 1, "author_id": "1", "text": "", "row_id": 7}),
    (_message, "message.about", {"kind": "row", "id": "claim:fixture"}),
    (_observed, "observation.scope.platform", "signal"),
    (_observed, "observation.scope.account_key", "another-account"),
    (_observed, "observation.scope.conversation_id", "another-room"),
    (_observed, "observation.actor_id", "another-actor"),
    (_observed, "kind", "pin"),
])
async def test_an_envelope_whose_inner_values_name_another_place_or_actor_is_broken(
    base, path, value,
) -> None:
    fields = _set(base(), path, value)
    if path == "kind":  # the source key names the kind too, so only the observation differs
        source = canonical_source_key(fields["platform"], fields["account_key"],
                                      fields["conversation_id"], "pin", "1")
        fields |= {"source_key": source, "event_id": event_id(source, key=b"k", key_version=1)}
    assert await _answer(fields) == (OperationOutcome.REJECTED, "broken")


@pytest.mark.parametrize(("change", "reason"), [
    ({"v": 1, "kind": "hologram"}, "unknown_kind"),
    ({"v": 1, "kind": "poll"}, "broken"),
    ({"kind": ["message"]}, "broken"),
    ({"kind": {"message": 1}}, "broken"),
    ({"v": True}, "unknown_version"),
])
async def test_a_kind_or_version_is_known_or_refused_with_its_own_reason(change, reason) -> None:
    assert await _answer(_message() | change) == (OperationOutcome.REJECTED, reason)


async def test_the_six_characters_of_an_escaped_nul_in_a_text_are_taken_and_a_real_nul_is_not():
    typed = _set(_message(), "message.body", "type \\u0000 to see")
    assert await _answer(typed) == (OperationOutcome.COMPLETE, None)
    real = _set(_message(), "message.body", "a real \x00 inside")
    assert await _answer(real) == (OperationOutcome.REJECTED, "broken")


def _nested(levels: int) -> dict:
    value: dict = {}
    for _ in range(levels):
        value = {"in": value}
    return value


@pytest.mark.parametrize("field, value", [
    ("message.body", "cut in an emoji \ud83d"), ("message.raw", _nested(40)),
    ("message.raw", {"size": 2**64}), ("message.raw", {"ratio": float("nan")}),
], ids=["lone-surrogate", "deep", "past-64-bits", "nan"])
async def test_nora_refuses_what_she_cannot_store_whatever_the_bridge_checked(field, value) -> None:
    assert await _answer(_set(_message(), field, value)) == (OperationOutcome.REJECTED, "broken")


@pytest.mark.parametrize("value", [2**70, 2**63, -1, "1767000000000", 1.5, None])
async def test_a_message_time_out_of_a_bigint_or_not_an_integer_is_broken(value) -> None:
    fields = _set(_message(), "message.timestamp", value)
    assert await _answer(fields) == (OperationOutcome.REJECTED, "broken")


async def test_a_key_that_names_another_path_of_the_bridge_is_never_asked_for() -> None:
    # Nothing listens there, so a request would come back as `bridge_unreachable`.
    source = BridgeMediaSource("signal", BridgeEndpoint(base_url="http://127.0.0.1:9", token="t"))  # noqa: S106
    got = await source.fetch(ref=MediaRef(platform_id="../health"))
    assert (got.available, got.reason) == (False, "absent")
