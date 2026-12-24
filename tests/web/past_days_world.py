"""A signed-in person, a circle of three and their recorded past, on the real stores: what the
past-day tests of the door share."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import sqlalchemy as sa

from nora.app.api import build_public_door
from nora.app.audience import AudienceHistory
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.ports import Roster
from nora.domain.presence import WireState
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_FOLD_STATE,
    SOURCE_HEALTH,
)
from nora.location import DaySources, map_routes
from nora.location.domain.rides import RideGuesser
from nora.memory.wire import SqlPastDays
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, named_viewable_rooms
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
#: Midnight of the past day in the installation's timezone, eight hours ahead of UTC.
DAY = datetime(2026, 12, 17, 16, tzinfo=UTC)
BEGAN = DAY - timedelta(days=5)
ROOM, UNIT = ("signal", "room-one"), "family"
ROOM_SCOPE = Scope(ScopeKind.ROOM, room_scope_id(*ROOM))
TOKEN = "synthetic-days-token"  # noqa: S105 — synthetic test fixture
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
#: Nowhere in particular: a stay's spot, and one a kilometre off that a trip passes.
SPOT, ROAD = (1.0, 2.0), (1.01, 2.01)
WINDOW = {"since": DAY.isoformat(), "until": (DAY + timedelta(days=1)).isoformat()}


def ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


async def _register(conn: Any, table: sa.Table, key: str) -> None:
    await conn.execute(sa.insert(REGISTRY).values(
        id=key, unit=UNIT, kind="aggregate", table_name=table.name))


def hour(n: float) -> datetime:
    """`n` hours into the past day."""
    return DAY + timedelta(hours=n)


@dataclass
class World:
    engine: Any
    bindings: FakeBindingStore
    sessions: FakeSessionAuthority
    statements: FakeStatementRecord
    authority: AuthorityService
    presence: PresenceStore
    build: int
    circles: dict[str, frozenset[str]]
    loc_units: dict[tuple[str, str], str]
    routes: tuple[Any, ...] = ()
    metrics: Metrics = field(default_factory=Metrics)

    def app(self) -> Any:
        return build_public_door(routes=self.routes, metrics=self.metrics,
                                 bindings=self.bindings, sessions=self.sessions)

    async def person(self, person_id: str) -> None:
        await self.bindings.register(
            person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE,
                                 display_name=person_id.title()),
            account=ManagedAccount(
                account_id=f"acct-{person_id}", person_id=person_id, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
                state=AccountState.BOUND))
        await self.bindings.set_membership(
            person_id=person_id, scope=ROOM_SCOPE, member=True, source="authored")

    async def shares(self, person_id: str, state: WireState = WireState.LIVE,
                     circle: str = "c1", at: datetime = BEGAN) -> None:
        await self.presence.record_member_state(
            circle_id=circle, person_id=person_id, state=state.value, at_ms=ms(at))

    async def record_policy(self, at: datetime, *, location: bool = True) -> None:
        await SqlRevisionStore(self.engine).record_config(
            file="policy.toml", path="/p", loaded_at=at, hostname="h", content=(
                f'[[conversations]]\nplatform = "{ROOM[0]}"\nid = "{ROOM[1]}"\n'
                f'label = "Room one"\nunit = "{UNIT}"\npersons = ["alice", "bob", "carol"]\n'
                f'location = {"true" if location else "false"}\n'))

    async def record_circles(
        self, at: datetime, circles: Mapping[str, list[str]] | None,
    ) -> None:
        await SqlRevisionStore(self.engine).record_config(
            file="circles", path="", loaded_at=at, hostname="h", content=json.dumps(circles))

    async def record_roster(self, at: datetime, *people: str, available: bool = True) -> None:
        await SqlRoomRosterStore(self.engine).record(
            platform=ROOM[0], conversation_id=ROOM[1], observed_at=at, roster=Roster(
                available=available, members=tuple(frozenset({f"sig-{p}"}) for p in people)))

    async def record_audience(self, at: datetime = BEGAN) -> None:
        await SqlRevisionStore(self.engine).record_config(
            file="config.toml", path="/c", content='[identity]\nbackend = "managed"\n',
            loaded_at=at, hostname="h")
        await self.record_policy(at)
        await self.record_circles(at, {"c1": ["alice", "bob", "carol"]})
        await self.record_roster(at, "alice", "bob", "carol")

    async def computed(self, person_id: str, until: datetime = NOW,
                       ongoing: dict[str, Any] | None = None) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(ROLLUP_FOLD_STATE).values(
                build_id=self.build, subject_id=person_id, pos_recorded_ms=0, pos_rank=0,
                pos_id=0, logical_now_ms=ms(until), frontier_ts=0, open_stay=ongoing))

    async def staying(self, person_id: str, start: datetime, last: datetime) -> None:
        """A stay at `SPOT` in progress since `start`, computed as far as `last`."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.delete(ROLLUP_FOLD_STATE).where(
                ROLLUP_FOLD_STATE.c.subject_id == person_id))
        await self.computed(person_id, ongoing={
            "subject_id": person_id, "person_id": person_id, "circle_id": "c1",
            "started_ts": ms(start), "ended_ts": ms(last), "lat": SPOT[0], "lng": SPOT[1],
            "radius_m": 50.0, "fix_count": 9, "address": None})

    async def polled(self, start: datetime, end: datetime, circle: str = "c1") -> None:
        """The circle read every ten minutes from `start` to `end`."""
        times = range(ms(start), ms(end) + 1, 600_000)
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [{
                "source": "presence", "scope": circle, "event": "poll", "outcome": "ok",
                "at_ms": at} for at in times])

    async def not_polled(self, start: datetime, end: datetime) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.delete(SOURCE_HEALTH).where(
                SOURCE_HEALTH.c.at_ms > ms(start), SOURCE_HEALTH.c.at_ms < ms(end)))

    async def computed_anew(self) -> None:
        """What a person's forgetting leaves until the build is computed again."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO graph_aggregate_revocation"
                " (unit, family, native_key, build_id, revoked_at, restored)"
                " VALUES ('', 'rollup_build', :build, 0, now(), false)"),
                {"build": str(self.build)})

    async def fixes(self, person_id: str, start: datetime, end: datetime, *,
                    circle: str = "c1", spot: tuple[float, float] = SPOT) -> None:
        times = []
        while start < end:
            times.append(start)
            start += timedelta(minutes=30)
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(PRESENCE_FIXES), [{
                "circle_id": circle, "person_id": person_id, "unit": UNIT, "ts": ms(at),
                "lat": spot[0], "lng": spot[1], "accuracy_m": 10.0, "wire_state": "live",
                "recorded_at": ms(at)} for at in [*times, end]])

    async def stay(self, person_id: str, start: datetime, end: datetime, *,
                   place: int | None = None, seen_by: tuple[str, ...] = ("c1",),
                   spot: tuple[float, float] = SPOT) -> str:
        key = f"stay:{person_id}:{ms(start)}"
        async with self.engine.begin() as conn:
            await _register(conn, PRESENCE_STAYS, key)
            await conn.execute(sa.insert(PRESENCE_STAYS).values(
                subject_id=person_id, person_id=person_id, circle_id="c1", started_ts=ms(start),
                ended_ts=ms(end), lat=spot[0], lng=spot[1], radius_m=50.0, fix_count=3,
                place_id=place, build_id=self.build, build_lineage=[], graph_id=key, unit=UNIT,
                asserted_at=end, lineage=[], exposure="location"))
        for circle in seen_by:
            await self.fixes(person_id, start, end, circle=circle, spot=spot)
        return key

    async def trip(self, person_id: str, start: datetime, end: datetime, *,
                   seen_by: tuple[str, ...] = ("c1",)) -> str:
        key = f"trip:{person_id}:{ms(start)}"
        async with self.engine.begin() as conn:
            await _register(conn, PRESENCE_TRIPS, key)
            await conn.execute(sa.insert(PRESENCE_TRIPS).values(
                subject_id=person_id, person_id=person_id, circle_id="c1", started_ts=ms(start),
                ended_ts=ms(end), distance_m=900.0, avg_speed_kmh=20.0, fix_count=2, sequence=[],
                build_id=self.build, build_lineage=[], graph_id=key, unit=UNIT, asserted_at=end,
                lineage=[], exposure="location"))
        for circle in seen_by:
            await self.fixes(person_id, start, end, circle=circle, spot=ROAD)
        return key

    async def place(self, person_id: str, *, kind: str = "unlabeled", label: str | None = None,
                    saved_in: str | None = None, saved_id: str | None = None) -> int:
        """A place of theirs; `saved_in` is the circle that saved it, with `label` as its name."""
        async with self.engine.begin() as conn:
            if saved_in is not None:
                await _register(conn, PRESENCE_PLACES, f"place:{saved_id}")
                await conn.execute(sa.insert(PRESENCE_PLACES).values(
                    circle_id=saved_in, place_id=saved_id, name=label, lat=SPOT[0], lng=SPOT[1],
                    radius_m=100.0, updated_ms=ms(BEGAN), unit=UNIT, graph_id=f"place:{saved_id}",
                    asserted_at=BEGAN, lineage=[], exposure="location"))
            key = f"derived:{person_id}:{saved_id or label}"
            await _register(conn, PRESENCE_DERIVED_PLACES, key)
            return int(await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
                subject_id=person_id, circle_id="c1", lat=SPOT[0], lng=SPOT[1], radius_m=60.0,
                source_kind=kind, place_confidence=1.0, label=label, saved_place_id=saved_id,
                first_seen_ts=0, last_seen_ts=0, build_id=self.build, build_lineage=[],
                graph_id=key, unit=UNIT, asserted_at=BEGAN,
                lineage=[], exposure="location").returning(PRESENCE_DERIVED_PLACES.c.id)))


async def build_world(
    engine: Any, *, episodes: Any = None, circles_fn: Callable[[], Any] | None = None,
    clock: Callable[[], datetime] = lambda: NOW, rides: RideGuesser | None = None,
    grounds: Any = None,
) -> World:
    """Alice asks; Bob and Carol share circle `c1` and the one location room with her now."""
    bindings, statements = FakeBindingStore(), FakeStatementRecord()
    topology = FakeTopologySource(
        rooms={ROOM_SCOPE.id: (UNIT, False)}, units={UNIT: "home"}, workspaces={"home"})
    authority = AuthorityService(bindings, statements, FakeGrantStore(), topology)
    async with engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="", status="current",
        ).returning(ROLLUP_BUILD.c.id))
    world = World(
        engine=engine, bindings=bindings, sessions=FakeSessionAuthority(), statements=statements,
        authority=authority, presence=PresenceStore(engine), build=int(build),
        circles={"c1": frozenset({"alice", "bob", "carol"})}, loc_units={ROOM: UNIT})
    for person_id in ("alice", "bob", "carol"):
        await world.person(person_id)
        await world.shares(person_id)
        await world.computed(person_id)
    await world.polled(BEGAN, NOW)
    world.sessions.mint(TOKEN, PersonSession(
        session_id="sess-alice", external_id="alice", authenticated_at=NOW,
        expires_at=NOW + timedelta(days=1), methods=("code",)))
    await statements.change(add=(Statement(
        Identity("alice"), Action.VIEW,
        ResourceAddress(ResourceKind.GROUP_ROOM, "/".join(ROOM)), Effect.ALLOW, authored(),
    ),), operation_id="op-seed-days")
    await authority.publish()

    async def circles() -> Mapping[str, frozenset[str]]:
        return dict(world.circles)

    world.routes = map_routes(
        past_days=DaySources(
            episodes=episodes or SqlPastDays(engine), audiences=AudienceHistory(engine),
            timezone="Asia/Hong_Kong", kept=timedelta(days=30), poll_gap_ms=900_000,
            together_radius_m=150.0, together_min_ms=600_000, rides=rides),
        store=world.presence, bindings=bindings, clock=clock, grounds=grounds,
        named_rooms=partial(named_viewable_rooms, topology=topology, authority=authority),
        current_circles=circles_fn or circles,
        location_unit=lambda platform, room: world.loc_units.get((platform, room)))
    return world
