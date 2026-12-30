"""`management` `set-up-steps`, `put_aside_step` and `take_up_step`: what is left between nothing
and her first answer (docs/design/system/connections.md «Set-up from nothing»).

A step is done when what it is for is there, whoever did it and wherever: each is asked of what
holds it, and only that somebody put it aside is recorded."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nora.app.connections_api import Connections
from nora.app.setup_api import as_started
from nora.app.status_api import ByManagement, RecordedHealth, refused_to_manage
from nora.config.models import BEDROCK
from nora.domain.access_contract import Action, ResourceKind
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.connections import model_service
from nora.domain.first_account import holds_chat
from nora.domain.managed import OperationConflictError, OutcomeStatus
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.resource_registry import INSTANCE, PolicyRegistry
from nora.infra.sql.connections import SqlConnections
from nora.infra.sql.set_up_steps import PUT_ASIDE, TAKE_UP, SqlSetUpSteps, StepChange
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.people import OwnProofs, Reach, journal_id
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config

log = logging.getLogger("nora.app.set_up_steps_api")

_SOURCE = "management.set-up-steps"
_SELF = Scope(kind=ScopeKind.SELF)
_PLATFORM = "platform."

StepName = Literal[
    "passkey", "model", "second_model", "group", "account", "own_account", "room", "answer"]
Kept = Literal["signing_in_without_a_chat", "answering", "talking_here", "adding_rooms",
               "private_chats", "claiming_an_account", "being_known_in_chats", "group_chats",
               "keeping_what_has_to_be_checked"]

#: What does not work while a step is left. After the last nothing is missing: it is the proof.
_KEEPS: Mapping[StepName, tuple[Kept, ...]] = MappingProxyType({
    "passkey": ("signing_in_without_a_chat",),
    "model": ("answering",),
    "second_model": ("keeping_what_has_to_be_checked",),
    "group": ("talking_here", "adding_rooms"),
    "account": ("private_chats", "claiming_an_account", "group_chats"),
    "own_account": ("being_known_in_chats",),
    "room": ("group_chats",),
    "answer": (),
})
#: What is done with the files of the host for as long as they hold the groups and rooms.
_AT_HOST: frozenset[StepName] = frozenset({"second_model", "group", "room"})
#: The action somebody needs for a step, where it is not one for whoever manages anything here.
_NEEDS: Mapping[StepName, Action] = MappingProxyType({
    "model": Action.MANAGE_SETTINGS, "second_model": Action.MANAGE_SETTINGS,
    "account": Action.MANAGE_CREDENTIALS,
    "group": Action.DELEGATE, "room": Action.DELEGATE,
})


def _held(reach: Reach) -> frozenset[Action]:
    """The management actions somebody holds on the instance itself."""
    return next((item.actions for item in reach.resources if item.address == INSTANCE),
                frozenset())


def manages_instance(reach: Reach) -> bool:
    """Whether they hold a management action on the instance itself."""
    return bool(_held(reach))


def may_do(step: StepName) -> Callable[[Reach], bool]:
    """Whether they may do this step, as far as it takes an action on the instance."""
    needed = _NEEDS.get(step)
    return manages_instance if needed is None else lambda reach: needed in _held(reach)


class SetUpStepItem(BaseModel):
    """One step from nothing to her first answer."""

    id: StepName
    state: Literal["done", "open", "aside"] = Field(
        description="`done` where what it is for is there, whoever did it and wherever, also "
        "after it was put aside. `passkey` and `own_account` are told of whoever asks.")
    keeps: list[Kept] = Field(
        description="What does not work while it is left. Empty once it is done.")
    at_host: bool = Field(
        description="Whether it is done with the files of the host, and nothing here does it.")


class _StepOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: StepName


class PutAsideStepOperation(_StepOperation):
    """Typed request body for `put_aside_step`: the step asks for nobody any more."""

    kind: Literal["put_aside_step"]


class TakeUpStepOperation(_StepOperation):
    """Typed request body for `take_up_step`: a step that was put aside asks again."""

    kind: Literal["take_up_step"]


class StepOperationItem(BaseModel):
    """One recorded change of a step, or the refusal of one whose id is another operation's."""

    id: str
    kind: Literal["put_aside_step", "take_up_step"]
    subject: StepName
    outcome: Literal["complete", "rejected"] = "complete"
    reason: Literal["operation_conflict"] | None = None
    recorded_at: datetime | None = None


@dataclass(frozen=True)
class SetUpSteps:
    """What holds each step. Whatever cannot be read raises, and then no step is told."""

    cfg: Config
    record: SqlSetUpSteps
    settings: SqlSettingReads
    health: RecordedHealth
    bindings: BindingStore
    topology: TopologySource
    proofs: OwnProofs
    connections: SqlConnections

    @classmethod
    def from_config(
        cls, cfg: Config, engine: AsyncEngine, managed: Any, proofs: OwnProofs,
        connections: Connections,
    ) -> SetUpSteps:
        return cls(cfg, SqlSetUpSteps(engine), SqlSettingReads(engine), connections.health,
                   managed.bindings, managed.topology, proofs, connections.reads)

    async def items(self, caller: Caller) -> tuple[SetUpStepItem, ...]:
        done, aside = await self._done(caller), await self.record.put_aside()
        host = set() if self.topology.rooms_on_record else set(_AT_HOST)
        if self.cfg.settings.source == "file":
            host.add("model")
        if not self.connections.seals:
            host.add("account")
        if not self.cfg.credentials.get(self.cfg.otp.secret_env, "").strip():
            host.add("own_account")  # without that key no code can be made, and it is a file's
        return tuple(SetUpStepItem(
            id=step, state="done" if step in done else "aside" if step in aside else "open",
            keeps=[] if step in done else list(_KEEPS[step]), at_host=step in host,
        ) for step in get_args(StepName))

    async def _done(self, caller: Caller) -> frozenset[StepName]:
        registry = await self.topology.registry()
        if not isinstance(registry, PolicyRegistry):
            raise LookupError("registry-undescribed")
        told: dict[StepName, bool] = {
            "passkey": await self._has_passkey(caller),
            "model": await self._runs_a_model(),
            "second_model": await self.record.model_answered(await self._second_model()),
            "group": registry.primary_unit() is not None,
            "account": await self._has_account(),
            "own_account": await self._is_known_in_chats(caller),
            "room": any(
                held.address.kind in (ResourceKind.SPACE, ResourceKind.GROUP_ROOM)
                and not held.retired for held, _ in registry.described()),
            "answer": await self.record.she_spoke(),
        }
        return frozenset(step for step, there in told.items() if there)

    async def _has_passkey(self, caller: Caller) -> bool:
        outcome, own = await self.proofs.own(caller)
        if own is None:
            raise LookupError(outcome.detail or "proofs-unread")
        return any(held.proof.kind == "passkey" and held.proof.usable for held in own)

    async def _runs_a_model(self) -> bool:
        """By her last start, else by this process: a model no start took up answers nobody."""
        llm = as_started(self.cfg, await self.settings.settings_at_start()).llm
        provider = self.cfg.providers.get(llm.provider)
        if not llm.model or (provider is not None and provider.api == BEDROCK):
            return bool(llm.model)  # one on Bedrock signs in through AWS and has no key
        key = (await self.connections.connection_facts()).get(model_service(llm.provider))
        return key is not None and not key.paused and (key.at_host or key.given is not None)

    async def _second_model(self) -> str:
        """The one that checks what she learns, by the name its calls are recorded under."""
        cfg = as_started(self.cfg, await self.settings.settings_at_start())
        return cfg.endpoint("lesson_check", cfg.judge.model)[2]

    async def _has_account(self) -> bool:
        """Whether she has an account on a chat platform, however it is doing now."""
        parts = [part for part in self.health.parts if part.id.startswith(_PLATFORM)]
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        found = await self.health.history.present(parts, now_ms=now_ms)
        return any(now.recorded_since_ms is not None and not now.absent
                   for now in found.values())

    async def _is_known_in_chats(self, caller: Caller) -> bool:
        return holds_chat(await self.bindings.accounts_for(caller.person_id or ""))


def set_up_steps_route(
    steps: SetUpSteps, *, by_management: ByManagement,
) -> CollectionRoute[SetUpStepItem]:
    """Declare `management` `set-up-steps`. `by_management` says who manages the instance;
    anybody else is answered as if there were none."""

    async def _list(request: ReadRequest) -> Read[Page[SetUpStepItem]]:
        async def _read(theirs: bool) -> tuple[SetUpStepItem, ...] | None:
            return await steps.items(request.caller) if theirs else None

        observed_at = datetime.now(UTC)
        try:
            outcome, items = await by_management(request.caller, _read)
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("set-up steps read unavailable: %s", type(exc).__name__)
            outcome, items = None, None
        if outcome is None or outcome.status is not OutcomeStatus.COMPLETE:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF, failed_sources=(_SOURCE,), complete=False)
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if items is None else ReadOutcome.OK,
            payload=None if items is None else Page(items=items, order="set-up"),
            observed_at=observed_at, source=_SOURCE, scope=_SELF)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="set-up-steps", stable_name="set_up_steps",
        item_name="set-up step", summary="List the steps to Nora's first answer.",
        item_type=SetUpStepItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        description="Every step from nothing to her first answer, in order: which are done, open "
        "or put aside, and what each keeps from working; for whoever holds a management action on "
        "the instance, and nothing found for anybody else.",
    )


def step_operations_route(
    steps: SqlSetUpSteps, *, by_management: Callable[[StepName], ByManagement],
    fresh_proof: FreshProofCheck,
) -> OperationRoute:
    """Declare both kinds on `POST /v1/management/operations`. `by_management` says who may do
    a step; nobody else puts it aside."""

    def _answer(
        outcome: OperationOutcome, payload: StepOperationItem | None = None,
    ) -> OperationAnswer[StepOperationItem]:
        return OperationAnswer(outcome=outcome, payload=payload, observed_at=datetime.now(UTC),
                               source=_SOURCE, scope=_SELF)

    def _item(id_: str, found: StepChange) -> StepOperationItem:
        return StepOperationItem.model_validate({
            "id": id_, "kind": PUT_ASIDE if found.aside else TAKE_UP, "subject": found.step,
            "recorded_at": found.at})

    async def _refused(request: OperationRequest) -> OperationOutcome | None:
        body = request.payload
        if not isinstance(body, (PutAsideStepOperation, TakeUpStepOperation)):
            raise TypeError("unexpected set-up step payload")
        return await refused_to_manage(request.caller, by_management(body.subject))

    async def _refused_first(
        request: OperationRequest,
    ) -> OperationAnswer[StepOperationItem] | None:
        refused = await _refused(request)
        return None if refused is None else _answer(refused)

    async def _submit(request: OperationRequest) -> OperationAnswer[StepOperationItem]:
        body, person = request.payload, request.caller.person_id
        refused = await _refused(request)
        if refused is not None or person is None:
            return _answer(refused or OperationOutcome.DENIED)
        try:
            found = await steps.change_step(
                journal_id(person, body.id), actor=person, step=body.subject,
                aside=body.kind == PUT_ASIDE)
        except OperationConflictError:
            return _answer(OperationOutcome.REJECTED, StepOperationItem(
                id=str(body.id), kind=body.kind, subject=body.subject, outcome="rejected",
                reason="operation_conflict"))
        return _answer(OperationOutcome.COMPLETE, _item(str(body.id), found))

    async def _get(request: ReadRequest) -> Read[StepOperationItem]:
        person, found = request.caller.person_id, None
        try:
            asked = UUID(request.item_id or "")
        except ValueError:
            asked = None
        if asked is not None and person is not None:
            found = await steps.step_change(journal_id(person, asked))
        return Read(outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
                    payload=None if found is None else _item(str(asked), found),
                    observed_at=datetime.now(UTC), source=_SOURCE, scope=_SELF)

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="set_up_step_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=tuple(
            OperationKindSpec(kind, model, fresh_proof=True, refused_first=_refused_first)
            for kind, model in ((PUT_ASIDE, PutAsideStepOperation),
                                (TAKE_UP, TakeUpStepOperation))),
        result_type=StepOperationItem, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof)
