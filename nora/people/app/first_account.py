"""A first account, claimed by writing to Nora: `docs/design/identity/linking.md`.

The person waits in the portal, their chat is given a code, and the code typed there brings the
account to them. Waits, codes and claims are records of people's operation journal, as link codes
are, and one lock takes every change of them in turn. A claim code and a link code are records of
different kinds, so neither is ever found as the other."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from nora.domain.access_contract import Effect, Identity, SourceKind
from nora.domain.first_account import (
    CLAIM_FIRST_ACCOUNT,
    FIRST_ACCOUNT_WAIT,
    PrivateChat,
    holds_chat,
    where_id,
)
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedError,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    complete,
    denied,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.people.app.link_publication import LinkPublicationService
from nora.people.app.managed_ops import MEMBER_BY_HAND, _ident_from, _ident_snapshot
from nora.people.domain.first_account import (
    ClaimedFrom,
    OfferedCode,
    claimed_from,
    plain_name,
)
from nora.people.domain.links import code_digest, code_for
from nora.people.domain.statement_record import StatementRecord

#: A wait ends with this many wrong codes.
WRONG_CODES = 5

_CODE, _WHERE = "claim_code_issued", "first_account_where"
_BY_ITSELF = "observe_account"
#: Memberships that no member list gave.
_BY_SOMEBODY = frozenset({MEMBER_BY_HAND, "registration"})

#: Whether the person turned recognition or the reading of their social accounts off.
SaidNo = Callable[[str], Awaitable[bool]]
#: Whether this chat, or its account's holder under these ids, has private words with Nora on
#: record that are none of the claimer's own ids, the last argument.
Talked = Callable[[PrivateChat, Collection[str], Collection[str]], Awaitable[bool]]
#: By platform, what a person needs to open a private chat with Nora; None where that cannot be
#: told now.
Where = Mapping[str, str | None]


class UnreadError(Exception):
    """Something the claim depends on could not be read: unknown, never «no»."""


@dataclass(frozen=True)
class FirstAccountChecks:
    """What tells whether an account is still nobody's, beside its binding."""

    statements: StatementRecord
    said_no: SaidNo
    talked: Talked


@dataclass(frozen=True)
class Wait:
    """One person's wait for their first account."""

    record: OperationRecord

    @property
    def person_id(self) -> str:
        return str(self.record.snapshot["person_id"])

    @property
    def until(self) -> datetime:
        return datetime.fromisoformat(self.record.snapshot["until"])

    @property
    def wrong(self) -> int:
        return int(self.record.detail or 0)

    def over(self, now: datetime) -> bool:
        return self.record.state is OperationJournalState.COMPLETE or self.until <= now


@dataclass(frozen=True)
class ClaimResult:
    """How typing a code ended, and the account it came from once the code was right."""

    outcome: Outcome
    account: ClaimedFrom | None = None


def _wait_id(asked_by: str) -> str:
    return f"{asked_by}:wait"


def _chat_of(snapshot: Mapping[str, Any]) -> PrivateChat:
    return PrivateChat(
        snapshot["platform"], snapshot["conversation"],
        frozenset(_ident_from(one) for one in snapshot["identifiers"]), snapshot["name"])


def chat_snapshot(chat: PrivateChat) -> dict[str, Any]:
    return {
        "platform": chat.platform, "conversation": chat.conversation_id,
        "identifiers": [_ident_snapshot(one) for one in sorted(
            chat.identifiers, key=lambda one: (one.kind, one.value))],
        "name": plain_name(chat.name)}


class FirstAccounts:
    """Who waits, the codes their chats are given, and the claim."""

    def __init__(
        self, bindings: BindingStore, registry: IdentityRegistry,
        publication: LinkPublicationService, checks: FirstAccountChecks, *, key: bytes,
        lifetime: timedelta, clock: Callable[[], datetime],
    ) -> None:
        self._bindings = bindings
        self._registry = registry
        self._publication = publication
        self._checks = checks
        self._key = key
        self._lifetime = lifetime
        self._clock = clock

    async def wait(self, person_id: str, *, asked_by: str) -> Wait | Outcome:
        """Begin to wait, in place of a wait they had. The same operation answers the same one."""
        record_id = _wait_id(asked_by)
        async with self._bindings.mutation():
            held = await self._bindings.operation(record_id)
            if held is not None:
                return Wait(held)
            refused = await self._may_not_wait(person_id)
            if refused is not None:
                return denied(refused)
            for wait in await self._open():
                if wait.person_id == person_id:
                    await self._close(wait, "replaced")
            now = self._clock()
            record = OperationRecord(
                record_id, FIRST_ACCOUNT_WAIT, OperationJournalState.PENDING,
                MappingProxyType({}), actor=person_id, snapshot=MappingProxyType({
                    "person_id": person_id, "since": now.isoformat(),
                    "until": (now + self._lifetime).isoformat()}))
            await self._written(self._bindings.record_operation(record))
            return Wait(record)

    async def waiting(self) -> tuple[Wait, ...]:
        """The waits a message is answered for now, the oldest first."""
        return await self._eligible(await self._live())

    async def answers(self, wait: Wait) -> bool:
        """Whether that wait is one a message is answered for now."""
        return not wait.over(self._clock()) and bool(await self._eligible((wait,)))

    async def _eligible(self, waits: tuple[Wait, ...]) -> tuple[Wait, ...]:
        return tuple([wait for wait in waits if await self._may_not_wait(wait.person_id) is None])

    async def say_where(self, ask: Callable[[], Awaitable[Where]]) -> None:
        """Answer each wait once with where Nora can be written to now. For the process that
        holds the platforms: that it answers also says that somebody there gives codes."""
        untold = await self._eligible(await self._live(untold=True))
        if not untold:
            return
        # Cleaned or cut it would be another's name, so one that is not plain is not known.
        told = [{"platform": name, "account": account if plain_name(account) == account else None}
                for name, account in (await ask()).items()]
        for wait in untold:
            with suppress(OperationConflictError):  # another process of hers was first
                await self._written(self._bindings.record_operation(OperationRecord(
                    where_id(wait.record.operation_id), _WHERE, OperationJournalState.COMPLETE,
                    MappingProxyType({}), outcome="told",
                    snapshot=MappingProxyType({"reach": told}))))

    async def where(self, *, asked_by: str) -> Where | None:
        """What the wait of that operation was answered, None while it was not."""
        said = await self._bindings.operation(where_id(_wait_id(asked_by)))
        return None if said is None else {
            one["platform"]: one["account"] for one in said.snapshot["reach"]}

    async def offers(self, chat: PrivateChat) -> tuple[OfferedCode, ...]:
        """A code for this chat for each person who waits: nobody can say which of them it is.
        A chat that asks again is given the same ones."""
        if not chat.identifiers or {one.platform for one in chat.identifiers} != {chat.platform}:
            raise ManagedError("a private chat is named by its own platform's identifiers")
        said = chat_snapshot(chat)
        named = ",".join(f"{one['kind']}:{one['value']}" for one in said["identifiers"])
        offered: list[OfferedCode] = []
        for wait in await self.waiting():
            code = code_for(
                self._key, f"first-account:{wait.record.operation_id}:{chat.platform}:{named}")
            if await self._code(code) is None:
                await self._made(OperationRecord(
                    self._code_id(code), _CODE, OperationJournalState.COMPLETE,
                    MappingProxyType({}), outcome="issued", snapshot=MappingProxyType({
                        "wait": wait.record.operation_id, "person_id": wait.person_id, **said})))
            person = await self._bindings.person(wait.person_id)
            offered.append(OfferedCode(
                code, plain_name(None if person is None else person.display_name) or "",
                wait.until))
        return tuple(offered)

    async def claim(
        self, person_id: str, code: str, *, operation_id: str, confirmed: bool,
    ) -> ClaimResult:
        """Bring the account `code` was given to. Without `confirmed` nothing is changed, and the
        answer says whose it is. Raises when something it depends on cannot be read."""
        async with self._bindings.mutation():
            done = await self._bindings.operation(operation_id)
            if done is not None:
                return ClaimResult(complete(), self._shown(_chat_of(done.snapshot)))
            wait = next((one for one in await self._live() if one.person_id == person_id), None)
            if wait is None:
                return ClaimResult(denied("not-waiting"))
            refused = await self._may_not_wait(person_id)
            if refused is not None:
                return ClaimResult(denied(refused))
            issued = await self._code(code)
            if issued is None or issued.snapshot["wait"] != wait.record.operation_id:
                return ClaimResult(await self._wrong(wait))
            chat = _chat_of(issued.snapshot)
            shown = self._shown(chat)
            account = await self._nobodys(person_id, chat)
            if isinstance(account, str):
                return ClaimResult(denied(account), shown)
            # A private chat is read by its address: whoever holds the account would read it.
            if await self._checks.talked(chat, await self._ids(account.person_id),
                                         await self._ids(person_id)):
                return ClaimResult(denied("account-taken"), shown)
            # Unknown is not nobody's, and as two identities it would stop a room's member list.
            if await self._bindings.known_otherwise(account):
                return ClaimResult(denied("account-unproven"), shown)
            if not confirmed:
                return ClaimResult(denied("account-unconfirmed"), shown)
            brought = await self._bindings.claim_account(
                person_id=person_id, account=account, record=OperationRecord(
                    operation_id, CLAIM_FIRST_ACCOUNT, OperationJournalState.COMPLETE,
                    MappingProxyType({}), outcome=OutcomeStatus.COMPLETE.value, actor=person_id,
                    snapshot=MappingProxyType({
                        "person_id": person_id, "account_id": account.account_id,
                        **chat_snapshot(chat)})))
            if brought.status is not OutcomeStatus.COMPLETE:
                return ClaimResult(denied("account-taken"), shown)
            # Every code of the wait ends with it, so each is used once.
            await self._close(wait, "claimed")
            return ClaimResult(brought, shown)

    async def claimed(self, account: ManagedAccount) -> bool:
        """Whether a claim brought this account to whoever holds it, or held it last."""
        return any(
            (claim.snapshot["account_id"], claim.snapshot["person_id"])
            == (account.account_id, account.person_id) for claim in await self._bindings.claims())

    def shown(self, claim: OperationRecord) -> ClaimedFrom:
        """Whose chat a carried-out claim brought in."""
        return self._shown(_chat_of(claim.snapshot))

    async def end_lapsed(self) -> None:
        """Close the waits whose time is over. They count for nothing already."""
        if all(wait.until > self._clock() for wait in await self._open()):
            return
        async with self._bindings.mutation():
            for wait in await self._open():
                if wait.until <= self._clock():
                    await self._close(wait, "lapsed")

    async def _open(self, *, untold: bool = False) -> tuple[Wait, ...]:
        return tuple(Wait(record) for record in await self._bindings.waits(untold=untold))

    async def _live(self, *, untold: bool = False) -> tuple[Wait, ...]:
        now = self._clock()
        return tuple(wait for wait in await self._open(untold=untold) if wait.until > now)

    async def _may_not_wait(self, person_id: str) -> str | None:
        """Why this person may not wait for a first account, or None when they may."""
        person = await self._bindings.person(person_id)
        if (person is None or person.person_id != person_id
                or person.lifecycle is not PersonLifecycle.ACTIVE):
            return "not-allowed"
        if await self._bindings.identity_held(person_id):
            raise UnreadError("identity-publication-pending")
        if holds_chat(await self._bindings.bound_accounts((person_id,))):
            return "account-held"
        if not await self._publication.managers(frozenset({person_id})):
            return "not-allowed"
        return None

    async def _wrong(self, wait: Wait) -> Outcome:
        """Count a wrong code: the last one ends the wait, and with it every code it gave."""
        counted = Wait(replace(wait.record, detail=str(wait.wrong + 1)))
        if counted.wrong >= WRONG_CODES:
            await self._close(counted, "wrong-codes")
            return denied("not-waiting")
        await self._written(self._bindings.update_operation(counted.record))
        return denied("no-such-code")

    async def _close(self, wait: Wait, outcome: str) -> None:
        await self._written(self._bindings.update_operation(replace(
            wait.record, state=OperationJournalState.COMPLETE, outcome=outcome)))

    async def _nobodys(self, person_id: str, chat: PrivateChat) -> ManagedAccount | str:
        """The account as the claim is to bind it, or why it is not to be had."""
        found = await self._bindings.accounts_naming(chat.identifiers)
        if not found:
            return ManagedAccount(
                str(uuid4()), person_id, chat.platform, chat.identifiers, AccountState.BOUND,
                label=plain_name(chat.name))
        if len(found) > 1:
            return "account-taken"
        [account] = found
        if account.state is AccountState.BOUND:
            if await self._restricted(account.person_id):
                return "account-restricted"
            if await self._somebodys(account):
                return "account-taken"
        elif account.person_id != person_id and not await self.claimed(account):
            # Unlinked by its holder, and theirs still; one that a claim brought was nobody's.
            return "account-taken"
        return replace(account, identifiers=account.identifiers | chat.identifiers,
                       label=account.label or plain_name(chat.name))

    async def _restricted(self, holder: str) -> bool:
        """Whether the identity is suspended, denied something, or said no to something."""
        person = await self._bindings.person(holder)
        if person is None or await self._bindings.identity_held(holder):
            raise UnreadError("holder-unread")
        if person.lifecycle is not PersonLifecycle.ACTIVE:
            return True
        state = await self._registry.identity_state(external_id=holder)
        if state.verdict is Verdict.UNAVAILABLE:
            raise UnreadError("holder-unread")
        if state.verdict is Verdict.DENIED:
            return True
        ids = await self._ids(holder)
        return any(
            isinstance(said.subject, Identity) and said.subject.id in ids
            and said.effect is Effect.DENY
            for said in await self._checks.statements.all_statements()
        ) or await self._checks.said_no(holder)

    async def _somebodys(self, account: ManagedAccount) -> bool:
        """Whether somebody signed in as its identity, or more than a member list gave to it."""
        holder = account.person_id
        ids = await self._ids(holder)
        if len(ids) > 1 or len(await self._bindings.bound_accounts((holder,))) > 1:
            return True  # linked
        if any(isinstance(said.subject, Identity) and said.subject.id in ids
               and said.source.kind is SourceKind.AUTHORED
               for said in await self._checks.statements.all_statements()):
            return True
        if any(member.sources & _BY_SOMEBODY
               for member in await self._bindings.memberships_for(holder)):
            return True
        person = await self._bindings.person(holder)
        arrivals = await self._bindings.arrivals_of(holder)
        if person is None or {record.kind for record in arrivals} != {_BY_ITSELF}:
            return True
        # A later observation adds an identifier to somebody who was there: it made nobody.
        return not any(
            record.recorded_at is not None and person.registered_at is not None
            and record.recorded_at <= person.registered_at for record in arrivals)

    async def _ids(self, person_id: str) -> tuple[str, ...]:
        ids = await self._bindings.identity_ids(person_id)
        if not ids:
            raise UnreadError("holder-unread")
        return ids

    async def _code(self, code: str) -> OperationRecord | None:
        record = await self._bindings.operation(self._code_id(code))
        return record if record is not None and record.kind == _CODE else None

    async def _made(self, record: OperationRecord) -> None:
        try:
            await self._written(self._bindings.record_operation(record))
        except OperationConflictError:
            if await self._bindings.operation(record.operation_id) is None:
                raise  # two messages at once under two names; whichever came first stands

    @staticmethod
    async def _written(writing: Awaitable[Outcome]) -> None:
        if (await writing).status is not OutcomeStatus.COMPLETE:
            raise ManagedError("the journal did not take a first account's record")

    @staticmethod
    def _shown(chat: PrivateChat) -> ClaimedFrom:
        return claimed_from(chat.platform, chat.name, chat.identifiers)

    @staticmethod
    def _code_id(code: str) -> str:
        return f"claim-code:{code_digest(code)}"
