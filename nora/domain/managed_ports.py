"""Managed identity and scoped access ports. File-backed mutations are denied because
operator-maintained configuration cannot accept writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from nora.domain.account_linking import ConsentProof, PendingLink
from nora.domain.identity import BoundAccount, Identifier
from nora.domain.managed import (
    AuthorityBlock,
    CheckResult,
    CollectionSnapshot,
    DiscoveryCapabilities,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    SourceObservation,
)
from nora.domain.management import LinkSide, Operation, Scope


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

    async def members_of(self, scope: Scope) -> tuple[ManagedMembership, ...]:
        """Current MEMBER standings only; memberships_for retains departed
        provenance. The roster comes from managed records, never a file fallback."""
        ...

    async def aclose(self) -> None:
        ...


@runtime_checkable
class BindingStore(PersonDirectory, Protocol):
    """Require bilateral proof for account linking and enforce identifier ownership at write
    time because a claimed name or number proves neither.
    """

    def mutation(self) -> AbstractAsyncContextManager[None]:
        """Serialize managed orchestration while preserving individually committed saga steps."""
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
        bound. Other accounts and the person are untouched."""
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

    async def record_observation(self, observation: SourceObservation) -> Outcome:
        """Persist `observation` as this source's newest accepted mark —
        ordering is decided by the caller under `mutation()`; this write
        is the durable half of that decision."""
        ...

    # --- revocation-first authority blocks -------------------------------------

    async def block_authority(self, block: AuthorityBlock) -> Outcome:
        """Raise a local block on (person, scope) — persists across restart
        until reconciliation clears it."""
        ...

    async def authority_blocks(self) -> tuple[AuthorityBlock, ...]:
        """Every standing block — check() consults this first."""
        ...

    async def clear_block(self, *, person_id: str, scope: Scope) -> Outcome:
        """Remove the block once reconciliation confirms the revocation —
        not before."""
        ...


@runtime_checkable
class TopologySource(Protocol):
    """Configuration establishes scope containment. Propagate read failures because unavailable
    topology cannot prove that a scope is absent.
    """

    async def scope_exists(self, scope: Scope) -> bool:
        """The scope is a real workspace, unit or room in the topology."""
        ...

    async def parent_of(self, scope: Scope) -> Scope | None:
        """The one parent this scope sits inside — a room's declared unit, a
        unit's workspace; `None` for a workspace and for an unknown scope."""
        ...

    async def is_open_room(self, scope: Scope) -> bool:
        """The room's explicit open-admission flag (file mode's `persons =
        "*"`). `False` for non-room scopes and unknown rooms."""
        ...

    async def scopes(self) -> tuple[Scope, ...]:
        """Enumerate canonical scopes from Nora's topology because a Keto object alone cannot
        establish a scope.
        """
        ...


@dataclass(frozen=True)
class ScopedRelation:
    """One asserted relation on a scope with its TYPED subject — a
    `person_id` string, or the parent `Scope` a containment subject-set
    names. The complete shape `scope_relations_on` returns."""

    relation: str
    subject: str | Scope


@runtime_checkable
class AuthorityBackend(Protocol):
    """Denies override inherited grants. Room membership grants speech and viewing only there.
    Management permits inherit, bare permit tuples grant nothing and an unreadable verdict is
    unavailable.
    """

    async def check(
        self, *, scope: Scope, person_id: str, permit: str
    ) -> CheckResult:
        ...

    async def put_relation(
        self, *, scope: Scope, relation: str, person_id: str
    ) -> Outcome:
        ...

    async def drop_relation(
        self, *, scope: Scope, relation: str, person_id: str
    ) -> Outcome:
        ...

    async def publish_containment(self, *, scope: Scope, parent: Scope) -> Outcome:
        """Write `parent` as this scope's containment link — only called
        after the topology source verified the pairing is real."""
        ...

    async def relations_on(
        self, *, scope: Scope
    ) -> CheckResult | frozenset[tuple[str, str]]:
        """The (relation, person_id) pairs currently asserted on the scope —
        the mutation read-back. `CheckResult` carries `unavailable` when the
        read itself cannot answer."""
        ...

    async def scope_relations_on(
        self, *, scope: Scope
    ) -> CheckResult | frozenset[ScopedRelation]:
        """Include subject sets because a person-only read can miss a foreign parent and falsely
        establish exclusive ownership.
        """
        ...

    async def aclose(self) -> None:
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

    async def identity_traits(
        self, *, external_id: str
    ) -> tuple[Outcome, dict[str, Any] | None]:
        """Read retained traits even for inactive identities. Missing or malformed preferences
        cannot establish defaults.
        """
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

    async def begin_commit(
        self, request_id: str, *, owners: Mapping[Identifier, str],
        active_people: frozenset[str], revisions: Mapping[str, str],
        now: datetime,
    ) -> PendingLink:
        """Atomically move a fully-approved request to `COMMITTING`,
        revalidating the recorded owners/lifecycle/revisions against these
        live reads. `LinkStateError` on any drift."""
        ...

    async def mark_committed(self, request_id: str) -> PendingLink:
        """Terminal publication marker — a `COMMITTING` request becomes
        `COMMITTED`; already-committed replays return the same row."""
        ...

    async def aclose(self) -> None:
        ...
