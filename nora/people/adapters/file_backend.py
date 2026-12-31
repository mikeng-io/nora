"""Read account, alias, admission and topology data from loaded file snapshots. Refuse managed
writes as denied because only operators maintain these files. A retryable outage or silent
success would misrepresent that boundary."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import datetime
from typing import Any

from nora.domain.access_contract import (
    Action,
    Question,
    ResourceAddress,
    ResourceRegistry,
    Statement,
    Subject,
    evaluate,
    statement_row,
)
from nora.domain.access_contract import (
    Verdict as ContractVerdict,
)
from nora.domain.account_linking import (
    ConsentProof,
    LinkStateError,
    PendingLink,
)
from nora.domain.identity import BoundAccount, Identifier
from nora.domain.managed import (
    CheckResult,
    ManagedAccount,
    ManagedError,
    ManagedMembership,
    ManagedPerson,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    PersonStanding,
    SourceObservation,
    allowed,
    check_denied,
    denied,
    room_scope_id,
    unknown_scope,
)
from nora.domain.managed_ports import (
    BindingStore,
    LinkRequestStore,
    TopologySource,
)
from nora.domain.management import LinkSide, Operation, Scope, ScopeKind
from nora.domain.registry_rows import RegistryRecord
from nora.domain.resource_registry import INSTANCE_SCOPE, PolicyRegistry
from nora.people.app.recorded_tree import RecordedTree
from nora.people.domain.grant_store import GrantStore
from nora.people.domain.statement_record import StatementRecord
from nora.persons import Persons
from nora.policy import Policy

_OPERATOR_MAINTAINED = "operator-maintained: edit identity.toml/policy.toml"


class FileBindingStore(BindingStore):
    """Reads delegate to `Persons`; writes refuse."""

    def __init__(self, persons: Persons) -> None:
        self._persons = persons

    def mutation(self) -> AbstractAsyncContextManager[None]:
        return nullcontext()

    def person_lock(self, person_id: str) -> AbstractAsyncContextManager[None]:
        return nullcontext()

    async def identity_held(self, person_id: str) -> bool:
        return False

    async def hold_identity(self, *, person_id: str, operation_id: str) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def release_identity_hold(self, *, person_id: str, operation_id: str) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def resolve(self, platform: str, value: str) -> BoundAccount | None:
        return self._persons.account_for(platform, value)

    async def account_for(
        self, platform: str, kind: str, value: str
    ) -> BoundAccount | None:
        account = self._persons.account_for(platform, value)
        if account is None:
            return None
        # The file's index is flat (platform, value): confirm the account
        # really carries an identifier of THIS kind — an exact question
        # never coalesces kinds sharing a value.
        ident = Identifier(platform=platform, kind=kind, value=value)
        return account if ident in account.identifiers else None

    async def accounts_for(self, person_id: str) -> tuple[BoundAccount, ...]:
        return self._persons.accounts_for(person_id)

    async def accounts_on(self, *platforms: str) -> tuple[BoundAccount, ...]:
        return tuple(account for person in await self.persons() for platform in platforms
                     for account in self._persons.accounts_for(person.person_id, platform))

    async def identifiers_of(
        self, person_ids: Sequence[str],
    ) -> dict[str, frozenset[tuple[str, str]]]:
        return {one: frozenset(
            (account.platform, identifier.value) for account in await self.accounts_for(one)
            for identifier in account.identifiers) for one in person_ids}

    async def bound_accounts(self, person_ids: Collection[str]) -> tuple[ManagedAccount, ...]:
        # A file's account has no id or revision to answer with, as in `record_for`.
        return ()

    async def accounts_naming(
        self, identifiers: Collection[Identifier],
    ) -> tuple[ManagedAccount, ...]:
        return ()

    async def known_otherwise(self, account: ManagedAccount) -> bool:
        return False

    async def arrivals_of(self, person_id: str) -> tuple[OperationRecord, ...]:
        return ()

    async def waits(self, *, untold: bool = False) -> tuple[OperationRecord, ...]:
        return ()

    async def claims(self) -> tuple[OperationRecord, ...]:
        return ()

    async def claim_account(
        self, *, person_id: str, account: ManagedAccount, record: OperationRecord,
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def canonical_person(self, person_id: str) -> str | None:
        # `subject_id_for` folds retired ids; whether the canonical id is a
        # KNOWN person is `is_allowed`'s scoped question, so existence is
        # answered by the check, not here.
        return self._persons.subject_id_for(person_id)

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return self._persons.former_ids_for(self._persons.subject_id_for(person_id))

    async def identity_ids(self, person_id: str) -> tuple[str, ...] | None:
        canonical = self._persons.subject_id_for(person_id)
        if canonical not in self._persons.by_person:
            return None
        return (canonical, *sorted(self._persons.former_ids_for(canonical)))

    async def persons(self) -> tuple[ManagedPerson, ...]:
        return tuple(
            ManagedPerson(
                person_id=pid,
                lifecycle=PersonLifecycle.ACTIVE,
                display_name=ref.name,
            )
            for pid, ref in sorted(self._persons.by_person.items())
            if not self._persons.is_suspended(pid)
        )

    async def person_lifecycle(self, person_id: str) -> PersonLifecycle | None:
        return (
            PersonLifecycle.SUSPENDED if self._persons.is_suspended(person_id)
            else PersonLifecycle.ACTIVE
        )

    async def person(self, person_id: str) -> ManagedPerson | None:
        ref = self._persons.by_person.get(
            self._persons.subject_id_for(person_id))
        if ref is None:
            return None
        return ManagedPerson(
            person_id=ref.person_id,
            lifecycle=(
                PersonLifecycle.SUSPENDED if self._persons.is_suspended(ref.person_id)
                else PersonLifecycle.ACTIVE
            ),
            display_name=ref.name,
        )

    async def account_record(self, account_id: str) -> ManagedAccount | None:
        # File mode has no surrogate account ids — nothing ever matches.
        return None

    async def record_for(self, *, account: Identifier) -> ManagedAccount | None:
        # No revisions exist in file mode — an ownership observed-revision
        # has nothing to compare against, so there is no record.
        return None

    async def register(
        self, *, person: ManagedPerson, account: ManagedAccount,
        membership: ManagedMembership | None = None,
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def bind_identifiers(
        self, *, account_id: str, identifiers: frozenset[Identifier]
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def correlate_kratos(
        self, *, person_id: str, kratos_identity_id: str
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def set_lifecycle(
        self, *, person_id: str, lifecycle: PersonLifecycle
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def set_display_name(
        self, *, person_id: str, display_name: str
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def social_choices(self, person_ids: Collection[str]) -> dict[str, bool]:
        return {one: not self._persons.social_off(one) for one in person_ids}

    async def set_social(
        self, person_ids: Collection[str], *, reading: bool, set_by: str,
    ) -> None:
        raise ManagedError(_OPERATOR_MAINTAINED)

    async def revoke_binding(self, *, account: Identifier) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def end_client_sign_ins(self, person_id: str) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def client_sign_ins_ended(self, person_id: str) -> int | None:
        return None  # file mode has no client sign-in

    async def announce_client_sign_ins(self, person_id: str) -> None:
        """File mode has no page to tell."""

    async def set_membership(
        self, *, person_id: str, scope: Scope,
        member: bool, source: str,
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def drop_membership_support(
        self, *, person_id: str, scope: Scope, source: str
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def consolidate(self, *, survivor: str, former: str) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def memberships_for(
        self, person_id: str
    ) -> tuple[ManagedMembership, ...]:
        return ()

    async def standings_of(self, person_ids: Collection[str]) -> dict[str, PersonStanding]:
        return {asked: PersonStanding(
                    person, (await self.identity_ids(asked)) or (person.person_id,), held=False)
                for asked in person_ids if (person := await self.person(asked)) is not None}

    async def rosters_of(
        self, scopes: Collection[Scope],
    ) -> dict[Scope, tuple[ManagedMembership, ...]]:
        return dict.fromkeys(scopes, ())

    async def members_of(self, scope: Scope) -> tuple[ManagedMembership, ...]:
        return ()

    async def add_alias(self, *, former_id: str, person_id: str) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def record_operation(self, record: OperationRecord) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def operation(self, operation_id: str) -> OperationRecord | None:
        return None

    async def update_operation(self, record: OperationRecord) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def incomplete_operations(self) -> tuple[OperationRecord, ...]:
        return ()

    async def latest_profile_operation(
        self, person_id: str, *, scope: Scope | None = None
    ) -> OperationRecord | None:
        return None

    async def set_scoped_name(
        self, *, person_id: str, scope: Scope, nickname: str,
        operation_id: str
    ) -> Outcome:
        # No TOML write and no silent managed fallback — file mode has no
        # scoped-name store, so the write is the standard honest refusal.
        return denied(_OPERATOR_MAINTAINED)

    async def scoped_name_for(
        self, *, person_id: str, scope: Scope
    ) -> str | None:
        # File mode holds no scoped names at all: `None` is the truthful
        # absence, never another scope's or a stale file name.
        return None


    async def observation_for(
        self, *, service: str, collection: str, scope: Scope
    ) -> SourceObservation | None:
        # File mode records no managed observation marks.
        return None

    async def member_list_marks(self) -> tuple[SourceObservation, ...]:
        return ()

    async def record_observation(self, observation: SourceObservation) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def aclose(self) -> None:
        ...


class FileTopologySource(TopologySource):
    """Scopes and containment as the loaded policy has them, from `policy.toml` or, with `recorded`,
    from Nora's record. `keeps_rooms`: this is the running Nora, whose own sightings are the record
    of a space's rooms, also while its platform is away."""

    def __init__(
        self, policy: Policy, *, keeps_rooms: bool = False, recorded: RecordedTree | None = None,
    ) -> None:
        self._policy = policy
        self._keeps_rooms, self._recorded = keeps_rooms, recorded

    @property
    def record(self) -> RegistryRecord | None:
        return None if self._recorded is None else self._recorded.record

    async def refresh(self, *, anew: bool = False) -> str | None:
        return None if self._recorded is None else await self._recorded.refresh(anew=anew)

    async def rooms_known(self) -> bool:
        registry = self._policy.registry
        if self._keeps_rooms or not isinstance(registry, PolicyRegistry):
            return True
        registry.refresh()
        return registry.discovery_complete

    async def registry(self) -> ResourceRegistry:
        return self._policy.registry

    async def address_of(self, scope: Scope) -> ResourceAddress | None:
        self._refuse_unknown(scope)
        return self._policy.registry.address_of(scope)

    def _refuse_unknown(self, scope: Scope) -> None:
        """Raise for a room in a space whose rooms are not known now: it is not absent."""
        registry = self._policy.registry
        platform, _, cid = scope.id.partition("/")
        if (scope.kind is ScopeKind.ROOM and isinstance(registry, PolicyRegistry)
                and registry.room_unknown(platform, cid)):
            raise RuntimeError("room discovery is incomplete")

    async def scope_exists(self, scope: Scope) -> bool:
        return await self.address_of(scope) is not None

    async def parent_of(self, scope: Scope) -> Scope | None:
        self._refuse_unknown(scope)
        if scope.kind is ScopeKind.ROOM:
            platform, sep, conversation_id = scope.id.partition("/")
            if not sep or not platform.strip() or not conversation_id.strip():
                return None
            convo = self._policy.conversation(platform, conversation_id)
            if convo is None or not convo.unit.strip():
                return None
            return Scope(ScopeKind.UNIT, convo.unit)
        if scope.kind is ScopeKind.SPACE:
            platform, sep, guild_id = scope.id.partition("/")
            if not sep or not platform.strip() or not guild_id.strip():
                return None
            unit = self._policy.registry.space_unit(platform, guild_id)
            return Scope(ScopeKind.UNIT, unit) if unit and unit.strip() else None
        if scope.kind is ScopeKind.UNIT:
            return INSTANCE_SCOPE if self._policy.registry.address_of(scope) is not None else None
        return None

    async def scopes(self) -> tuple[Scope, ...]:
        """Every scope policy.toml admits — the instance, units, spaces, and rooms. Raises while a
        declared space cannot be listed: its rooms would be missing, not absent."""
        rooms = self._policy.rooms()
        registry = self._policy.registry
        if isinstance(registry, PolicyRegistry) and not registry.discovery_complete:
            raise RuntimeError("room discovery is incomplete")
        out: set[Scope] = {INSTANCE_SCOPE}
        out |= {Scope(ScopeKind.UNIT, unit) for unit in self._policy.named_units()}
        out |= {
            Scope(ScopeKind.SPACE, room_scope_id(platform, guild_id))
            for platform, guild_id, _ in self._policy.registry.spaces()
        }
        out |= {Scope(ScopeKind.SPACE, room_scope_id(*server))
                for server in self._policy.registry.given_spaces()}
        for convo in rooms:
            out |= {
                Scope(ScopeKind.ROOM, room_scope_id(convo.platform, cid))
                for cid in convo.ids
            }
        return tuple(sorted(out, key=lambda s: (s.kind.value, s.id)))


class FileGrantStore(GrantStore):
    """Evaluates access questions over the loaded file policy; refuses rebuilds."""

    def __init__(self, policy: Policy) -> None:
        self._policy = policy

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        return tuple(
            allowed()
            if evaluate(question, self._policy.statements, registry) is ContractVerdict.ALLOWED
            else check_denied()
            for question in questions
        )

    async def rebuild(
        self,
        registry: ResourceRegistry,
        statements: Iterable[Statement],
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)


class FileStatementRecord(StatementRecord):
    """Reads statements from the loaded file policy; refuses writes."""

    def __init__(self, policy: Policy) -> None:
        self._policy = policy

    async def all_statements(self) -> tuple[Statement, ...]:
        return tuple(sorted(self._policy.statements, key=statement_row))

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        narrow: Iterable[Subject] = (),
        operation_id: str,
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def tell_in_force(self, resource: ResourceAddress, actions: Iterable[Action]) -> None:
        """Nothing is written here, so nothing comes in force."""

    async def blocked_subjects(self) -> frozenset[Subject]:
        return frozenset()

    async def clear_blocks(self) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)


class FileIdentityRegistry:
    """`IdentityRegistry` for file mode: there is no managed identity
    record, so every verb refuses — correlation, session teardown and state
    checks are managed-mode facts and file mode must not pretend them."""

    async def ensure_identity(
        self, *, external_id: str, traits: dict[str, Any]
    ) -> tuple[Outcome, str | None]:
        return denied(_OPERATOR_MAINTAINED), None

    async def identity_state(self, *, external_id: str) -> CheckResult:
        return unknown_scope("file mode holds no identity record")

    async def identity_traits(
        self, *, external_id: str
    ) -> tuple[Outcome, dict[str, Any] | None]:
        return denied(_OPERATOR_MAINTAINED), None

    async def set_state(self, *, external_id: str, active: bool) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def set_display_name(
        self, *, external_id: str, display_name: str
    ) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def drop_sessions(self, *, external_id: str) -> Outcome:
        return denied(_OPERATOR_MAINTAINED)

    async def aclose(self) -> None:
        ...


class FileLinkRequests(LinkRequestStore):
    """`LinkRequestStore` for file mode: a durable consent row is a managed
    record — there is no place for it in TOML, so recording or committing
    one refuses, and reads answer honestly: nothing is stored."""

    async def create(
        self, link: PendingLink, *, nonces: Mapping[LinkSide, str]
    ) -> PendingLink:
        raise LinkStateError(_OPERATOR_MAINTAINED)

    async def get(self, request_id: str) -> PendingLink | None:
        return None

    async def challenge(self, request_id: str, *, side: LinkSide) -> str | None:
        return None

    async def decide(
        self, operation: Operation, proof: ConsentProof, *, now: datetime
    ) -> PendingLink:
        raise LinkStateError(_OPERATOR_MAINTAINED)

    async def open_for(self, person_id: str, *, now: datetime) -> tuple[PendingLink, ...]:
        return ()

    async def opened_since(self, moment: datetime) -> tuple[PendingLink, ...]:
        return ()

    async def that_brought(self, account_ids: Collection[str]) -> tuple[PendingLink, ...]:
        return ()

    async def close(self, request_id: str) -> None:
        raise LinkStateError(_OPERATOR_MAINTAINED)

    async def begin_commit(
        self, request_id: str, *, owners: Mapping[Identifier, str],
        active_people: frozenset[str], revisions: Mapping[str, str],
        now: datetime, kept: frozenset[str] = frozenset(), brought: frozenset[str] = frozenset(),
    ) -> PendingLink:
        raise LinkStateError(_OPERATOR_MAINTAINED)

    async def mark_committed(self, request_id: str) -> PendingLink:
        raise LinkStateError(_OPERATOR_MAINTAINED)

    async def aclose(self) -> None:
        ...
