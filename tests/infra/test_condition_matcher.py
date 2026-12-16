"""Observed witnesses settle only the conditions they prove."""

# ruff: noqa: F811 - pytest resolves imported fixture names.

from dataclasses import replace
from datetime import timedelta
from typing import cast

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ROW, Lineage, LineageEntry
from nora.domain.observations import (
    Observation,
    Operation,
    PollPayload,
    ReactionPayload,
    SourceScope,
)
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_RESTORE_REVOCATION,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.schema import (
    MESSAGES,
    PLATFORM_OBJECT_STATE,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_OCCUPANCY,
    ROLLUP_BUILD,
    ROLLUP_OUTING,
    ROW_HISTORY,
    SOCIAL_ITEM,
    SOURCE_HEALTH,
)
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.condition_sources import ConditionSources
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.acts import Outcome, Verdict
from nora.memory.domain.conditions import Predicate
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


async def _health(
    engine, source, outcome, unit=_UNIT, scope="", *,
    at=_AT, recorded_at=None, event="transition",
):
    async with engine.begin() as conn:
        values = {
            "source": source, "scope": scope, "event": event, "outcome": outcome,
            "detail": "", "at_ms": int(at.timestamp() * 1000),
            "recorded_at": at if recorded_at is None else recorded_at,
        }
        planes = await _registration().planes(
            conn, SOURCE_HEALTH, unit=unit, occurred_at=at,
        )
        await conn.execute(sa.insert(SOURCE_HEALTH).values(**values, **planes))


def _platform_act(*, destination=f"signal:{_ROOM}"):
    act = _act(context=None)
    return replace(act, identity=replace(act.identity, executor="platform.reply"),
                   destination=destination, fulfils=True)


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


async def test_a_legacy_text_condition_still_closes_on_the_exact_message(engine):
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
    assert (await _rows(engine, INTENTION))["waiting"]["content"] is None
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


async def test_future_aggregate_revision_cannot_end_an_earlier_intention(engine):
    current = await _head(engine, "create", "closed")
    await _health(engine, "signal", "up")
    await _intention(engine, "waiting", "predicate", {
        "graph_id": current["graph_id"], "path": ["source_state", "state"], "equals": "closed",
    })
    h = ROW_HISTORY.c
    async with engine.begin() as conn:
        await conn.execute(sa.update(ROW_HISTORY).where(
            h.table_name == PLATFORM_OBJECT_STATE.name,
        ).values(recorded_at=_AT + timedelta(hours=1)))
    now = _AT
    engine.update_execution_options(semantic_clock=lambda: now)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}
    now += timedelta(hours=1)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": "achieved"}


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


@pytest.mark.parametrize("kind", ["presence", "social"])
async def test_aggregate_condition_sources_do_not_use_forgotten_inputs(engine, kind):
    lineage = Lineage.of({ROW: [LineageEntry(kind=kind, subject=_PERSON)]}).to_json()
    registration = _registration()
    async with engine.begin() as conn:
        build = await conn.scalar(ROLLUP_BUILD.insert().values(
            code_version="generated", params_sha256="", status="current",
        ).returning(ROLLUP_BUILD.c.id))
        if kind == "social":
            source = await registration.planes(conn, SOCIAL_ITEM, unit=_UNIT, occurred_at=_AT)
            await conn.execute(sa.insert(SOCIAL_ITEM).values(
                network="instagram", item_id="generated-instagram", person=_PERSON,
                account="generated-account", source_kind="post", taken_at=_AT,
                seen_at=_AT, origin="poll", **source,
            ))
            table = ROLLUP_OUTING
            values: dict[str, object] = {
                "persons": [_PERSON], "lat": 1.0, "lng": 1.0, "valid_from_ms": _MS - 1,
                "valid_to_ms": _MS - 1, "as_of_ms": _MS,
            }
            expected = {("social.instagram", "")}
        else:
            source = {"graph_id": "generated-condition-place", "unit": _UNIT}
            await conn.execute(REGISTRY.insert().values(
                id=source["graph_id"], unit=_UNIT, kind="aggregate",
                table_name=PRESENCE_DERIVED_PLACES.name,
            ))
            place_id = await conn.scalar(PRESENCE_DERIVED_PLACES.insert().values(
                subject_id=_PERSON, circle_id="generated-circle", lat=1.0, lng=1.0,
                radius_m=20.0, source_kind="home", place_confidence=1.0,
                first_seen_ts=_MS, last_seen_ts=_MS, build_id=build, build_lineage=lineage,
                **source,
            ).returning(PRESENCE_DERIVED_PLACES.c.id))
            table = PRESENCE_OCCUPANCY
            values = {"subject_id": _PERSON, "place_id": place_id, "hour_of_week": 0,
                      "updated_ts": _MS}
            expected = {("presence", "generated-circle")}
        graph_id = "generated-condition-aggregate"
        await conn.execute(REGISTRY.insert().values(
            id=graph_id, unit=_UNIT, kind="aggregate", table_name=table.name,
        ))
        await conn.execute(table.insert().values(build_id=build, build_lineage=lineage,
                                                 unit=_UNIT, graph_id=graph_id, **values))
        condition = Predicate(graph_id, ("id",), 1)
        intention = {"unit": _UNIT}
        resolver = ConditionSources(conn)
        assert await resolver.resolve(intention, condition) == expected
        acquired = await resolver.aggregate(_UNIT, graph_id)
        assert acquired is not None

    await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine)).forget(
        unit=_UNIT, author=_PERSON, targets=(source["graph_id"],), at=_AT,
    )
    async with engine.connect() as conn:
        resolver = ConditionSources(conn)
        # Source resolution must recheck availability even after the aggregate was acquired.
        assert await resolver.aggregate_sources(*acquired) == set()
        assert await resolver.resolve(intention, condition) == set()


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
    ("waiting", "delivery", "failed", None),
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


async def _occurrence(engine, store, index, at, steps):
    """One owed occurrence of a series: its due row, its closed claim and its pass's sends."""
    pass_id = f"series-pass-{index}"
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "intention_due", "series", at, "clock", occurrence=at.isoformat(),
        ))
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=_UNIT, kind="intention_due", graph_id="series", occurrence=at.isoformat(),
            claimant="proactive", pass_id=pass_id, state="closed", claimed=at, settled=at,
        ))
    base = _platform_act()
    for ordinal, (fulfils, verdict) in enumerate(steps):
        act = replace(base, identity=replace(base.identity, trigger_id=pass_id, ordinal=ordinal),
                      authority=replace(base.authority, unit=_UNIT, intention="series"),
                      fulfils=fulfils)
        assert await store.reserve(act)
        await store.observe(act, Outcome(verdict))


_DELIVERED, _HEADS_UP, _UNCERTAIN = (True, "done"), (False, "done"), (True, "uncertain")


async def _series(engine, occurrences):
    first = _AT + timedelta(hours=1)
    await _intention(engine, "series", "act_event", {"own_delivery": True}, trigger={
        "kind": "time", "at": first.isoformat(), "zone": "UTC",
        "recurrence": {"every": "hourly", "count": len(occurrences)},
    })
    await _health(engine, "signal", "up")
    store = SqlActStore(engine, _registration())
    for index, steps in enumerate(occurrences):
        await _occurrence(engine, store, index, first + timedelta(hours=index), steps)


@pytest.mark.parametrize(("occurrences", "ending"), [
    (((_DELIVERED,), (), (_DELIVERED,)), None),
    (((_UNCERTAIN,), (_DELIVERED,)), None),
    (((_HEADS_UP,), (_DELIVERED,)), None),
    (((_DELIVERED,), (_DELIVERED,), (_DELIVERED,)), "achieved"),
], ids=["delivered-silent-delivered", "uncertain-delivered", "heads-up-then-silence",
        "all-delivered"])
async def test_a_series_is_achieved_only_when_each_occurrence_has_its_own_delivery(
    engine, occurrences, ending,
):
    await _series(engine, occurrences)
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"series": ending}


async def test_a_revoked_delivery_outcome_leaves_its_occurrence_owed(engine):
    await _series(engine, ((_DELIVERED,), (_DELIVERED,)))
    async with engine.begin() as conn:
        outcome = await conn.scalar(sa.select(NORA_ACT_OUTCOME.c.graph_id).join(
            NORA_ACT, NORA_ACT.c.id == NORA_ACT_OUTCOME.c.act_id,
        ).where(NORA_ACT.c.trigger_id == "series-pass-0"))
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=_UNIT, key_kind="graph", key_value=outcome))
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"series": None}


@pytest.mark.parametrize("case", [
    "message", "reaction", "wrong-person", "wrong-room", "opening-message",
    "deleted", "hidden", "withdrawn", "readded", "cleared", "revised", "unhealthy",
])
async def test_an_answer_closes_only_when_named(engine, case):
    from nora.domain.models import EditTarget, Touch
    from nora.infra.sql.schema import MESSAGE_REACTION
    from nora.memory.adapters.condition_matcher import SqlIntentionBatch
    from nora.memory.app.condition_matcher import ConditionMatcher

    graph = SqlCognitiveGraph(engine)
    identity = {"identity_id": _PERSON, "platform": "signal", "room": _ROOM}
    await _intention(
        engine, "waiting", "identity_event", identity, deadline=_AT + timedelta(days=1),
    )
    await _health(engine, "signal", "down" if case == "unhealthy" else "up")
    now = _AT if case == "opening-message" else _AT + timedelta(minutes=1)
    writer = _Writer(engine, _registration(clock=lambda: now))
    records = SqlRecordStore(engine, registration=writer.registration)
    message = replace(
        writer._message(), body="Let's go with the copper one.",
        timestamp=int(now.timestamp() * 1000),
    )
    target = await records.append(
        message=(replace(message, conversation_id="another-room")
                 if case == "wrong-room" else message),
        person_id="generated-other-person" if case == "wrong-person" else _PERSON,
    )
    witness = (await _rows(engine, MESSAGES))[target]["graph_id"]
    withdrawn = None
    if case in ("reaction", "withdrawn", "readded", "cleared"):
        touch = Touch("reaction", EditTarget(sent_ts=message.timestamp), emoji="👍")
        reaction = await records.append_reaction(
            message_id=target, message=replace(message, touch=touch), person_id=_PERSON,
        )
        witness = (await _rows(engine, MESSAGE_REACTION))[reaction]["graph_id"]
        if case in ("withdrawn", "readded"):
            await records.append_reaction(
                message_id=target, message=replace(message, touch=replace(touch, removed=True)),
                person_id=_PERSON,
            )
        if case == "readded":
            withdrawn = witness
            reaction = await records.append_reaction(
                message_id=target, message=replace(message, touch=touch), person_id=_PERSON,
            )
            witness = (await _rows(engine, MESSAGE_REACTION))[reaction]["graph_id"]
        if case == "cleared":
            await SqlObservationStore(engine, registration=writer.registration).append(
                observation=Observation(
                    object_kind="reaction", scope=SourceScope("signal", "fixture-account", _ROOM),
                    object_ref="fixture-target", operation="clear",
                    payload=ReactionPayload(covered_emojis=(touch.emoji,)),
                    actor_status="not_supplied", time_quality="unknown", target=touch.target,
                ),
                event_id="fixture-cleared", source_digest="fixture-cleared",
                target_message_id=target,
            )
    if case == "deleted":
        await records.append_delete(message_id=target, message=message, person_id=_PERSON)
    if case == "hidden":
        assert await records.hide_message(message_id=target, now_ms=message.timestamp)
    key = "waiting"
    if case == "revised":
        first = (await _rows(engine, INTENTION))[key]
        key = "revised"
        await graph.revise(INTENTION, dict(
            first, id=key, replaces=first["id"], asserted_at=now + timedelta(minutes=1),
        ))
    await condition_matcher(engine).run_once()
    assert (await _endings(engine))[key] is None
    accepted = case in ("message", "reaction", "readded", "revised", "unhealthy")
    async with engine.begin() as conn:
        batch = SqlIntentionBatch(conn, graph)
        waiting = await batch.one(_UNIT, key)
        matcher = ConditionMatcher()
        if withdrawn is not None:
            decision = await matcher.close(batch, waiting, withdrawn)
            assert decision is not None and decision.reason == "witness_not_met"
        decision = await matcher.close(batch, waiting, witness)
        if accepted:
            assert decision is None
        else:
            assert decision is not None and decision.reason == "witness_not_met"
    assert (await _endings(engine))[key] == ("achieved" if accepted else None)
    if accepted:
        assert (await _edges(engine))[key]["dst_id"] == witness


async def test_later_answer_does_not_close_intention_before_semantic_clock(engine):
    text = "I accept the generated option."
    opened = _AT
    mid = _AT + timedelta(minutes=5)
    later = _AT + timedelta(minutes=10)
    write_clock = later
    registration = _registration(clock=lambda: write_clock)
    writer = _Writer(engine, registration)
    store = SqlRecordStore(engine, registration=registration)
    await _intention(engine, "waiting", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    }, asserted_at=opened)
    await _health(engine, "signal", "up", at=opened)
    message = replace(writer._message(), body=text, timestamp=int(later.timestamp() * 1000))
    matching = await store.append(message=message, person_id=_PERSON)

    now = mid
    engine.update_execution_options(semantic_clock=lambda: now)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}
    assert await _edges(engine) == {}

    now = later
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": "achieved"}
    assert (await _edges(engine))["waiting"]["dst_id"] == (
        await _rows(engine, MESSAGES)
    )[matching]["graph_id"]


async def test_future_source_health_does_not_make_source_healthy_before_clock(engine):
    text = "I accept the generated option."
    opened = _AT
    answer_at = _AT + timedelta(minutes=1)
    mid = _AT + timedelta(minutes=5)
    recovery = _AT + timedelta(minutes=10)
    registration = _registration(clock=lambda: answer_at)
    writer = _Writer(engine, registration)
    store = SqlRecordStore(engine, registration=registration)
    await _intention(engine, "waiting", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    }, asserted_at=opened)
    await _health(engine, "signal", "down", at=opened)
    await _health(engine, "signal", "up", at=recovery)
    message = replace(writer._message(), body=text, timestamp=int(answer_at.timestamp() * 1000))
    await store.append(message=message, person_id=_PERSON)

    now = mid
    engine.update_execution_options(semantic_clock=lambda: now)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}

    now = recovery
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": "achieved"}


async def test_late_recorded_source_health_does_not_affect_earlier_clock(engine):
    text = "I accept the generated option."
    opened = _AT
    answer_at = _AT + timedelta(minutes=1)
    recovery_at = _AT + timedelta(minutes=2)
    mid = _AT + timedelta(minutes=5)
    recorded_late = _AT + timedelta(minutes=10)
    registration = _registration(clock=lambda: answer_at)
    writer = _Writer(engine, registration)
    store = SqlRecordStore(engine, registration=registration)
    await _intention(engine, "waiting", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    }, asserted_at=opened)
    await _health(engine, "signal", "down", at=opened, recorded_at=opened)
    await _health(engine, "signal", "up", at=recovery_at, recorded_at=recorded_late)
    message = replace(writer._message(), body=text, timestamp=int(answer_at.timestamp() * 1000))
    await store.append(message=message, person_id=_PERSON)

    now = mid
    engine.update_execution_options(semantic_clock=lambda: now)
    matcher = condition_matcher(engine)
    await matcher.run_once()
    assert await _endings(engine) == {"waiting": None}

    # Live unclocked matcher sees the late-recorded recovery unchanged.
    unclocked = engine.execution_options(semantic_clock=None)
    await condition_matcher(unclocked).run_once()
    assert await _endings(engine) == {"waiting": "achieved"}

    # Clocked matcher sees the recovery once the clock reaches its recording time.
    await _intention(engine, "waiting-clocked", "identity_event", {
        "identity_id": _PERSON, "platform": "signal", "room": _ROOM, "text": text,
    }, asserted_at=opened)
    now = mid
    await matcher.run_once()
    assert (await _endings(engine))["waiting-clocked"] is None
    now = recorded_late
    await matcher.run_once()
    assert (await _endings(engine))["waiting-clocked"] == "achieved"
