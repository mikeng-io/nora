"""Managed-port contract fakes."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Collection, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import quote

from nora.domain.access_contract import (
    Identity,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    ResourceRegistry,
)
from nora.domain.identity import BoundAccount, Identifier
from nora.domain.lineage import PORTAL
from nora.domain.managed import (
    AccountState,
    IdentifierConflictError,
    ManagedAccount,
    ManagedError,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    PersonStanding,
    SourceObservation,
    check_unavailable,
    complete,
    denied,
)
from nora.domain.managed_ports import (
    BindingStore,
    TopologySource,
)
from nora.domain.management import (
    Scope,
    ScopeKind,
)
from nora.domain.resource_registry import (
    room_address,
    space_address,
    unit_address,
    workspace_address,
)
from nora.testing.managed_registry import (
    FakeIdentityRegistry as FakeIdentityRegistry,
)
from nora.testing.managed_registry import (
    FakeLinkRequests as FakeLinkRequests,
)

#: When every operation here was recorded.
RECORDED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakeBindingStore(BindingStore):
    """In-memory bindings with switchable outages."""

    def __init__(self) -> None:
        self._mutation_lock = asyncio.Lock()
        self._person_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.identity_holds: set[tuple[str, str]] = set()
        self.people: dict[str, ManagedPerson] = {}
        self.accounts: dict[str, ManagedAccount] = {}
        self.owners: dict[Identifier, str] = {}  # identifier -> account_id
        self.memberships: dict[tuple[str, Scope], ManagedMembership] = {}
        self.supports: dict[tuple[str, Scope], set[str]] = {}
        self.aliases: dict[str, str] = {}
        self.operations: dict[str, OperationRecord] = {}
        self.scoped_names: dict[tuple[str, Scope], tuple[str, str]] = {}
        self.observations: dict[tuple[str, str, Scope], SourceObservation] = {}
        self.sign_ins_ended: dict[str, int] = {}
        self.announced: list[str] = []
        self.down = False

    def mutation(self) -> AbstractAsyncContextManager[None]:
        self._up()
        return self._mutation_lock

    def person_lock(self, person_id: str) -> AbstractAsyncContextManager[None]:
        self._up()
        return self._person_locks[person_id]

    def _up(self) -> None:
        if self.down:
            raise RuntimeError("fake store is down")

    def _canonical(self, person_id: str) -> str:
        seen: set[str] = set()
        pid = person_id
        while pid in self.aliases and pid not in seen:
            seen.add(pid)
            pid = self.aliases[pid]
        return pid

    async def resolve(self, platform: str, value: str) -> BoundAccount | None:
        self._up()
        for ident, account_id in self.owners.items():
            if ident.platform != platform or ident.value != value:
                continue
            account = self.accounts.get(account_id)
            if account is not None and account.state is AccountState.BOUND:
                return account.bound_account()
        return None

    async def account_for(
        self, platform: str, kind: str, value: str
    ) -> BoundAccount | None:
        self._up()
        ident = Identifier(platform=platform, kind=kind, value=value)
        account = self.accounts.get(self.owners.get(ident, ""))
        if account is None or account.state is not AccountState.BOUND:
            return None
        return account.bound_account()

    async def accounts_for(self, person_id: str) -> tuple[BoundAccount, ...]:
        self._up()
        pid = self._canonical(person_id)
        return tuple(
            a.bound_account()
            for a in self.accounts.values()
            if a.person_id == pid and a.state is AccountState.BOUND
        )

    async def accounts_on(self, platform: str) -> tuple[BoundAccount, ...]:
        self._up()
        return tuple(
            a.bound_account() for a in self.accounts.values()
            if a.platform == platform and a.state is AccountState.BOUND
            and self.people[a.person_id].lifecycle is PersonLifecycle.ACTIVE
        )

    async def identifiers_of(
        self, person_ids: Sequence[str],
    ) -> dict[str, frozenset[tuple[str, str]]]:
        return {one: frozenset(
            (account.platform, identifier.value) for account in await self.accounts_for(one)
            for identifier in account.identifiers) for one in person_ids}

    async def bound_accounts(self, person_ids: Collection[str]) -> tuple[ManagedAccount, ...]:
        self._up()
        return tuple(a for a in self.accounts.values()
                     if a.person_id in person_ids and a.state is AccountState.BOUND)

    async def canonical_person(self, person_id: str) -> str | None:
        self._up()
        pid = self._canonical(person_id)
        return pid if pid in self.people else None

    async def identity_ids(self, person_id: str) -> tuple[str, ...] | None:
        self._up()
        canonical = self._canonical(person_id)
        if canonical not in self.people:
            return None
        return (canonical, *sorted(f for f, s in self.aliases.items() if s == canonical))

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return (await self.identity_ids(person_id) or ())[1:]

    async def persons(self) -> tuple[ManagedPerson, ...]:
        self._up()
        return tuple(
            p for p in sorted(self.people.values(), key=lambda m: m.person_id)
            if p.lifecycle is PersonLifecycle.ACTIVE
        )

    async def identity_held(self, person_id: str) -> bool:
        self._up()
        return any(person in {person_id, self._canonical(person_id)}
                   for person, _ in self.identity_holds)

    async def hold_identity(self, *, person_id: str, operation_id: str) -> Outcome:
        self._up()
        if not operation_id.strip():
            raise ManagedError("an identity hold requires an owning operation")
        canonical = await self.canonical_person(person_id)
        if canonical is None:
            return denied("unknown-person")
        self.identity_holds.add((canonical, operation_id))
        return complete()

    async def release_identity_hold(self, *, person_id: str, operation_id: str) -> Outcome:
        self._up()
        if not operation_id.strip():
            raise ManagedError("an identity hold requires an owning operation")
        for person in {person_id, self._canonical(person_id)}:
            self.identity_holds.discard((person, operation_id))
        return complete()

    async def person_lifecycle(self, person_id: str) -> PersonLifecycle | None:
        self._up()
        person = self.people.get(self._canonical(person_id))
        return person.lifecycle if person else None

    async def person(self, person_id: str) -> ManagedPerson | None:
        self._up()
        return self.people.get(self._canonical(person_id))

    async def account_record(self, account_id: str) -> ManagedAccount | None:
        self._up()
        return self.accounts.get(account_id)

    async def record_for(self, *, account: Identifier) -> ManagedAccount | None:
        self._up()
        held = self.accounts.get(self.owners.get(account, ""))
        if held is None or held.state is not AccountState.BOUND:
            return None
        return held

    async def register(
        self, *, person: ManagedPerson, account: ManagedAccount,
        membership: ManagedMembership | None = None,
    ) -> Outcome:
        self._up()
        if account.person_id != person.person_id:
            raise ManagedError(
                "account.person_id disagrees with the registering person"
            )
        existing = self.people.get(person.person_id)
        if existing is not None:
            person = existing  # idempotent: keep lifecycle/correlation
        current = self.accounts.get(account.account_id)
        if current is not None and current.person_id != person.person_id:
            raise IdentifierConflictError("account id claimed by another person")
        for ident in account.identifiers:
            owner = self.owners.get(ident)
            if owner is None:
                continue
            held = self.accounts.get(owner)
            if held is None:
                continue
            if held.person_id != person.person_id:
                raise IdentifierConflictError(
                    f"{ident} is owned by a different person"
                )
            if owner != account.account_id and held.state is AccountState.BOUND:
                raise IdentifierConflictError(
                    f"{ident} is owned by a different bound account"
                )
        # As a database stamps each row when it is written.
        self.people.setdefault(person.person_id, replace(
            person, registered_at=person.registered_at or datetime.now(UTC)))
        for ident in account.identifiers:
            owner = self.owners.get(ident)
            held = self.accounts.get(owner or "")
            if held is None:
                continue
            # revoked owner on the same person: re-point to this account
            if owner != account.account_id:
                self.owners[ident] = account.account_id
            elif held.state is AccountState.REVOKED:
                held = ManagedAccount(
                    account_id=held.account_id, person_id=held.person_id,
                    platform=held.platform, identifiers=held.identifiers,
                    state=AccountState.BOUND, label=held.label,
                    revision=held.revision + 1,
                )
                self.accounts[owner] = held
        for ident in account.identifiers:
            self.owners.setdefault(ident, account.account_id)
        if current is None:
            self.accounts[account.account_id] = account
        if membership is not None:
            if membership.person_id not in self.people:
                return denied("membership names an absent person")
            self.memberships[(membership.person_id, membership.scope)] = membership
            self.supports.setdefault(
                (membership.person_id, membership.scope), set()
            ).add(membership.source)
        return complete()

    async def bind_identifiers(
        self, *, account_id: str, identifiers: frozenset[Identifier]
    ) -> Outcome:
        self._up()
        held = self.accounts.get(account_id)
        if held is None or held.state is not AccountState.BOUND:
            return denied("account-not-bound")
        wanted = frozenset(identifiers)
        for ident in wanted:
            if ident.platform != held.platform:
                raise ManagedError(
                    "an identifier disagrees with the account's platform"
                )
        for ident in wanted:
            owner = self.owners.get(ident)
            if owner is not None and owner != account_id:
                # bound or revoked — a revoked binding keeps its ownership
                # reserved; nothing here re-points it.
                raise IdentifierConflictError(
                    f"{ident} is owned by a different account"
                )
        added = False
        for ident in wanted:
            if ident not in self.owners:
                self.owners[ident] = account_id
                added = True
        if added:
            self.accounts[account_id] = replace(
                held,
                identifiers=held.identifiers | wanted,
                revision=held.revision + 1,
            )
        return complete()

    async def correlate_kratos(
        self, *, person_id: str, kratos_identity_id: str
    ) -> Outcome:
        self._up()
        person = self.people.get(person_id)
        if person is None:
            return denied("absent")
        if person.kratos_identity_id is None:
            for other in self.people.values():
                if (
                    other.kratos_identity_id == kratos_identity_id
                    and other.person_id != person_id
                ):
                    return denied("kratos-id-claimed")
            self.people[person_id] = ManagedPerson(
                person_id=person.person_id, lifecycle=person.lifecycle,
                kratos_identity_id=kratos_identity_id,
                display_name=person.display_name,
                revision=person.revision + 1, registered_at=person.registered_at,
            )
            return complete()
        if person.kratos_identity_id == kratos_identity_id:
            return complete()
        return denied("kratos-id-mismatch")

    async def set_lifecycle(
        self, *, person_id: str, lifecycle: PersonLifecycle
    ) -> Outcome:
        self._up()
        person = self.people.get(person_id)
        if person is None:
            return denied("absent")
        self.people[person_id] = ManagedPerson(
            person_id=person.person_id, lifecycle=lifecycle,
            kratos_identity_id=person.kratos_identity_id,
            display_name=person.display_name,
            revision=person.revision + 1, registered_at=person.registered_at,
        )
        if lifecycle is PersonLifecycle.SUSPENDED:
            await self.end_client_sign_ins(person_id)
        return complete()

    async def end_client_sign_ins(self, person_id: str) -> Outcome:
        self._up()
        self.sign_ins_ended[person_id] = self.sign_ins_ended.get(person_id, 0) + 1
        return complete()

    async def client_sign_ins_ended(self, person_id: str) -> int | None:
        self._up()
        return self.sign_ins_ended.get(person_id, 0) if person_id in self.people else None

    async def announce_client_sign_ins(self, person_id: str) -> None:
        self._up()
        self.announced.append(person_id)

    async def set_display_name(
        self, *, person_id: str, display_name: str
    ) -> Outcome:
        self._up()
        person = self.people.get(self._canonical(person_id))
        if person is None:
            return denied("absent")
        self.people[person.person_id] = ManagedPerson(
            person_id=person.person_id, lifecycle=person.lifecycle,
            kratos_identity_id=person.kratos_identity_id,
            display_name=display_name,
            revision=person.revision, registered_at=person.registered_at,
        )
        return complete()

    async def set_scoped_name(
        self, *, person_id: str, scope: Scope, nickname: str,
        operation_id: str
    ) -> Outcome:
        self._up()
        if not nickname.strip():
            raise ManagedError("a scoped nickname cannot be blank")
        canonical = self._canonical(person_id)
        person = self.people.get(canonical)
        if person is None:
            return denied("absent-person")
        if person.lifecycle is not PersonLifecycle.ACTIVE:
            return denied("person-suspended")
        self.scoped_names[(canonical, scope)] = (nickname, operation_id)
        return complete()

    async def scoped_name_for(
        self, *, person_id: str, scope: Scope
    ) -> str | None:
        self._up()
        canonical = self._canonical(person_id)
        row = self.scoped_names.get((canonical, scope))
        return None if row is None else row[0]

    async def revoke_binding(self, *, account: Identifier) -> Outcome:
        self._up()
        account_id = self.owners.get(account)
        held = self.accounts.get(account_id or "")
        if held is None or held.state is not AccountState.BOUND:
            return denied("not-bound")
        self.accounts[held.account_id] = ManagedAccount(
            account_id=held.account_id, person_id=held.person_id,
            platform=held.platform, identifiers=held.identifiers,
            state=AccountState.REVOKED, label=held.label,
            revision=held.revision + 1,
        )
        return await self.end_client_sign_ins(held.person_id)

    async def set_membership(
        self, *, person_id: str, scope: Scope,
        member: bool, source: str,
    ) -> Outcome:
        self._up()
        if person_id not in self.people:
            return denied("absent")
        key = (person_id, scope)
        current = self.memberships.get(key)
        if member:
            self.supports.setdefault(key, set()).add(source)
        else:
            self.supports.pop(key, None)
        self.memberships[key] = ManagedMembership(
            person_id=person_id, scope=scope,
            state=MembershipState.MEMBER if member else MembershipState.LEFT,
            source=source,
            revision=(current.revision if current else 0) + 1,
        )
        return complete()

    async def drop_membership_support(
        self, *, person_id: str, scope: Scope, source: str
    ) -> Outcome:
        self._up()
        if person_id not in self.people:
            return denied("absent")
        key = (person_id, scope)
        remaining = self.supports.get(key, set()) - {source}
        current = self.memberships.get(key)
        if remaining:
            self.supports[key] = remaining
            return complete()
        self.supports.pop(key, None)
        self.memberships[key] = ManagedMembership(
            person_id=person_id, scope=scope,
            state=MembershipState.LEFT, source=source,
            revision=(current.revision if current else 0) + 1,
        )
        return complete()

    def _with_sources(self, m: ManagedMembership) -> ManagedMembership:
        return replace(
            m, sources=frozenset(self.supports.get((m.person_id, m.scope), ()))
        )

    async def memberships_for(
        self, person_id: str
    ) -> tuple[ManagedMembership, ...]:
        self._up()
        pid = self._canonical(person_id)
        return tuple(
            self._with_sources(m)
            for (p, _), m in self.memberships.items() if p == pid
        )

    async def standings_of(self, person_ids: Collection[str]) -> dict[str, PersonStanding]:
        self._up()
        found = {}
        for asked in person_ids:
            if (person := await self.person(asked)) is not None:
                found[asked] = PersonStanding(
                    person, await self.identity_ids(asked) or (person.person_id,),
                    await self.identity_held(asked))
        return found

    async def rosters_of(
        self, scopes: Collection[Scope],
    ) -> dict[Scope, tuple[ManagedMembership, ...]]:
        self._up()
        return {scope: await self.members_of(scope) for scope in scopes}

    async def members_of(self, scope: Scope) -> tuple[ManagedMembership, ...]:
        self._up()
        return tuple(
            self._with_sources(m)
            for (_, s), m in self.memberships.items()
            if s == scope and m.state is MembershipState.MEMBER
        )

    async def consolidate(self, *, survivor: str, former: str) -> Outcome:
        self._up()
        if survivor not in self.people:
            return denied("absent-survivor")
        if former not in self.people:
            return complete() if self.aliases.get(former) == survivor else denied("absent-former")
        if (
            self.people[survivor].lifecycle is not PersonLifecycle.ACTIVE
            or self.people[former].lifecycle is not PersonLifecycle.ACTIVE
        ):
            return denied("person-inactive")
        for account_id, account in self.accounts.items():
            if account.person_id == former:
                self.accounts[account_id] = replace(
                    account, person_id=survivor,
                    revision=account.revision + 1,
                )
        for (pid, scope), sources in list(self.supports.items()):
            if pid == former:
                self.supports.setdefault((survivor, scope), set()).update(sources)
                del self.supports[(pid, scope)]
        fallen = {s: m for (p, s), m in self.memberships.items() if p == former}
        for scope in fallen:
            del self.memberships[(former, scope)]
        for scope in {
            s for (p, s) in self.supports if p == survivor
        } | set(fallen):
            existing = self.memberships.get((survivor, scope))
            fallen_m = fallen.get(scope)
            member = bool(self.supports.get((survivor, scope)))
            self.memberships[(survivor, scope)] = ManagedMembership(
                person_id=survivor, scope=scope,
                state=MembershipState.MEMBER if member else MembershipState.LEFT,
                source=(existing.source if existing is not None
                        else fallen_m.source if fallen_m is not None
                        else "consolidation"),
                revision=max(
                    existing.revision if existing is not None else 0,
                    fallen_m.revision if fallen_m is not None else 0,
                ) + 1,
            )
        # The survivor's own same-scope nickname wins on a collision.
        for (pid, scope), row in list(self.scoped_names.items()):
            if pid == former:
                self.scoped_names.setdefault((survivor, scope), row)
                del self.scoped_names[(pid, scope)]
        self.aliases.update({f: survivor for f, s in self.aliases.items() if s == former})
        self.aliases[former] = survivor
        self.identity_holds = {
            (survivor if p == former else p, op)
            for (p, op) in self.identity_holds
        }
        del self.people[former]
        self.people[survivor] = replace(
            self.people[survivor], revision=self.people[survivor].revision + 1,
        )
        return complete()

    async def add_alias(self, *, former_id: str, person_id: str) -> Outcome:
        self._up()
        if former_id in self.people:
            return denied("former id is a live person")
        existing = self.aliases.get(former_id)
        if existing is not None and existing != person_id:
            return denied("alias points elsewhere")
        if person_id not in self.people:
            return denied("absent")
        self.aliases[former_id] = person_id
        return complete()

    async def record_operation(self, record: OperationRecord) -> Outcome:
        self._up()
        existing = self.operations.get(record.operation_id)
        if existing is None:
            self.operations[record.operation_id] = replace(record, recorded_at=RECORDED_AT)
            return complete()
        if existing.kind != record.kind or existing.snapshot != record.snapshot:
            raise OperationConflictError(
                f"{record.operation_id} recorded a different effect"
            )
        return complete()  # replay of the SAME effect is a no-op

    async def operation(self, operation_id: str) -> OperationRecord | None:
        self._up()
        return self.operations.get(operation_id)

    async def update_operation(self, record: OperationRecord) -> Outcome:
        self._up()
        if record.operation_id not in self.operations:
            return denied("absent")
        # As the table does: who asked, and when, are written once.
        held = self.operations[record.operation_id]
        self.operations[record.operation_id] = replace(
            record, actor=held.actor, recorded_at=held.recorded_at)
        return complete()

    async def incomplete_operations(self) -> tuple[OperationRecord, ...]:
        self._up()
        return tuple(
            r for r in self.operations.values()
            if r.state is not OperationJournalState.COMPLETE
        )

    async def latest_profile_operation(
        self, person_id: str, *, scope: Scope | None = None
    ) -> OperationRecord | None:
        self._up()
        wanted = (
            None if scope is None
            else {"kind": scope.kind.value, "id": scope.id}
        )
        # `operations` is an insertion-ordered journal: the last matching
        # record is the newest intent for THIS profile target.
        for record in reversed(list(self.operations.values())):
            if (record.kind == "update_profile"
                    and record.snapshot.get("target_person") == person_id
                    and record.snapshot.get("profile_scope") == wanted):
                return record
        return None

    async def observation_for(
            self, *, service: str, collection: str,
            scope: Scope) -> SourceObservation | None:
        self._up()
        return self.observations.get((service, collection, scope))

    async def record_observation(self, observation: SourceObservation) -> Outcome:
        self._up()
        o = observation
        self.observations[(o.service, o.collection, o.scope)] = o
        return complete()

    async def aclose(self) -> None:
        ...


def _fake_space_address(space_id: str) -> ResourceAddress:
    platform, sep, guild_id = space_id.partition("/")
    if sep and platform.strip() and guild_id.strip():
        return space_address(platform, guild_id)
    return ResourceAddress(ResourceKind.SPACE, quote(space_id, safe=""))


def _fake_room_address(room_id: str) -> ResourceAddress:
    platform, sep, cid = room_id.partition("/")
    if sep and platform.strip() and cid.strip():
        return room_address(platform, cid)
    return ResourceAddress(ResourceKind.GROUP_ROOM, quote(room_id, safe=""))


class _FakeRegistry:
    """Point-in-time `ResourceRegistry` snapshot built from `FakeTopologySource`."""

    def __init__(
        self,
        resources: dict[ResourceAddress, RegisteredResource],
        workspaces: frozenset[ResourceAddress],
        primary: ResourceAddress | None,
    ) -> None:
        self._resources = resources
        self._workspaces = workspaces
        self._primary = primary

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None:
        if address.kind is ResourceKind.DIRECT_ROOM and self._primary is not None:
            return self._resources.get(address, RegisteredResource(address, self._primary))
        return self._resources.get(address)

    def registered(self) -> tuple[RegisteredResource, ...]:
        return tuple(self._resources.values())

    def workspaces(self) -> frozenset[ResourceAddress]:
        return self._workspaces

    def primary_unit(self) -> ResourceAddress | None:
        return self._primary

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None:
        if address.kind is ResourceKind.DIRECT_ROOM and self.lookup(address) is not None:
            return Identity(address.key)
        return None


class FakeTopologySource(TopologySource):
    """Declared scopes + parents + ResourceRegistry. `down=True` raises like a real read
    failure; an undeclared scope answers `False`/`None`, distinctly."""

    def __init__(
        self,
        *,
        rooms: dict[str, tuple[str, bool] | str] | None = None,
        units: dict[str, str] | None = None,
        workspaces: set[str] | None = None,
        spaces: dict[str, str] | None = None,
        room_spaces: dict[str, str] | None = None,
        room_aliases: dict[str, str] | None = None,
        primary_unit: str | None = None,
    ) -> None:
        # rooms: room_scope_id -> (unit, open) or unit; spaces: space_scope_id -> unit
        # room_spaces: room_scope_id -> space_scope_id; room_aliases: alt_id -> canonical_id
        self.rooms: dict[str, tuple[str, bool] | str] = dict(rooms or {})
        self.units: dict[str, str] = dict(units or {})
        self.workspaces: set[str] = set(workspaces or set())
        self.spaces: dict[str, str] = dict(spaces or {})
        self.room_spaces: dict[str, str] = dict(room_spaces or {})
        self.room_aliases: dict[str, str] = dict(room_aliases or {})
        self.primary_unit: str | None = primary_unit
        self.down = False
        self.partial = False  # as in a process that cannot list a space's rooms

    async def rooms_known(self) -> bool:
        return not self.partial

    def _room_unit(self, room_id: str) -> str | None:
        canonical = self.room_aliases.get(room_id, room_id)
        entry = self.rooms.get(canonical)
        if entry is None:
            return None
        return entry[0] if isinstance(entry, tuple) else entry

    async def registry(self) -> ResourceRegistry:
        if self.down:
            raise RuntimeError("fake topology is down")
        resources: dict[ResourceAddress, RegisteredResource] = {}
        ws_addrs = frozenset(workspace_address(w) for w in self.workspaces)
        for ws in ws_addrs:
            resources[ws] = RegisteredResource(ws, None)
        for u, w in self.units.items():
            addr = unit_address(u)
            resources[addr] = RegisteredResource(addr, workspace_address(w))
        for s, u in self.spaces.items():
            addr = _fake_space_address(s)
            resources[addr] = RegisteredResource(addr, unit_address(u))
        for r in self.rooms:
            unit = self._room_unit(r)
            if unit is None:
                continue
            addr = _fake_room_address(r)
            space_id = self.room_spaces.get(r)
            parent = _fake_space_address(space_id) if space_id is not None else unit_address(unit)
            resources[addr] = RegisteredResource(addr, parent)
        primary = (
            unit_address(self.primary_unit)
            if self.primary_unit is not None and self.primary_unit in self.units
            else None
        )
        return _FakeRegistry(resources, ws_addrs, primary)

    async def address_of(self, scope: Scope) -> ResourceAddress | None:
        if self.down:
            raise RuntimeError("fake topology is down")
        if scope.kind is ScopeKind.WORKSPACE:
            return workspace_address(scope.id) if scope.id in self.workspaces else None
        if scope.kind is ScopeKind.UNIT:
            return unit_address(scope.id) if scope.id in self.units else None
        if scope.kind is ScopeKind.SPACE:
            return _fake_space_address(scope.id) if scope.id in self.spaces else None
        platform, _, person = scope.id.partition("/")
        if platform == PORTAL:
            held = bool(person) and person == person.strip() and self.primary_unit in self.units
            return ResourceAddress(ResourceKind.DIRECT_ROOM, person) if held else None
        canonical = self.room_aliases.get(scope.id, scope.id)
        return _fake_room_address(canonical) if canonical in self.rooms else None

    async def scope_exists(self, scope: Scope) -> bool:
        return await self.address_of(scope) is not None

    async def parent_of(self, scope: Scope) -> Scope | None:
        if self.down:
            raise RuntimeError("fake topology is down")
        if scope.kind is ScopeKind.ROOM:
            unit = self._room_unit(scope.id)
            if unit is None and await self.address_of(scope) is not None:
                unit = self.primary_unit
            return Scope(ScopeKind.UNIT, unit) if unit is not None else None
        if scope.kind is ScopeKind.SPACE:
            unit = self.spaces.get(scope.id)
            return Scope(ScopeKind.UNIT, unit) if unit is not None else None
        if scope.kind is ScopeKind.UNIT:
            ws = self.units.get(scope.id)
            return Scope(ScopeKind.WORKSPACE, ws) if ws is not None else None
        return None

    async def scopes(self) -> tuple[Scope, ...]:
        if self.down:
            raise RuntimeError("fake topology is down")
        return tuple(sorted(
            {Scope(ScopeKind.ROOM, r) for r in self.rooms}
            | {Scope(ScopeKind.ROOM, alias) for alias in self.room_aliases}
            | {Scope(ScopeKind.SPACE, s) for s in self.spaces}
            | {Scope(ScopeKind.UNIT, u) for u in self.units}
            | {Scope(ScopeKind.WORKSPACE, w) for w in self.workspaces},
            key=lambda s: (s.kind.value, s.id),
        ))


class UnavailableAccess:
    """Fail closed with unavailable when authority cannot answer. Delegate all calls except
    permitted to the real facade."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def permitted(self, **kwargs):
        return check_unavailable()
