"""Linking and unlinking a signed-in person's own accounts through Nora's API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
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
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
)
from nora.domain.identity import Identifier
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
    SESSION_ISSUER,
    active_canonical_person,
    list_own_sessions,
    session_account,
)
from nora.people.app.first_account import UnreadError, Wait
from nora.people.app.fresh_proof import proved_again
from nora.people.app.holder_link import HolderLinkService, HolderProof
from nora.people.app.link_publication import LinkPublicationService
from nora.people.app.session_operations import (
    LINK,
    REASONS,
    ManagementOperation,
    ManagementRejection,
    ReachedAt,
    answer,
    final_record,
    from_record,
    journal_id,
    link_id,
)
from nora.people.domain.first_account import ClaimedFrom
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
UNLINK = "unlink"
AWAIT_ACCOUNT = "await_account"
CLAIM_ACCOUNT = "claim_account"
LINK_KINDS = frozenset({
    LINK_CODE, LINK, APPROVE_LINK, REFUSE_LINK, UNLINK, AWAIT_ACCOUNT, CLAIM_ACCOUNT})

_STEP = "link"
#: How long an answer is held for the running Nora to say where she is written to: a little more
#: than she takes at most.
_LOOK_SECONDS, _LOOKS = 0.25, 20
_OPEN = frozenset({LinkState.PENDING, LinkState.COMMITTING, LinkState.COMMITTED})

#: Why the asking session cannot give an account's side of a link.
UnlinkableReason = Literal[
    "account_not_linkable", "linking_not_set_up", "account_not_proved", "second_factor_needed"]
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
    subject: str = ""
    code: str = field(default="", repr=False)
    revision: str = ""
    #: Of a claim: whether the person saw whose account it is and confirmed it. No part of what
    #: is recorded, for only a confirmed one is.
    confirmed: bool = False


def _snapshot(actor: str, operation_id: UUID, command: LinkCommand) -> dict[str, str]:
    """What the operation is, as recorded: the code is told apart by its hash alone."""
    said = {"code": code_digest(command.code) if command.code else "",
            "subject": command.subject, "revision": command.revision}
    return {"actor": actor, "id": str(operation_id),
            **{name: value for name, value in said.items() if value}}


@dataclass(frozen=True)
class _Standing:
    """What the asking session proves: the account it was opened with, and when its proofs were
    made. Whether they are recent enough is the door's fresh proof to say."""

    person_id: str
    #: Whether they manage access anywhere.
    manages: bool
    #: The person's bound accounts, by id.
    own: Mapping[str, ManagedAccount]
    account: ManagedAccount | None
    proved_at: datetime
    second_factor_at: datetime | None


@dataclass(frozen=True)
class _Ended:
    """How one operation ended; all but its outcome and detail are in no record of it."""

    outcome: OperationOutcome
    detail: str = ""
    code: str | None = field(default=None, repr=False)
    until: datetime | None = None
    account: ClaimedFrom | None = None

    def shown_on(self, found: ManagementOperation) -> ManagementOperation:
        return replace(found, code=self.code, until=self.until, account=self.account)


def _holding(
    accounts: Collection[ManagedAccount], identifier: Identifier,
) -> ManagedAccount | None:
    return next((held for held in accounts if identifier in held.identifiers), None)


def _rejected(reason: ManagementRejection) -> _Ended:
    return _Ended(OperationOutcome.REJECTED, reason)


#: The link service's refusals in the contract's words; any other is `stale_revision`.
_REFUSALS: dict[str, ManagementRejection] = {
    "no-such-code": "no_such_code", "own-code": "own_code", "not-a-party": "no_such_link",
    "unknown-request": "no_such_link", "second-factor-needed": "second_factor_needed",
    "codes-not-set-up": "linking_not_set_up", "account-brought-in": "account_brought_in",
    "not-waiting": "not_waiting", "account-taken": "account_taken", "account-held": "account_held",
    "account-restricted": "account_restricted", "account-unconfirmed": "account_unconfirmed",
    "account-unproven": "account_unproven",
    "not-allowed": "not_allowed",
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


def _without_codes(found: ManagementOperation) -> ManagementOperation:
    """A wait refused for want of a key says so for all that ask."""
    none = found.kind == AWAIT_ACCOUNT and found.reason == "linking_not_set_up"
    return replace(found, makes_codes=False) if none else found


class PortalLinks:
    """A signed-in person's own link requests, and the operations on them. The link service
    decides; this says what the session proves and keeps each operation's record."""

    def __init__(
        self, *, bindings: BindingStore, sessions: SessionAuthority, links: LinkRequestStore,
        publication: LinkPublicationService, service: HolderLinkService,
        reach: Sequence[str] = (), clock: Callable[[], datetime] = _now_utc,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """`reach`: the platforms on which Nora is written to in private, by the settings."""
        self._reach = tuple(ReachedAt(platform) for platform in reach)
        self._sleep = sleep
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
            people = {owner for link in requests for owner in link.owners.values()}
            held = await self._bindings.bound_accounts(people) if requests else ()
            standing = await self._standing(caller, caller.person_id, held)
            if standing is None:
                return None
            found = [self._own_link(link, standing, held) for link in requests]
            verdict, _ = await active_canonical_person(self._bindings, caller.person_id)
        except Exception as exc:  # noqa: BLE001 — unknown, never empty
            log.error("links unavailable: error=%s", type(exc).__name__)
            return None
        if verdict is not Verdict.ALLOWED:
            return None
        return tuple(link for link in found if link is not None)

    def _own_link(
        self, link: PendingLink, standing: _Standing, held: Collection[ManagedAccount],
    ) -> OwnLink | None:
        finishing = link.state is LinkState.COMMITTING
        sides: dict[LinkRole, OwnLinkSide] = {}
        for role, side in SIDE_OF.items():
            account = _holding(held, link.pair.account(side))
            owner = link.owners[side]
            if account is None or (account.person_id != owner and not finishing):
                return None
            sides[role] = OwnLinkSide(
                shown_account(account.platform, account.label, account.identifiers),
                yours=owner == standing.person_id, approved=side in link.approved)
        survivor = next(side for side in LinkSide if link.owners[side] == link.surviving_person)
        return OwnLink(
            id=link.request_id, revision=link.effect_id, asked=sides["asked"],
            brought=sides["brought"], survivor=ROLE_OF[survivor],
            finishing=finishing, opened_at=link.created_at, until=link.expires_at)

    async def account_acts(
        self, caller: Caller, accounts: Collection[ManagedAccount],
    ) -> dict[str, AccountActs] | None:
        """What the asking session may do with each of `accounts`, the caller's own; None when
        that cannot be read."""
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return None
        try:
            standing = await self._standing(caller, caller.person_id, accounts)
            if standing is None:
                return None
            unlinked_by = await self._unlinks(standing, standing.own.keys())
            acts: dict[str, AccountActs] = {}
            for account in accounts:
                may: list[AccountAct] = []
                proof = self._link_proof(standing, account)
                reason = proof if isinstance(proof, str) else None
                if reason is None:
                    may.append("link")
                if account.account_id in unlinked_by:
                    may.append("unlink")
                acts[account.account_id] = AccountActs(tuple(may), reason)
            return acts
        except Exception as exc:  # noqa: BLE001 — unknown, never «nothing»
            log.error("account acts unavailable: error=%s", type(exc).__name__)
            return None

    async def _standing(
        self, caller: Caller, person_id: str, held: Collection[ManagedAccount],
    ) -> _Standing | None:
        """What the session proves, a client sign-in nothing; None when it cannot be read."""
        session_id = caller.session_id
        own = {a.account_id: a for a in held if a.person_id == person_id}
        manages = bool(await self._publication.managers(frozenset({person_id})))
        if session_id is None:
            return _Standing(person_id, manages, own, account=None, proved_at=self._clock(),
                             second_factor_at=None)
        listed, live = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions)
        if listed.status is not OutcomeStatus.COMPLETE or live is None:
            return None
        session = next(item for item in live if item.session_id == session_id)
        proofs = (*session.proofs, *await proved_again(self._bindings, session_id))
        return _Standing(
            person_id, manages, own,
            account=await session_account(self._bindings, session_id=session_id, own=own),
            proved_at=max((p.completed_at for p in proofs), default=session.authenticated_at),
            second_factor_at=max((p.completed_at for p in proofs if p.second_factor),
                                 default=None))

    def _link_proof(
        self, standing: _Standing, account: ManagedAccount,
    ) -> HolderProof | UnlinkableReason:
        """The proof to ask for a code for `account` or bring one from it, or why not."""
        proof = self._side_proof(standing, account)
        if self._service.codes is None and proof != "account_not_linkable":
            return "linking_not_set_up"
        return proof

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

    async def _unlinks(
        self, standing: _Standing, asked: Collection[str],
    ) -> dict[str, str | None]:
        """Which `asked` accounts the session's own may unlink: itself and what a link brought."""
        if standing.account is None:  # a passkey proves no account
            return {}
        proved = standing.account.account_id
        others = [account_id for account_id in asked if account_id != proved]
        joined = await self._service.unlinks(proved, others) if others else {}
        return {**({proved: None} if proved in asked else {}), **joined}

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
            standing = await self._standing(
                caller, actor, await self._bindings.bound_accounts((actor,)))
            if standing is None:
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            asks_whose = command.kind == CLAIM_ACCOUNT and not command.confirmed
            async with self._bindings.mutation():  # one submission of an identity is ever new
                recorded = await self._bindings.operation(pending.operation_id)
                if recorded is None and not asks_whose:
                    written = await self._bindings.record_operation(pending)
                    if written.status is not OutcomeStatus.COMPLETE:
                        return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        except Exception as exc:  # noqa: BLE001 — nothing was changed
            log.error("link operation not attempted: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if recorded is not None:
            return await self._replay(recorded, pending, operation_id, command, observed_at)
        if asks_whose:
            return await self._whose(standing, pending, operation_id, command, observed_at)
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
        try:
            found = await self.settled(recorded.snapshot["actor"], from_record(recorded))
            if (found.kind in (AWAIT_ACCOUNT, CLAIM_ACCOUNT)
                    and found.outcome is OperationOutcome.COMPLETE):
                found = await self._first_shown(
                    recorded.snapshot["actor"], found, recorded.operation_id, command)
            if (found.kind == LINK_CODE and found.outcome is OperationOutcome.COMPLETE
                    and self._service.codes is not None):
                made = await self._service.codes.made(asked_by=recorded.operation_id)
                if made is not None:
                    found = replace(found, code=made[0], until=made[1])
            found = _without_codes(found)
        except Exception as exc:  # noqa: BLE001 — asked again, it may be readable
            log.error("link operation not read again: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        return answer(found.outcome, found, observed_at)

    async def settled_read(
        self, caller: Caller, read: Read[ManagementOperation],
    ) -> Read[ManagementOperation]:
        """One of the caller's operations as read back, with what became of it since."""
        if read.payload is None or caller.person_id is None:
            return read
        try:
            return replace(read, payload=await self.settled(caller.person_id, read.payload))
        except Exception as exc:  # noqa: BLE001 — what is recorded may be out of date
            log.error("link operation not settled: error=%s", type(exc).__name__)
            return replace(read, outcome=ReadOutcome.UNAVAILABLE, payload=None,
                           failed_sources=(read.source,), complete=False)

    async def settled(self, actor: str, found: ManagementOperation) -> ManagementOperation:
        """What became of an operation recorded as incomplete: Nora may have finished it since,
        or the request lapsed and nobody will. Raises when that cannot be read."""
        if (found.kind == CLAIM_ACCOUNT and found.outcome is OperationOutcome.UNCERTAIN
                and await self._bindings.operation(f"{journal_id(actor, found.id)}:claim")):
            return replace(found, outcome=OperationOutcome.COMPLETE)
        if found.outcome is not OperationOutcome.INCOMPLETE:
            return found
        if found.kind == APPROVE_LINK:
            link = await self._links.get(found.subject or "")
            state = LinkState.CANCELLED if link is None else link.expire(self._clock()).state
            if state is LinkState.COMMITTED:
                return replace(found, outcome=OperationOutcome.COMPLETE, state="linked")
            if state is LinkState.COMMITTING or (link is not None and link.expire(
                    self._clock()).ready):
                return found
            return replace(found, outcome=OperationOutcome.REJECTED, reason=(
                "link_lapsed" if state is LinkState.EXPIRED else "no_such_link"))
        if found.kind == UNLINK:
            done = await self._bindings.operation(f"{journal_id(actor, found.id)}:unlink")
            if done is not None and done.state is OperationJournalState.COMPLETE:
                return replace(found, outcome=OperationOutcome(done.outcome))
        return found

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
        shown = ended.shown_on(from_record(final))
        if shown.kind == AWAIT_ACCOUNT and shown.until is not None:
            shown = await self._with_where(shown, pending.operation_id, looks=_LOOKS)
        return answer(ended.outcome, _without_codes(shown), observed_at)

    async def _with_where(
        self, found: ManagementOperation, record_id: str, *, looks: int = 1,
    ) -> ManagementOperation:
        """With where she is written to by her own answer; before it, the platforms alone."""
        first, told = self._service.first, None
        try:
            for look in range(looks):
                if look:
                    await self._sleep(_LOOK_SECONDS)
                told = None if first is None else await first.where(asked_by=record_id)
                if told is not None:
                    return replace(found, makes_codes=True, reach=tuple(
                        ReachedAt(platform, account) for platform, account in told.items()))
        except Exception as exc:  # noqa: BLE001 — the wait stands, and this is unknown
            log.error("where Nora is written to is unread: error=%s", type(exc).__name__)
        return replace(found, reach=self._reach)

    async def _whose(
        self, standing: _Standing, pending: OperationRecord, operation_id: UUID,
        command: LinkCommand, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        """Whose a code is, before it counts: never recorded, so its id is free to confirm."""
        try:
            ended = await self._on_first_account(standing, pending.operation_id, command)
        except Exception as exc:  # noqa: BLE001 — nothing was changed
            log.error("claim code not looked up: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        return answer(ended.outcome, ended.shown_on(ManagementOperation(
            operation_id, command.kind, None, ended.outcome,
            REASONS.get(ended.detail))), observed_at)

    async def _first_shown(
        self, actor: str, found: ManagementOperation, record_id: str, command: LinkCommand,
    ) -> ManagementOperation:
        """What an operation that ended well showed, for whoever sends it again."""
        first = self._service.first
        if first is None:
            return found
        if found.kind == CLAIM_ACCOUNT:
            again = await first.claim(
                actor, command.code, operation_id=f"{record_id}:claim", confirmed=True)
            return replace(found, account=again.account)
        wait = await first.wait(actor, asked_by=record_id)
        if not isinstance(wait, Wait) or not await first.answers(wait):
            return found
        return await self._with_where(replace(found, until=wait.until), record_id)

    async def _carry_out(
        self, standing: _Standing, record_id: str, command: LinkCommand,
    ) -> _Ended:
        if command.kind in (AWAIT_ACCOUNT, CLAIM_ACCOUNT):
            return await self._on_first_account(standing, record_id, command)
        if command.kind in (LINK_CODE, LINK, UNLINK):
            account = standing.own.get(command.subject)
            if account is None:
                return _rejected("no_such_account")
            if command.kind == UNLINK:
                return await self._unlink(standing, record_id, account)
            proof = self._link_proof(standing, account)
            if isinstance(proof, str):
                return _rejected(proof)
            if command.kind == LINK_CODE:
                if self._service.codes is None:
                    return _rejected("linking_not_set_up")
                code, until = await self._service.codes.make(account, asked_by=record_id)
                return _Ended(OperationOutcome.COMPLETE, code=code, until=until)
            opened = await self._service.link_with_code(
                proof, code=command.code, request_id=link_id(record_id))
            return (_ended(opened) if isinstance(opened, Outcome)
                    else _Ended(OperationOutcome.COMPLETE))
        return await self._on_request(standing, record_id, command)

    async def _unlink(
        self, standing: _Standing, record_id: str, account: ManagedAccount,
    ) -> _Ended:
        may = await self._unlinks(standing, (account.account_id,))
        if account.account_id not in may or standing.account is None:
            return _rejected("account_not_proved")
        proof = HolderProof(exact_identifier(standing.account), standing.person_id, SESSION_ISSUER,
                            ConsentSurface.PORTAL_SIGN_IN, standing.proved_at)
        return _ended(await self._service.unlink_account(
            proof, operation_id=f"{record_id}:unlink", account=account,
            brought_by=may[account.account_id]))

    async def _on_first_account(
        self, standing: _Standing, record_id: str, command: LinkCommand,
    ) -> _Ended:
        """Wait for the caller's first account, or take the code its chat was given."""
        if not standing.manages:
            return _rejected("not_allowed")
        first = self._service.first
        if first is None:
            return _rejected("linking_not_set_up")
        try:  # who manages has given the door a strong proof
            if command.kind == AWAIT_ACCOUNT:
                wait = await first.wait(standing.person_id, asked_by=record_id)
                return (_Ended(OperationOutcome.COMPLETE, until=wait.until)
                        if isinstance(wait, Wait) else _ended(wait))
            claimed = await first.claim(
                standing.person_id, command.code, operation_id=f"{record_id}:claim",
                confirmed=command.confirmed)
        except UnreadError:
            return _Ended(OperationOutcome.UNAVAILABLE)
        return replace(_ended(claimed.outcome), account=claimed.account)

    async def _on_request(
        self, standing: _Standing, record_id: str, command: LinkCommand,
    ) -> _Ended:
        """Approve or refuse one of the caller's own open requests."""
        link = await self._links.get(command.subject)
        side = None if link is None else next(
            (s for s in LinkSide if link.owners[s] == standing.person_id), None)
        if link is None or side is None or link.expire(self._clock()).state not in _OPEN:
            return _rejected("no_such_link")
        account = _holding(standing.own.values(), link.pair.account(side))
        if account is None:
            return _rejected("no_such_link")
        proof = self._side_proof(standing, account)
        if isinstance(proof, str):
            return _rejected(proof)
        proof = replace(proof, account=link.pair.account(side))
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
                # Recorded, and Nora carries it out without the holder while it stands.
                return _Ended(OperationOutcome.INCOMPLETE)
        return ended
