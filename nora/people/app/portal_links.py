"""Linking and unlinking a signed-in person's own accounts through Nora's API."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from nora.domain.account_linking import (
    LINKABLE_PLATFORMS,
    ConsentSurface,
    LinkState,
    PendingLink,
)
from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome
from nora.domain.managed import (
    ManagedAccount,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    Verdict,
)
from nora.domain.managed_ports import BindingStore, LinkRequestStore
from nora.domain.management import LinkSide
from nora.people.app.authentication import (
    active_canonical_person,
    list_own_sessions,
    session_account,
)
from nora.people.app.holder_link import HolderLinkService, HolderProof
from nora.people.app.link_publication import LinkPublicationService
from nora.people.app.managed_ops import bound_records
from nora.people.app.session_operations import (
    LINK,
    ManagementOperation,
    ManagementRejection,
    answer,
    final_record,
    from_record,
    journal_id,
    link_id,
)
from nora.people.app.sign_in import SESSION_ISSUER
from nora.people.domain.links import (
    ROLE_OF,
    SIDE_OF,
    LinkRole,
    OwnLink,
    OwnLinkSide,
    code_digest,
    exact_identifier,
    shown_account,
)
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.portal_links")

LINK_CODE = "link_code"
APPROVE_LINK = "approve_link"
REFUSE_LINK = "refuse_link"
CHOOSE_SURVIVOR = "choose_survivor"
UNLINK = "unlink"
LINK_KINDS = frozenset(
    {LINK_CODE, LINK, APPROVE_LINK, REFUSE_LINK, CHOOSE_SURVIVOR, UNLINK})

_STEP = "link"
_OPEN = frozenset({LinkState.PENDING, LinkState.COMMITTING, LinkState.COMMITTED})

#: Why the asking session cannot give an account's side of a link.
UnlinkableReason = Literal["account_not_linkable", "account_not_proved", "second_factor_needed"]
#: What the asking session may do with one of the person's accounts, given fresh proof.
AccountAct = Literal["link", "unlink"]


@dataclass(frozen=True)
class AccountActs:
    """What the asking session may do with one account and, where it cannot link it, why."""

    can: tuple[AccountAct, ...] = ()
    reason: UnlinkableReason | None = "account_not_proved"


@dataclass(frozen=True)
class LinkCommand:
    """One link operation as the caller sent it."""

    kind: str
    subject: str
    code: str = field(default="", repr=False)
    revision: str = ""
    survivor: LinkRole | None = None


def _snapshot(actor: str, operation_id: UUID, command: LinkCommand) -> dict[str, str]:
    """What the operation is, as recorded: the code is told apart by its hash alone."""
    said = {"code": code_digest(command.code) if command.code else "",
            "revision": command.revision, "survivor": command.survivor or ""}
    return {"actor": actor, "id": str(operation_id), "subject": command.subject,
            **{name: value for name, value in said.items() if value}}


@dataclass(frozen=True)
class _Standing:
    """What the asking session proves: the account it was opened with, and when its proofs were
    made. Whether they are recent enough is the door's fresh proof to say."""

    person_id: str
    manages: bool
    account: ManagedAccount | None
    proved_at: datetime
    second_factor_at: datetime | None


@dataclass(frozen=True)
class _Ended:
    """How one operation ended; `code` and `until` are in no record of it."""

    outcome: OperationOutcome
    detail: str = ""
    code: str | None = field(default=None, repr=False)
    until: datetime | None = None


def _rejected(reason: ManagementRejection) -> _Ended:
    return _Ended(OperationOutcome.REJECTED, reason)


#: The link service's refusals in the contract's words; any other is `stale_revision`.
_REFUSALS: dict[str, ManagementRejection] = {
    "no-such-code": "no_such_code", "own-code": "own_code", "not-a-party": "no_such_link",
    "unknown-request": "no_such_link", "second-factor-needed": "second_factor_needed",
    "administrator-survives": "survivor_not_allowed",
}


def _ended(outcome: Outcome) -> _Ended:
    if outcome.status is OutcomeStatus.COMPLETE:
        return _Ended(OperationOutcome.COMPLETE)
    if outcome.status is OutcomeStatus.DENIED:
        return _rejected(_REFUSALS.get(outcome.detail, "stale_revision"))
    if outcome.status is OutcomeStatus.INCOMPLETE:
        return _Ended(OperationOutcome.INCOMPLETE)
    return _Ended(OperationOutcome.UNAVAILABLE)


def _now_utc() -> datetime:
    return datetime.now(UTC)


class PortalLinks:
    """A signed-in person's own link requests, and the operations on them. The link service
    decides; this says what the session proves and keeps each operation's record."""

    def __init__(
        self, *, bindings: BindingStore, sessions: SessionAuthority, links: LinkRequestStore,
        publication: LinkPublicationService, service: HolderLinkService,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._sessions = sessions
        self._links = links
        self._publication = publication
        self._service = service
        self._clock = clock

    async def open_links(self, caller: Caller) -> tuple[OwnLink, ...] | None:
        """The caller's open requests, oldest first; None when they cannot be read. One whose
        account changed hands since is gone: it can no longer be carried out."""
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return None
        try:
            requests = await self._links.open_for(caller.person_id, now=self._clock())
            standing = await self._standing(caller, caller.person_id) if requests else None
            if requests and standing is None:
                return None
            found = [await self._own_link(link, standing) for link in requests if standing]
            verdict, _ = await active_canonical_person(self._bindings, caller.person_id)
        except Exception as exc:  # noqa: BLE001 — unknown, never empty
            log.error("links unavailable: error=%s", type(exc).__name__)
            return None
        if verdict is not Verdict.ALLOWED:
            return None
        return tuple(link for link in found if link is not None)

    async def _own_link(self, link: PendingLink, standing: _Standing) -> OwnLink | None:
        finishing = link.state is LinkState.COMMITTING
        survivors: tuple[LinkSide, ...] = ()
        sides: dict[LinkRole, OwnLinkSide] = {}
        for role, side in SIDE_OF.items():
            account = await self._bindings.record_for(account=link.pair.account(side))
            owner = link.owners[side]
            if account is None or (account.person_id != owner and not finishing):
                return None
            sides[role] = OwnLinkSide(
                shown_account(account.platform, account.label, account.identifiers),
                yours=owner == standing.person_id, approved=side in link.approved)
            if (owner == standing.person_id and not finishing
                    and isinstance(self._side_proof(standing, account), HolderProof)):
                survivors = await self._service.survivors(link)
        survivor = next(side for side in LinkSide if link.owners[side] == link.surviving_person)
        return OwnLink(
            id=link.request_id, revision=link.effect_id, asked=sides["asked"],
            brought=sides["brought"], survivor=ROLE_OF[survivor],
            survivors=tuple(role for role, side in SIDE_OF.items() if side in survivors),
            finishing=finishing,
            opened_at=link.created_at, until=link.expires_at)

    async def account_acts(self, caller: Caller) -> dict[str, AccountActs] | None:
        """What the asking session may do with each of the caller's accounts; None when that
        cannot be read."""
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return None
        try:
            standing = await self._standing(caller, caller.person_id)
            if standing is None:
                return None
            acts: dict[str, AccountActs] = {}
            for account in (await bound_records(self._bindings, caller.person_id)).values():
                may: list[AccountAct] = []
                proof = self._side_proof(standing, account)
                reason = proof if isinstance(proof, str) else None
                if reason is None:
                    may.append("link")
                if (await self._unlink_right(standing, account))[0]:
                    may.append("unlink")
                acts[account.account_id] = AccountActs(tuple(may), reason)
            return acts
        except Exception as exc:  # noqa: BLE001 — unknown, never «nothing»
            log.error("account acts unavailable: error=%s", type(exc).__name__)
            return None

    async def _standing(self, caller: Caller, person_id: str) -> _Standing | None:
        """None when the session cannot be read. A client sign-in proves nothing."""
        session_id = caller.session_id
        if session_id is None:
            return _Standing(person_id, manages=False, account=None, proved_at=self._clock(),
                             second_factor_at=None)
        listed, live = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions)
        if listed.status is not OutcomeStatus.COMPLETE or live is None:
            return None
        session = next(item for item in live if item.session_id == session_id)
        proofs = session.proofs
        return _Standing(
            person_id,
            manages=bool(await self._publication.managers(frozenset({person_id}))),
            account=await session_account(
                self._bindings, issuer=SESSION_ISSUER, session_id=session_id,
                person_id=person_id),
            proved_at=max((p.completed_at for p in proofs), default=session.authenticated_at),
            second_factor_at=max((p.completed_at for p in proofs if p.second_factor),
                                 default=None))

    def _side_proof(
        self, standing: _Standing, account: ManagedAccount,
    ) -> HolderProof | UnlinkableReason:
        """The proof that the asking session gives a link's side for `account`, or why not."""
        if account.platform not in LINKABLE_PLATFORMS:
            return "account_not_linkable"
        if standing.manages:
            if standing.second_factor_at is None:
                return "second_factor_needed"
            surface, proved_at = ConsentSurface.PORTAL_SECOND_FACTOR, standing.second_factor_at
        elif standing.account is not None and standing.account.account_id == account.account_id:
            surface, proved_at = ConsentSurface.PORTAL_SIGN_IN, standing.proved_at
        else:
            return "account_not_proved"
        # A clock a little ahead of ours must not date a proof after the approval it is for.
        return HolderProof(exact_identifier(account), standing.person_id, SESSION_ISSUER, surface,
                           min(proved_at, self._clock()))

    async def _unlink_right(
        self, standing: _Standing, account: ManagedAccount,
    ) -> tuple[bool, str | None]:
        """Whether the session's own account may unlink `account`, and by which link if another."""
        if standing.account is None:  # a passkey proves no account
            return False, None
        if standing.account.account_id == account.account_id:
            return True, None
        brought_by = await self._service.unlinks(
            standing.account.account_id, account.account_id)
        return brought_by is not None, brought_by

    async def submit(
        self, caller: Caller, *, operation_id: UUID, command: LinkCommand,
    ) -> OperationAnswer[ManagementOperation]:
        """Carry out one link operation of the caller's and record how it ended. The door has
        already asked for fresh proof."""
        observed_at = self._clock()
        if (caller.kind is not CallerKind.PERSON or caller.person_id is None
                or caller.session_id is None):
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        actor = caller.person_id
        pending = OperationRecord(
            journal_id(actor, operation_id), command.kind, OperationJournalState.PENDING,
            MappingProxyType({_STEP: "pending"}),
            snapshot=MappingProxyType(_snapshot(actor, operation_id, command)))
        try:
            standing = await self._standing(caller, actor)
            if standing is None:
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            async with self._bindings.mutation():  # one submission of an identity is ever new
                recorded = await self._bindings.operation(pending.operation_id)
                if recorded is None:
                    written = await self._bindings.record_operation(pending)
                    if written.status is not OutcomeStatus.COMPLETE:
                        return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        except Exception as exc:  # noqa: BLE001 — nothing was changed
            log.error("link operation not attempted: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if recorded is not None:
            return await self._replay(recorded, pending, operation_id, command, observed_at)
        try:
            ended = await self._carry_out(standing, pending.operation_id, command)
        except Exception as exc:  # noqa: BLE001 — how far it came is unknown
            log.error("link operation not finished: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNCERTAIN, None, observed_at)
        return await self._recorded(pending, ended, observed_at)

    async def _replay(
        self, recorded: OperationRecord, pending: OperationRecord, operation_id: UUID,
        command: LinkCommand, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        if recorded.kind != command.kind or dict(recorded.snapshot) != dict(pending.snapshot):
            return answer(OperationOutcome.REJECTED, ManagementOperation(
                operation_id, command.kind, command.subject, OperationOutcome.REJECTED,
                "operation_conflict"), observed_at)
        found = from_record(recorded)
        if found.kind == LINK_CODE and found.outcome is OperationOutcome.COMPLETE:
            try:
                made = await self._service.issued_code(asked_by=recorded.operation_id)
            except Exception as exc:  # noqa: BLE001 — asked again, it may be readable
                log.error("link code not read again: error=%s", type(exc).__name__)
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            if made is not None:
                found = replace(found, code=made[0], until=made[1])
        return answer(found.outcome, found, observed_at)

    async def _recorded(
        self, pending: OperationRecord, ended: _Ended, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        final = final_record(pending, ended.outcome, ended.detail, step=_STEP)
        try:
            written = await self._bindings.update_operation(final)
        except Exception as exc:  # noqa: BLE001 — the effect stands; the record cannot say so
            log.error("link operation record not finished: error=%s", type(exc).__name__)
            written = None
        if written is None or written.status is not OutcomeStatus.COMPLETE:
            return answer(OperationOutcome.UNCERTAIN, None, observed_at)
        shown = replace(from_record(final), code=ended.code, until=ended.until)
        return answer(ended.outcome, shown, observed_at)

    async def _carry_out(
        self, standing: _Standing, record_id: str, command: LinkCommand,
    ) -> _Ended:
        if command.kind in (LINK_CODE, LINK, UNLINK):
            own = await bound_records(self._bindings, standing.person_id)
            account = own.get(command.subject)
            if account is None:
                return _rejected("no_such_account")
            if command.kind == UNLINK:
                return await self._unlink(standing, record_id, account)
            proof = self._side_proof(standing, account)
            if isinstance(proof, str):
                return _rejected(proof)
            if command.kind == LINK_CODE:
                code, until = await self._service.issue_code(account, asked_by=record_id)
                return _Ended(OperationOutcome.COMPLETE, code=code, until=until)
            opened = await self._service.link_with_code(
                proof, code=command.code, request_id=link_id(record_id))
            return (_ended(opened) if isinstance(opened, Outcome)
                    else _Ended(OperationOutcome.COMPLETE))
        return await self._on_request(standing, record_id, command)

    async def _unlink(
        self, standing: _Standing, record_id: str, account: ManagedAccount,
    ) -> _Ended:
        may, brought_by = await self._unlink_right(standing, account)
        if not may or standing.account is None:
            return _rejected("account_not_proved")
        proof = HolderProof(exact_identifier(standing.account), standing.person_id, SESSION_ISSUER,
                            ConsentSurface.PORTAL_SIGN_IN, standing.proved_at)
        return _ended(await self._service.unlink_account(
            proof, operation_id=f"{record_id}:unlink", account=account, brought_by=brought_by))

    async def _on_request(
        self, standing: _Standing, record_id: str, command: LinkCommand,
    ) -> _Ended:
        """Approve, refuse or choose the survivor, on one of the caller's own open requests."""
        link = await self._links.get(command.subject)
        side = None if link is None else next(
            (s for s in LinkSide if link.owners[s] == standing.person_id), None)
        if link is None or side is None or link.expire(self._clock()).state not in _OPEN:
            return _rejected("no_such_link")
        account = await self._bindings.record_for(account=link.pair.account(side))
        if account is None or account.person_id != standing.person_id:
            return _rejected("no_such_link")
        proof = self._side_proof(standing, account)
        if isinstance(proof, str):
            return _rejected(proof)
        proof = replace(proof, account=link.pair.account(side))
        if command.kind == CHOOSE_SURVIVOR:
            if command.survivor is None:
                raise ValueError("choosing a survivor names one")
            return _ended(await self._service.choose_survivor(
                proof, request_id=link.request_id, effect_id=command.revision,
                side=SIDE_OF[command.survivor]))
        result = await self._service.decide_shown(
            proof, operation_id=record_id, request_id=link.request_id,
            effect_id=command.revision, approve=command.kind == APPROVE_LINK)
        ended = _ended(result.outcome)
        if command.kind != APPROVE_LINK:
            return ended
        if ended.outcome is OperationOutcome.COMPLETE:
            return replace(
                ended, detail="linked" if result.state is LinkState.COMMITTED else "waiting")
        if ended.outcome is OperationOutcome.UNAVAILABLE:
            now = await self._links.get(link.request_id)
            if now is not None and side in now.approved:
                # Recorded, and the rest is taken up again without the holder.
                return _Ended(OperationOutcome.INCOMPLETE)
        return ended
