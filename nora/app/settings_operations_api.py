"""The `management` operations `set_setting` and `unset_setting`: whoever may manage settings
changes one (docs/design/system/settings.md «A change»).

The door records what is asked and waits a moment for running Nora, who alone can check a change
against the credentials a start needs. It judges nothing itself but that the host's file holds
them."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from time import monotonic
from types import MappingProxyType
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nora.app.operator_caller import asker, callers_by
from nora.app.settings_api import SettingValue
from nora.app.status_api import ByManagement, refused_to_manage
from nora.config.settings import LONGEST_TEXT, same
from nora.domain.api import (
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.infra.sql.setting_requests import RequestState, SettingRequest, SqlSettingRequests
from nora.web.v1 import OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

_SOURCE = "management.settings"
_SELF = Scope(kind=ScopeKind.SELF)
_SET, _UNSET = "set_setting", "unset_setting"
#: How long a submission waits for running Nora before it answers `pending`.
WAIT_SECONDS = 5.0
_LOOK_SECONDS = 0.2

Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]*$", max_length=128)]
#: No setting is near either bound; what is stored and read back must stay an ordinary value.
_Text = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$", max_length=2 * LONGEST_TEXT)]
_Number = Annotated[float, Field(ge=-1e15, le=1e15, allow_inf_nan=False)]
_Whole = Annotated[int, Field(ge=-(10**15), le=10**15)]
Value = bool | _Whole | _Number | _Text

Reason = Literal[
    "no_such_setting", "stale_revision", "not_allowed", "clash", "no_credential", "in_file",
    "at_host", "operation_conflict", "not_carried_out"]
_REASONS: Mapping[str, Reason] = MappingProxyType({
    "undeclared": "no_such_setting", "changed_since": "stale_revision",
    "not_allowed": "not_allowed", "clash": "clash", "credential": "no_credential",
    "in_file": "in_file", "conflict": "operation_conflict"})
_OUTCOMES: Mapping[RequestState, OperationOutcome] = MappingProxyType({
    "asked": OperationOutcome.PENDING, "taken": OperationOutcome.PENDING,
    "complete": OperationOutcome.COMPLETE, "refused": OperationOutcome.REJECTED,
    "denied": OperationOutcome.DENIED, "undone": OperationOutcome.UNAVAILABLE})


class SetSettingOperation(BaseModel):
    """Typed request body for `set_setting`. `seen` is what was set when the asker looked, null
    where nothing was: another there now refuses it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["set_setting"]
    subject: Name
    value: Value
    seen: Value | None


class UnsetSettingOperation(BaseModel):
    """Typed request body for `unset_setting`: the default holds again, also a later one. A setting
    that this release no longer has is taken away by it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["unset_setting"]
    subject: Name
    seen: Value


class SettingOperationItem(BaseModel):
    """One change of a setting that was asked for. While it is `pending` it is read back."""

    id: str
    kind: Literal["set_setting", "unset_setting"]
    subject: str
    outcome: Literal["complete", "pending", "rejected", "denied", "unavailable"]
    reason: Reason | None = Field(
        default=None, description="Why nothing was changed. `stale_revision`: it was changed "
        "since, and `current` is what is set. `not_allowed`: a value it does not take. `clash`: "
        "with it the settings break a rule, told in `rule`. `no_credential`: a start with it "
        "would lack one. `in_file`: the host's file still gives `names` another value. `at_host`: "
        "the host's file holds the settings, and nothing was recorded. `not_carried_out`: Nora did "
        "not take it in time.")
    names: list[str] = Field(
        default_factory=list, description="The settings that `reason` is about.")
    rule: dict[str, str] | None = Field(
        default=None, description="What the settings may not be, by language as in `words` of a "
        "setting. Null where nobody has words for it.")
    current: SettingValue | None = Field(
        default=None, description="With `stale_revision`: what is set now, null where nothing is.")
    recorded_at: datetime | None = None


def _item(found: SettingRequest) -> SettingOperationItem:
    refusal = found.refusal
    reason = (_REASONS[refusal.why] if refusal is not None
              else "not_carried_out" if found.state == "undone" else None)
    return SettingOperationItem.model_validate({
        "id": str(found.id), "kind": _UNSET if found.value is None else _SET,
        "subject": found.name, "outcome": _OUTCOMES[found.state].value, "reason": reason,
        "names": [] if refusal is None else list(refusal.names),
        "rule": None if refusal is None else refusal.rule,
        "current": None if refusal is None else refusal.current,
        "recorded_at": found.asked_at})


def setting_operations_route(
    store: SqlSettingRequests, *, at_host: bool, by_management: ByManagement,
    fresh_proof: FreshProofCheck | None, wait: float = WAIT_SECONDS,
) -> OperationRoute:
    """Declare both kinds beside people's on `POST /v1/management/operations`. `by_management`
    says who may manage settings; nobody else has them. Without `fresh_proof` they are the
    operator's."""

    def _answer(
        outcome: OperationOutcome, payload: SettingOperationItem | None = None,
    ) -> OperationAnswer[SettingOperationItem]:
        return OperationAnswer(outcome=outcome, payload=payload, observed_at=datetime.now(UTC),
                               source=_SOURCE, scope=_SELF)

    async def _refused_first(
        request: OperationRequest,
    ) -> OperationAnswer[SettingOperationItem] | None:
        refused = await refused_to_manage(request.caller, by_management)
        return None if refused is None else _answer(refused)

    async def _submit(request: OperationRequest) -> OperationAnswer[SettingOperationItem]:
        body, person = request.payload, asker(request.caller)
        if not isinstance(body, (SetSettingOperation, UnsetSettingOperation)):
            raise TypeError("unexpected setting payload")
        refused = await refused_to_manage(request.caller, by_management)
        if refused is not None or person is None:
            return _answer(refused or OperationOutcome.DENIED)

        def _rejected(reason: Reason) -> OperationAnswer[SettingOperationItem]:
            return _answer(OperationOutcome.REJECTED, SettingOperationItem(
                id=str(body.id), kind=body.kind, subject=body.subject, outcome="rejected",
                reason=reason, names=[body.subject]))

        if at_host:
            return _rejected("at_host")
        value = body.value if isinstance(body, SetSettingOperation) else None
        found = await store.ask_setting(
            body.id, person_id=person, name=body.subject, value=value, seen=body.seen)
        if not (found.name == body.subject and same(found.value, value)
                and same(found.seen, body.seen)):
            return _rejected("operation_conflict")
        until = monotonic() + wait
        while _OUTCOMES[found.state] is OperationOutcome.PENDING and monotonic() < until:
            await asyncio.sleep(_LOOK_SECONDS)
            found = await store.setting_request(body.id, person_id=person) or found
        return _answer(_OUTCOMES[found.state], _item(found))

    async def _get(request: ReadRequest) -> Read[SettingOperationItem]:
        person, found, now = asker(request.caller), None, datetime.now(UTC)
        try:
            asked = UUID(request.item_id or "")
        except ValueError:
            asked = None
        allowed = (None if asked is None or person is None
                   else await refused_to_manage(request.caller, by_management))
        if allowed is OperationOutcome.UNAVAILABLE:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=now,
                        source=_SOURCE, scope=_SELF, failed_sources=(_SOURCE,), complete=False)
        if allowed is None and asked is not None and person is not None:
            found = await store.setting_request(asked, person_id=person)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
                    payload=None if found is None else _item(found), observed_at=now,
                    source=_SOURCE, scope=_SELF)

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="setting_operations",
        callers=callers_by(fresh_proof),
        kinds=tuple(
            OperationKindSpec(
                kind, model, fresh_proof=fresh_proof is not None, refused_first=_refused_first)
            for kind, model in ((_SET, SetSettingOperation), (_UNSET, UnsetSettingOperation))),
        result_type=SettingOperationItem, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof)
