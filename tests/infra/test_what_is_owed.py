"""What has to be done by a day, and who owes it to whom, on real Postgres: as reflection writes it,
as the list of threads and what is coming tell it, and as a later pass is shown it."""

from __future__ import annotations

from datetime import timedelta

from nora.memory.adapters.matters import open_matters
from tests.builders import HONG_KONG
from tests.infra.test_graph_propose import about, claim_payload, propose, wake_scope
from tests.infra.test_graph_threads import UNIT, A, B
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_graph_threads_matters import _note, _opened
from tests.infra.test_plan_days import (
    DAY,
    NEXT,
    NOW,
    TODAY,
    _claims,
    _coming,
    _end,
    _start,
    _threads,
)

LONG_AGO = NOW - timedelta(days=40)


async def test_reflection_says_who_owes_what_to_whom_and_a_revision_keeps_it(scenario):
    await scenario.item("observed-source")
    await scenario.entity("entity-ann", pointer_kind="identity", pointer_ref=A)
    await scenario.entity("entity-bo", pointer_kind="identity", pointer_ref=B)
    said = claim_payload(part="situation", sort="ongoing", title="The tickets",
                         content="Bo pays Ann back for the tickets.", about=[about("entity-ann")])
    with wake_scope("observed-source", "entity-ann", "entity-bo"):
        [owed, nobody] = (await propose(scenario, [
            {**said, "due": DAY.isoformat(), "owed_by": "entity-bo", "owed_to": A},
            {**said, "title": "The boat", "content": "Somebody pays Nora for the boat.",
             "apart": "another debt", "owed_by": "somebody-else", "owed_to": "nora"},
        ]))["operations"]
        assert (owed["status"], nobody["status"]) == ("admitted", "admitted"), (owed, nobody)
        assert "owed_by" in nobody["note"] and "owed" not in owed["note"]
        [later] = (await propose(scenario, [{
            **said, "op": "revise", "base": owed["id"], "content": "Bo has paid half."}]))[
                "operations"]
        [done] = (await propose(scenario, [{
            **said, "op": "revise", "base": later["id"], "content": "Ann let it go.",
            "owed_by": "", "owed_to": "", "due": ""}]))["operations"]
    rows = await _claims(scenario)
    told = {name: (row["due"], row["owed_by"], row["owed_to"]) for name, row in (
        ("owed", rows[owed["id"]]), ("nobody", rows[nobody["id"]]), ("later", rows[later["id"]]),
        ("done", rows[done["id"]]))}
    assert told == {"owed": (DAY, B, A), "nobody": (None, None, "nora"), "later": (DAY, B, A),
                    "done": (None, None, None)}
    assert set(rows[owed["id"]]["identities"]) == {A, B}, "who owes it is somebody it concerns"
    assert rows[nobody["id"]]["identities"] == [A]


async def test_the_list_tells_what_is_due_and_overdue_and_who_owes_it(world):
    late = TODAY - timedelta(days=1)
    await _note(world, "claim:slip", "The slip", "ongoing", due=DAY, owed_by=B, owed_to=A,
                identities=[A, B])
    await _note(world, "claim:bill", "The bill", "plan", due=late, owed_by="nora",
                asserted_at=LONG_AGO)
    await _note(world, "claim:old", "The old bill", "plan", due=TODAY - timedelta(days=31),
                asserted_at=LONG_AGO)
    await _note(world, "claim:trip", "The trip", "plan", valid_from=_start(NEXT),
                valid_to=_end(NEXT), due=DAY)
    dinner = await _note(world, "claim:dinner", "The dinner", "plan")
    await world.edge(await _note(world, "claim:table", "Book the table", "plan", due=DAY),
                     dinner, "draws_on")
    told = {thread.title: thread for thread in await _threads(world)}
    assert set(told) == {"The slip", "The bill", "The trip", "The dinner"}
    assert {title: (one.event.date, one.event.due, one.event.overdue)
            for title, one in told.items() if one.event} == {
        "The slip": (DAY, True, False), "The bill": (late, True, True),
        "The trip": (NEXT, False, False)}
    assert told["The dinner"].event is None, "a part's last day is not the day of its matter"
    slip, bill = told["The slip"].owed, told["The bill"].owed
    assert (slip.by.id, slip.to.id, slip.by_nora, slip.to_nora) == (B, A, False, False)
    assert (bill.by, bill.by_nora, bill.to, bill.to_nora) == (None, True, None, False)
    assert told["The trip"].owed is None
    assert sorted(await _coming(world)) == ["Book the table", "The slip", "The trip"]
    done = await _note(world, "claim:done", "Done", "plan", due=late,
                       valid_to=NOW - timedelta(hours=1))
    assert (await _opened(world, done)).event.overdue is False


async def test_a_pass_is_told_what_is_due_before_what_has_no_day(world):
    await _note(world, "claim:slip", "The slip", "ongoing", due=DAY, asserted_at=NOW)
    await _note(world, "claim:soon", "Soon", "plan", valid_to=_end(TODAY), asserted_at=NOW)
    await _note(world, "claim:someday", "Some day", "plan", asserted_at=NOW)
    async with world.scenario.engine.connect() as conn:
        told = [(one.title, one.due) for one in await open_matters(
            conn, UNIT, NOW, 9, zone=HONG_KONG)]
    assert told == [("Soon", None), ("The slip", DAY), ("Some day", None)]


async def test_what_comes_back_is_a_fact_that_a_revision_keeps(scenario):
    await scenario.item("observed-source")
    said = claim_payload(title="Training", summary="Training on Tuesdays at seven.",
                         content="They train every Tuesday at seven.")
    with wake_scope("observed-source"):
        [held] = (await propose(scenario, [{**said, "repeats": {
            "every": "weekly", "at": "2026-12-01T19:00+08:00"}}]))["operations"]
        assert held["status"] == "admitted" and "Comes back every week" in str(
            held["neighbourhood"]), held
        [again] = (await propose(scenario, [{
            **said, "op": "revise", "base": held["id"], "content": "Training moved indoors."}]))[
                "operations"]
    rows = await _claims(scenario)
    assert rows[again["id"]]["repeats"] == rows[held["id"]]["repeats"] == {
        "every": "weekly", "at": "2026-12-01T19:00:00+08:00", "interval": 1}
