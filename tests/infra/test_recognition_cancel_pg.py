"""`recognition_cancel` against real Postgres: asked in chat, it turns the sender's recognition off
and erases what was learned of them, and it never reports an off that did not happen."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.room import Room
from nora.agent.tool_deps import (
    MemoryDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.domain.models import PersonRef
from nora.infra.sql.engine import create_sql_engine
from nora.media import FaceReferenceErasure
from nora.memory.wire import SightingErasure
from nora.obs.metrics import Metrics
from nora.people import RecognitionOff, SqlRecognitionChoice
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.infra.recognition_world import FRIENDS, World
from tests.test_room_tools import _call, _NullStore

FORMER = "ada-before-linking"


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield await World.agreed(engine)
    finally:
        await engine.dispose()


async def _ids(person_id: str) -> tuple[str, ...]:
    """Scaffolding: ada was linked, so a former id is hers too."""
    return ("ada", FORMER) if person_id in ("ada", FORMER) else (person_id,)


def _off(engine: AsyncEngine, *more: Any, identity_ids: Any = _ids) -> RecognitionOff:
    return RecognitionOff(
        choices=SqlRecognitionChoice(engine), identity_ids=identity_ids,
        erasers=(FaceReferenceErasure(), SightingErasure(), *more))


def _tool(
    off: Any, *, sender: str | None = "ada", name: str = "Generated",
    metrics: Metrics | None = None,
) -> Any:
    room = Room(
        platform="signal", conversation_id="room", roster_source=None,
        tagger=PersonRef(sender, name) if sender else None)
    built = build_tools(
                deps=ToolDeps(
                    zone=HONG_KONG,
                    turn=TurnDeps(
                        store=_NullStore(),
                        conversation_id="room",
                        conversation_type="group",
                        persons=None,
                        deliverer=SinkSender(),
                        metrics=metrics or Metrics(),
                        room=room,
                        question="",
                        context_window=40,
                    ),
                    collaborators=ToolCollaborators(memory=MemoryDeps(recognition_off=off)),
                ),
            )
    return {t.tool_name: t for t in built}["recognition_cancel"]


async def _off_ids(world: World) -> set[str]:
    return {c.person_id for c in await world.choices.choices(("ada", FORMER, "bea"))
            if c.state == "off"}


async def test_it_turns_off_the_sender_under_every_id_and_nobody_else(world: World) -> None:
    await world.learned("ada", "bea")
    await world.post("both", "ada", world.picture("ada", "bea"))
    await world.perception().tick()
    assert await world.sighted("both") == ["ada", "bea"]
    tool = _tool(_off(world.engine), sender=FORMER)

    # The model has nothing to fill in, so it cannot name anyone.
    assert not tool.tool_spec["inputSchema"]["json"].get("properties")
    result = await _call(tool)

    assert result["status"] == "ok"
    assert await _off_ids(world) == {"ada"}
    assert set(await world.held()) == {"bea"}
    assert await world.sighted("both") == ["bea"]
    assert await world.learning().run(FRIENDS) == "complete"
    assert set(await world.held()) == {"bea"}


async def test_asking_again_changes_nothing_more(world: World) -> None:
    await world.learned("ada")
    first = await _call(_tool(_off(world.engine)))
    [before] = await world.choices.choices(("ada",))
    second = await _call(_tool(_off(world.engine)))
    [after] = await world.choices.choices(("ada",))

    assert (first["status"], second["status"]) == ("ok", "ok")
    assert before == after


async def test_a_message_from_nobody_known_changes_nothing(world: World) -> None:
    await world.learned("ada")
    before = await world.held()

    result = await _call(_tool(_off(world.engine), sender=None))

    assert result["status"] == "refused" and result["note"]
    assert await _off_ids(world) == set() and await world.held() == before


async def test_an_id_linked_while_it_turns_off_is_turned_off_too(world: World) -> None:
    """The link commits after the ids were read: it saw no off, so it erased nothing."""
    await world.learned("ada", "bea")
    answers = iter([("ada",), ("ada", "bea"), ("ada", "bea")])

    async def linking(person_id: str) -> tuple[str, ...]:
        return next(answers)

    result = await _call(_tool(_off(world.engine, identity_ids=linking)))

    assert result["status"] == "ok" and await world.held() == {}


async def test_an_id_never_stands_in_for_a_missing_name(world: World) -> None:
    tool = _tool(_off(world.engine), name="ada")

    result = await _call(tool)

    assert result["status"] == "ok"
    assert result["person"] == "The sender" and "ada" not in result["note"]


class _FailingEraser:
    async def erase(self, conn: Any, person_ids: tuple[str, ...], *, unit: str | None) -> None:
        raise RuntimeError("generated failure naming ada")


async def _no_ids(person_id: str) -> None:
    return None


@pytest.mark.parametrize("trouble", ["an eraser fails", "ids unreadable", "no eraser", "unwired"])
async def test_an_off_that_did_not_happen_is_never_reported(
    world: World, trouble: str, caplog: pytest.LogCaptureFixture,
) -> None:
    await world.learned("ada")
    before = await world.held()
    metrics = Metrics()
    off: Any = {
        "an eraser fails": _off(world.engine, _FailingEraser()),
        "ids unreadable": _off(world.engine, identity_ids=_no_ids),
        "no eraser": RecognitionOff(
            choices=SqlRecognitionChoice(world.engine), erasers=(), identity_ids=_ids),
        "unwired": None,
    }[trouble]

    result = await _call(_tool(off, metrics=metrics))

    assert result["status"] == "unavailable" and "may still be on" in result["note"]
    assert await _off_ids(world) == set() and await world.held() == before
    assert "naming ada" not in caplog.text
