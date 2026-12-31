"""Managed identity and scoped access ports. File-backed mutations are denied because
operator-maintained configuration cannot accept writes.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from nora.domain.access_contract import (
    MANAGEMENT_ACTIONS,
    Action,
    Identity,
    ResourceAddress,
    ResourceRegistry,
    Statement,
    Subject,
)
from nora.domain.account_linking import ConsentProof, PendingLink
from nora.domain.first_account import FirstAccountStore
from nora.domain.identity import BoundAccount, Identifier
from nora.domain.managed import (
    CheckResult,
    CollectionSnapshot,
    DiscoveryCapabilities,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    PersonStanding,
    SourceObservation,
)
from nora.domain.management import LinkSide, Operation, Scope
from nora.domain.registry_rows import RegistryRecord


@runtime_checkable
class PersonDirectory(Protocol):
    """Resolve account bindings through aliases so retired person ids still work. None means
    genuinely unmapped.
    """

    async def resolve(self, platform: str, value: str) -> BoundAccount | None:
        """The bound account any matchable identifier `(platform, value)`
        names, or `None`."""
        ...

    async def account_for(
        self, platform: str, kind: str, value: str
    ) -> BoundAccount | None:
        """The bound account the exact `Identifier` names, or `None`."""
        ...

    async def accounts_for(self, person_id: str) -> tuple[BoundAccount, ...]:
        """Every active binding on the canonical person — empty for an
        unknown person, and aliases resolve before the read."""
        ...

    async def accounts_on(self, *platforms: str) -> tuple[BoundAccount, ...]:
        """Every bound account on these platforms whose person is active, by one read."""
        ...

    async def identifiers_of(
        self, person_ids: Sequence[str],
    ) -> dict[str, frozenset[tuple[str, str]]]:
        """In one read, the `(platform, value)` of every active binding of each canonical person."""

    async def bound_accounts(self, person_ids: Collection[str]) -> tuple[ManagedAccount, ...]:
        """Every account bound to one of these people now, by one read; an alias finds none."""
        ...

    async def canonical_person(self, person_id: str) -> str | None:
        """The surviving person id `person_id` resolves to through the alias
        chain, or `None` when no such person exists."""
        ...

    async def identity_ids(self, person_id: str) -> tuple[str, ...] | None:
        """One snapshot: canonical id first, then sorted former ids; None when unknown."""
        ...

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        """Enumerate retired ids that resolve to the survivor so historical references remain
        discoverable. Unknown people yield no aliases.
        """
        ...

    async def persons(self) -> tuple[ManagedPerson, ...]:
        """The ACTIVE canonical-person roster — the enumeration a roster view
        (room members, known names, direct addresses) reads. Suspended
        people stay resolvable by id (`person`) but are not enumerated."""
        ...

    async def person(self, person_id: str) -> ManagedPerson | None:
        """The person's record including lifecycle and Kratos correlation."""
        ...

    async def person_lifecycle(self, person_id: str) -> PersonLifecycle | None:
        """The canonical person's global state, or `None` when unknown.
        File mode has no lifecycle and answers `ACTIVE` for mapped persons."""
        ...

    async def identity_held(self, person_id: str) -> bool:
        """An unfinished publication blocks the canonical identity across all scopes."""
        ...

    async def standings_of(self, person_ids: Collection[str]) -> dict[str, PersonStanding]:
        """In one read, whom each of these ids names now; an id that names nobody is left out."""
        ...

    async def rosters_of(
        self, scopes: Collection[Scope],
    ) -> dict[Scope, tuple[ManagedMembership, ...]]:
        """`members_of` for each of these scopes, in one read."""
        ...

    async def members_of(self, scope: Scope) -> tuple[ManagedMembership, ...]:
        """Current MEMBER standings only; memberships_for retains departed
        provenance. The roster comes from managed records, never a file fallback."""
        ...

    async def aclose(self) -> None:
        ...


@runtime_checkable
class BindingStore(PersonDirectory, FirstAccountStore, Protocol):
    """Require bilateral proof for account linking and enforce identifier ownership at write
    time because a claimed name or number proves neither.
    """

    def mutation(self) -> AbstractAsyncContextManager[None]:
        """Serialize managed orchestration while preserving individually committed saga steps. Where
        the rooms are on record, whoever gets it has the tree of now before they go on."""
        ...

    def person_lock(self, person_id: str) -> AbstractAsyncContextManager[None]:
        """Serialize what is changed at the identity service for one person, across processes,
        while everybody else goes on. Taken inside `mutation()` where both are, never around
        it."""
        ...

    async def hold_identity(self, *, person_id: str, operation_id: str) -> Outcome:
        """Persist the owning operation's publication hold before changing dependent stores."""
        ...

    async def release_identity_hold(self, *, person_id: str, operation_id: str) -> Outcome:
        """Release this operation's hold without clearing another operation's hold."""
        ...

    async def account_record(self, account_id: str) -> ManagedAccount | None:
        """One account by its surrogate id — the stable handle a revocation
        names."""
        ...

    async def record_for(self, *, account: Identifier) -> ManagedAccount | None:
        """The binding an exact identifier resolves to, WITH its revision —
        the record an `ownership` observed-revision compares against."""
        ...

    async def register(
        self, *, person: ManagedPerson, account: ManagedAccount,
        membership: ManagedMembership | None = None,
    ) -> Outcome:
        """Register person, account and optional membership atomically to prevent partial
        visibility. Return the recorded state on identical replay.
        """
        ...

    async def bind_identifiers(
        self, *, account_id: str, identifiers: frozenset[Identifier]
    ) -> Outcome:
        """Bind identifiers observed together to one existing account. Reject conflicting
        ownership because a grouped observation cannot authorize an account merge.
        """
        ...

    async def correlate_kratos(
        self, *, person_id: str, kratos_identity_id: str
    ) -> Outcome:
        """Record the person↔Kratos correlation read back after create —
        `denied` when the person already correlates to a DIFFERENT identity."""
        ...

    async def set_lifecycle(
        self, *, person_id: str, lifecycle: PersonLifecycle
    ) -> Outcome:
        """Global suspension or reinstatement — bumps the person revision."""
        ...

    async def revoke_binding(self, *, account: Identifier) -> Outcome:
        """End one account's binding — `denied` when the identifier is not
        bound. Other accounts are untouched; every client sign-in of the person ends."""
        ...

    async def end_client_sign_ins(self, person_id: str) -> Outcome:
        """End every client sign-in of the person as of now. Suspending somebody and revoking a
        binding do it in the same write."""
        ...

    async def client_sign_ins_ended(self, person_id: str) -> int | None:
        """How often all of this person's client sign-ins were ended: an approval stands only
        while the count it was given at does. `None` for an id nobody holds, a former one too."""
        ...

    async def announce_client_sign_ins(self, person_id: str) -> None:
        """Tell the person's open pages that their client sign-ins changed."""
        ...

    async def set_membership(
        self, *, person_id: str, scope: Scope,
        member: bool, source: str,
    ) -> Outcome:
        """Retain departures for provenance. Joining adds one support while explicit removal
        clears all supports so a stale source cannot preserve membership.
        """
        ...

    async def drop_membership_support(
        self, *, person_id: str, scope: Scope, source: str,
    ) -> Outcome:
        """Withdraw only the departing source's support because other sources can independently
        establish membership.
        """
        ...

    async def set_display_name(
        self, *, person_id: str, display_name: str
    ) -> Outcome:
        """Update the projected name without advancing identity revision because descriptive
        edits cannot change ownership. Replays are idempotent.
        """
        ...

    async def social_choices(self, person_ids: Collection[str]) -> dict[str, bool]:
        """Whether social accounts are read, as recorded under each of exactly these ids. An id
        that is not in the answer has none, which is unknown and never a yes."""
        ...

    async def set_social(
        self, person_ids: Collection[str], *, reading: bool, set_by: str,
    ) -> None:
        """Record the holder's choice under each of these ids, all or none; a failure raises."""
        ...

    async def memberships_for(
        self, person_id: str
    ) -> tuple[ManagedMembership, ...]:
        ...

    async def consolidate(self, *, survivor: str, former: str) -> Outcome:
        """Retire an identity and transfer accounts atomically. Bump survivor and moved account
        revisions together so observers detect consolidation without rewriting history.
        """
        ...

    async def add_alias(self, *, former_id: str, person_id: str) -> Outcome:
        """Record a retired id for a surviving person — `denied` when the
        former id is a LIVE person or already aliases a different one."""
        ...

    # --- the operation journal ------------------------------------------------

    async def record_operation(self, record: OperationRecord) -> Outcome:
        """Journal the intended effect before the first store write —
        `denied` when `operation_id` already records a DIFFERENT effect."""
        ...

    async def operation(self, operation_id: str) -> OperationRecord | None:
        ...

    async def update_operation(
        self, record: OperationRecord
    ) -> Outcome:
        """Persist the record's new state/steps — the caller passes the whole
        revised record so step transitions are explicit."""
        ...

    async def incomplete_operations(self) -> tuple[OperationRecord, ...]:
        """Every `pending`/`incomplete`/`blocked` operation — the
        reconciler's queue, and the restart recovery set."""
        ...

    async def latest_profile_operation(
        self, person_id: str, *, scope: Scope | None = None
    ) -> OperationRecord | None:
        """Only the latest intent for a target may replay. Scope None selects the global name so
        a nickname edit cannot supersede a global or sibling name.
        """
        ...

    async def set_scoped_name(
        self, *, person_id: str, scope: Scope, nickname: str,
        operation_id: str
    ) -> Outcome:
        """Resolve aliases before setting a scope-local nickname. The label confers no authority
        and leaves the global name intact.
        """
        ...

    async def scoped_name_for(
        self, *, person_id: str, scope: Scope
    ) -> str | None:
        """Read the exact scope through the surviving identity so retired aliases cannot select
        stale labels. None means unset.
        """
        ...

    # --- per-source observation ordering ------------------------------------

    async def observation_for(
        self, *, service: str, collection: str, scope: Scope
    ) -> SourceObservation | None:
        """The newest roster observation this (service, collection, scope)
        accepted — the durable ordering mark every sync re-validates
        against. `None` means none recorded."""
        ...

    async def member_list_marks(self) -> tuple[SourceObservation, ...]:
        """The mark of every accepted member list, one for each source, collection and scope."""
        ...

    async def record_observation(self, observation: SourceObservation) -> Outcome:
        """Persist `observation` as this source's newest accepted mark —
        ordering is decided by the caller under `mutation()`; this write
        is the durable half of that decision."""
        ...


@runtime_checkable
class TopologySource(Protocol):
    """Configuration establishes scope containment. Propagate read failures because unavailable
    topology cannot prove that a scope is absent.
    """

    @property
    def record(self) -> RegistryRecord | None:
        """Nora's record of groups, servers and rooms, and None while a file holds them."""
        return None

    @property
    def rooms_on_record(self) -> bool:
        return self.record is not None

    @property
    def management_actions(self) -> frozenset[Action]:
        """Every management action that can be given here. A file that holds the rooms leaves
        nobody anything to manage of them, so `manage_rooms` is refused."""
        return MANAGEMENT_ACTIONS if self.rooms_on_record else (
            MANAGEMENT_ACTIONS - {Action.MANAGE_ROOMS})

    async def refresh(self, *, anew: bool = False) -> str | None:
        """Have the tree that is on record now, and answer its revision. `anew` reads it whatever
        that says. A failure raises. Without a record there is nothing to do and no revision."""
        return None

    async def registry(self) -> ResourceRegistry:
        """The current resource registry snapshot for evaluation and publishing."""
        ...

    async def address_of(self, scope: Scope) -> ResourceAddress | None:
        """Convert `scope` to its one canonical `ResourceAddress`, or `None` when unknown.
        Every id a room carries maps to the room's one address."""
        ...

    async def scope_exists(self, scope: Scope) -> bool:
        """The scope is the instance or a real unit, space or room in the topology."""
        ...

    async def parent_of(self, scope: Scope) -> Scope | None:
        """A room's or a space's unit, and the instance for a unit; `None` for any other."""
        ...

    async def scopes(self) -> tuple[Scope, ...]:
        """Enumerate canonical scopes from Nora's topology because a Keto object alone cannot
        establish a scope.
        """
        ...

    async def rooms_known(self) -> bool:
        """Whether what this process lists is every room there is. While it is not, a room it
        does not list may exist, so nothing may be taken away because it is missing."""
        ...


@runtime_checkable
class IdentityRegistry(Protocol):
    """Kratos owns identity lifecycle and session teardown. Keep platform identifiers in the
    binding store because traits cannot establish account ownership.
    """

    async def ensure_identity(
        self, *, external_id: str, traits: dict[str, Any]
    ) -> tuple[Outcome, str | None]:
        """Create by external id and resolve conflicts by read-back because a failed create
        cannot attest to the existing identity.
        """
        ...

    async def identity_state(self, *, external_id: str) -> CheckResult:
        """`allowed` while the identity is active, `denied` when inactive
        (state=inactive gates real session checks in v26.2.0), `unknown` —
        `CheckResult(UNKNOWN_SCOPE)` — when absent."""
        ...

    async def identity_states(
        self, people: Mapping[str, str | None],
    ) -> dict[str, CheckResult]:
        """`identity_state` of each person, named with the id the service gave their identity
        where it is known, so that a service that can answers for all of them at once."""
        return {person: await self.identity_state(external_id=person) for person in people}

    async def identity_traits(
        self, *, external_id: str
    ) -> tuple[Outcome, dict[str, Any] | None]:
        """Read retained traits even for inactive identities."""
        ...

    async def set_state(
        self, *, external_id: str, active: bool
    ) -> Outcome:
        ...

    async def set_display_name(
        self, *, external_id: str, display_name: str
    ) -> Outcome:
        """Patch only display_name to preserve credentials and unrelated traits. Distinguish
        absence from inability to confirm the write.
        """
        ...

    async def drop_sessions(self, *, external_id: str) -> Outcome:
        """End every derived session for the identity — absent sessions are
        a completed effect, not an error."""
        ...

    async def aclose(self) -> None:
        ...


@runtime_checkable
class LinkChallengeDelivery(Protocol):
    """Deliver privately to the exact bound account. False means the send was unconfirmed. The
    holder can still retrieve the same challenge through their authenticated view.
    """

    async def deliver(self, *, account: Identifier, text: str) -> bool:
        ...


@runtime_checkable
class CollectionDiscovery(Protocol):
    """Translate platform collections and report discovery capability. An unavailable roster
    must never imply mass departure.
    """

    platform: str
    capabilities: DiscoveryCapabilities

    def collection_of(self, *, conversation_id: str) -> str | None:
        """The collection a conversation belongs to (a Discord room's
        guild), or `None` when the id names no collection."""
        ...

    def collection_ref(self, *, object_ref: str) -> str | None:
        """The collection an observation's `object_ref` names
        (`guild:G` → `G`), or `None` when it is not a member-set object."""
        ...

    async def members(self, *, collection: str) -> CollectionSnapshot:
        """The collection's current member set — `available=False` when the
        read cannot complete."""
        ...

    async def sender_identifiers(
        self, *, collection: str, value: str
    ) -> frozenset[Identifier] | None:
        """The matchable identifiers the account `value` presents inside
        `collection`, or `None` when the platform cannot prove them."""
        ...


@runtime_checkable
class LinkRequestStore(Protocol):
    """Durable bilateral link consent (`account-linking.md`) — the request
    row and its decision evidence, serialized under the request's lock.
    The store records consent; it never publishes ownership."""

    async def create(
        self, link: PendingLink, *, nonces: Mapping[LinkSide, str]
    ) -> PendingLink:
        """Persist request and private challenges together because a crash between writes would
        strand the holders. Reject a conflicting reuse of the id.
        """
        ...

    async def get(self, request_id: str) -> PendingLink | None:
        ...

    async def challenge(self, request_id: str, *, side: LinkSide) -> str | None:
        """The private nonce ONE side was sent — read per side, so a
        holder's own view can never return the other holder's challenge."""
        ...

    async def decide(
        self, operation: Operation, proof: ConsentProof, *, now: datetime
    ) -> PendingLink:
        """Record one holder decision — `LinkStateError` when the proof
        does not authenticate it, and idempotent on a true retry."""
        ...

    async def open_for(self, person_id: str, *, now: datetime) -> tuple[PendingLink, ...]:
        """The requests naming `person_id` as a holder that are undecided at `now` or being
        carried out, oldest first."""
        ...

    async def opened_since(self, moment: datetime) -> tuple[PendingLink, ...]:
        """Every request opened at or after `moment`, whatever became of it, oldest first."""
        ...

    async def that_brought(self, account_ids: Collection[str]) -> tuple[PendingLink, ...]:
        """The completed links whose `brought` holds one of `account_ids`, oldest first."""
        ...

    async def begin_commit(
        self, request_id: str, *, owners: Mapping[Identifier, str],
        active_people: frozenset[str], revisions: Mapping[str, str],
        now: datetime, kept: frozenset[str] = frozenset(), brought: frozenset[str] = frozenset(),
    ) -> PendingLink:
        """Atomically move a fully-approved request to `COMMITTING`,
        revalidating the recorded owners/lifecycle/revisions against these
        live reads. `LinkStateError` on any drift."""
        ...

    async def close(self, request_id: str) -> None:
        """End a request nobody carried out and nobody ever can; one that moved on stays."""
        ...

    async def mark_committed(self, request_id: str) -> PendingLink:
        """Terminal publication marker — a `COMMITTING` request becomes
        `COMMITTED`; already-committed replays return the same row."""
        ...

    async def aclose(self) -> None:
        ...


@dataclass(frozen=True)
class HeldStatement:
    """One stored row of a statement: its source, when it was recorded, and its subject as
    the identity it now is, a merged identity folded into the one it became."""

    statement: Statement
    holder: Subject
    #: The holder's display name; empty for *anyone* or an identity with no record.
    name: str
    since: datetime


@dataclass(frozen=True)
class SubjectsAsked:
    """The statements a page of subjects is read from: on each place, only the actions named
    there; then only those of `person` (*anyone* is ANYONE) and of a holder whose display
    name holds `text`, case ignored and every character literal."""

    places: Mapping[ResourceAddress, frozenset[Action]]
    person: Subject | None = None
    text: str | None = None


@dataclass(frozen=True)
class HeldSubject:
    """A holder of statements as `subjects_within` finds them, with how many statements (a
    resource, an action and an effect) they hold there."""

    holder: Subject
    name: str
    statements: int


def subject_place(holder: Subject, name: str) -> tuple[int, str, str]:
    """The order of subjects and a cursor's place in it: *anyone*, then by display name case
    ignored, then by id; nameless last. Compared code point by code point, as SQL's "C"."""
    if not isinstance(holder, Identity):
        return 0, "", ""
    return (1 if name else 2), name.lower(), holder.id


@dataclass(frozen=True)
class PeopleAsked:
    """Whom a page of people is read from: the members of `scopes`, and the holders of a
    statement on `places` for the actions named there; then only a display name holding
    `text`, case ignored and every character literal."""

    scopes: frozenset[Scope]
    places: Mapping[ResourceAddress, frozenset[Action]]
    text: str | None = None


@dataclass(frozen=True)
class KnownPerson:
    """An identity `people_within` finds, with their memberships in the asked scopes alone,
    each with its sources, and every bound account, seen there or not."""

    person_id: str
    name: str
    suspended: bool
    seen: tuple[tuple[Scope, frozenset[str]], ...]
    accounts: tuple[ManagedAccount, ...]


@dataclass(frozen=True)
class StatementChange:
    """A source of a statement that began or ended. `by` is who made it and `operation_id` the
    operation it was part of, each where recorded."""

    holder: Subject
    name: str
    statement: Statement
    given: bool
    at: datetime
    by: Identity | None = None
    by_name: str = ""
    operation_id: str | None = None


@runtime_checkable
class StatementReads(Protocol):
    """Reads Nora's record for whoever manages a resource: the statements on it, a page of
    subjects or of people across many, and what changed on it; a failure raises."""

    async def statements_on(self, resource: ResourceAddress) -> tuple[HeldStatement, ...]:
        """Every row standing on `resource` itself, never on its ancestors or children."""
        ...

    async def subjects_within(
        self, asked: SubjectsAsked, *, after: Subject | None, limit: int,
    ) -> tuple[HeldSubject, ...] | None:
        """At most `limit` holders of a statement `asked` names, in `subject_place` order and
        past `after`'s place among them. None when `after` is not among them: a holder's
        place is read only from what this same question finds."""
        ...

    async def statements_of(
        self, asked: SubjectsAsked, holders: tuple[Subject, ...],
    ) -> tuple[HeldStatement, ...]:
        """Every row `asked` names that `holders` hold, a merged subject's under its survivor."""
        ...

    async def people_within(
        self, asked: PeopleAsked, *, after: str | None, limit: int,
    ) -> tuple[KnownPerson, ...] | None:
        """At most `limit` identities on record whom `asked` names, suspended ones too, in
        `subject_place` order past `after`'s place among them; None when `after` is not."""
        ...

    async def changes_of(
        self, asked: SubjectsAsked, *, before: datetime | None, skip: int, limit: int,
    ) -> tuple[StatementChange, ...]:
        """At most `limit` changes of the statements `asked` names, newest first, at `before`
        or earlier and past the first `skip`. Identities that became one read as if they
        always were: joining them is no change."""
        ...
