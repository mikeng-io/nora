"""Commit and close generated intentions through the real admission store."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.agent.ports import adapt
from nora.agent.toolkit.spec import _spec
from nora.domain.identity import room_handle
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.schema import MESSAGES
from nora.memory import ActAuthority, act_pass, parse_intention_operation
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.memory.domain.graph import IntentionForm
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.infra.test_cognitive_graph_admission import (
    ACCOUNT,
    PASS,
    PERSON,
    _rows,
    _service,
    engine,  # noqa: F401
)
from tests.infra.test_condition_matcher import _health
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.test_room_tools import _call

_CONTEXT = replace(PASS, occasion="called", writer="engagement")
_WITNESS = "item:person-event"
_TEXT = "The generated work is finished."
_TRIGGER = {
    "kind": "condition", "form": "predicate",
    "value": {"graph_id": "generated-aggregate", "path": ["state"], "equals": "ready"},
}


def _open(*, form: IntentionForm = "achieve", **changes) -> dict:
    return {
        "content": "Follow up on the generated commitment.",
        "op": "open", "form": form, "delivery": "when_it_comes_up",
        "deadline": "2099-01-01T00:00:00Z",
        "owner": "nora", "owed_to": PERSON.person_id, "citations": ["item-1"],
        "condition": {
            "form": "identity_event",
            "value": {
                "identity_id": PERSON.person_id, "platform": "signal",
                "room": "room-1",
            },
        },
        **changes,
    }


@contextmanager
def _pass(*shown):
    with act_pass(ActAuthority(PASS.unit, pass_context=_CONTEXT), shown=frozenset(shown)):
        yield


def _tool(engine):
    return _make_graph_commit(SimpleNamespace(
        intention_admission=_service(engine), metrics=Metrics(),
    ))


async def _opened(tool, **fields):
    with _pass("item-1"):
        result = await tool([_open(**fields)])
    assert result["status"] == "ok", result
    return result["operations"][0]["id"]


async def _witness(engine):
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=_WITNESS, unit=PASS.unit, kind="item"))
        await conn.execute(sa.insert(MESSAGES).values(
            graph_id=_WITNESS, unit=PASS.unit, platform="signal", conversation_id="room-1",
            origin_room="room-1", conversation_type="group", sender_id=ACCOUNT, ts=2000,
            person_id=PERSON.person_id, identities=[PERSON.person_id], body=_TEXT,
        ))
    await _health(engine, "signal", "up", unit=PASS.unit)


async def test_open_stamps_pass_provenance_and_computes_people_links(engine):
    await SqlCognitiveGraph(engine).create(ENTITY, {
        "id": "entity:person", "unit": PASS.unit, "kind": "entity", "basis": "computed",
        "state": "admitted", "writer": "fixture", "exposure": "internal",
        "name": PERSON.name, "pointer_kind": "identity", "pointer_ref": PERSON.person_id,
    })
    async with engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "item-1").values(
            exposure="internal",
        ))
    graph_id = await _opened(_tool(engine))
    row = (await _rows(engine, INTENTION))[graph_id]
    assert row["exposure"] == "internal"
    assert row["state"] == "open"
    assert {name: row[name] for name in _CONTEXT.provenance()} == _CONTEXT.provenance()
    assert {(r["type"], r["dst_id"], r["basis"]) for r in (await _rows(engine, EDGE)).values()} == {
        ("cites", "item-1", "committed"), ("about", "entity:person", "computed"),
    }


async def test_a_citation_outside_the_pass_shown_set_is_refused(engine):
    with _pass():
        result = await _tool(engine)([_open()])
    assert result["status"] == "refused"
    assert result["operations"][0]["reason"] == "citation_not_shown"
    assert await _rows(engine, INTENTION) == {}


async def test_a_proactive_pass_can_persist_and_revise_its_own_passive_intention(engine):
    tool = _tool(engine)
    context = replace(_CONTEXT, occasion="proactive")
    with act_pass(ActAuthority(context.unit, pass_context=context), shown=frozenset({"item-1"})):
        opened = await tool([_open()])
        assert opened["status"] == "ok"
        base = opened["operations"][0]["id"]
        revised = await tool([_open(op="revise", base=base)])
        assert revised["status"] == "ok"

    rows = await _rows(engine, INTENTION)
    head = rows[revised["operations"][0]["id"]]
    assert head["state"] == "open"
    assert head["delivery_mode"] == "when_it_comes_up"
    assert (head["replaces"], rows[base]["state"]) == (base, "superseded")


def _daily(at: datetime) -> dict:
    return {"kind": "time", "at": f"{at:%a} {at.isoformat()}", "zone": "UTC",
            "recurrence": {"every": "daily", "count": 5}}


_OWN = {"form": "act_event", "value": {"own_delivery": True}}


async def _running(engine, start: datetime, **recurrence) -> tuple[str, dict]:
    """A daily series opened before `start`, which has passed, and the operation that holds it."""
    trigger = _daily(start)
    trigger["recurrence"] |= recurrence
    series = {"delivery": "choose_moment", "trigger": trigger, "condition": _OWN}
    context = replace(_CONTEXT, clock=start - timedelta(days=1))
    with act_pass(ActAuthority(PASS.unit, pass_context=context), shown=frozenset({"item-1"})):
        opened = await _tool(engine)([_open(**series)])
    assert opened["status"] == "ok", opened
    return opened["operations"][0]["id"], series


async def test_a_time_that_has_passed_is_refused_when_newly_set(engine):
    now = datetime.now(UTC)
    late = {"kind": "time", "at": (now - timedelta(hours=1)).isoformat(), "zone": "UTC"}
    with _pass("item-1"):
        result = await _tool(engine)([_open(delivery="choose_moment", trigger=late)])
    assert result["status"] == "refused", result
    [refusal] = result["operations"]
    assert (refusal["reason"], refusal["field"]) == ("invalid_field", "trigger.at")
    assert "passed" in refusal["note"]
    assert await _rows(engine, INTENTION) == {}

    base, series = await _running(engine, now - timedelta(days=1))
    with _pass(base, "item-1"):
        moved = await _tool(engine)([_open(op="revise", base=base, **{
            **series, "trigger": _daily(now - timedelta(hours=3))})])
    assert moved["status"] == "refused", moved
    assert moved["operations"][0]["field"] == "trigger.at"


@pytest.mark.parametrize("change", ["end", "count", "interval", "offset", "migrated"])
async def test_a_running_series_is_revised_with_the_start_it_already_has(engine, change):
    start = (datetime.now(UTC) - timedelta(days=1, hours=1)).replace(microsecond=0)
    base, series = await _running(engine, start)
    trigger = series["trigger"]
    if change == "migrated":  # its anchor and offset are stored, and no operation can say them
        async with engine.begin() as conn:
            await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == base).values(trigger={
                **trigger, "at": start.isoformat(),
                "recurrence": {**trigger["recurrence"], "offset": 2,
                               "anchor": (start - timedelta(days=2)).isoformat()}}))
    rule = {
        "end": {"every": "daily", "until": (start + timedelta(days=3)).isoformat()},
        "count": {"every": "daily", "count": 3}, "interval": {**trigger["recurrence"],
                                                              "interval": 2},
    }.get(change, trigger["recurrence"])
    at = start.astimezone(timezone(timedelta(hours=8))) if change == "offset" else start
    with _pass(base, "item-1"):
        revised = await _tool(engine)([_open(
            op="revise", base=base, content="Say it shorter.",
            **{**series, "trigger": {**trigger, "at": at.isoformat(), "recurrence": rule}})])
    assert revised["status"] == "ok", revised
    following = start + timedelta(days=2)
    assert f"next on {following:%A %Y-%m-%d at %H:%M} (UTC)" in revised["operations"][0]["note"]


_ENDS = (datetime.now(UTC) + timedelta(days=90)).isoformat()


@pytest.mark.parametrize("held", [
    {"condition": _OWN}, {"condition": {"form": "untyped", "value": "The venue answered."}}, {},
    {"form": "maintain", "condition": {"form": "untyped", "value": "The booking stands."},
     "drop_when": {"form": "deadline", "value": {"at": _ENDS}}},
], ids=("sent", "untyped", "answer", "maintain"))
async def test_a_revision_without_a_condition_keeps_the_one_it_holds(engine, held):
    fields = {"deadline": _ENDS, **held}
    base = await _opened(_tool(engine), **fields)
    revision = _open(op="revise", base=base, content="Say it shorter.", **fields)
    del revision["condition"]
    with _pass(base, "item-1"):
        revised = await _tool(engine)([revision])
    assert revised["status"] == "ok", revised
    rows = await _rows(engine, INTENTION)
    head = rows[revised["operations"][0]["id"]]
    assert head["content"] == "Say it shorter."
    for name in ("done_when", "done_when_form", "holds_while", "holds_while_form"):
        assert head[name] == rows[base][name]


async def test_a_revision_into_a_series_does_not_keep_a_condition_no_series_can_end_by(engine):
    base = await _opened(_tool(engine))
    revision = _open(op="revise", base=base, delivery="choose_moment",
                     trigger=_daily(datetime.now(UTC) + timedelta(days=1)))
    del revision["condition"]
    with _pass(base, "item-1"):
        result = await _tool(engine)([revision])
    [refusal] = result["operations"]
    assert (refusal["reason"], refusal["field"]) == ("invalid_field", "condition")
    assert "own_delivery true" in refusal["note"]


@pytest.mark.parametrize("named", ["nora", "nora:nora", f"{PASS.unit}:nora:nora", "a1"])
async def test_nora_is_one_owner_however_she_is_named(engine, named):
    key = f"{PASS.unit}:nora:nora"
    await SqlCognitiveGraph(engine).create(ENTITY, {
        "id": key, "unit": PASS.unit, "kind": "entity", "basis": "computed",
        "state": "admitted", "writer": "fixture", "exposure": "internal",
        "name": "Nora", "pointer_kind": "nora", "pointer_ref": "nora",
    })
    with act_pass(ActAuthority(PASS.unit, pass_context=_CONTEXT),
                  shown=frozenset({"item-1", key}), handles={key: "a1"}):
        result = await _tool(engine)([_open(owner=named)])
    assert result["status"] == "ok", result
    row = (await _rows(engine, INTENTION))[result["operations"][0]["id"]]
    assert (row["owner"], row["identities"]) == ("nora", [PERSON.person_id])


async def test_a_malformed_operation_leaves_its_valid_sibling_admitted(engine):
    tool = adapt(_spec("graph_commit", _tool(engine)))
    with _pass("item-1"):
        result = await _call(tool, operations=[_open(about=["entity:topic"]), _open()])
    assert result["status"] == "refused"
    refused, admitted = result["operations"]
    assert (refused["reason"], refused["field"]) == ("invalid_field", "about")
    assert admitted["status"] == "admitted"
    assert refused.get("note") and admitted.get("note")
    assert set(await _rows(engine, INTENTION)) == {admitted["id"]}


@pytest.mark.parametrize("platform", ["signal", "Signal"])
async def test_commit_resolves_the_destination_and_event_rooms_before_storage(engine, platform):
    room = room_handle("signal:room-1")
    event = {"identity_id": PERSON.person_id, "platform": platform, "room": room}
    graph_id = await _opened(
        _tool(engine), rooms=[room], delivery="choose_moment",
        condition={"form": "identity_event", "value": event},
        trigger={"kind": "condition", "form": "identity_event",
                 "value": {**event, "text": "ready"}},
    )
    row = (await _rows(engine, INTENTION))[graph_id]
    assert row["origin_room"] == "signal:room-1"
    assert row["done_when"]["room"] == row["trigger"]["value"]["room"] == "room-1"
    assert row["done_when"]["platform"] == row["trigger"]["value"]["platform"] == "signal"


async def test_other_unit_missing_and_mismatched_event_rooms_are_equally_unavailable(engine):
    for key, platform in (("signal:room-2", "Signal"), ("signal:missing", "signal"),
                          ("signal:room-1", "Discord")):
        event = {"identity_id": PERSON.person_id, "platform": platform, "room": room_handle(key)}
        with _pass("item-1"):
            result = await _tool(engine)([_open(condition={"form": "identity_event",
                                                           "value": event})])
        assert result["operations"][0]["reason"] == "unresolved_room"
    assert await _rows(engine, INTENTION) == {}


async def test_a_predicate_trigger_is_admitted_through_the_tool(engine):
    tool = adapt(_spec("graph_commit", _tool(engine)))
    with _pass("item-1"):
        result = await _call(tool, operations=[_open(delivery="choose_moment", trigger=_TRIGGER)])
    assert result["status"] == "ok", result
    row = (await _rows(engine, INTENTION))[result["operations"][0]["id"]]
    assert (row["state"], row["delivery_mode"], row["trigger"]) == (
        "open", "choose_moment", _TRIGGER,
    )


@pytest.mark.parametrize(("trigger", "field", "repair"), (
    ({**_TRIGGER, "value": {"graph_id": "generated-aggregate"}}, "trigger.value.path",
     "named field"),
    ({"kind": "condition", "form": "deadline", "value": {"at": "2029-01-01T12:00:00Z"}},
     "trigger.form", "predicate"),
    ({"kind": "condition", "form": "untyped", "value": "When the generated work starts."},
     "trigger.form", "predicate"),
), ids=("undecodable", "deadline", "untyped"))
async def test_admission_refuses_an_invalid_condition_trigger(engine, trigger, field, repair):
    with _pass("item-1"):
        result = await _tool(engine)([_open(delivery="choose_moment", trigger=trigger)])
    assert result["status"] == "refused"
    [refusal] = result["operations"]
    assert (refusal["reason"], refusal["field"]) == ("invalid_field", field)
    assert repair in refusal["note"]
    assert await _rows(engine, INTENTION) == {}


async def test_moving_a_condition_trigger_requires_a_citation(engine):
    tool = _tool(engine)
    base = await _opened(tool, delivery="choose_moment", trigger=_TRIGGER)
    moved = {**_TRIGGER, "value": {**_TRIGGER["value"], "equals": "started"}}
    operation = _open(op="revise", base=base, delivery="choose_moment", trigger=moved)
    with _pass(base, "item-1"):
        refused = await tool([{**operation, "citations": []}])
        accepted = await tool([operation])
    assert refused["status"] == "refused", refused
    assert (refused["operations"][0]["reason"], refused["operations"][0]["field"]) == (
        "trigger_without_evidence", "citations",
    )
    assert accepted["status"] == "ok", accepted
    row = (await _rows(engine, INTENTION))[accepted["operations"][0]["id"]]
    assert (row["replaces"], row["trigger"]) == (base, moved)


async def _act_outcome(engine, act_kind: str, verdict: str) -> str:
    act_id = f"act:{act_kind}-{verdict}"
    act_gid = item_graph_id("nora_act", (act_id,), PASS.unit)
    outcome_gid = item_graph_id("nora_act_outcome", (act_id,), PASS.unit)
    plane = {
        "unit": PASS.unit, "kind": "item", "basis": "observed", "state": "live",
        "exposure": "internal", "writer": "SqlActStore", "identities": [], "lineage": {},
        "asserted_at": sa.func.clock_timestamp(),
    }
    async with engine.begin() as conn:
        for graph_id in (act_gid, outcome_gid):
            await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=PASS.unit, kind="item"))
        await conn.execute(sa.insert(NORA_ACT).values(
            id=act_id, executor="job.run", trigger_id="pass-job", ordinal=0, act_kind=act_kind,
            destination="job", guarantee="unknown", graph_id=act_gid, **plane,
        ))
        await conn.execute(sa.insert(NORA_ACT_OUTCOME).values(
            act_id=act_id, verdict=verdict, graph_id=outcome_gid, **plane,
        ))
    return outcome_gid


async def test_dates_moved_without_news_stop_at_the_bound_until_a_job_finishes(engine):
    tool = _tool(engine)
    head = await _opened(tool)
    for day in (2, 3, 4):
        with _pass(head, "item-1"):
            moved = await tool([
                _open(op="revise", base=head, deadline=f"2099-01-0{day}T00:00:00Z"),
            ])
        assert moved["status"] == "ok", moved
        head = moved["operations"][0]["id"]
        assert (await _rows(engine, INTENTION))[head]["date_moves"] == day - 1
    late = _open(op="revise", base=head, deadline="2099-01-05T00:00:00Z")
    failed = await _act_outcome(engine, "delegation", "failed")
    sent = await _act_outcome(engine, "delivery", "done")
    finished = await _act_outcome(engine, "delegation", "done")
    for own in ("item-1", failed, sent):
        with _pass(head, own):
            refused = await tool([{**late, "citations": [own]}])
        assert (refused["operations"][0]["reason"], refused["operations"][0]["field"]) == (
            "date_move_bound", "citations",
        ), own
    with _pass(head, finished):
        news = await tool([{**late, "citations": [finished]}])
    assert news["status"] == "ok", news
    assert (await _rows(engine, INTENTION))[news["operations"][0]["id"]]["date_moves"] == 0


async def test_drop_writes_the_dropped_ending(engine):
    tool = _tool(engine)
    base = await _opened(tool)
    with _pass(base, "item-1"):
        result = await tool([{"op": "drop", "base": base, "citations": ["item-1"]}])
    assert result["status"] == "ok", result
    row = (await _rows(engine, INTENTION))[result["operations"][0]["id"]]
    assert (row["state"], row["ending"], row["replaces"]) == ("ended", "dropped", base)


@pytest.mark.parametrize("ending", ["achieved", "ceased", "leaked", "unknown", "deadline"])
async def test_drop_refuses_any_other_model_supplied_ending(engine, ending):
    tool = _tool(engine)
    base = await _opened(tool)
    with _pass(base):
        result = await tool([{"op": "drop", "base": base, "ending": ending}])
    assert result["status"] == "refused"
    refusal = result["operations"][0]
    assert (refusal["reason"], refusal["field"]) == ("invalid_field", "ending")
    assert (await _rows(engine, INTENTION))[base]["state"] == "open"


async def test_no_active_pass_cannot_commit(engine):
    result = await _tool(engine)([_open()])
    assert result["status"] == "unavailable"
    assert result["operations"] == [{
        "status": "unavailable", "commit_uncertain": False,
        "note": "The operation could not be submitted.",
    }]
    assert await _rows(engine, INTENTION) == {}


async def test_commit_uncertainty_is_reported_as_unavailable(engine):
    tool = _tool(engine)

    def fail_commit(_conn):
        raise sa.exc.OperationalError(None, None, ConnectionError("generated commit failure"))

    sa.event.listen(engine.sync_engine, "commit", fail_commit)
    try:
        with _pass("item-1"):
            result = await tool([_open()])
    finally:
        sa.event.remove(engine.sync_engine, "commit", fail_commit)
    assert result["status"] == "unavailable"
    assert result["operations"] == [{
        "status": "unavailable", "commit_uncertain": True,
        "note": "Read back the intention before retrying.",
    }]


async def test_close_uses_the_named_message_and_writes_one_closed_by_edge(engine):
    tool = _tool(engine)
    base = await _opened(tool)
    await _witness(engine)
    with _pass(base, _WITNESS):
        result = await tool([{"op": "close", "base": base, "closing_evidence": _WITNESS}])
    assert result["status"] == "ok", result
    assert (await _rows(engine, INTENTION))[base]["ending"] == "achieved"
    with _pass(base, _WITNESS):
        closed = await tool([{"op": "close", "base": base, "closing_evidence": _WITNESS}])
    assert closed["operations"][0]["reason"] == "not_open"
    assert (closed["status"], closed["operations"][0]["status"]) == ("ok", "unneeded")
    edges = (await _rows(engine, EDGE)).values()
    assert [(r["src_id"], r["dst_id"]) for r in edges if r["type"] == "closed_by"] == [
        (base, _WITNESS),
    ]


async def test_a_close_receipt_needs_the_exact_witness(engine):
    tool = _tool(engine)
    base = await _opened(tool)
    await _witness(engine)
    close = {"op": "close", "base": base, "closing_evidence": _WITNESS}
    proposal = parse_intention_operation(close, PASS, zone=HONG_KONG)
    service = _service(engine)
    assert not await service.confirmed(PASS, proposal)
    with _pass(base, _WITNESS):
        assert (await tool([close]))["status"] == "ok"
    assert await service.confirmed(PASS, proposal)
    assert not await service.confirmed(PASS, replace(proposal, witness="item-1"))


async def test_close_refuses_the_wrong_or_unshown_witness(engine):
    tool = _tool(engine)
    base = await _opened(tool)
    await _witness(engine)
    with _pass(base, "item-1"):
        wrong = await tool([{"op": "close", "base": base, "closing_evidence": "item-1"}])
        missing = await tool([{"op": "close", "base": base, "closing_evidence": _WITNESS}])
    assert wrong["operations"][0]["reason"] == "closing_evidence_not_met"
    assert missing["operations"][0]["reason"] == "citation_not_shown"
    assert (await _rows(engine, INTENTION))[base]["state"] == "open"


async def test_close_refuses_an_untyped_condition(engine):
    tool = _tool(engine)
    base = await _opened(
        tool, condition={"form": "untyped", "value": "When the fixture is ready."},
        deadline="2029-01-01T12:00:00Z",
    )
    with _pass(base, "item-1"):
        result = await tool([{"op": "close", "base": base, "closing_evidence": "item-1"}])
    assert result["operations"][0]["reason"] == "untyped_condition"
    assert (await _rows(engine, INTENTION))[base]["state"] == "open"


async def test_revise_stores_the_replacement_and_close_refuses_the_stale_base(engine):
    tool = _tool(engine)
    base = await _opened(tool)
    with _pass(base, "item-1"):
        revised = await tool([_open(op="revise", base=base)])
        closed = await tool([{"op": "close", "base": base, "closing_evidence": "item-1"}])
    assert revised["status"] == "ok", revised
    current = revised["operations"][0]["id"]
    rows = await _rows(engine, INTENTION)
    assert (rows[current]["replaces"], rows[base]["state"]) == (base, "superseded")
    assert closed["operations"][0]["reason"] == "stale_base"


async def test_a_later_commit_can_revise_an_intention_opened_in_the_same_pass(engine):
    tool = _tool(engine)
    with _pass("item-1"):
        opened = await tool([_open()])
        assert opened["status"] == "ok", opened
        base = opened["operations"][0]["id"]
        revised = await tool([_open(op="revise", base=base)])
    assert revised["status"] == "ok", revised
    current = revised["operations"][0]["id"]
    rows = await _rows(engine, INTENTION)
    assert (rows[current]["replaces"], rows[base]["state"]) == (base, "superseded")


async def _wake_tools(scenario, *operations, shown):
    from tests.infra.test_graph_propose import surface, wake_scope
    from tests.infra.test_pass_anchors import NOW, SCOPE

    tool = next(tool for tool in surface(scenario).bind(SCOPE, NOW, lambda: None)
                if tool.tool_name == "graph_commit")
    with wake_scope(*shown):
        return await _call(tool, operations=list(operations))


async def _inferred_topics(scenario, row_id):
    async with scenario.engine.connect() as conn:
        return set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == row_id, EDGE.c.type == "about", EDGE.c.basis == "inferred",
            EDGE.c.state == "live",
        )))


async def test_wake_open_links_a_new_topic_and_rediscover_returns_it(scenario):
    from tests.infra.test_graph_propose import about, topic
    from tests.infra.test_pass_leftovers import opening

    await scenario.item("observed-source")
    result = await _wake_tools(
        scenario, topic(), opening(citations=["observed-source"], about=[about()]),
        shown=("observed-source",),
    )
    assert result["status"] == "ok", result
    new_topic, commitment = result["operations"]
    assert await _inferred_topics(scenario, commitment["id"]) == {new_topic["id"]}
    neighbourhood = commitment["neighbourhood"]
    assert any(kind == "entity" for kind, _ in neighbourhood["keys"])
    assert "Generated subject" in neighbourhood["rows"]
    assert new_topic["id"] not in neighbourhood["rows"]


async def test_decide_writes_committed_rows_and_indexes_about_by_derivation(scenario):
    from tests.infra.test_graph_propose import about, topic
    from tests.infra.test_pass_leftovers import CONTEXT, opening
    from tests.infra.test_retrieval_scope import PERSON as MEMBER
    from tests.infra.test_room_busy import service, slots

    await scenario.item("observed-source")
    await scenario.entity("fixture-person-pointer", pointer_kind="identity", pointer_ref=MEMBER)
    result = await _wake_tools(
        scenario, topic("live-topic"), topic("retired-topic"),
        opening(citations=["observed-source"], owed_to=MEMBER,
                about=[about("live-topic"), about("retired-topic")]),
        shown=("observed-source",),
    )
    live, retired, base = [entry["id"] for entry in result["operations"]]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(EDGE).where(
            EDGE.c.src_id == base, EDGE.c.dst_id == retired, EDGE.c.type == "about",
        ).values(state="retired"))
    context = replace(CONTEXT, occasion="called", writer="engagement")
    tool = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=service(scenario, slots(scenario)), metrics=Metrics(),
    ))))
    before = set(await _rows(scenario.engine, REGISTRY))
    with act_pass(
        ActAuthority(context.unit, pass_context=context),
        shown=frozenset({base, "observed-source"}),
    ):
        revised = await _call(tool, operations=[
            opening(op="revise", base=base, owed_to=MEMBER, citations=["observed-source"]),
        ])
    assert revised["status"] == "ok", revised
    new_id = revised["operations"][0]["id"]
    assert await _inferred_topics(scenario, new_id) == {live}
    registered = await _rows(scenario.engine, REGISTRY)
    written = registered.keys() - before
    edges = (await _rows(scenario.engine, EDGE)).items()
    new_edges = {id_: edge for id_, edge in edges if id_ in written}
    assert written == {new_id, *new_edges}
    assert (await _rows(scenario.engine, INTENTION))[new_id]["basis"] == "committed"
    assert {
        (edge["src_id"], edge["type"], edge["dst_id"], edge["basis"])
        for edge in new_edges.values()
    } == {
        (new_id, "cites", "observed-source", "committed"),
        (new_id, "about", live, "inferred"),
        (new_id, "about", "fixture-person-pointer", "computed"),
    }


async def test_graph_propose_claim_revision_carries_subject_unless_explicitly_replaced(scenario):
    from tests.infra.test_graph_propose import about, claim_payload, propose, topic, wake_scope

    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        opened = await propose(scenario, [topic(), claim_payload(about=[about()])])
        entity, first = [entry["id"] for entry in opened["operations"]]
        revise = await propose(scenario, [claim_payload(op="revise", base=first)])
        [next_head] = revise["operations"]
        assert await _inferred_topics(scenario, next_head["id"]) == {entity}
        explicit = await propose(scenario, [
            topic("replacement"),
            claim_payload(op="revise", base=next_head["id"], about=[about("replacement")]),
        ])
    replacement, new_head = [entry["id"] for entry in explicit["operations"]]
    assert await _inferred_topics(scenario, new_head) == {replacement}


async def test_scheduled_deliveries_with_the_same_topic_and_recipient_are_arbitrated(scenario):
    from tests.infra.test_graph_propose import about
    from tests.infra.test_pass_leftovers import opening
    from tests.infra.test_retrieval_scope import PERSON as MEMBER

    await scenario.item("observed-source")
    await scenario.entity("delivery-topic")
    scheduled = opening(
        owed_to=MEMBER, citations=["observed-source"], delivery="choose_moment",
        trigger={"kind": "time", "at": "Wed 2098-01-01T12:00:00Z", "zone": "UTC"},
        about=[about("delivery-topic")],
    )
    result = await _wake_tools(
        scenario, scheduled, scheduled, shown=("observed-source", "delivery-topic"),
    )
    first, duplicate = result["operations"]
    assert first["status"] == "admitted", result
    assert (duplicate.get("reason"), duplicate.get("field")) == ("duplicate_delivery", first["id"])


async def test_a_called_pass_refuses_the_valid_wake_about_shape(engine):
    operation = _open(about=[{
        "target": "entity:generated-topic", "reasoning": "deduced", "confidence": "high",
    }])
    with _pass("item-1"):
        result = await _tool(engine)([operation])
    [refusal] = result["operations"]
    assert (refusal.get("reason"), refusal.get("field")) == ("invalid_field", "about")


@pytest.mark.parametrize("content", [None, "   "])
async def test_an_intention_without_content_is_refused(engine, content):
    operation = _open()
    del operation["content"]
    if content is not None:
        operation["content"] = content
    with _pass("item-1"):
        result = await _tool(engine)([operation])
    refusal = result["operations"][0]
    assert (refusal.get("reason"), refusal.get("field")) == ("invalid_field", "content")


async def test_an_intention_shows_what_it_is_for(engine):
    sentence = "Check whether the generated room needs a spare projector."
    tool = _tool(engine)
    base = await _opened(tool, content=sentence)
    revised_sentence = "Bring the spare projector to the generated room."
    with _pass(base, "item-1"):
        revised = await tool([_open(op="revise", base=base, content=revised_sentence)])
    assert revised["status"] == "ok", revised
    rows = await _rows(engine, INTENTION)
    assert rows[base]["content"] == sentence
    head = revised["operations"][0]["id"]
    assert rows[head]["content"] == revised_sentence
    await SqlCognitiveGraph(engine).tombstone(
        INTENTION, row_id=head, unit=PASS.unit, content_hash="generated-digest",
    )
    assert (await _rows(engine, INTENTION))[head]["content"] is None


@pytest.mark.parametrize("op", ["close", "drop", "revise"])
async def test_an_intention_stored_without_content_can_still_end(engine, op):
    tool = _tool(engine)
    base = await _opened(tool)
    await _witness(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == base).values(content=None))
    raw = {
        "close": {"op": "close", "base": base, "closing_evidence": _WITNESS},
        "drop": {"op": "drop", "base": base, "citations": ["item-1"]},
        "revise": _open(op="revise", base=base, content="Return the updated lantern."),
    }[op]
    with _pass(base, _WITNESS, "item-1"):
        result = await tool([raw])
    assert result["status"] == "ok", result
    rows = await _rows(engine, INTENTION)
    assert rows[base]["content"] is None
    stored = rows[result["operations"][0]["id"]]
    if op == "revise":
        assert (stored["state"], stored["content"]) == ("open", raw["content"])
    else:
        assert (stored["ending"], stored["content"]) == (
            "achieved" if op == "close" else "dropped", None,
        )



@pytest.mark.parametrize(("case", "field"), [
    ("text", "condition.value.text"), ("deadline", "deadline"),
    ("maintain", "condition.form"), ("drop_when", "drop_when.form"),
])
async def test_an_answer_requires_an_achieve_condition_and_deadline(engine, case, field):
    raw = _open()
    if case == "text":
        raw["condition"]["value"]["text"] = _TEXT
    elif case == "deadline":
        del raw["deadline"]
    elif case == "maintain":
        raw["form"] = "maintain"
    else:
        raw["drop_when"] = raw["condition"]
        raw["condition"] = {"form": "act_event", "value": {"own_delivery": True}}
    with _pass("item-1"):
        result = await _tool(engine)([raw])
    verdict, = result["operations"]
    assert (verdict.get("reason"), verdict.get("field")) == ("invalid_field", field)


@pytest.mark.parametrize(("operation", "room", "with_rooms", "field"), [
    ("open", "signal:room-1", True, None),
    ("open", "signal:room-1", False, None),
    ("revise", "signal:room-1", False, None),
    ("open", "discord:room-1", False, "condition.value.platform"),
    ("open", None, False, "condition.value.room"),
])
def test_a_named_answer_room_key_is_normalized(operation, room, with_rooms, field):
    from nora.memory.domain.admission import Refusal
    from nora.memory.domain.admission_proposals import Revise
    from nora.memory.domain.intention_operations import parse_intention_operation

    raw = _open(op=operation)
    if operation == "revise":
        raw["base"] = "fixture-base"
    if with_rooms:
        raw.update(rooms=["signal:room-1"], delivery="choose_moment", trigger=_TRIGGER)
    value = raw["condition"]["value"]
    if room is None:
        del value["room"]
    else:
        value["room"] = room
    parsed = parse_intention_operation(raw, _CONTEXT, zone=HONG_KONG)
    if field is not None:
        assert parsed == Refusal("invalid_field", field)
        return
    assert not isinstance(parsed, Refusal)
    proposal = parsed.replacement if isinstance(parsed, Revise) else parsed
    assert proposal.condition.value["room"] == "room-1"


@pytest.mark.parametrize(("changes", "repair"), [
    ({"condition": {"form": "deadline", "value": "2099-01-01T12:00:00Z"}}, "top-level deadline"),
    ({"form": "other"}, "achieve or maintain"),
    ({"form": "maintain"}, "act_event, predicate, deadline or untyped"),
    ({"condition": {"form": "untyped", "value": ""}}, "nonempty text"),
    ({"deadline": "soon"}, "offset"),
])
async def test_invalid_field_gives_the_applicable_repair_rule(engine, changes, repair):
    with _pass("item-1"):
        result = await _tool(engine)([_open(**changes)])
    [refusal] = result["operations"]
    assert refusal["reason"] == "invalid_field"
    assert repair in refusal["note"]
    assert ("offset" in refusal["note"]) == ("deadline" in changes)
