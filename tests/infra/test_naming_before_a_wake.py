"""What is asked before a wake reads, of whom, how often, and what is made of the answer: the wake
reads along the new links and goes on without them. The people, rooms and things are invented."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app import wake_pass
from nora.domain import usage
from nora.domain.provenance import instruction_sha256
from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY
from nora.memory.app import named_entities
from nora.obs.metrics import Metrics
from tests.infra import test_entities_talks_name as talks
from tests.infra.test_entities_talks_name import (
    ALONE,
    ASKS,
    COURT,
    FEW,
    HALL,
    SMALL,
    Model,
    _about,
    _forget,
    _linked,
    _met,
    _name,
    _naming,
    _picture,
    _say_privately,
    _talk,
    _went,
    _written,
)
from tests.infra.test_entities_talks_name import world as world
from tests.infra.test_graph_propose import WAKE
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, claim, observation, runner


async def test_a_request_holds_one_groups_talks_and_the_names_of_that_group_alone(world) -> None:
    await _say_privately(world, "private-talk", body="The surprise at Elm Court")
    await world.exchange("small-talk", "Our plan for Birch House", room=SMALL)
    await world.exchange("old-talk", "Again at Cedar Hall")
    await _linked(world, "private-talk", COURT, private=True)
    await _linked(world, "small-talk", "Birch House")
    await _linked(world, "old-talk", HALL)
    await _say_privately(world, "private-late", body="Something for the holder alone")
    for talk, room in (("group-late", ROOM), ("small-late", SMALL)):
        await world.exchange(talk, f"Generated words of {talk}", room=room)
    model = Model(lambda _: [])
    await _name(world, model, "group-late", "small-late", "private-late")
    group, small = sorted(model.prompts, key=lambda prompt: "small-late" in prompt)
    assert "group-late" in group and f'name="{HALL}"' in group
    assert "small-late" in small and 'name="Birch House"' in small
    for prompt, others in ((group, ("small-late", "Birch House")), (small, ("group-late", HALL))):
        assert not [word for word in (*others, COURT, "holder alone", "surprise")
                    if word in prompt]
    # The holder's own chat is asked about by itself.
    await _name(world, model, "private-late", private=True)
    assert f'name="{COURT}"' in model.prompts[-1] and HALL not in model.prompts[-1]


async def test_what_is_too_short_or_a_sticker_or_holds_a_secret_is_not_asked_about(world) -> None:
    await world.exchange("secret-talk", "The key is fixture-secret", room=SMALL)
    said = await world.exchange("short-talk", f"ok! [sticker {'0' * 6}]",
                                sender_name="Generated Sender")
    await _picture(world, "a-sticker", said)
    model = Model(lambda _: [HALL])
    assert await _name(world, model, "short-talk", said, "a-sticker", "secret-talk") == {}
    assert not model.prompts


async def test_a_run_asks_so_much_and_no_more_and_a_groups_first_before_anothers_second(
    world, monkeypatch,
) -> None:
    monkeypatch.setattr(named_entities, "MOST_ITEMS", 2)
    for index in range(5):
        await world.exchange(f"talk-{index}", f"group {index}", at=AT + timedelta(hours=index))
    await world.exchange("small-talk", "small one", room=SMALL)
    model = Model(lambda _: [])
    assert await _name(world, model, *(f"talk-{n}" for n in range(5)), "small-talk", most=2) == {
        "nothing": 2}
    # The newest are asked about first.
    assert [[text.partition(": ")[2] for text in asked] for asked in model.texts()] == [
        ["group 4", "group 3"], ["small one"]]


@pytest.mark.parametrize(("said", "outcome"), [
    ("no list", "unreadable"),
    ({"items": [{"n": 7, "entities": [{"kind": "place", "name": HALL}]}]}, "nothing"),
    ({"items": [{"n": 1, "entities": "Cedar Hall"}]}, "nothing"),
    ({"items": [{"n": 1, "entities": [
        {"kind": "person", "name": "Paul"}, {"kind": "place", "name": "「」"}, "Cedar Hall",
        {"kind": "place", "name": 3}, {"kind": "place", "name": "x" * 90}]}]}, "nothing"),
    (ConnectionError("generated"), "failed"),
], ids=["no-answer", "no-such-text", "no-names", "no-things", "away"])
async def test_an_answer_that_says_nothing_of_use_writes_nothing(world, said, outcome) -> None:
    await world.exchange("first-talk")
    before = await _written(world)

    class Odd(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            self.prompts.append(prompt)
            if isinstance(said, Exception):
                raise said
            return self.answer(said)

    model = Odd(lambda _: [])
    assert await _name(world, model, "first-talk") == {outcome: 1}
    assert len(model.prompts) == 1 and await _written(world) == before


async def test_a_request_that_fails_leaves_the_other_groups_theirs(world) -> None:
    await world.exchange("group-talk", at=AT + timedelta(hours=1))
    await world.exchange("small-talk", room=SMALL)

    class First(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            if not self.prompts:
                self.prompts.append(prompt)
                raise ConnectionError("generated")
            return await super().complete(system=system, prompt=prompt)

    assert await _name(world, First(lambda _: [HALL]), "group-talk", "small-talk") == {
        "named": 1, "failed": 1}
    assert not await _about(world, "group-talk") and await _about(world, "small-talk")


@pytest.mark.parametrize("what", ["forgotten", "gone-on"])
async def test_what_changed_while_the_model_thought_is_not_named_by_what_it_said(
    world, what,
) -> None:
    talk = await _talk(world, "m1", "m2")

    class Slow(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            if what == "forgotten":
                await _forget(world, "m2")
            else:
                await _talk(world, "m3")
            return await super().complete(system=system, prompt=prompt)

    assert await _name(world, Slow(lambda _: [HALL]), talk) == {"nothing": 1}
    assert not await _about(world, talk)


def test_the_instruction_tells_the_kinds_an_answer_may_name() -> None:
    told = Path("nora/prompts/reflection/checks/name-entities.md").read_text()
    [kinds] = re.findall(r"^- `kind` is (.*?)\.", told, re.M)
    assert tuple(re.split(", | or ", kinds)) == named_entities.KINDS


async def test_no_more_than_four_names_of_one_text_are_kept(world) -> None:
    await world.exchange("first-talk")
    assert len(await _linked(world, "first-talk", *(f"Thing {n}" for n in range(6)))) == 4


async def test_only_what_came_in_with_a_wake_is_named(world) -> None:
    """The write asks for a wake's authority again, as for any other write."""
    await world.exchange("first-talk")
    model = Model(lambda _: [HALL])
    assert await _name(world, model, "first-talk", occasion="proactive") == {}
    assert not model.prompts and not await _about(world, "first-talk")


async def test_a_talk_and_its_other_name_in_another_language_are_one_thing(world) -> None:
    for talk in ("first-talk", "second-talk", "third-talk"):
        await world.exchange(talk)
    [hall] = await _linked(world, "first-talk", f"{HALL}|香柏樓|the hall")
    before = await _written(world)
    # By what else it is called, and by what else the new one is called.
    assert await _linked(world, "second-talk", "香柏樓") == [hall]
    assert await _linked(world, "third-talk", "The big one|「香柏樓」") == [hall]
    after = await _written(world)
    # What is held stays as it is.
    assert after["entity"] == before["entity"]
    async with world.engine.connect() as conn:
        assert await conn.scalar(sa.select(ENTITY.c.aliases)) == ["香柏樓", "the hall"]


async def test_two_groups_meet_by_what_else_a_thing_is_called(world) -> None:
    await world.exchange("group-talk")
    await world.exchange("small-talk", room=SMALL)
    await _linked(world, "group-talk", f"{HALL}|香柏樓")
    await _linked(world, "small-talk", "香柏樓")
    assert await _met(world, "group-talk", FEW) == ["small-talk"]
    assert await _met(world, "group-talk") == []


async def test_texts_of_one_request_share_a_thing_by_any_name(world) -> None:
    """What a name leads to stays its own: a thing found by one name takes no other's names."""
    talks = [f"talk-{n}" for n in range(4)]
    for n, talk in enumerate(talks):
        await world.exchange(talk, f"Generated text {n}", at=AT - timedelta(hours=n))
    await _linked(world, "talk-3", COURT)
    named = {"0": [f"{HALL}|香柏樓"], "1": [f"香柏樓|{COURT}", HALL], "2": [COURT]}
    model = Model(lambda text: named[text.strip()[-1]])
    await _name(world, model, *talks[:3])
    first, second, third, old = [await _about(world, talk) for talk in talks]
    assert first == second == {HALL: first[HALL]} and third == old == {COURT: old[COURT]}
    async with world.engine.connect() as conn:
        assert len(list(await conn.scalars(sa.select(EDGE.c.id).where(
            EDGE.c.src_id == "talk-1", EDGE.c.type == "about", EDGE.c.basis == "inferred")))) == 1


async def test_a_name_of_its_own_comes_before_what_another_is_also_called(world) -> None:
    for talk in ("first-talk", "second-talk", "third-talk", "late-talk"):
        await world.exchange(talk)
    await _linked(world, "first-talk", COURT)
    [hall] = await _linked(world, "second-talk", HALL)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.name == COURT).values(aliases=[HALL]))
    await _linked(world, "third-talk", COURT)
    assert await _linked(world, "late-talk", HALL) == [hall]


@pytest.mark.parametrize(("also", "kept"), [
    (["a", "b", "c"], ["a", "b"]),
    (["fixture OTHER reader", "the hall"], ["the hall"]),
    (["cedar  hall", "「」", 3, "x" * 90], []),
    ("the hall", []), (None, []),
], ids=["three", "a-person", "none-of-use", "no-list", "null"])
async def test_only_two_fit_other_names_are_kept(world, also, kept) -> None:
    await world.exchange("first-talk")

    class Also(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            return self.answer({"items": [
                {"n": 1, "entities": [{"kind": "place", "name": HALL, "also": also}]}]})

    assert await _name(world, Also(lambda _: []), "first-talk") == {"named": 1}
    async with world.engine.connect() as conn:
        assert list(await conn.scalar(sa.select(ENTITY.c.aliases)) or ()) == kept


async def test_every_name_of_a_forgotten_thing_is_gone(world) -> None:
    talk = await _talk(world, "m1")
    [hall] = await _linked(world, talk, f"{HALL}|the hall")
    await _forget(world, "m1")
    async with world.engine.connect() as conn:
        assert (await conn.execute(sa.select(ENTITY.c.name, ENTITY.c.aliases).where(
            ENTITY.c.id == hall))).one() == (None, None)


async def _wake(world: Any, model: Any, *came_in: str, **options: Any) -> tuple[Any, ...]:
    """The end of a wake that names first, what it read, and how the naming went."""
    metrics, pass_ = Metrics(), WakeModel([])
    wake = claim(*(replace(observation(key), eligible_at=AT) for key in came_in))
    closed = await runner(world, pass_, naming=model and _naming(world, model, metrics),
                          embedding_model="generated-model", **options).run(wake)
    return closed, pass_.prompt(), _went(metrics), wake.pass_id


@pytest.mark.parametrize("replaying", [False, True], ids=["live", "over-history"])
@pytest.mark.parametrize("room", [ROOM, SMALL], ids=["held-thing", "new-thing"])
async def test_a_wake_asks_by_the_link_that_was_just_made(world, room, replaying) -> None:
    """The older talk is reached by the thing both name, whether this group had named it or not."""
    async def connected(model: Any) -> str:
        nonlocal went, pass_id
        closed, read, went, pass_id = await _wake(world, model, said, replaying=replaying)
        assert closed.state == "closed"
        return read.partition("<connected_records")[2].partition("</connected_records>")[0]

    went, pass_id = {}, ""
    await world.exchange("old-talk", "It was closed.", room=room, at=AT - timedelta(days=60))
    await _name(world, Model(lambda _: [HALL]), "old-talk", at=AT - timedelta(days=59))
    said = await world.exchange("new-talk", "Pizza at Cedar Hall?")
    assert "old-talk" not in await connected(None)
    model = Model(lambda _: [HALL])
    assert "[old-talk]" in await connected(model)
    assert went == {"named": 1} and model.systems == {ASKS}
    # It is the wake's own write, by the instruction that was asked.
    async with world.engine.connect() as conn:
        row = (await conn.execute(sa.select(EDGE).where(
            EDGE.c.src_id == "new-talk", EDGE.c.type == "about",
            EDGE.c.basis == "inferred"))).one()
    assert (row._mapping["pass"], row.rev_instruction) == (pass_id, instruction_sha256(ASKS))


@pytest.mark.parametrize("how", ["slow", "away", "nonsense", "no-instruction"])
async def test_a_wake_goes_on_the_same_when_nothing_could_be_named(
    world, monkeypatch, how,
) -> None:
    said = await world.exchange("new-talk", "Pizza at Cedar Hall?")
    before, plain = await _written(world), await _wake(world, None, said)

    class Bad(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            if how == "slow":
                await asyncio.sleep(60)
            if how == "away":
                raise ConnectionError("generated")
            return self.answer("no list")

    if how == "slow":
        monkeypatch.setattr(wake_pass, "NAMING_SECONDS", 0.2)
    if how == "no-instruction":
        monkeypatch.setattr(talks, "ASKS", None)
    closed, read, went, _ = await _wake(world, Bad(lambda _: []), said)
    assert (closed, read) == plain[:2] and closed.state == "closed"
    assert went == {{"slow": "timeout", "nonsense": "unreadable"}.get(how, "failed"): 1}
    assert await _written(world) == before


async def test_a_wake_sends_three_requests_and_a_given_list_eight(world, monkeypatch) -> None:
    monkeypatch.setattr(named_entities, "MOST_ITEMS", 1)
    said = [await world.exchange(f"talk-{n}", f"Generated text {n}", at=AT - timedelta(hours=n))
            for n in range(10)]
    model = Model(lambda _: [])
    closed, *_ = await _wake(world, model, *said)
    assert closed.state == "closed" and len(model.prompts) == 3
    await _naming(world, model, Metrics()).name(WAKE, ALONE, said, now=AT + timedelta(days=1))
    assert len(model.prompts) == 3 + 8


@pytest.mark.parametrize("private", [False, True], ids=["unit", "private-chat"])
async def test_a_private_chat_is_not_booked_on_the_unit(world, private) -> None:
    await (_say_privately(world, "a-talk") if private else world.exchange("a-talk"))
    booked = []

    class Books(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            booked.append(usage.usage_unit())
            return await super().complete(system=system, prompt=prompt)

    await _name(world, Books(lambda _: [HALL]), "a-talk", private=private)
    assert booked == [None if private else UNIT]
