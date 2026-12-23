"""`nora persons recognise` against real Postgres: it says yes only for the person named, under
every id they have had, and refuses where people can say it themselves."""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.persons_cli import RecognitionCliError, turn_on_for
from nora.domain.models import PersonRef
from nora.infra.sql.engine import create_sql_engine
from nora.people import SqlRecognitionChoice
from nora.persons import Persons


class _Erased:
    async def erase(self, conn: Any, person_ids: tuple[str, ...], *, unit: str | None) -> None:
        """Nothing was learned in these tests."""


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


async def _states(engine: AsyncEngine, *ids: str) -> dict[str, tuple[str, str]]:
    choices = await SqlRecognitionChoice(engine).choices(ids)
    return {c.person_id: (c.state, c.set_by) for c in choices}


PEOPLE = Persons(
    by_person={p: PersonRef(person_id=p, name=p.title()) for p in ("ada", "bea")},
    index={}, _subject_aliases={"ada-old": "ada"},
)


def _cfg(backend: str, *, recognising: bool = True) -> Any:
    return SimpleNamespace(
        identity=SimpleNamespace(backend=backend),
        media=SimpleNamespace(recognition=SimpleNamespace(enabled=recognising)))


async def _off(engine: AsyncEngine, *ids: str) -> None:
    for person_id in ids:
        await SqlRecognitionChoice(engine).turn_off(
            [person_id], set_by=person_id, erasers=[_Erased()])


async def test_it_says_yes_for_the_person_named_under_every_id_and_nobody_else(
    engine: AsyncEngine, clean_pg_url: str,
) -> None:
    await _off(engine, "ada", "ada-old", "bea")

    said = await turn_on_for(_cfg("file"), clean_pg_url, PEOPLE, "ada-old")

    assert said.startswith("ada may be recognised.")
    assert "learns their face" in said
    assert await _states(engine, "ada", "ada-old", "bea") == {
        "ada": ("on", "operator"), "ada-old": ("on", "operator"), "bea": ("off", "bea")}


async def test_it_says_yes_for_someone_who_never_answered_and_once_is_enough(
    engine: AsyncEngine, clean_pg_url: str,
) -> None:
    await turn_on_for(_cfg("file"), clean_pg_url, PEOPLE, "ada")
    assert await _states(engine, "ada", "ada-old") == {"ada": ("on", "operator")}

    assert "nothing changed" in await turn_on_for(_cfg("file"), clean_pg_url, PEOPLE, "ada")


@pytest.mark.parametrize(("backend", "person_id"), [("managed", "ada"), ("file", "nobody")])
async def test_it_refuses_where_people_sign_in_and_for_an_unknown_person(
    engine: AsyncEngine, clean_pg_url: str, backend: str, person_id: str,
) -> None:
    await _off(engine, "ada")

    with pytest.raises(RecognitionCliError):
        await turn_on_for(_cfg(backend), clean_pg_url, PEOPLE, person_id)

    assert await _states(engine, "ada") == {"ada": ("off", "ada")}


async def test_it_does_not_promise_learning_while_nobody_is_recognised(
    engine: AsyncEngine, clean_pg_url: str,
) -> None:
    await _off(engine, "ada")

    said = await turn_on_for(_cfg("file", recognising=False), clean_pg_url, PEOPLE, "ada")

    assert "Nothing is learned while [media.recognition] is off" in said


async def test_a_database_that_is_away_is_said_in_one_line() -> None:
    away = "postgresql+asyncpg://nora:private@127.0.0.1:1/nora"

    with pytest.raises(RecognitionCliError, match="could not be used") as failed:
        await turn_on_for(_cfg("file"), away, PEOPLE, "ada")

    assert "private" not in str(failed.value)
