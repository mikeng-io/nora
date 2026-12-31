"""`whereis` and its fail-closed disclosure seam.

`test_whereis_refuses_to_disclose_outside_the_circle` proves the gate through
the real `PresenceStore`: somebody outside the circle hears nothing of who is not in the room.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from nora.agent.clearance import Readers
from nora.agent.room import Room
from nora.agent.tool_deps import (
    LocationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.whereis import Circle, Whereis
from nora.domain.lineage import PORTAL, LiveRoom
from nora.domain.presence import PresenceFix, WireState
from nora.infra.sql.engine import create_sql_engine
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.testing import FakeReverseGeocoder, FakeRosterSource
from tests.builders import room_lineage
from tests.fixtures.presence_places import PLACE_UNIT, registered_place_store

GROUP = "Lf2L9zqeNUahRsOz6BA+sTB8aWfbuvqu9vOhpvmJi34="
NORA = frozenset({"+85290000100"})
MILES = frozenset({"+85290000101"})
GRANT = frozenset({"+85290000104"})
STRANGER = frozenset({"+85260000000"})
CIRCLE_ID = "circle-ridgeline"
NOW = 1_000_000_000_000

IDENTITY = """
[persons.miles_novak]
first_name = "Miles"
last_name  = "Novak"
aliases = ["Miles"]
[[persons.miles_novak.signal]]
phone = "+85290000101"

[persons.grant_carver]
first_name = "Grant"
last_name  = "Carver"
aliases = ["Chi"]
[[persons.grant_carver.signal]]
phone = "+85290000104"

[persons.outsider]
first_name = "Sam"
last_name  = "Outsider"
[[persons.outsider.signal]]
phone = "+85260000000"
"""


@pytest.fixture
def persons(tmp_path):
    path = tmp_path / "identity.toml"
    path.write_text(IDENTITY)
    return load_persons(path)


@pytest.fixture
async def store(clean_pg_url, persons):
    s = registered_place_store(create_sql_engine(clean_pg_url), persons, room=GROUP,
                               person="miles_novak", circles=(CIRCLE_ID,))
    yield s
    await s.aclose()


# The circle roster: Miles and Grant. The disclosure seam checks a conversation
# is a SUBSET of these person_ids.
CIRCLE = Circle(circle_id=CIRCLE_ID, person_ids=frozenset({"miles_novak", "grant_carver"}))


def _room(persons, *, members, fail=False, tagger=None):
    return Room(
        platform="signal", conversation_id=GROUP,
        roster_source=FakeRosterSource(groups={GROUP: tuple(members)}, fail=fail),
        persons=persons, self_ids=NORA, tagger=tagger,
    )


def _whereis(persons, store, *, members, fail=False, tagger=None, metrics=None,
             refresher=None, geocoder=None, location=True, circle=None,
             people=("miles_novak", "grant_carver", "pat_ho"), elsewhere=()):
    room = _room(persons, members=members, fail=fail, tagger=tagger)
    return _Asked(
        persons, location, people, elsewhere, room=room, circle=circle or CIRCLE,
        presence=store, refresher=refresher, geocoder=geocoder,
        unit=PLACE_UNIT, metrics=metrics,
    )


async def _cleared(persons, room, *, location=True, circles=(CIRCLE,),
                   people=("miles_novak", "grant_carver", "pat_ho"), elsewhere=()):
    view = await room.scope()
    lineage = room_lineage(persons, GROUP, circles=circles, location=location, people=people,
                           elsewhere=elsewhere)
    live = LiveRoom(frozenset(p.person_id for p in view.people), view.unnamed,
                    view.available, view.degraded)
    return (await Readers(lineage._access, lineage).clearance_for("signal", GROUP, live))[1]


class _Asked:
    """`Whereis` with the clearance of its room, asked for each question as the tool does."""

    def __init__(self, persons, location, people, elsewhere, **parts):
        self._persons, self._parts = persons, parts
        self._where = {"location": location, "people": people, "elsewhere": elsewhere}

    async def locate(self, person, **asked):
        clearance = await _cleared(
            self._persons, self._parts["room"], circles=(self._parts["circle"],), **self._where)
        return await Whereis(clearance=clearance, **self._parts).locate(person, **asked)


class _FakeRefresher:
    """Records who was asked for, and optionally writes a FRESH fix on refresh —
    the collector's job in production. `ok` is what the HTTP round trip returns."""

    def __init__(self, store=None, *, fresh_ts=None, ok=True):
        self.calls: list[str] = []
        self._store = store
        self._fresh_ts = fresh_ts
        self._ok = ok

    async def refresh(self, *, person_id: str) -> bool:
        self.calls.append(person_id)
        if self._store is not None and self._fresh_ts is not None:
            await _record(self._store, person=person_id, ts=self._fresh_ts, address="Live Spot")
        return self._ok


async def _record(store, *, person, ts, address=None, is_driving=None):
    await store.record_fix(fix=PresenceFix(
        circle_id=CIRCLE_ID, person_id=person, ts=ts, lat=22.44, lng=114.02,
        wire_state=WireState.LIVE, recorded_at=ts, address=address, is_driving=is_driving,
    ))


async def test_whereis_returns_the_latest_fix_with_its_age(persons, store):
    await _record(store, person="miles_novak", ts=NOW - 20 * 60_000, address="Yoho Mall")
    w = _whereis(persons, store, members=(MILES, GRANT, NORA))
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "ok"
    assert out["person"] == "Miles Novak"
    assert out["age_seconds"] == 20 * 60          # the fix's age reaches the model
    # DEC-156 follow-through: NO address in the payload — lat/lng instead,
    # for `place_read` to fetch one on demand.
    assert "address" not in out
    assert out["lat"] == 22.44 and out["lng"] == 114.02
    assert out["wire_state"] == "live"
    # Twenty minutes is inside one Life360 heartbeat: a live record.
    assert "stale" not in out
    assert out["recorded_iso"].startswith("2001-09-09T")


async def test_a_fix_past_the_record_edge_says_the_record_stopped(persons, store):
    """Past `STALE_AFTER_MS` the answer says what it is: the last recorded
    position, and that nothing came after. A stale fix is never presented as
    where the person is now, even when the refresh silently fails."""
    await _record(store, person="miles_novak", ts=NOW - 2 * 3_600_000)
    refresher = _FakeRefresher(ok=False)
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), refresher=refresher)
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "ok"
    assert out["stale"] is True
    assert out["recorded_iso"] in out["note"]
    assert "LAST RECORDED" in out["note"]
    assert "live refresh just now got no answer" in out["note"]


async def test_whereis_forces_a_live_refresh_before_reading(persons, store):
    """With a refresher wired `location_read` pings for a fresh fix BEFORE the read, so the
    answer is live, not stale; only for the RESOLVED person, after disclosure passed."""
    await _record(store, person="miles_novak", ts=NOW - 20 * 60_000, address="Old Spot")
    refresher = _FakeRefresher(store, fresh_ts=NOW)      # writes a fresh fix on refresh
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), refresher=refresher)
    out = await w.locate("Miles", now_ms=NOW)
    assert refresher.calls == ["miles_novak"]                # asked for the resolved person
    assert out["status"] == "ok"
    assert out["age_seconds"] == 0                        # the LIVE fix, not the 20-min-old one
    assert "address" not in out


@pytest.mark.parametrize(("age_ms", "driving", "asks"), [
    (2 * 60_000, False, False), (4 * 60_000, False, True), (2 * 60_000, True, True),
    (2 * 60_000, None, True)])
async def test_the_phone_is_asked_unless_somebody_still_was_seen_minutes_ago(
    persons, store, age_ms, driving, asks):
    """An unanswered ping costs the whole wait, so a fix this young answers by itself."""
    await _record(store, person="miles_novak", ts=NOW - age_ms, is_driving=driving)
    refresher = _FakeRefresher(ok=False)
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), refresher=refresher)
    out = await w.locate("Miles", now_ms=NOW)
    assert refresher.calls == (["miles_novak"] if asks else [])
    assert (out["status"], out["age_seconds"]) == ("ok", age_ms // 1000)


async def test_whereis_falls_back_to_the_stored_fix_when_the_refresh_fails(persons, store):
    """Never load-bearing: a refresh that times out / cannot reach the collector
    returns False and writes nothing, and `location_read` still answers from the last
    stored fix rather than «unavailable»."""
    await _record(store, person="miles_novak", ts=NOW - 20 * 60_000, address="Yoho Mall")
    refresher = _FakeRefresher(ok=False)                 # refresh failed, no fresh write
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), refresher=refresher)
    out = await w.locate("Miles", now_ms=NOW)
    assert refresher.calls == ["miles_novak"]
    assert out["status"] == "ok"
    assert "address" not in out                          # no address at all (DEC-156)


# ── on-demand reverse-geocode ────────────────────────────────────────────────
#
# Geocoding is billed per call, so it happens here, lazily, only when locate()
# has nothing cheaper to say — the call-count assertions below are the point of
# these tests, not incidental.

async def test_no_address_is_ever_geocoded_or_carried(persons, store):
    """locate() NEVER geocodes and NEVER carries an address, Life360's own or looked up: the
    geocoder stays untouched, and the coordinate is the fetch surface (`place_read` resolves it)."""
    await _record(store, person="miles_novak", ts=NOW - 5 * 60_000, address="Grand Century Place")
    geocoder = FakeReverseGeocoder("should never be returned")
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), geocoder=geocoder)
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "ok"
    assert "address" not in out
    assert out["lat"] == 22.44 and out["lng"] == 114.02
    assert geocoder.calls == []


async def test_a_saved_place_hit_never_reaches_the_geocoder(persons, store):
    """A household place name is the cheapest, best answer — checked BEFORE
    the geocoder is ever considered, address or no address."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    await _record(store, person="miles_novak", ts=NOW - 5 * 60_000, address=None)
    geocoder = FakeReverseGeocoder("should never be returned")
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), geocoder=geocoder)
    out = await w.locate("Miles", now_ms=NOW)
    assert out["place"] == "Home"
    assert geocoder.calls == []


async def test_no_geocoder_wired_falls_back_to_raw_coordinates(persons, store):
    """Unwired (offline/eval, or an operator who leaves it off): the
    last-resort shape holds — the model gets `lat`/`lng` rather than
    nothing, and nothing crashes for lacking a geocoder."""
    await _record(store, person="miles_novak", ts=NOW - 5 * 60_000, address=None)
    w = _whereis(persons, store, members=(MILES, GRANT, NORA))  # geocoder=None
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "ok"
    assert "address" not in out
    assert out["lat"] == 22.44
    assert out["lng"] == 114.02


async def test_a_geocode_failure_falls_back_to_raw_coordinates_not_a_crash(persons, store):
    """NEVER raises into the tool call — a geocoder outage costs an address,
    never the whole answer."""
    class _RaisingGeocoder:
        async def address_for(self, *, lat, lng):
            raise ConnectionError("geocode unreachable")

    await _record(store, person="miles_novak", ts=NOW - 5 * 60_000, address=None)
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), geocoder=_RaisingGeocoder())
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "ok"
    assert "address" not in out
    assert out["lat"] == 22.44
    assert out["lng"] == 114.02


GUEST = frozenset({"+85299999999"})  # an account of nobody she knows
WITH_SOMEBODY = pytest.mark.parametrize(
    "somebody", [STRANGER, GUEST], ids=["of no room of the unit", "unknown"])


@WITH_SOMEBODY
async def test_a_stranger_closes_no_location_of_who_is_in_the_room(persons, store, somebody):
    """The room's switch says that it is told here, and a group always has somebody unknown."""
    await _record(store, person="miles_novak", ts=NOW)
    metrics = Metrics()
    out = await _whereis(
        persons, store, members=(MILES, GRANT, somebody, NORA), metrics=metrics,
    ).locate("Miles", now_ms=NOW)
    assert out["status"] == "ok" and out["lat"] == 22.44
    assert metrics.get("nora_presence_disclosure_refusals_total", reason="off") == 0


@WITH_SOMEBODY
async def test_whereis_refuses_to_disclose_outside_the_circle(persons, store, somebody):
    """Grant tells it in another group of Miles: here, before a stranger, it is said what is said
    of somebody without any position, and nobody is asked for a fresh one."""
    circle = Circle(CIRCLE_ID, CIRCLE.person_ids, (persons.by_person["grant_carver"],))
    await _record(store, person="grant_carver", ts=NOW)
    refresher = _FakeRefresher()
    where = {"circle": circle, "people": ("miles_novak",),
             "elsewhere": ("miles_novak", "grant_carver")}
    alone = await _whereis(persons, store, members=(MILES, NORA), **where).locate(
        "Grant", now_ms=NOW)
    out = await _whereis(persons, store, members=(MILES, somebody, NORA), refresher=refresher,
                         **where).locate("Grant", now_ms=NOW)
    assert alone["status"] == "ok"
    assert out["status"] == "unavailable" and "lat" not in out and "address" not in out
    assert "no recorded location" in out["note"] and refresher.calls == []


async def test_nobody_is_located_before_strangers_alone(persons, store):
    circle = Circle(CIRCLE_ID, CIRCLE.person_ids, (persons.by_person["miles_novak"],))
    await _record(store, person="miles_novak", ts=NOW)
    out = await _whereis(persons, store, members=(GUEST, NORA), circle=circle, people=()).locate(
        "Miles", now_ms=NOW)
    assert out["status"] == "refused" and "lat" not in out


async def test_nobody_is_located_where_location_is_off(persons, store):
    await _record(store, person="miles_novak", ts=NOW)
    metrics = Metrics()
    out = await _whereis(
        persons, store, members=(MILES, GRANT, NORA), location=False, metrics=metrics,
    ).locate("Miles", now_ms=NOW)
    assert out["status"] == "refused" and "lat" not in out
    assert metrics.get("nora_presence_disclosure_refusals_total", reason="off") == 1


async def test_a_degraded_room_answers_unavailable_and_never_refused(persons, store):
    """A list that could not be read says nothing of who is there, so it is no refusal."""
    await _record(store, person="miles_novak", ts=NOW)
    metrics = Metrics()
    tagger = persons.resolve("signal", "+85290000101")
    w = _whereis(
        persons, store, members=(MILES, GRANT, NORA), fail=True,
        metrics=metrics, tagger=tagger,
    )
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "unavailable"          # not "refused"
    assert "circle" not in out["note"]             # no false claim about the room
    assert "lat" not in out and "address" not in out
    assert metrics.get("nora_presence_disclosure_refusals_total", reason="unread") == 1


async def test_whereis_is_unavailable_and_never_null_island_without_a_fix(persons, store):
    """No stored fix → `unavailable`, never a (0,0) null-island or a guess."""
    w = _whereis(persons, store, members=(MILES, GRANT, NORA))
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "unavailable"
    assert "lat" not in out and "lng" not in out and "address" not in out


async def test_whereis_is_unavailable_when_the_room_cannot_be_read(persons, store):
    await _record(store, person="miles_novak", ts=NOW)
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), fail=True)
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "unavailable"


async def test_whereis_discloses_nothing_on_a_degraded_room_it_cannot_verify(
    persons, store,
):
    """A degraded (tagger-only) view cannot VERIFY group ⊆ circle, so the
    fail-closed guard never discloses on an unverifiable room.

    The STATUS is `unavailable`, not `refused` (R-27): the property that matters
    is that no position escapes, and calling an unread roster a policy refusal
    would put a false sentence about the room in Nora's mouth. See
    `test_a_degraded_room_answers_unavailable_and_never_refused`."""
    await _record(store, person="miles_novak", ts=NOW)
    tagger = persons.resolve("signal", "+85290000101")
    w = _whereis(persons, store, members=(MILES, GRANT, NORA), fail=True, tagger=tagger)
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "unavailable"
    assert "lat" not in out and "address" not in out


async def test_whereis_not_found_for_a_name_not_in_the_room(persons, store):
    w = _whereis(persons, store, members=(MILES, GRANT, NORA))
    out = await w.locate("Nobody", now_ms=NOW)
    assert out["status"] == "not_found"


# ── the DEC-59 wiring: `whereis` as a native tool over this seam ─────────────
#
# The seam above is what the tool CLOSES OVER; these prove the closure in
# `nora.agent.tools.build_tool_specs` composes it honestly: unavailable (never
# a crash, never a guess) when presence is not wired, the seam's own answer
# when it is, and — with several circles — no answer from a circle the room is
# not a verified subset of (R-31 held through the wiring, not just the seam).

from nora.agent.tools import build_tool_specs  # noqa: E402
from nora.agent.whereis import circles_from_persons  # noqa: E402


def _turn(persons, room, *, metrics=None, supplied_unit=None, question="", context_window=40):
    return TurnDeps(
        store=None, conversation_id=GROUP, conversation_type="group", persons=persons,
        deliverer=None, metrics=metrics if metrics is not None else Metrics(), room=room,
        supplied_unit=supplied_unit, question=question, context_window=context_window,
    )


def _whereis_tool(persons, *, room, presence_source=None, presence_circles=(),
                  metrics=None, location=True, refresher=None, clock=None, historical=False):
    turn = _turn(persons, room, metrics=metrics, supplied_unit=PLACE_UNIT)
    loc = LocationDeps(presence_source=presence_source, presence_circles=presence_circles,
                       refresher=refresher)
    mem = MemoryDeps(lineage=room_lineage(persons, GROUP, circles=(*presence_circles, CIRCLE),
                                          location=location))
    collabs = ToolCollaborators(location=loc, memory=mem,
                                runtime=RuntimeDeps(clock=clock, historical=historical))
    specs = build_tool_specs(deps=ToolDeps(turn=turn, collaborators=collabs))
    return next(s for s in specs if s.name == "location_read")


async def test_the_whereis_tool_is_unavailable_when_presence_is_not_wired(persons):
    """Offline/eval compositions and `[presence] enabled=false` build the same
    tool with no reader — it must say «I could not check», never crash and
    never guess (R-5)."""
    spec = _whereis_tool(persons, room=_room(persons, members=(MILES, NORA)))
    out = await spec.call("Miles")
    assert out["status"] == "unavailable"


async def test_a_replayed_location_read_reads_as_of_its_instant_and_never_refreshes(
    persons, store,
):
    await _record(store, person="miles_novak", ts=NOW - 20 * 60_000)
    # Taken a minute before the instant but recorded a minute after it.
    await store.record_fix(fix=PresenceFix(
        circle_id=CIRCLE_ID, person_id="miles_novak", ts=NOW - 60_000, lat=22.5, lng=114.1,
        wire_state=WireState.LIVE, recorded_at=NOW + 60_000,
    ))
    refresher = _FakeRefresher()
    spec = _whereis_tool(
        persons, room=_room(persons, members=(MILES, GRANT, NORA)),
        presence_source=store, presence_circles=(CIRCLE,), refresher=refresher,
        clock=lambda: datetime.fromtimestamp(NOW / 1000, UTC), historical=True,
    )
    out = await spec.call("Miles")
    assert (out["status"], out["lat"], out["age_seconds"]) == ("ok", 22.44, 20 * 60)
    assert refresher.calls == []


async def test_the_whereis_tool_answers_through_the_wired_seam(persons, store):
    await _record(store, person="miles_novak", ts=NOW - 300_000, address="Acme Tower")
    spec = _whereis_tool(
        persons, room=_room(persons, members=(MILES, GRANT, NORA)),
        presence_source=store, presence_circles=(CIRCLE,),
    )
    out = await spec.call("Miles")
    assert out["status"] == "ok"
    assert "address" not in out        # DEC-156: no address — lat/lng is the fetch surface


async def test_the_whereis_tool_never_discloses_via_a_circle_the_room_is_not_in(
    persons, store,
):
    """Two circles wired: the answer comes from the one that holds the person's positions."""
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Yoho Mall")
    outsiders_only = Circle(circle_id="c-other", person_ids=frozenset({"outsider"}))
    spec = _whereis_tool(
        persons, room=_room(persons, members=(MILES, GRANT, NORA)),
        presence_source=store, presence_circles=(outsiders_only, CIRCLE),
    )
    out = await spec.call("Miles")
    assert out["status"] == "ok"
    assert "address" not in out        # DEC-156: no address — lat/lng is the fetch surface


# ── ADR 0015 §3: how to report a status rides in the result ─────────────────

PAT = frozenset({"+85268886688"})
_WITH_PAT = IDENTITY + """
[persons.pat_ho]
first_name = "Pat"
last_name  = "Ho"
aliases = ["Miles"]
[[persons.pat_ho.signal]]
phone = "+85268886688"
"""


async def test_every_non_ok_status_carries_a_note(persons, store, tmp_path):
    """ADR 0015 §3/§6: the description only NAMES the statuses; what to say
    for each is the result's `note`. Every non-ok code path is driven here, so
    a path that loses its note (the reporting rule for that status) goes red."""
    tagger = persons.resolve("signal", "+85290000101")
    path = tmp_path / "with_pat.toml"
    path.write_text(_WITH_PAT)
    with_pat = load_persons(path)
    both = Circle(circle_id=CIRCLE_ID, person_ids=frozenset({"miles_novak", "grant_carver",
                                                            "pat_ho"}))
    cases = {
        "unavailable/unwired": _whereis_tool(
            persons, room=_room(persons, members=(MILES, NORA)),
        ).call("Miles"),
        "unavailable/room": _whereis(
            persons, store, members=(MILES, NORA), fail=True,
        ).locate("Miles", now_ms=NOW),
        "unavailable/degraded": _whereis(
            persons, store, members=(MILES, NORA), fail=True, tagger=tagger,
        ).locate("Miles", now_ms=NOW),
        "unavailable/no_fix": _whereis(
            persons, store, members=(MILES, NORA),
        ).locate("Miles", now_ms=NOW),
        "refused": _whereis(
            persons, store, members=(MILES, NORA), location=False,
        ).locate("Miles", now_ms=NOW),
        "not_found": _whereis(
            persons, store, members=(MILES, NORA),
        ).locate("Nobody", now_ms=NOW),
        "ambiguous": _whereis(
            with_pat, store, members=(MILES, PAT, NORA), circle=both,
        ).locate("Miles", now_ms=NOW),
    }
    for case, pending in cases.items():
        out = await pending
        assert out["status"] == case.split("/")[0], (case, out)
        assert isinstance(out.get("note"), str) and out["note"].strip(), case
        assert "—" not in out["note"] and "–" not in out["note"], case


async def test_an_ok_note_carries_the_rules_its_answer_needs(persons, store):
    """The reporting rules that left the description (carry the age, never
    read lat/lng aloud) arrive with the `ok` they are about, and the place
    and movement clauses only when those fields are there."""
    await _record(store, person="miles_novak", ts=NOW - 20 * 60_000)
    out = await _whereis(persons, store, members=(MILES, GRANT, NORA)).locate(
        "Miles", now_ms=NOW,
    )
    assert out["status"] == "ok"
    assert "age_seconds" in out["note"]
    assert "place_read" in out["note"]
    assert "`place`" not in out["note"]           # no saved place in this answer
    assert "promise" not in out["note"]           # and no movement either


async def test_the_rooms_switch_reaches_the_tool(persons, store):
    await _record(store, person="miles_novak", ts=NOW, address="Trust Tower")
    room = _room(persons, members=(MILES, GRANT, NORA))
    for location, status in ((True, "ok"), (False, "refused")):
        out = await _whereis_tool(
            persons, room=room, presence_source=store, presence_circles=(CIRCLE,),
            location=location,
        ).call("Miles")
        assert out["status"] == status and "Trust Tower" not in str(out)


async def test_a_tool_that_nobody_gave_the_people_of_rooms_locates_nobody(persons, store):
    await _record(store, person="miles_novak", ts=NOW)
    turn = _turn(persons, _room(persons, members=(MILES, NORA)), supplied_unit=PLACE_UNIT)
    loc = LocationDeps(presence_source=store, presence_circles=(CIRCLE,))
    collabs = ToolCollaborators(location=loc)
    specs = build_tool_specs(deps=ToolDeps(turn=turn, collaborators=collabs))
    out = await next(s for s in specs if s.name == "location_read").call("Miles")
    assert out["status"] == "unavailable" and "lat" not in out


def test_circles_from_persons_groups_by_circle_and_skips_unplaced(tmp_path):
    """The tool-side roster derivation: same grouping as the collector's
    `_circles_from_identity`, but LENIENT — an unplaced block is skipped (the
    collector is what refuses over it) and an empty identity yields no circles
    (whereis degrades to unavailable rather than Nora refusing to start)."""
    path = tmp_path / "identity.toml"
    path.write_text(IDENTITY + """
[[persons.miles_novak.life360]]
member_id = "m-miles"
circle_id = "c1"

[[persons.grant_carver.life360]]
member_id = "m-gab"
circle_id = "c1"

[[persons.outsider.life360]]
member_id = "m-sam"
""")
    circles = circles_from_persons(load_persons(path))
    (circle,) = circles
    assert circle.circle_id == "c1"
    assert circle.person_ids == frozenset({"miles_novak", "grant_carver"})
    # R-47: the circle carries its members RESOLVED, not just their ids — that
    # is what lets `location_read` match a NAME against the circle rather than
    # against room membership. Ids alone cannot answer "who did they mean?".
    assert {p.person_id for p in circle.people} == {"miles_novak", "grant_carver"}


def test_circles_from_persons_is_empty_for_an_identity_with_no_life360_blocks(persons):
    assert circles_from_persons(persons) == ()


# ── the at-place answer + saved-place resolution scope ───────────────────────

from nora.agent.whereis import resolvable_places  # noqa: E402
from nora.domain.presence import SavedPlace  # noqa: E402


def _saved(name, *, lat=22.44, lng=114.02, radius=300.0, circle=CIRCLE_ID):
    return SavedPlace(circle_id=circle, place_id=f"p-{name}", name=name,
                      lat=lat, lng=lng, radius_m=radius, updated_ms=NOW)


async def test_whereis_names_the_saved_place_the_fix_sits_inside(persons, store):
    """A fix inside a place's geofence answers with the household's own name
    for the spot, AND the address — both, so the model never guesses. Geometry
    runs server-side; the model sees only names."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Jvvilxgd Road")
    w = _whereis(persons, store, members=(MILES, GRANT, NORA))
    out = await w.locate("Miles", now_ms=NOW)
    assert out["status"] == "ok"
    assert out["place"] == "Home"
    # DEC-156 follow-through: no address — the coordinate is the fetch surface.
    assert "address" not in out
    assert "lat" in out and "lng" in out
    assert "`place`" in out["note"]      # ADR 0015 §3: prefer the household's name


async def test_a_place_of_the_unit_is_not_named_where_only_a_guest_says_where_they_are(
    persons, store,
):
    """Grant is a guest here and shares; nobody of the unit does, so its places are not told."""
    await _record(store, person="grant_carver", ts=NOW)
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    circle = Circle(CIRCLE_ID, frozenset({"grant_carver"}))
    room = {"members": (MILES, GRANT, NORA), "circle": circle}
    out = await _whereis(persons, store, people=("miles_novak",), **room).locate(
        "Grant", now_ms=NOW)
    assert out["status"] == "ok" and "place" not in out and "towards" not in out
    of_unit = await _whereis(persons, store, **room).locate("Grant", now_ms=NOW)
    assert of_unit["place"] == "Home"


async def test_whereis_outside_every_geofence_answers_without_a_place(persons, store):
    """~1.1 km from the saved place with a 300 m radius: no place name, address
    only. A place with no radius cannot contain."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[
        _saved("Home", lat=22.45, lng=114.02, radius=300.0),
        _saved("NoRadius", lat=22.44, lng=114.02, radius=None),
    ])
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Jvvilxgd Road")
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert "place" not in out
    assert "address" not in out        # DEC-156: no address — lat/lng is the fetch surface


async def _places(persons, room, presence, **where):
    return await resolvable_places(
        clearance=await _cleared(persons, room, **where), circles=(CIRCLE,),
        presence=presence, unit=PLACE_UNIT)


async def test_the_circles_places_are_named_where_its_people_may_be_located(persons, store):
    """A closed room resolves nothing, silently: a refusal would confirm the name exists."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    room = _room(persons, members=(MILES, GRANT, NORA))
    assert [p.name for p in await _places(persons, room, store)] == ["Home"]
    assert await _places(persons, room, store, location=False) == ()
    for somebody in (STRANGER, GUEST):
        joined = _room(persons, members=(MILES, GRANT, somebody, NORA))
        assert [p.name for p in await _places(persons, joined, store)] == ["Home"]
        assert await _places(persons, joined, store, location=False) == ()
    nobody = _room(persons, members=(GUEST, NORA))
    assert await _places(persons, nobody, store, people=()) == ()
    unshared = _room(persons, members=(GRANT, GUEST, NORA))
    alone = Circle(CIRCLE_ID, frozenset({"miles_novak"}))
    assert await _places(persons, unshared, store, circles=(alone,)) == ()
    unread = _room(persons, members=(MILES, NORA), fail=True)
    assert await _places(persons, unread, store) is None


class _ThrowingPresence:
    """A presence store whose read RAISES — an unreachable Postgres, not an
    empty table. Behaves like the real store right up to the failure, which is
    the point: a fake that simply returned `[]` would make the bug invisible."""

    async def latest_fix(self, **_kw):
        raise RuntimeError("presence store unreachable")

    async def places_for(self, **_kw):
        raise RuntimeError("presence store unreachable")

    async def window(self, **_kw):
        raise RuntimeError("presence store unreachable")


async def test_a_failed_read_is_none_and_never_an_empty_list(persons):
    """R-27: `()` and a THROWN read are different values; collapsing them would
    render an unreachable presence store as 「你冇 save 過任何地方」 — a confident wrong
    answer — with `status="ok"` in the metrics. An ERROR is never a PASS: `()`
    means «no names you may have», `None` means «I could not check».

    Revert the `except` branch to `return ()` and this reds."""
    room = _room(persons, members=(MILES, GRANT, NORA))
    out = await _places(persons, room, _ThrowingPresence())
    assert out is None                      # not (), which would read as «none saved»


# ── the movement read (DEC-61) ───────────────────────────────────────────────

async def test_whereis_reports_measured_movement_towards_a_saved_place(persons, store):
    """Two fixes closing on the saved place: `moving` and `towards` — measured
    facts, not a forecast. The fix history is the evidence."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[
        _saved("Home", lat=22.46, lng=114.02, radius=300.0),
    ])
    await _record(store, person="miles_novak", ts=NOW - 300_000, address="Far Road")
    # ~1.1km nearer Home five minutes later.
    await store.record_fix(fix=PresenceFix(
        circle_id=CIRCLE_ID, person_id="miles_novak", ts=NOW - 60_000,
        lat=22.45, lng=114.02, wire_state=WireState.LIVE,
        recorded_at=NOW - 60_000, address="Near Road", is_driving=True,
    ))
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert out["moving"] is True
    assert out["towards"] == "Home"
    assert out["driving"] is True


async def test_whereis_reports_still_when_recent_fixes_are_together(persons, store):
    await _record(store, person="miles_novak", ts=NOW - 300_000, address="Same Road")
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Same Road")
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert out["moving"] is False
    assert "towards" not in out


async def test_one_fix_has_no_direction_and_claims_none(persons, store):
    """A single point cannot say moving or still — the keys are ABSENT, the
    honest «cannot tell» (R-5: absence, never a guessed boolean)."""
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Jvvilxgd Road")
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert "moving" not in out and "towards" not in out


async def test_inside_a_place_the_containment_wins_over_movement(persons, store):
    """«at Home» and «moving» cannot both be the headline: inside a geofence
    the movement read is skipped entirely."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    await _record(store, person="miles_novak", ts=NOW - 300_000, address="Far Road")
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Home Road")
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert out["place"] == "Home"
    assert "moving" not in out and "towards" not in out


# ── speed (Life360's own reported ground speed, converted to km/h at parse
# time by `nora.infra.life360.members`; `location_read` only relays it) ───────────

async def test_whereis_reports_speed_when_above_the_jitter_floor(persons, store):
    await store.record_fix(fix=PresenceFix(
        circle_id=CIRCLE_ID, person_id="miles_novak", ts=NOW - 60_000,
        lat=22.44, lng=114.02, wire_state=WireState.LIVE,
        recorded_at=NOW - 60_000, address="Tjnw Highway", speed_kmh=62.3,
    ))
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert out["speed_kmh"] == 62.3
    assert "never promise" in out["note"]   # ADR 0015 §3: measured, not intent


async def test_whereis_omits_speed_when_the_fix_carries_none(persons, store):
    """Life360's own `-1` "unknown" sentinel is already `None` by the time a
    fix reaches the store — `location_read` must not render that as stationary."""
    await _record(store, person="miles_novak", ts=NOW - 60_000, address="Jvvilxgd Road")
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert "speed_kmh" not in out


async def test_whereis_omits_speed_inside_a_saved_place(persons, store):
    """«at Home» and a speed reading cannot both be the headline — indoor GPS
    jitter routinely exceeds the floor, and containment already wins over
    `moving`/`towards` for the identical reason."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    await store.record_fix(fix=PresenceFix(
        circle_id=CIRCLE_ID, person_id="miles_novak", ts=NOW - 60_000,
        lat=22.44, lng=114.02, wire_state=WireState.LIVE,
        recorded_at=NOW - 60_000, address="Home Road", speed_kmh=8.0,
    ))
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert out["place"] == "Home"
    assert "speed_kmh" not in out


async def test_whereis_omits_speed_below_the_jitter_floor(persons, store):
    """A near-zero speed off a stationary phone's GPS noise is omitted, not
    rendered as `0` (R-5: absence, never a manufactured number)."""
    await store.record_fix(fix=PresenceFix(
        circle_id=CIRCLE_ID, person_id="miles_novak", ts=NOW - 60_000,
        lat=22.44, lng=114.02, wire_state=WireState.LIVE,
        recorded_at=NOW - 60_000, address="Jvvilxgd Road", speed_kmh=1.2,
    ))
    out = await _whereis(persons, store, members=(MILES, NORA)).locate(
        "Miles", now_ms=NOW
    )
    assert out["status"] == "ok"
    assert "speed_kmh" not in out


# ── the route tool's saved-place GLUE ────────────────────────────────────────
#
# The seam (`resolvable_places`) and the client (`local_places`) are tested
# separately; these two tests cover the glue at tools.py that turns
# resolvable_places into the client's map, so reverting it to
# `local_places = None` cannot leave R-35's end-to-end path inert under a green
# suite. Subset room → the client receives the Home map under the casefolded
# key; non-subset room → it receives None.

from nora.agent.tools import build_tools  # noqa: E402


class _RecordingRoute:
    """Records the `local_places` it was handed, then answers a fixed ok."""

    def __init__(self):
        self.local_places = "unset"

    async def route(self, origin, destination, *, mode="TRANSIT", arrive_by="",
                    by="", prefer="", depart_after="", local_places=None):
        self.local_places = local_places
        return {"status": "ok", "origin": origin, "destination": destination,
                "mode": "TRANSIT", "duration_seconds": 60, "legs": []}


def _route_search_tool(persons, store, *, members, location=True):
    rec = _RecordingRoute()
    turn = _turn(persons, _room(persons, members=members), supplied_unit=PLACE_UNIT,
                 question="點去")
    loc = LocationDeps(route_source=rec, presence_source=store, presence_circles=(CIRCLE,))
    mem = MemoryDeps(lineage=room_lineage(persons, GROUP, circles=(CIRCLE,), location=location))
    deps = ToolDeps(turn=turn, collaborators=ToolCollaborators(location=loc, memory=mem))
    return {t.tool_name: t for t in build_tools(deps=deps)}["route_search"], rec


async def test_a_subset_room_hands_the_route_client_the_saved_place_map(persons, store):
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    tool, rec = _route_search_tool(persons, store, members=(MILES, GRANT, NORA))
    out = await tool._tool_func(origin="home", destination="Yoho Mall")
    assert out["status"] == "ok"
    assert rec.local_places is not None
    # Casefolded key, and it resolves to the stored Home coordinate.
    assert "home" in rec.local_places
    assert rec.local_places["home"].name == "Home"


async def test_a_room_with_location_off_hands_the_route_client_no_map(persons, store):
    """End to end through the tool: the glue passes None, so «Home» falls through to
    Google's public lookup and the guarded name is never resolved locally."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    tool, rec = _route_search_tool(persons, store, members=(MILES, GRANT, NORA), location=False)
    out = await tool._tool_func(origin="home", destination="Yoho Mall")
    assert out["status"] == "ok"
    assert rec.local_places is None


# ── place_list tool: list names, model picks (the model matches
#    «屋企»→"Home" semantically, no casefold filter) ──────────────────────────

def _place_list_tool(persons, store, *, members, metrics=None, location=True):
    turn = _turn(persons, _room(persons, members=members), metrics=metrics,
                 supplied_unit=PLACE_UNIT)
    loc = LocationDeps(presence_source=store, presence_circles=(CIRCLE,))
    mem = MemoryDeps(lineage=room_lineage(persons, GROUP, circles=(CIRCLE,), location=location))
    deps = ToolDeps(turn=turn, collaborators=ToolCollaborators(location=loc, memory=mem))
    return {t.tool_name: t for t in build_tools(deps=deps)}["place_list"]


async def test_place_list_lists_names_for_a_subset_room(persons, store):
    """The model gets NAMES (never coordinates) and picks the match itself."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[
        _saved("Home"), _saved("Miles Home"), _saved("Acme Tower"),
    ])
    tool = _place_list_tool(persons, store, members=(MILES, GRANT, NORA))
    out = await tool._tool_func()
    assert out["status"] == "ok"
    assert out["names"] == ["Acme Tower", "Home", "Miles Home"]
    # No coordinate anywhere in the payload.
    assert "lat" not in json.dumps(out) and "22.4" not in json.dumps(out)


async def test_place_list_is_empty_for_a_room_with_location_off(persons, store):
    """No names surface, silently, so that there are any is never confirmed."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    tool = _place_list_tool(persons, store, members=(MILES, GRANT, NORA), location=False)
    out = await tool._tool_func()
    assert out["status"] == "ok"
    assert out["names"] == []


async def test_place_list_says_unavailable_when_the_read_fails(persons):
    """A thrown read must not render as `{"status": "ok", "names": []}`: she would say 「你冇
    save 過任何地方」 wrongly. Revert `resolvable_places`' `except` to `return ()` and this reds."""
    metrics = Metrics()
    tool = _place_list_tool(
        persons, _ThrowingPresence(), members=(MILES, GRANT, NORA), metrics=metrics,
    )
    out = await tool._tool_func()
    assert out["status"] == "unavailable"
    assert "names" not in out                    # never an empty list on a failure
    m = "nora_tool_calls_total"
    assert metrics.get(m, tool="place_list", status="unavailable") == 1
    assert metrics.get(m, tool="place_list", status="ok") == 0


async def test_place_list_unavailable_when_presence_not_wired(persons):
    tools = build_tools(deps=ToolDeps(turn=_turn(persons, _room(persons, members=(MILES, NORA)))))
    tool = {t.tool_name: t for t in tools}["place_list"]
    out = await tool._tool_func()
    assert out["status"] == "unavailable"


async def test_every_non_ok_place_list_carries_a_dash_free_note(persons):
    """ADR 0015 §3/§6: the description only NAMES `unavailable`; what to say
    is the result's `note`. Both unavailable paths (unwired, failed read)."""
    turn = _turn(persons, _room(persons, members=(MILES, NORA)))
    unwired = {t.tool_name: t for t in build_tools(deps=ToolDeps(turn=turn))}["place_list"]
    failed = _place_list_tool(persons, _ThrowingPresence(), members=(MILES, GRANT, NORA))
    for case, tool in (("unwired", unwired), ("failed", failed)):
        out = await tool._tool_func()
        assert out["status"] == "unavailable", case
        assert isinstance(out.get("note"), str) and out["note"].strip(), case
        assert "—" not in out["note"] and "–" not in out["note"], case


async def test_a_place_list_ok_note_carries_the_rules_its_list_needs(persons, store):
    """How to use the list left the description and rides with it: the
    match-and-pass clause only when there are names, the ask-instead clause
    only when there are none, and the address clause only with `addresses`."""
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    named = await _place_list_tool(persons, store, members=(MILES, GRANT, NORA))._tool_func()
    assert named["names"] == ["Home"]
    assert "pass that name to route" in named["note"]
    assert "no saved names" not in named["note"]
    assert "street address" not in named["note"]          # no `addresses` here

    empty = await _place_list_tool(
        persons, store, members=(MILES, GRANT, NORA), location=False,
    )._tool_func()
    assert empty["names"] == []
    assert "no saved names" in empty["note"]
    assert "pass that name to route" not in empty["note"]

    await store.replace_places(circle_id=CIRCLE_ID, places=[
        SavedPlace(circle_id=CIRCLE_ID, place_id="p-work", name="Work", lat=22.44,
                   lng=114.02, radius_m=300.0, updated_ms=NOW, address="1 Main St"),
    ])
    addressed = await _place_list_tool(persons, store, members=(MILES, GRANT, NORA))._tool_func()
    assert addressed["addresses"] == {"Work": "1 Main St"}
    assert "street address" in addressed["note"]
    for out in (named, empty, addressed):
        assert "—" not in out["note"] and "–" not in out["note"]


# ---------------------------------------------------------------------------
# Somebody who is not here may be asked about too
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("elsewhere", "status"), [
    (("miles_novak", "grant_carver"), "ok"),
    (("grant_carver",), "unavailable"),
    ((), "unavailable"),
], ids=["told where Miles heard it", "told where Miles is not", "told nowhere"])
async def test_a_circle_member_who_is_not_in_the_room_can_still_be_asked_about(
    persons, store, elsewhere, status,
):
    """Grant is known by name, so it is never «nobody here goes by that». Where he is comes up
    only if everybody here is in a group where he tells it: sharing it with Miles is not enough."""
    circle = Circle(CIRCLE_ID, CIRCLE.person_ids, people=(persons.by_person["grant_carver"],))
    await _record(store, person="grant_carver", ts=NOW)
    whereis = _whereis(persons, store, members=(MILES, NORA), circle=circle,
                       people=("miles_novak",), elsewhere=elsewhere)

    out = await whereis.locate("Grant", now_ms=NOW)

    assert out["status"] == status and ("lat" in out) is (status == "ok")


async def test_everybody_may_ask_in_their_own_chat_where_they_were_themselves(persons, store):
    """No group tells it here: Miles hears of himself and his own places, and nothing of Grant."""
    for person in CIRCLE.person_ids:
        await _record(store, person=person, ts=NOW)
    await store.replace_places(circle_id=CIRCLE_ID, places=[_saved("Home")])
    circle = replace(CIRCLE, people=tuple(persons.by_person[p] for p in sorted(CIRCLE.person_ids)))
    lineage = room_lineage(persons, GROUP, circles=(circle,), location=False)
    mine = (await Readers(lineage._access, lineage).clearance_for(
        PORTAL, "miles_novak", LiveRoom(frozenset({"miles_novak"}))))[1]
    whereis = Whereis(room=_room(persons, members=(MILES, NORA)), circle=circle, presence=store,
                      unit=PLACE_UNIT, clearance=mine)
    assert (await whereis.locate("Miles", now_ms=NOW))["place"] == "Home"
    assert (await whereis.locate("Grant", now_ms=NOW))["status"] == "unavailable"
    others = replace(circle, person_ids=frozenset({"pat_ho"}))
    for held, named in ((circle, ["Home"]), (others, [])):
        places = await resolvable_places(
            clearance=mine, circles=(held,), presence=store, unit=PLACE_UNIT)
        assert [place.name for place in places] == named


async def test_somebody_in_the_room_but_outside_the_circle_still_resolves(
    persons, store,
):
    """The union's other half, and why the room is not simply dropped.

    Someone present but NOT in the circle has no fix to report — but they are a
    person Nora knows, so the honest answer is «I have no recorded location for
    them», not «nobody goes by that». Resolving against the circle ALONE would
    turn that into a `not_found` lie.
    """
    circle = Circle(
        circle_id=CIRCLE_ID,
        person_ids=frozenset({"miles_novak"}),
        people=(persons.by_person["miles_novak"],),
    )
    whereis = _whereis(persons, store, members=(MILES, GRANT, NORA), circle=circle)

    out = await whereis.locate("Grant", now_ms=NOW)

    assert out["status"] == "unavailable"
    assert "Grant" in json.dumps(out, ensure_ascii=False)
