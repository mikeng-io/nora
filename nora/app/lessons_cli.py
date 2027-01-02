"""Read and retire graph lessons and learned skills, and report tensions."""

from __future__ import annotations

import json
from collections.abc import Sequence
from uuid import uuid4

import nora.memory as memory
from nora.access import IdentityAccess
from nora.domain.doctrine_check import Tension
from nora.domain.prompt import one_line
from nora.domain.time_text import HER_ZONE
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.memory import HeldLesson
from nora.persons import Persons
from nora.policy import Policy


class GraphLessonError(Exception):
    """A graph lesson command could not be applied."""


def _print(lessons: Sequence[HeldLesson]) -> None:
    for one in lessons:
        print(f"{one.id} [{one.state}] {one.kind} unit={one.unit} "
              f"support={one.support or 0} contradiction={one.contradiction or 0}")
        print(f"  {one.content}")
        print("  citations: " + ", ".join(one.cites))


async def list_lessons(url: str, unit: str, *, everything: bool) -> int:
    engine = create_readonly_sql_engine(url)
    try:
        found = await memory.wire.SqlLessons(engine).lessons(
            (unit,), state=None if everything else "live")
    finally:
        await engine.dispose()
    _print(found)
    if not found:
        print(f"No graph lessons in {unit}.")
    return 0


async def show_lesson(url: str, policy: Policy, graph_id: str) -> int:
    """One graph lesson in a unit the operator's policy names, live or retired, with its
    tally and citations; an id that is absent, outside policy or in two units is refused."""
    engine = create_readonly_sql_engine(url)
    try:
        found = await memory.wire.SqlLessons(engine).lessons(policy.named_units(), id_=graph_id)
    finally:
        await engine.dispose()
    if len(found) != 1:
        raise GraphLessonError(f"no unique graph lesson: {graph_id}")
    _print(found)
    return 0


async def retire_lesson(
    url: str, policy: Policy, graph_id: str, *, apply: bool, why: str,
) -> int:
    engine = create_sql_engine(url) if apply else create_readonly_sql_engine(url)
    try:
        found = await memory.wire.SqlLessons(engine).lessons(
            policy.named_units(), state="live", id_=graph_id)
        if len(found) != 1:
            raise GraphLessonError(f"no unique live graph lesson: {graph_id}")
        [lesson] = found
        if not apply:
            print(f"Would retire {graph_id} in {lesson.unit}; nothing written.")
            return 0
        operation = uuid4()
        done = await memory.wire.lesson_corrections(
            engine, policy, IdentityAccess.for_files(Persons({}, {}), policy),
            zone=HER_ZONE,
        ).correct(operation, unit=lesson.unit, subject=lesson.id,
                  revision=memory.lesson_revision(lesson))
    finally:
        await engine.dispose()
    if done.payload is None:
        raise GraphLessonError(f"graph lesson retirement {done.outcome.value}")
    if done.payload.reason is not None:
        raise GraphLessonError(f"graph lesson retirement refused: {done.payload.reason}")
    print(json.dumps({"status": "ok", "id": memory.retirement_id(operation), "base": graph_id,
                      "why": why}))
    return 0


def render_tensions(tensions: tuple[Tension, ...]) -> list[str]:
    """Each refused lesson, the law rule it pulled against (file and line), the
    check's reason and the evidence it cited, newest first."""
    if not tensions:
        return ["no tensions"]
    out: list[str] = []
    for t in tensions:
        out.append(f"{t.id}  unit={t.unit}  written_at={t.written_at}  "
                   f"law={t.doctrine_file}:{t.doctrine_line}  check={t.check_model}")
        out.append(f"    would have said: {one_line(t.would_have_said)}")
        out.append(f"    law: {one_line(t.doctrine_text)}")
        out.append(f"    why: {one_line(t.why)}")
        out.append(f"    cites: {', '.join(t.citations)}")
    return out
