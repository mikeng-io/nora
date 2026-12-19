"""Every input since the backfill began has one owner: a stimulus it has, or a new one."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.social_stream import SocialItem
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, MEDIA_ITEM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import SOCIAL_PERCEPTION
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.subject.window_mark import _HANDLED_ITEM_SOURCES, mark_gap
from tests.infra.test_item_registration import (
    _AT,
    _PERSON,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)
from tests.infra.test_window_mark import _SELF, _clear_stimuli

_SOURCES = sorted(_HANDLED_ITEM_SOURCES - {"presence_event"})
_BEGAN = _AT - timedelta(minutes=1)


async def _mark(engine, *, since=_BEGAN) -> dict[str, int]:
    async with engine.begin() as conn:
        return await mark_gap(
            conn, engine, unit=_UNIT, since=since, registration=_registration(),
            self_ids=lambda _platform: _SELF,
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
    assert live or source == "nora_act_outcome", "a done act wakes nobody"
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


async def test_a_reading_in_the_gap_is_raised_for_a_post_the_backfill_worked(engine) -> None:
    registration = _registration()
    await SocialItemWrites(engine, registration=registration).insert_item(
        SocialItem("instagram", "post-1", "acct", "post", _AT, expires_at=None,
                   caption="Generated", alt_text=None, media=()),
        person=_PERSON, origin="poll", seen_at=_AT,
    )
    [(kind, post, occurrence)] = await _raised(engine)
    assert occurrence == ""
    async with engine.begin() as conn:
        await conn.execute(sa.insert(SOCIAL_PERCEPTION).values(
            network="instagram", item_id="post-1", person=_PERSON, units=[_UNIT],
            origin="poll", outcome="ok", calls=1, at=_AT, recorded_at=_AT,
        ))
    assert (await _mark(engine))["social_item"] == 1
    expected = [(kind, post, ""), ("new_item", post, "media_reading")]
    assert await _raised(engine) == sorted(expected)
    assert (await _mark(engine))["social_item"] == 0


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
