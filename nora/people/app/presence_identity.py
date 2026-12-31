"""Selected managed account ownership at the presence write and refresh boundaries."""

from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from typing import TypeVar

from nora.domain.managed import PersonLifecycle, Verdict
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.domain.presence_circles import (
    CircleObservation,
    CircleObservations,
    CircleRecord,
    CircleSharers,
    CircleUnavailableError,
    NoCircleSourceError,
)
from nora.persons import Life360Membership

T = TypeVar("T")
#: What one read records into; `None` for a process that decides no audience.
_Record = Callable[[CircleSharers | None], Awaitable[bool]] | None


class ManagedPresenceAccounts:
    """Resolve provider member IDs without registration, grants or file fallback."""

    def __init__(
        self, bindings: BindingStore, registry: IdentityRegistry,
        observations: CircleObservations | None = None,
        record: CircleRecord | None = None,
    ) -> None:
        self._bindings = bindings
        self._registry = registry
        self._observations = observations
        self._record = record

    async def _owner(self, member_id: str) -> str | None:
        account = await self._bindings.account_for("life360", "member_id", member_id)
        if account is None:
            return None
        person = await self._bindings.canonical_person(account.person_id)
        if person is None or await self._bindings.identity_held(person):
            return None
        if await self._bindings.person_lifecycle(person) is not PersonLifecycle.ACTIVE:
            return None
        state = await self._registry.identity_state(external_id=person)
        if state.verdict is Verdict.UNAVAILABLE:
            raise RuntimeError("managed presence identity is unavailable")
        return person if state.verdict is Verdict.ALLOWED else None

    @asynccontextmanager
    async def recording(self, member_id: str) -> AsyncIterator[str | None]:
        """Keep managed mutations serialized through the dependent fix write."""
        async with self._bindings.mutation():
            yield await self._owner(member_id)

    @asynccontextmanager
    async def refreshing(
        self, person_id: str, members: tuple[tuple[str, str], ...],
    ) -> AsyncIterator[tuple[str, str] | None]:
        """Keep ownership and eligibility current through the provider request."""
        async with self._bindings.mutation():
            canonical = await self._bindings.canonical_person(person_id)
            target = None
            if canonical is not None:
                for circle_id, member_id in members:
                    if await self._owner(member_id) == canonical:
                        target = (circle_id, member_id)
                        break
            yield target

    async def _memberships(
        self, observations: tuple[CircleObservation, ...],
    ) -> tuple[Life360Membership, ...]:
        owners = await self._owners({m for circle in observations for m in circle.member_ids})
        return tuple(Life360Membership(owners[member], member, circle.circle_id)
                     for circle in observations for member in circle.member_ids
                     if member in owners)

    async def _observe(self) -> tuple[CircleObservation, ...]:
        if self._observations is None:
            raise NoCircleSourceError("current provider circle source is unavailable")
        return await self._observations.read()

    async def _established(self, record: _Record, read: Awaitable[T]) -> T:
        """`read`'s result; a failure is recorded unreadable, so no earlier record stands."""
        try:
            return await read
        except Exception:
            if record is not None:
                await record(None)
            raise

    async def _hold(self, record: _Record, circles: CircleSharers) -> None:
        """An audience is served only once the record holds it."""
        if record is not None and not await record(circles):
            raise CircleUnavailableError("current circle membership is not recorded")

    @asynccontextmanager
    async def reading(self) -> AsyncIterator[tuple[Life360Membership, ...]]:
        record = None if self._record is None else self._record()
        observations = await self._established(record, self._observe())
        async with self._bindings.mutation():
            rows = await self._established(record, self._memberships(observations))
            await self._hold(record, {
                circle.circle_id: frozenset(
                    row.person_id for row in rows if row.circle_id == circle.circle_id)
                for circle in observations
            })
            yield rows

    async def current_memberships(self) -> tuple[Life360Membership, ...]:
        async with self.reading() as rows:
            return rows

    async def _circles(
        self, observations: tuple[CircleObservation, ...],
    ) -> dict[str, frozenset[str]]:
        owners = await self._owners({m for circle in observations for m in circle.member_ids})
        return {circle.circle_id: frozenset(
            owners[member] for member in circle.member_ids if member in owners)
            for circle in observations}

    async def _owners(self, member_ids: Collection[str]) -> dict[str, str]:
        """The active person behind each account that has one; asked again if any changed."""
        for _ in range(2):
            held = {identifier.value: account.person_id
                    for account in await self._bindings.accounts_on("life360")
                    for identifier in account.identifiers
                    if identifier.kind == "member_id" and identifier.value in member_ids}
            standings = await self._bindings.standings_of(set(held.values()))
            usable = {s.person.person_id: s.person.kratos_identity_id
                      for s in standings.values() if s.usable}
            states = await self._registry.identity_states(usable)
            if any(state.verdict is Verdict.UNAVAILABLE for state in states.values()):
                raise RuntimeError("managed presence identity is unavailable")
            after = await self._bindings.standings_of(usable)
            if all(person in after and after[person].person.person_id == person
                   for person in usable):
                owners = {member: standings[person].person.person_id
                          for member, person in held.items() if person in standings}
                return {member: person for member, person in owners.items()
                        if person in states and states[person].verdict is Verdict.ALLOWED}
        raise RuntimeError("managed presence identity changed during resolution")

    async def circles_or_none(self) -> dict[str, frozenset[str]] | None:
        """`current_circles`, none where there is no source of them, and None where unread."""
        if self._observations is None:
            return {}
        try:
            return await self.current_circles()
        except Exception:  # noqa: BLE001 — unread circles authorize nobody's location
            return None

    async def current_circles(self) -> dict[str, frozenset[str]]:
        """Resolve each current observed circle to its active canonical people without taking
        the managed mutation lock. Unresolved accounts are nobody; unreadable identity state,
        circle inventory or record raises."""
        record = None if self._record is None else self._record()
        observations = await self._established(record, self._observe())
        circles = await self._established(record, self._circles(observations))
        await self._hold(record, circles)
        return circles
