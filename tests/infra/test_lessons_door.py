"""`graph` `lessons` and the `intake` operation `correction` at the private door, over lessons that
admission wrote: what the operator reads of a unit, and what becomes of one they retire."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.api import build_private_door, private_operations, private_routes
from nora.app.operator_door import OperatorParts
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory import LessonCorrections, wire
from nora.memory.app.admission import Stored
from nora.memory.domain.admission import Refusal
from nora.memory.domain.operations import MemoryCommitUncertainError
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from tests.builders import HONG_KONG
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_lesson_admission import BODY, admit, verdicts
from tests.infra.test_lesson_admission import lesson_setup as lesson_setup
from tests.infra.test_retrieval_scope import AT, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

OPERATOR = {"Authorization": "Bearer generated-operator-token"}
LESSONS, OPERATIONS = "/v1/graph/lessons", "/v1/intake/operations"


@dataclass
class Door:
    client: Any
    corrections: LessonCorrections

    async def page(self, **asked: Any) -> dict[str, Any]:
        response = await self.client.get(LESSONS, headers=OPERATOR, params={"unit": UNIT, **asked})
        body: dict[str, Any] = await response.json()
        return {"status": response.status, **body}

    async def items(self, **asked: Any) -> list[dict[str, Any]]:
        body = await self.page(**asked)
        assert body["outcome"] == "ok", body
        found: list[dict[str, Any]] = body["payload"]["items"]
        return found

    async def correct(
        self, lesson: dict[str, Any], *, id_: str = "", headers: Any = None, **of: Any,
    ) -> dict[str, Any]:
        response = await self.client.post(OPERATIONS, headers=headers or OPERATOR, json={
            "id": id_ or str(uuid4()), "kind": "correction", "unit": UNIT,
            "subject": lesson["id"], "revision": lesson["revision"], **of})
        return {"status": response.status, **await response.json()}

    async def back(self, id_: str) -> dict[str, Any]:
        body: dict[str, Any] = await (await self.client.get(
            f"{OPERATIONS}/{id_}", headers=OPERATOR)).json()
        return body


@pytest.fixture
async def door(scenario: Any, aiohttp_client: Any) -> Door:
    lessons, units = wire.SqlLessons(scenario.engine), scenario.policy.named_units
    corrections = wire.lesson_corrections(
        scenario.engine, scenario.policy,
        IdentityAccess.for_files(Persons({}, {}), scenario.policy), zone=HONG_KONG)
    deps = SimpleNamespace(
        registry=AdapterRegistry(adapters={}, identities={}), record_store=FakeRecordStore(),
        doctrine_store=None, operator=OperatorParts(
            lessons=lessons, units=units, corrections=corrections))
    return Door(await aiohttp_client(build_private_door(
        routes=private_routes(deps), operations=private_operations(deps), metrics=Metrics(),
        token="generated-operator-token")), corrections)  # noqa: S106


async def test_a_lesson_is_read_with_what_taught_it_and_retired_for_good(
    door: Door, scenario: Any, lesson_setup: Any,
) -> None:
    svc, _checker = lesson_setup
    taught = await verdicts(scenario)
    written = await admit(svc, taught)
    assert isinstance(written, Stored)
    [lesson] = await door.items()
    assert (lesson["id"], lesson["kind"], lesson["state"], lesson["text"], lesson["skill"]) == (
        written.id, "lesson", "live", BODY, None)
    assert set(lesson["cites"]) == set(taught) and lesson["unit"] == UNIT

    id_ = str(uuid4())
    done = await door.correct(lesson, id_=id_)
    assert (done["status"], done["outcome"], done["payload"]["reason"]) == (200, "complete", None)
    assert await door.items() == []
    [retired] = await door.items(state="retired")
    assert (retired["state"], retired["text"], retired["cites"]) == (
        "retired", BODY, lesson["cites"])
    [row] = [row for row in (await _rows(scenario.engine, CLAIM)).values()
             if row["state"] == "retired"]
    assert (row["writer"], row["pass"], row["replaces"]) == (
        "operator", f"operator:{id_}", lesson["id"])
    assert await admit(svc, taught) == Refusal("relearn", "content")

    # The same operation again and its read-back tell the same; its id for another is refused.
    assert (await door.correct(lesson, id_=id_))["payload"] == done["payload"]
    assert (await door.back(id_))["payload"] == done["payload"]
    for of in ({"id": "claim:other"}, {"revision": "another"}):
        other = await door.correct({**lesson, **of}, id_=id_)
        assert (other["outcome"], other["payload"]["reason"]) == (
            "rejected", "operation_conflict"), of
    assert len(await door.items(state="retired")) == 1


async def test_a_correction_of_what_changed_since_or_is_not_there_retires_nothing(
    door: Door, scenario: Any,
) -> None:
    await scenario.claim("lesson-one", part="lesson", content="Generated practice at sunset")
    await scenario.claim("a-fact")
    await scenario.claim("elsewhere", unit="affiliate", part="lesson", content="Generated habit")
    [seen] = await door.items()
    await scenario.item("taught-later")
    await write_edge(scenario, "lesson-one", "taught-later", "cites")
    id_ = str(uuid4())
    stale = await door.correct(seen, id_=id_)
    [now] = await door.items()
    assert (stale["outcome"], stale["payload"]["reason"], stale["payload"]["revision"]) == (
        "rejected", "stale_revision", now["revision"])
    assert now["revision"] != seen["revision"]
    for of in ({"subject": "a-fact"}, {"subject": "elsewhere"}, {"subject": "nothing"},
               {"unit": "affiliate", "subject": "elsewhere"}):
        other_id = str(uuid4())
        refused = await door.correct(now, id_=other_id, **of)
        assert (refused["outcome"], refused["payload"]["reason"]) == (
            "rejected", "no_such_lesson"), of
        assert (await door.back(other_id))["payload"] == refused["payload"]
    # What was refused stays so, with the revision there was, though the lesson can be had now.
    await write_edge(scenario, "lesson-one", "a-fact", "cites")
    assert (await door.back(id_))["payload"] == stale["payload"]
    assert (await door.correct(seen, id_=id_))["payload"] == stale["payload"]
    assert (await door.back(str(uuid4())))["outcome"] == "nothing_found"
    [now] = await door.items()
    assert await door.items(state="retired") == []
    assert (await door.correct(now))["outcome"] == "complete"


async def test_a_lesson_that_changes_while_it_is_corrected_is_not_retired(
    door: Door, scenario: Any,
) -> None:
    await scenario.claim("lesson-one", part="lesson", content="Generated practice at sunset")
    [seen] = await door.items()
    async with scenario.engine.connect() as counting:
        await counting.execute(sa.text(
            "UPDATE claim SET content = to_jsonb('Generated practice at noon'::text) "
            "WHERE id = 'lesson-one'"))
        asked = asyncio.create_task(door.correct(seen))
        for _ in range(200):
            async with scenario.engine.connect() as watching:
                if await watching.scalar(sa.text(
                        "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                        "WHERE NOT l.granted AND d.datname = current_database()")):
                    break
            await asyncio.sleep(0.01)
        assert not asked.done()
        await counting.commit()
    told = await asked
    [now] = await door.items()
    assert (told["outcome"], told["payload"]["reason"], told["payload"]["revision"]) == (
        "rejected", "stale_revision", now["revision"])


async def test_one_correction_sent_twice_at_once_is_one(door: Door, scenario: Any) -> None:
    await scenario.claim("lesson-one", part="lesson", content="Generated practice at sunset")
    [lesson] = await door.items()
    id_ = str(uuid4())
    first, second = await asyncio.gather(*(door.correct(lesson, id_=id_) for _ in range(2)))
    assert first["payload"] == second["payload"] and first["outcome"] == "complete"
    assert len(await door.items(state="retired")) == 1


async def test_lessons_come_page_by_page_and_only_of_a_unit_that_is_on(
    door: Door, scenario: Any,
) -> None:
    for number in range(5):
        # Two of one moment: the place of the last one told holds its id too.
        await scenario.claim(f"lesson-{number}", part="lesson", content=f"Practice {number}",
                             asserted_at=AT + timedelta(minutes=number // 2))
    await scenario.claim("elsewhere", unit="affiliate", part="lesson", content="Generated habit")
    told: list[str] = []
    asked: dict[str, Any] = {"limit": 2}
    while True:
        page = (await door.page(**asked))["payload"]
        told += [item["id"] for item in page["items"]]
        if page["next_cursor"] is None:
            break
        asked["cursor"] = page["next_cursor"]
    assert told == ["lesson-4", "lesson-2", "lesson-3", "lesson-0", "lesson-1"]
    assert (await door.page(cursor=asked["cursor"], state="retired"))["status"] == 400
    assert (await door.page(unit="affiliate"))["outcome"] == "nothing_found"
    assert (await door.client.get(LESSONS, headers=OPERATOR)).status == 400


async def test_a_learned_skill_is_told_by_its_parts(door: Door, scenario: Any) -> None:
    skill = {"name": "find-a-table", "when_to_load": "Somebody asks for a table.",
             "body": "Look up the place, then ask.", "tools": ["web_search"]}
    await scenario.claim("a-skill", part="skill", content=skill)
    [item] = await door.items()
    assert (item["kind"], item["text"], item["skill"]) == ("skill", None, skill)
    assert (item["support"], item["contradiction"]) == (None, None)


async def test_what_cannot_be_read_is_unavailable_and_what_cannot_be_read_back_uncertain(
    door: Door, scenario: Any,
) -> None:
    await scenario.claim("lesson-one", part="lesson", content="Generated practice at sunset")
    [lesson] = await door.items()
    retiring = door.corrections._retiring

    class _LostAfterTheWrite:
        async def retire_lesson(self, record: Any, *, seen: str) -> Any:
            await retiring.retire_lesson(record, seen=seen)
            raise MemoryCommitUncertainError("lost")

    door.corrections._retiring = _LostAfterTheWrite()
    id_ = str(uuid4())
    lost = await door.correct(lesson, id_=id_)
    assert (lost["status"], lost["outcome"], lost["payload"]) == (503, "uncertain", None)
    assert (await door.back(id_))["payload"]["outcome"] == "complete"
    door.corrections._retiring = retiring

    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE lesson_tally RENAME TO lesson_tally_away"))
    answers = [await door.page(), await door.correct({**lesson, "id": "lesson-two"})]
    assert [(one["status"], one["outcome"]) for one in answers] == [(503, "unavailable")] * 2
