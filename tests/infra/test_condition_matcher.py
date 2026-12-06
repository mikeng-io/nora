"""Observed witnesses settle only the conditions they prove."""

# ruff: noqa: F811 - pytest resolves imported fixture names.

from dataclasses import replace
from datetime import timedelta
from typing import cast

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LineageEntry
from nora.domain.observations import Observation, Operation, PollPayload, SourceScope
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.schema import (
    MESSAGES,
    PLATFORM_OBJECT_STATE,
    ROLLUP_OUTING,
    ROW_HISTORY,
    SOCIAL_ITEM,
    SOURCE_HEALTH,
)
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.condition_sources import ConditionSources
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.acts import Outcome, Verdict
from nora.memory.wire import condition_matcher
from nora.subject import sandbox_as_of
from tests.infra.test_act_envelope import _act
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_item_registration import (
    _AT,
    _MS,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)


async def _intention(
    engine, id_, form, value, *, mode="achieve", drop=None, unit=_UNIT,
    origin_room=_ROOM, asserted_at=_AT, exposure="internal", **fields,
):
    role = "done_when" if mode == "achieve" else "holds_while"
    graph = SqlCognitiveGraph(engine)
    await graph.create(INTENTION, {
        "id": id_, "unit": unit, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": exposure,
        "origin_room": origin_room, "owner": "generated-nora", "owed_to": _PERSON,
        "form": mode, role: value, f"{role}_form": form, "asserted_at": asserted_at,
        "delivery_mode": "choose_moment" if fields.get("trigger") else "when_it_comes_up",
        **({"drop_when": drop[1], "drop_when_form": drop[0]} if drop else {}), **fields,
    })


async def _health(engine, source, outcome, unit=_UNIT, scope="", *, at=_AT, event="transition"):
    async with engine.begin() as conn:
        values = {
            "source": source, "scope": scope, "event": event, "outcome": outcome,
            "detail": "", "at_ms": int(at.timestamp() * 1000), "recorded_at": at,
        }
        planes = await _registration().planes(
            conn, SOURCE_HEALTH, unit=unit, occurred_at=at,
        )
        await conn.execute(sa.insert(SOURCE_HEALTH).values(**values, **planes))


def _platform_act(*, destination=f"signal:{_ROOM}"):
    act = _act(context=None)
    return replace(act, identity=replace(act.identity, executor="platform.reply"),
                   destination=destination)


async def _endings(engine):
    return {key: row["ending"] for key, row in (await _rows(engine, INTENTION)).items()}


async def _edges(engine, edge_type="closed_by"):
    return {
        row["src_id"]: row for row in (await _rows(engine, EDGE)).values()
        if row["type"] == edge_type
    }


@pytest.mark.parametrize("verdict", ["done", "failed", "uncertain"])
async def test_only_the_named_done_act_closes_its_intention(engine, verdict):
    act = _platform_act()
    act = replace(act, authority=replace(act.authority, unit=_UNIT, intention="waiting"))
    store = SqlActStore(engine, _registration())
    await _intention(engine, "waiting", "act_event", {"act_id": act.identity.id})
    await _intention(engine, "unrelated", "act_event", {"act_id": "generated-other"})
    await _health(engine, "signal", "up")
    assert await store.reserve(act)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None, "unrelated": None}
    await store.observe(act, Outcome(cast(Verdict, verdict)))
    await matcher.run_once()
    await matcher.run_once()
    expected = "achieved" if verdict == "done" else None
    assert await _endings(engine) == {"waiting": expected, "unrelated": None}
    (outcome,) = (await _rows(engine, NORA_ACT_OUTCOME)).values()
    edges = await _edges(engine)
    assert list(edges) == (["waiting"] if expected else [])
    if expected:
        assert edges["waiting"]["dst_id"] == outcome["graph_id"]
        assert edges["waiting"]["basis"] == "computed"
    failed = tuple(s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "failed_act")
    assert tuple(s.graph_id for s in failed) == (
        (outcome["graph_id"],) if verdict == "failed" else ()
    )


async def test_failed_act_ends_maintain_intention_with_its_outcome_as_witness(engine):
    act = _platform_act()
    act = replace(act, authority=replace(act.authority, unit=_UNIT, intention="maintaining"))
    store = SqlActStore(engine, _registration())
    await _intention(
        engine, "maintaining", "act_event", {"act_id": act.identity.id}, mode="maintain",
    )
    await _health(engine, "signal", "up")
    assert await store.reserve(act)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"maintaining": None}

    await store.observe(act, Outcome("failed"))
    await matcher.run_once()

    assert await _endings(engine) == {"maintaining": "ceased"}
    (outcome,) = (await _rows(engine, NORA_ACT_OUTCOME)).values()
    closed_by = await _edges(engine)
    assert set(closed_by) == {"maintaining"}
    assert closed_by["maintaining"]["dst_id"] == outcome["graph_id"]


async def test_the_explicit_message_must_come_from_the_awaited_person(engine):
    text = "I accept the generated option."
    await _intention(engine, "waiting", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    })
    await _health(engine, "signal", "up")
    writer = _Writer(engine, _registration())
    store = SqlRecordStore(engine, registration=writer.registration)
    message = replace(writer._message(), body=text)
    await store.append(message=message, person_id="generated-other-person")
    await store.append(message=replace(message, body="Another topic."), person_id=_PERSON)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}
    assert await _edges(engine) == {}
    matching = await store.append(message=message, person_id=_PERSON)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": "achieved"}
    assert (await _edges(engine))["waiting"]["dst_id"] == (
        await _rows(engine, MESSAGES)
    )[matching]["graph_id"]


async def test_historical_identity_event_requires_a_message_after_the_intention(engine):
    before = _AT - timedelta(seconds=1)
    after = _AT + timedelta(seconds=1)
    now = before
    registration = _registration(clock=lambda: now)
    writer = _Writer(engine, registration)
    store = SqlRecordStore(engine, registration=registration)
    text = "I accept the generated option."
    message = replace(writer._message(), body=text)
    prior = await store.append(
        message=replace(message, timestamp=int(before.timestamp() * 1000)), person_id=_PERSON,
    )
    await _intention(engine, "waiting", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    }, asserted_at=_AT)
    await _health(engine, "signal", "up", at=before)
    now = after
    engine.update_execution_options(semantic_clock=lambda: now)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}

    later = await store.append(
        message=replace(message, timestamp=int(after.timestamp() * 1000)), person_id=_PERSON,
    )
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": "achieved"}
    rows = await _rows(engine, MESSAGES)
    assert (await _edges(engine))["waiting"]["dst_id"] == rows[later]["graph_id"]
    assert rows[later]["graph_id"] != rows[prior]["graph_id"]


async def _head(engine, operation: Operation, state: str):
    store = SqlObservationStore(engine, registration=_registration())
    await store.append(
        observation=Observation(
            "poll", SourceScope("signal", "generated-account", _ROOM), "generated-poll",
            operation, PollPayload(options=(("a", "Generated choice"),), state=state),
            occurred_ms=_MS, received_ms=_MS, time_quality="upstream",
        ),
        event_id=state, source_digest=state,
    )
    (head,) = (await _rows(engine, PLATFORM_OBJECT_STATE)).values()
    return head


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("witness", ["message", "aggregate", "act", "act-outcome", "health"])
async def test_forgotten_witness_cannot_settle_condition(
    engine, clean_pg_url, pg_template, mode, witness,
):
    await _health(engine, "signal", "up")
    if witness in {"message", "health"}:
        text = "Generated acceptance to forget."
        await _intention(engine, "waiting", "identity_event", {
            "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
        })
        registration = _registration()
        store = SqlRecordStore(engine, registration=registration)
        message = replace(_Writer(engine, registration)._message(), body=text)
        native = await store.append(message=message, person_id=_PERSON)
        if witness == "message":
            graph_id = (await _rows(engine, MESSAGES))[native]["graph_id"]
        else:
            (health,) = (await _rows(engine, SOURCE_HEALTH)).values()
            graph_id = health["graph_id"]
    elif witness == "aggregate":
        head = await _head(engine, "create", "closed")
        graph_id = head["graph_id"]
        await _intention(engine, "waiting", "predicate", {
            "graph_id": graph_id, "path": ["source_state", "state"], "equals": "closed",
        })
    else:
        act = _platform_act()
        act = replace(act, authority=replace(act.authority, unit=_UNIT, intention="waiting"))
        store = SqlActStore(engine, _registration())
        await _intention(engine, "waiting", "act_event", {"act_id": act.identity.id})
        assert await store.reserve(act)
        await store.observe(act, Outcome("done"))
        table = NORA_ACT if witness == "act" else NORA_ACT_OUTCOME
        (event,) = (await _rows(engine, table)).values()
        graph_id = event["graph_id"]

    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine))
    await intake.forget(unit=_UNIT, author=_PERSON, targets=(graph_id,), at=_AT)

    async def check(read_engine):
        await condition_matcher(read_engine).run_once()
        assert await _endings(read_engine) == {"waiting": None}
        assert await _edges(read_engine) == {}

    if mode == "live":
        await check(engine)
    else:
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            held = create_sql_engine(url)
            try:
                await check(held)
            finally:
                await held.dispose()


@pytest.mark.parametrize(
    ("role", "ending"), [("done", "achieved"), ("drop", "dropped"), ("holds", "ceased")],
)
async def test_current_head_revision_settles_the_condition_and_pins_its_witness(
    engine, role, ending,
):
    head = await _head(engine, "create", "open")
    await _health(engine, "signal", "up")
    predicate = {
        "graph_id": head["graph_id"], "path": ["source_state", "state"],
        "equals": "open" if role == "holds" else "closed",
    }
    graph = SqlCognitiveGraph(engine)
    if role == "drop":
        await _intention(engine, role, "act_event", {"act_id": "other"},
                         drop=("predicate", predicate))
    else:
        await _intention(engine, role, "predicate", predicate,
                         mode="maintain" if role == "holds" else "achieve")
    if role == "holds":
        await graph.create(ENTITY, {
            "unit": _UNIT, "id": "generated-watched", "kind": "entity", "basis": "computed",
            "state": "admitted", "writer": "fixture", "exposure": "internal",
            "name": "Generated page",
        })
        await graph.create(EDGE, {
            "id": "generated-watches", "unit": _UNIT, "kind": "edge", "basis": "committed",
            "type": "watches", "state": "live", "writer": "fixture", "exposure": "internal",
            "src_id": role, "dst_id": "generated-watched",
        })
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {role: None}
    current = await _head(engine, "revise", "closed")
    table = PLATFORM_OBJECT_STATE
    if role == "holds":
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "ALTER TABLE edge ADD CONSTRAINT generated_reject_close "
                "CHECK (type <> 'closed_by')",
            ))
        try:
            with pytest.raises(sa.exc.IntegrityError):
                await matcher.run_once()
            assert await _endings(engine) == {role: None}
            assert (await _edges(engine, "watches"))[role]["state"] == "live"
        finally:
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "ALTER TABLE edge DROP CONSTRAINT generated_reject_close",
                ))
    await matcher.run_once()
    assert await _endings(engine) == {role: ending}
    edges = await _edges(engine)
    assert set(edges) == {role}
    edge = edges[role]
    assert edge["dst_id"] == current["graph_id"]
    if role == "holds":
        assert (await _edges(engine, "watches"))[role]["state"] == "retired"
    await _head(engine, "revise", "withdrawn")
    async with engine.connect() as conn:
        h = ROW_HISTORY.c
        image = await conn.scalar(sa.select(h.image).where(
            h.table_name == table.name, h.recorded_at == edge["occurred_at"],
        ))
    assert image is not None and image["source_state"]["state"] == "closed"


async def test_done_wins_and_unhealthy_or_absent_health_is_unknown(engine):
    head = await _head(engine, "create", "open")
    value = {"graph_id": head["graph_id"], "path": ["source_state", "state"], "equals": "open"}
    await _intention(engine, "waiting", "predicate", value, drop=("predicate", value))
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}
    await _health(engine, "signal", "down")
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}
    await _health(engine, "signal", "up")
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": "achieved"}


async def test_social_aggregate_resolves_the_lineage_subjects_live_network(engine):
    lineage = Lineage.of({ROW: [LineageEntry(kind="social", subject=_PERSON)]})
    async with engine.begin() as conn:
        registration = _registration()
        for network, subject in (("instagram", _PERSON), ("threads", "generated-other-person")):
            planes = await registration.planes(conn, SOCIAL_ITEM, unit=_UNIT, occurred_at=_AT)
            await conn.execute(sa.insert(SOCIAL_ITEM).values(
                network=network, item_id=f"generated-{network}", person=subject,
                account=f"generated-{network}-account", source_kind="post", taken_at=_AT,
                seen_at=_AT, origin="poll", **planes,
            ))
        sources = await ConditionSources(conn).aggregate_sources(
            ROLLUP_OUTING, {"unit": _UNIT, "build_lineage": lineage.to_json()},
        )
    assert sources == {("social.instagram", "")}


async def test_deadline_and_untyped_intentions_are_left_for_verify(engine):
    await _intention(
        engine, "left-open", "untyped", "generated condition",
        deadline=_AT + timedelta(minutes=1), drop=("deadline", _AT.isoformat()),
    )
    text = "I confirm."
    await _intention(engine, "positive-control", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    })
    await _health(engine, "signal", "up")
    writer = _Writer(engine, _registration())
    await SqlRecordStore(engine, registration=writer.registration).append(
        message=replace(writer._message(), body=text), person_id=_PERSON,
    )
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"left-open": None, "positive-control": "achieved"}
    assert set(await _edges(engine)) == {"positive-control"}


@pytest.mark.parametrize(("authority", "kind", "verdict", "ending"), (
    ("waiting", "delivery", "done", "achieved"),
    ("different", "delivery", "done", None),
    ("waiting", "effect", "done", None),
    ("waiting", "delivery", "uncertain", None),
))
async def test_own_delivery_matches_only_the_intentions_latest_delivery_outcome(
    engine, authority, kind, verdict, ending,
):
    act = _platform_act()
    act = replace(act, kind=kind, authority=replace(act.authority, unit=_UNIT, intention=authority))
    store = SqlActStore(engine, _registration())
    await _intention(engine, "waiting", "act_event", {"own_delivery": True})
    await _health(engine, "signal", "up")
    assert await store.reserve(act)
    await store.observe(act, Outcome(verdict))
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"waiting": ending}
    assert set(await _edges(engine)) == ({"waiting"} if ending else set())


async def test_own_delivery_uses_the_latest_live_outcome_across_acts(engine):
    act = _platform_act()
    act = replace(act, authority=replace(act.authority, unit=_UNIT, intention="waiting"))
    later = replace(act, identity=replace(act.identity, ordinal=1))
    store = SqlActStore(engine, _registration())
    await _intention(engine, "waiting", "act_event", {"own_delivery": True}, mode="maintain")
    await _health(engine, "signal", "up")
    assert await store.reserve(act)
    await store.observe(act, Outcome("failed"))
    assert await store.reserve(later)
    await store.observe(later, Outcome("uncertain"))
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"waiting": None}
    assert await _edges(engine) == {}
