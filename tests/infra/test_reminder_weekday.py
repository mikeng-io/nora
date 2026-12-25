"""A reminder's day is written with its weekday, so that a wrong day shows before it is set."""

from tests.infra.test_graph_commit import (
    INTENTION,
    _open,
    _pass,
    _rows,
    _tool,
    engine,  # noqa: F401
)


async def _outcome(engine, *shown, **fields):  # noqa: F811
    with _pass("item-1", *shown):
        [outcome] = (await _tool(engine)([_open(delivery="choose_moment", **fields)]))["operations"]
    return outcome


async def test_a_newly_set_time_without_its_weekday_is_refused_with_the_weekday_it_has(engine):  # noqa: F811
    bare = {"kind": "time", "at": "2098-01-01T12:00:00Z", "zone": "UTC"}
    refused = await _outcome(engine, trigger=bare)
    assert (refused["reason"], refused["field"]) == ("no_weekday", "trigger.at")
    assert "2098-01-01 is a Wednesday. If that is the day they mean, write Wed" in refused["note"]
    assert await _rows(engine, INTENTION) == {}

    held = await _outcome(engine, trigger={**bare, "at": f"Wed {bare['at']}"})
    assert held["status"] == "admitted", held
    revision = {"op": "revise", "base": held["id"]}
    moved = await _outcome(
        engine, held["id"], **revision, trigger={**bare, "at": "2098-01-02T12:00:00Z"})
    assert (moved["reason"], "is a Thursday" in moved["note"]) == ("no_weekday", True)
    restated = await _outcome(engine, held["id"], **revision, trigger=bare)
    assert restated["status"] == "admitted", restated


async def test_a_missing_weekday_joins_a_refusal_that_is_due_and_not_that_of_a_passed_time(engine):  # noqa: F811
    bare = {"kind": "time", "at": "2098-01-01T12:00:00Z", "zone": "UTC"}
    unfinished = await _outcome(engine, trigger=bare, deadline=None)
    assert unfinished["field"] == "deadline"
    assert "Add deadline" in unfinished["note"] and "is a Wednesday" in unfinished["note"]
    passed = await _outcome(engine, trigger={**bare, "at": "2020-01-01T12:00:00Z"})
    assert "passed" in passed["note"] and "is a Wednesday" not in passed["note"]
