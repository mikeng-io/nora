"""Every input since the backfill began has one owner: a stimulus it has, or a new one."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.social_stream import HIDING_STATES, SocialItem
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, MEDIA_ITEM, REGISTRY
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import SOCIAL_ITEM, SOCIAL_PERCEPTION
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.domain.acts import Outcome
from nora.subject.eval_evidence import EvidenceError
from nora.subject.window_mark import _HANDLED_ITEM_SOURCES, mark_gap
from tests.infra.test_act_envelope import _act
from tests.infra.test_item_registration import (
    _AT,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)
from tests.infra.test_media_items import blob, media_stimuli, visual_message
from tests.infra.test_retrieval_scope import AT, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_mark import _SELF, _clear_stimuli

_SOURCES = sorted(_HANDLED_ITEM_SOURCES - {"presence_event"})
_BEGAN = _AT - timedelta(minutes=1)


async def _mark(engine, *, since=_BEGAN, opted_out=frozenset()) -> dict[str, int]:
    async with engine.begin() as conn:
        return await mark_gap(
            conn, engine, unit=_UNIT, since=since, registration=_registration(),
            self_ids=lambda _platform: _SELF, opted_out=opted_out,
        )


async def _raised(engine) -> list[tuple[str, str, str]]:
    return sorted(
        (s.kind, s.graph_id, s.occurrence) for s in await SqlGraphStimuli(engine).read(_UNIT)
    )


@pytest.mark.parametrize("source", _SOURCES)
async def test_an_input_without_a_stimulus_gets_the_one_it_would_have_had_live(
    engine, source,
) -> None:
    await _Writer(engine, _registration()).write(source)
    live = await _raised(engine)
    # Neither a done act nor a receipt that a feed was checked wakes anybody.
    assert bool(live) == (source not in {"nora_act_outcome", "social_poll"})
    if source == "social_item_state":
        # The state hides its post, and the gap is worked now: only the state itself is raised.
        async with engine.connect() as conn:
            posts = set(await conn.scalars(sa.select(SOCIAL_ITEM.c.graph_id)))
        live = [stimulus for stimulus in live if stimulus[1] not in posts]
    await _clear_stimuli(engine)
    await _mark(engine)
    assert await _raised(engine) == live
    assert not any((await _mark(engine)).values())
    assert await _raised(engine) == live


@pytest.mark.parametrize("source", _SOURCES)
async def test_an_input_the_backfill_judged_otherwise_is_left_to_it(engine, source) -> None:
    await _Writer(engine, _registration()).write(source)
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS).values(kind="verdict"))
    held = await _raised(engine)
    assert not any((await _mark(engine)).values())
    assert await _raised(engine) == held


async def test_a_media_item_takes_the_kind_its_message_already_has(engine) -> None:
    await _Writer(engine, _registration()).write("media_item")
    s = GRAPH_STIMULUS.c
    async with engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_STIMULUS).where(s.source == MEDIA_ITEM.name))
        await conn.execute(sa.update(GRAPH_STIMULUS).values(kind="strong_cue"))
    await _mark(engine)
    assert [kind for kind, _, _ in await _raised(engine)] == ["strong_cue", "strong_cue"]


async def _post_and_reading(engine, registration, *, networks=("instagram",)) -> None:
    """Store one post id on each network, and a reading of the first one."""
    for network in networks:
        await SocialItemWrites(engine, registration=registration).insert_item(
            SocialItem(network, "post-1", "acct", "post", _AT, expires_at=None,
                       caption="Generated", alt_text=None, media=()),
            person=_PERSON, origin="poll", seen_at=_AT,
        )
    async with engine.begin() as conn:
        await conn.execute(sa.insert(SOCIAL_PERCEPTION).values(
            network=networks[0], item_id="post-1", person=_PERSON, units=[_UNIT],
            origin="poll", outcome="ok", calls=1, at=_AT, recorded_at=_AT,
        ))


async def test_a_reading_in_the_gap_is_raised_for_a_post_the_backfill_worked(engine) -> None:
    await _post_and_reading(engine, _registration())
    [(kind, post, occurrence)] = await _raised(engine)
    assert occurrence == ""
    assert (await _mark(engine))["social_item"] == 1
    expected = [(kind, post, ""), ("new_item", post, "media_reading")]
    assert await _raised(engine) == sorted(expected)
    assert (await _mark(engine))["social_item"] == 0


async def test_a_reading_belongs_to_its_own_network_and_unit(engine) -> None:
    await _post_and_reading(
        engine, _registration(multiple=True), networks=("instagram", "threads"),
    )
    assert (await _mark(engine))["social_item"] == 1
    assert (await _mark(engine))["social_item"] == 0


async def test_a_reading_of_someone_who_opted_out_is_not_raised(engine) -> None:
    await _post_and_reading(engine, _registration())
    assert (await _mark(engine, opted_out=frozenset({_PERSON})))["social_item"] == 0


@pytest.mark.parametrize("since", ["removed", "opted_out"])
async def test_a_post_removed_or_opted_out_since_wakes_nobody(engine, since) -> None:
    """The gap is worked now, so what is gone now isn't raised, whatever it was when it came."""
    await _post_and_reading(engine, _registration())
    await _clear_stimuli(engine)
    if since == "removed":
        await SocialItemWrites(engine).record_state(
            network="instagram", item_id="post-1", state=HIDING_STATES[0],
        )
    opted_out = frozenset({_PERSON}) if since == "opted_out" else frozenset()
    assert (await _mark(engine, opted_out=opted_out))["social_item"] == 0
    s = GRAPH_STIMULUS.c
    async with engine.connect() as conn:
        assert not await conn.scalar(sa.select(sa.func.count()).where(s.source == "social_item"))


@pytest.mark.parametrize("source", ["social_item_count", "social_item_state"])
async def test_nothing_of_someone_opted_out_since_wakes_anybody(engine, source) -> None:
    await _Writer(engine, _registration()).write(source)
    await _clear_stimuli(engine)
    marked = await _mark(engine, opted_out=frozenset({_PERSON}))
    assert (marked[source], marked["social_item"]) == (0, 0)
    assert await _raised(engine) == []


async def test_a_count_of_a_post_removed_since_wakes_nobody(engine) -> None:
    await _Writer(engine, _registration()).write("social_item_count")
    await _clear_stimuli(engine)
    async with engine.connect() as conn:
        [network] = set(await conn.scalars(sa.select(SOCIAL_ITEM.c.network)))
        [item] = set(await conn.scalars(sa.select(SOCIAL_ITEM.c.item_id)))
    await SocialItemWrites(engine).record_state(
        network=network, item_id=item, state=HIDING_STATES[0],
    )
    marked = await _mark(engine)
    assert (marked["social_item_count"], marked["social_item"]) == (0, 0)


async def test_the_gap_needs_an_aware_start(engine) -> None:
    with pytest.raises(EvidenceError):
        await _mark(engine, since=_BEGAN.replace(tzinfo=None))


async def test_a_failed_act_is_raised_once(engine) -> None:
    acts = SqlActStore(engine, _registration())
    act = _act(context=None)
    act = replace(act, authority=replace(act.authority, unit=_UNIT, room=f"signal:{_ROOM}"))
    assert await acts.reserve(act)
    await acts.observe(act, Outcome("failed"))
    await _clear_stimuli(engine)
    assert (await _mark(engine))["nora_act_outcome"] == 1
    assert [kind for kind, _, _ in await _raised(engine)] == ["failed_act"]
    assert (await _mark(engine))["nora_act_outcome"] == 0


async def test_noras_own_reaction_is_not_raised(engine) -> None:
    registration = _registration()
    records = SqlRecordStore(engine, registration=registration, self_ids=lambda _platform: _SELF)
    message = _Writer(engine, registration)._message()
    row_id = await records.append(message=message, person_id=_PERSON)
    await records.append_reaction(
        message_id=row_id, message=replace(message, sender_id=next(iter(_SELF))), person_id=None,
    )
    assert (await _mark(engine))["message_reaction"] == 0


async def test_a_source_it_does_not_know_stops_it(engine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="item:unknown-1", unit=_UNIT, kind="item", table_name="unknown_future_table",
        ))
    with pytest.raises(EvidenceError, match="unknown_future_table"):
        await _mark(engine)


async def test_only_inputs_since_the_backfill_began_are_marked_whatever_their_clock(engine) -> None:
    registration = _registration()
    records = SqlRecordStore(engine, registration=registration, self_ids=lambda _platform: _SELF)
    message = _Writer(engine, registration)._message()
    ids = {}
    for name, at in (
        ("before", _BEGAN - timedelta(minutes=1)), ("gap", _AT),
        ("fast clock", _AT + timedelta(days=4000)),
    ):
        await _clear_stimuli(engine)
        await records.append(
            message=replace(message, timestamp=int(at.timestamp() * 1000)), person_id=_PERSON,
        )
        [(_, ids[name], _)] = await _raised(engine)
    await _clear_stimuli(engine)
    assert (await _mark(engine))["messages"] == 2
    assert {graph_id for _, graph_id, _ in await _raised(engine)} == {ids["gap"], ids["fast clock"]}


async def test_no_presence_event_is_made_or_raised(engine) -> None:
    await _Writer(engine, _registration()).write("presence_event")
    await _clear_stimuli(engine)
    assert "presence_event" not in await _mark(engine)
    assert await _raised(engine) == []


async def test_a_place_change_of_a_post_removed_since_wakes_nobody(engine) -> None:
    await _Writer(engine, _registration()).write("social_item")
    async with engine.connect() as conn:
        [(network, item)] = (await conn.execute(
            sa.select(SOCIAL_ITEM.c.network, SOCIAL_ITEM.c.item_id).distinct(),
        )).tuples().all()
    writes = SocialItemWrites(engine, registration=_registration())
    await writes.record_place(network=network, item_id=item, place="Generated place")
    await writes.record_state(network=network, item_id=item, state=HIDING_STATES[0])
    await _clear_stimuli(engine)
    marked = await _mark(engine)
    assert (marked["social_item_state"], marked["social_item"]) == (1, 0), "only the removal"
    assert not any((await _mark(engine)).values())


async def test_noras_own_photo_is_counted_only_as_what_it_raised(scenario) -> None:
    engine = scenario.engine
    async with engine.begin() as conn:
        own = await visual_message(conn, "own-photo", at=AT, stimulus=None, is_nora=1)
        await write_media_items(conn, own, (blob("own-photo"),))

    async def mark() -> dict[str, int]:
        async with engine.begin() as conn:
            return await mark_gap(
                conn, engine, unit=UNIT, since=AT - timedelta(minutes=1),
                registration=_registration(), self_ids=lambda _platform: _SELF,
                opted_out=frozenset(),
            )

    first = await mark()
    assert first["media_item"] == len(await media_stimuli(engine))
    assert not any((await mark()).values())
