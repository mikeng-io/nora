"""The `management` operations on Nora's API: ending a session or a client sign-in, turning
recognition or social reading off or on, one's own «profile», linking and unlinking the caller's
own accounts, one's own strong proofs, access, groups and rooms, and registering an account.
Every kind needs fresh proof, except ending one's own session or client sign-in and turning a
choice off, which only take away, and a look and having been told, which give nothing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
)
from nora.domain.authentication import ProofKind
from nora.domain.managed_ports import BindingStore
from nora.domain.values import now_utc
from nora.people.adapters.grants_api import (
    GRANT_MODELS,
    GrantOperation,
    RetractOperation,
    statement_asked,
)
from nora.people.adapters.identity_operations_api import (
    REGISTER_MODELS,
    RegisterOperation,
    register_asked,
)
from nora.people.adapters.management_api import LookItem
from nora.people.adapters.management_reach_api import _ActionName
from nora.people.adapters.proofs_api import AppCode, Ceremony, PasskeyCreation
from nora.people.adapters.registry_api import (
    REGISTRY_MODELS,
    EffectsItem,
    RegistryOperation,
    effects_item,
    registry_asked,
)
from nora.people.app.fresh_proof import FreshProof
from nora.people.app.grant_operations import GrantOperations
from nora.people.app.identity_operations import RegisterOperations
from nora.people.app.own_look import PROFILE, LookOperations
from nora.people.app.portal_links import (
    APPROVE_LINK,
    AWAIT_ACCOUNT,
    CLAIM_ACCOUNT,
    LINK_CODE,
    REFUSE_LINK,
    UNLINK,
    LinkCommand,
    PortalLinks,
)
from nora.people.app.proofs import ADD_PROOF, REMOVE_PROOF, OwnProofs
from nora.people.app.recognition import (
    ACKNOWLEDGE_RECOGNITION,
    TURN_OFF_RECOGNITION,
    TURN_ON_RECOGNITION,
    RecognitionOperations,
)
from nora.people.app.registry_operations import RegistryOperations
from nora.people.app.session_operations import (
    END_SESSION,
    LINK,
    LinkStanding,
    ManagementOperation,
    ManagementRejection,
    SessionOperations,
)
from nora.people.app.session_operations import answer as unwired
from nora.people.app.social_choice import (
    TURN_OFF_SOCIAL_READING,
    TURN_ON_SOCIAL_READING,
    SocialChoiceOperations,
)
from nora.people.domain.people_in_reach import Look
from nora.people.domain.sessions import Issuer, SessionAuthority
from nora.people.domain.statement_record import StatementRecord
from nora.web.v1 import OperationKindSpec, OperationRoute

ManagementOperationOutcome = Literal[
    "complete", "denied", "rejected", "incomplete", "unavailable", "uncertain",
]


class EndSessionOperation(BaseModel):
    """Typed request body for `end_session`: the subject is one of the asking person's
    session ids or client sign-in ids, the one they are using included."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["end_session"]
    subject: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class _OwnChoice(BaseModel):
    """A choice names no subject: it is always the asking person's own."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID


class TurnOffRecognitionOperation(_OwnChoice):
    """Typed request body for `turn_off_recognition`."""

    kind: Literal["turn_off_recognition"]


class TurnOnRecognitionOperation(_OwnChoice):
    """Typed request body for `turn_on_recognition`."""

    kind: Literal["turn_on_recognition"]


class AcknowledgeRecognitionOperation(_OwnChoice):
    """Typed request body for `acknowledge_recognition`: the asking person closed the notice that
    they are `included`, which is not shown again on any device. It changes nothing else, and is
    taken only from their own session."""

    kind: Literal["acknowledge_recognition"]


class ProfileOperation(BaseModel):
    """Typed request body for `profile`: how the asking person is drawn, always their own. The
    look given is the whole of it, so what is null is left open again."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["profile"]
    look: LookItem


class _OwnAccount(BaseModel):
    """An operation on one of the asking person's own accounts, by its id in `accounts`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: Annotated[str, Field(min_length=1, max_length=128)]


class LinkCodeOperation(_OwnAccount):
    """Typed request body for `link_code`: a code for `subject`, to bring from the
    other account. Sent again, it answers the same code while that can still be brought."""

    kind: Literal["link_code"]


class LinkOperation(_OwnAccount):
    """Typed request body for `link`: opens a link request between `subject` and
    the account the code was made for. It approves nothing. `account_brought_in`: another link
    brought `subject` in and its identity would end, so an account held before must bring it."""

    kind: Literal["link"]
    code: Annotated[str, Field(min_length=1, max_length=64, repr=False)]


class UnlinkOperation(_OwnAccount):
    """Typed request body for `unlink`. Every session of the person ends with it."""

    kind: Literal["unlink"]


class AwaitAccountOperation(_OwnChoice):
    """Typed request body for `await_account`: the asking person, who manages something and has
    no chat account, is about to write to Nora from the one that is to be theirs. Until `until`
    she answers `!!!link` in private with a code. Asked anew, an earlier wait is over."""

    kind: Literal["await_account"]


class ClaimAccountOperation(_OwnChoice):
    """Typed request body for `claim_account`: the code of the private chat. Unless `confirmed`, it
    is an `account_unconfirmed` with its `account`. One `account_unproven` may be known by another
    address: claim from a chat that shows both, on another platform, or have it done at the host."""

    kind: Literal["claim_account"]
    code: Annotated[str, Field(min_length=1, max_length=64, repr=False)]
    confirmed: Annotated[bool, Field(
        description="The person knows the `account` they were shown as their own.")] = False


class _SeenLink(BaseModel):
    """An operation on one open request, naming the `revision` the person was shown: what
    changed since is rejected as `stale_revision`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: Annotated[str, Field(min_length=1, max_length=128)]
    revision: Annotated[str, Field(min_length=1, max_length=128)]


class ApproveLinkOperation(_SeenLink):
    """Typed request body for `approve_link`: the asking person's own side."""

    kind: Literal["approve_link"]


class RefuseLinkOperation(_SeenLink):
    """Typed request body for `refuse_link`: ends the request, from either side."""

    kind: Literal["refuse_link"]


class TurnOffSocialReadingOperation(_OwnChoice):
    """Typed request body for `turn_off_social_reading`. It needs no fresh proof, and is taken
    even while the state reads as null."""

    kind: Literal["turn_off_social_reading"]


class TurnOnSocialReadingOperation(_OwnChoice):
    """Typed request body for `turn_on_social_reading`, which needs fresh proof."""

    kind: Literal["turn_on_social_reading"]


class AddProofOperation(_OwnChoice):
    """Typed request body for `add_proof`: the subject is the ceremony that the `new-proof`
    sign-in step opened, finished by the new passkey or by a code its app shows. `label` is the
    person's own word for it."""

    kind: Literal["add_proof"]
    subject: Ceremony
    credential: PasskeyCreation | None = None
    code: AppCode | None = None
    label: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$",
    )] | None = None

    @model_validator(mode="after")
    def _one_answer(self) -> AddProofOperation:
        if (self.credential is None) == (self.code is None):
            raise ValueError("add_proof takes a credential or a code")
        return self


class RemoveProofOperation(_OwnChoice):
    """Typed request body for `remove_proof`: the subject is one of the asking person's proofs."""

    kind: Literal["remove_proof"]
    subject: Annotated[str, Field(
        pattern=r"^[a-z_]{1,32}:[0-9a-f]{12}$", max_length=128)]


ManagementKind = Literal[
    "end_session", "turn_off_recognition", "turn_on_recognition", "acknowledge_recognition",
    "turn_off_social_reading", "turn_on_social_reading", "profile", "link_code", "link",
    "approve_link", "refuse_link", "unlink", "await_account", "claim_account", "add_proof",
    "remove_proof", "grant", "retract", "add_unit", "add_room", "add_space", "change_resource",
    "move_resource", "remove_resource", "restore_resource", "register",
]


class SubjectProofItem(BaseModel):
    """One strong proof of somebody else, as far as they need to recognise it: the word they gave
    it stays theirs."""

    id: str
    kind: ProofKind
    added_at: datetime


class ReachedAtItem(BaseModel):
    """One platform on which Nora can be written to in private."""

    platform: str
    account: str | None = Field(None, description=(
        "What opens a chat with her: her number on Signal and WhatsApp, else her public name. "
        "None where her own bridge can't tell it now."))


class ClaimedAccountItem(BaseModel):
    """Whose chat a code came from. `name` is what that chat calls itself, which anybody may
    choose; `digits` are the last of its phone number, where the platform tells it."""

    platform: str
    name: str | None = None
    digits: str | None = None


class ManagementOperationItem(BaseModel):
    """One recorded `management` operation. A choice and a profile have no subject. Nora finishes
    an incomplete change of access, never sent again. A refusal as `no_second_factor` and a
    `claim_account` without `confirmed` are not recorded, so their id may be."""

    id: str
    kind: ManagementKind
    subject: str | None = None
    outcome: ManagementOperationOutcome
    reason: ManagementRejection | None = None
    link: Annotated[str | None, Field(
        description="`link`: the request it opened, by its id in `links`.")] = None
    state: Annotated[LinkStanding | None, Field(
        description="`approve_link`: `waiting` for the other side, or `linked`.")] = None
    code: Annotated[str | None, Field(repr=False, description=(
        "`link_code`: the code, also when the operation is sent again. None once it lapsed or "
        "was used, and none when the operation is read back."))] = None
    until: Annotated[datetime | None, Field(description=(
        "When `code` lapses, with the code only; `await_account`: until when Nora answers, None "
        "once that is over."))] = None
    #: `await_account`: where she can be written to, while the wait lasts.
    reach: list[ReachedAtItem] | None = None
    makes_codes: Annotated[bool | None, Field(description=(
        "`await_account`: whether this Nora gives codes at all, False without the key she makes "
        "them with. None where she did not answer in time, and with it no `account` is told."
        ))] = None
    #: `claim_account`: whose chat the code came from, whatever became of a right one.
    account: ClaimedAccountItem | None = None
    #: Null where nothing was recorded: the id is another operation's, or proof was wanting.
    recorded_at: datetime | None = None
    #: Once an allow was taken back: the asked actions something allows even so, not what or
    #: where. Null when none was, before it is in force, and in a record read back.
    still: list[_ActionName] | None = None
    #: What stands for the subject there now, for the next change. Null in a record read back,
    #: before it is in force, and after changing what the caller manages themselves.
    revision: str | None = None
    #: With `subject_proofs_unconfirmed` alone, which is not recorded either: what the subject
    #: holds, for the caller to ask them which are theirs and send `their_proofs`.
    proofs: list[SubjectProofItem] | None = None
    #: Of a room, a server or a unit: with `unconfirmed`, which is not recorded, for the caller to
    #: say that it is meant; and with the change once it is made. Null in a record read back.
    effects: EffectsItem | None = None


def _to_item(record: ManagementOperation) -> ManagementOperationItem:
    return ManagementOperationItem.model_validate({
        "id": str(record.id),
        "kind": record.kind,
        "subject": record.subject,
        "outcome": record.outcome.value,
        "reason": record.reason,
        "link": record.link,
        "state": record.state,
        "code": record.code,
        "until": record.until,
        "reach": None if record.reach is None else [vars(one) for one in record.reach],
        "makes_codes": record.makes_codes,
        "account": None if record.account is None else vars(record.account),
        "recorded_at": record.recorded_at,
        "still": None if record.still is None else list(record.still),
        "revision": record.revision,
        "proofs": None if record.proofs is None else [
            {"id": p.id, "kind": p.kind, "added_at": p.added_at} for p in record.proofs],
        "effects": effects_item(record.effects),
    })


def _command(body: BaseModel) -> LinkCommand | None:
    """The one link command a request body names, or None for a body of another subject."""
    if not isinstance(body, (
            _OwnAccount, _SeenLink, AwaitAccountOperation, ClaimAccountOperation)):
        return None
    return LinkCommand(**body.model_dump(exclude={"id"}))


def _answered(
    answer: OperationAnswer[ManagementOperation],
) -> OperationAnswer[ManagementOperationItem]:
    payload = _to_item(answer.payload) if answer.payload is not None else None
    return cast("OperationAnswer[ManagementOperationItem]",
                replace(cast("Any", answer), payload=payload))


# Exemption from fresh proof is the explicit act: every other kind here needs it.
_NO_FRESH_PROOF = frozenset({
    END_SESSION, TURN_OFF_RECOGNITION, ACKNOWLEDGE_RECOGNITION, TURN_OFF_SOCIAL_READING, PROFILE})
_KINDS: tuple[tuple[str, type[BaseModel]], ...] = (
    (END_SESSION, EndSessionOperation),
    (TURN_OFF_RECOGNITION, TurnOffRecognitionOperation),
    (TURN_ON_RECOGNITION, TurnOnRecognitionOperation),
    (ACKNOWLEDGE_RECOGNITION, AcknowledgeRecognitionOperation),
    (TURN_OFF_SOCIAL_READING, TurnOffSocialReadingOperation),
    (TURN_ON_SOCIAL_READING, TurnOnSocialReadingOperation),
    (PROFILE, ProfileOperation),
    (LINK_CODE, LinkCodeOperation),
    (LINK, LinkOperation),
    (APPROVE_LINK, ApproveLinkOperation),
    (REFUSE_LINK, RefuseLinkOperation),
    (UNLINK, UnlinkOperation),
    (AWAIT_ACCOUNT, AwaitAccountOperation),
    (CLAIM_ACCOUNT, ClaimAccountOperation),
    (ADD_PROOF, AddProofOperation),
    (REMOVE_PROOF, RemoveProofOperation),
    *GRANT_MODELS,
    *REGISTRY_MODELS,
    *REGISTER_MODELS,
)
_ALL_KINDS = frozenset(kind for kind, _ in _KINDS) - {
    kind for kind, _ in (*GRANT_MODELS, *REGISTRY_MODELS, *REGISTER_MODELS)}


def management_operations_route(
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    statements: StatementRecord,
    fresh_proof_window: timedelta,
    codes: bool = True,
    recognition: RecognitionOperations | None = None,
    social: SocialChoiceOperations | None = None,
    looks: LookOperations | None = None,
    links: PortalLinks | None = None,
    proofs: OwnProofs | None = None,
    grants: GrantOperations | None = None,
    registry: RegistryOperations | None = None,
    registrations: RegisterOperations | None = None,
    issuer: Issuer | None = None,
    clock: Callable[[], datetime] = now_utc,
) -> OperationRoute:
    """Declare `POST /v1/management/operations` and `GET /v1/management/operations/{id}`.
    A kind whose part is not given is unavailable, and without `issuer` no client sign-in ends.
    `codes`: the door sends them."""
    ops = SessionOperations(bindings=bindings, sessions=sessions, issuer=issuer, clock=clock)
    fresh_proof = FreshProof(
        bindings=bindings, sessions=sessions, statements=statements, window=fresh_proof_window,
        codes=codes, clock=clock,
    )

    async def _own(
        caller: Caller, body: Any,
    ) -> OperationAnswer[ManagementOperation]:
        if social is not None and isinstance(
                body, (TurnOffSocialReadingOperation, TurnOnSocialReadingOperation)):
            return await social.submit(caller, kind=body.kind, operation_id=body.id)
        if proofs is not None and isinstance(body, AddProofOperation):
            shown = body.code if body.credential is None else body.credential.model_dump()
            return await proofs.add(
                caller, operation_id=body.id, ceremony=body.subject, answer=shown or "",
                label=body.label)
        if proofs is not None and isinstance(body, RemoveProofOperation):
            return await proofs.remove(caller, operation_id=body.id, proof_id=body.subject)
        return unwired(OperationOutcome.UNAVAILABLE, None, clock())

    async def _submit(request: OperationRequest) -> OperationAnswer[ManagementOperationItem]:
        body = request.payload
        if isinstance(body, EndSessionOperation):
            answer = await ops.end(request.caller, operation_id=body.id, session_id=body.subject)
            answer = replace(answer, ended_own_session=(
                answer.outcome is OperationOutcome.COMPLETE
                and body.subject == request.caller.session_id))
        elif isinstance(body, (TurnOffRecognitionOperation, TurnOnRecognitionOperation,
                               AcknowledgeRecognitionOperation)):
            if recognition is None:
                answer = unwired(OperationOutcome.UNAVAILABLE, None, clock())
            else:
                answer = await recognition.submit(
                    request.caller, kind=body.kind, operation_id=body.id)
        elif isinstance(body, ProfileOperation):
            if looks is None:
                answer = unwired(OperationOutcome.UNAVAILABLE, None, clock())
            else:
                answer = await looks.submit(
                    request.caller, operation_id=body.id, look=Look(**body.look.model_dump()))
        elif (command := _command(body)) is not None:
            if links is None:
                answer = unwired(OperationOutcome.UNAVAILABLE, None, clock())
            else:
                answer = await links.submit(request.caller, operation_id=body.id, command=command)
        elif isinstance(body, (GrantOperation, RetractOperation)):
            answer = (unwired(OperationOutcome.UNAVAILABLE, None, clock()) if grants is None
                      else await grants.submit(request.caller, statement_asked(body)))
        elif isinstance(body, RegistryOperation):
            answer = (unwired(OperationOutcome.UNAVAILABLE, None, clock()) if registry is None
                      else await registry.submit(request.caller, registry_asked(body)))
        elif isinstance(body, RegisterOperation):
            answer = (unwired(OperationOutcome.UNAVAILABLE, None, clock())
                      if registrations is None
                      else await registrations.submit(request.caller, register_asked(body)))
        else:
            answer = await _own(request.caller, body)
        return _answered(answer)

    async def _refused_first(
        request: OperationRequest,
    ) -> OperationAnswer[ManagementOperationItem] | None:
        body = request.payload
        if registry is not None and isinstance(body, RegistryOperation):
            first = await registry.refused_first(request.caller, registry_asked(body))
            return None if first is None else _answered(first)
        if registrations is not None and isinstance(body, RegisterOperation):
            first = await registrations.refused_first(request.caller, register_asked(body))
            return None if first is None else _answered(first)
        if grants is None or not isinstance(body, (GrantOperation, RetractOperation)):
            return None
        refused = await grants.refused_first(request.caller, statement_asked(body))
        return None if refused is None else _answered(refused)

    async def _get(request: ReadRequest) -> Read[ManagementOperationItem]:
        if request.item_id is None:
            raise ValueError("a management operation read needs its id")
        read = await ops.get(request.caller, operation_id=request.item_id, kinds=_ALL_KINDS)
        if links is not None:
            read = await links.settled_read(request.caller, read)
        if read.outcome is ReadOutcome.NOTHING_FOUND and grants is not None:
            # The same journal: an id is held by one kind, whichever reads it.
            read = await grants.get(request.caller, operation_id=request.item_id)
        if read.outcome is ReadOutcome.NOTHING_FOUND and registry is not None:
            read = await registry.get(request.caller, operation_id=request.item_id)
        if read.outcome is ReadOutcome.NOTHING_FOUND and registrations is not None:
            read = await registrations.get(request.caller, operation_id=request.item_id)
        payload = _to_item(read.payload) if read.payload is not None else None
        return cast("Read[ManagementOperationItem]", replace(cast("Any", read), payload=payload))

    return OperationRoute(
        contract=ContractName.MANAGEMENT,
        stable_name="management_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=tuple(
            OperationKindSpec(kind, model, fresh_proof=kind not in _NO_FRESH_PROOF,
                              refused_first=_refused_first)
            for kind, model in _KINDS
        ),
        result_type=ManagementOperationItem,
        submit_handler=_submit,
        get_handler=_get,
        fresh_proof=fresh_proof.missing_step,
    )
