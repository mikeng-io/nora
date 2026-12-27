"""A real Keto that still holds what the release before the instance published to it.

Nobody is allowed more than before at any moment, from the new model's first answer over an old
store until the publish that replaces its entries, and afterwards every answer is the one it was.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from nora.domain.managed import OutcomeStatus, Verdict
from nora.infra.ory import KetoClient, RelationTuple
from nora.people import KetoGrantStore
from tests.integration.managed_ory import keto_module as keto_module
from tests.unit.test_instance_keeps_answers import BEFORE, Shape, shape_after


def _entry(row: list[Any]) -> RelationTuple:
    namespace, place, relation, subject = row
    if isinstance(subject, list):
        return RelationTuple(namespace, place, relation, subject_set=(subject[0], subject[1]))
    return RelationTuple(namespace, place, relation, subject_id=subject)


async def _gained(store: KetoGrantStore, shape: Shape) -> list[Any]:
    answers = await store.ask(shape.questions, shape.registry)
    return [question for question, answer in zip(shape.questions, answers, strict=True)
            if answer.allowed and question not in shape.allowed]


@pytest.mark.parametrize("name", sorted(BEFORE))
async def test_an_old_store_is_turned_over_without_anybody_gaining_access(
    keto_module: tuple[str, str], tmp_path: Path, name: str,
) -> None:
    shape = shape_after(name, tmp_path)
    async with aiohttp.ClientSession() as session:
        client = KetoClient(session, *keto_module)
        left = await client.all_tuples()
        assert isinstance(left, frozenset)
        assert (await client.patch_tuples(
            inserts=[_entry(row) for row in BEFORE[name]["keto"]], deletes=tuple(left)
        )).status is OutcomeStatus.COMPLETE

        # The model is new and the entries are old: Keto starts before Nora publishes.
        asking = KetoGrantStore(client)  # as another process, which shares no counter
        assert await _gained(asking, shape) == []

        published = asyncio.Event()

        async def watch() -> int:
            rounds = 0
            while not published.is_set() or rounds < 2:
                assert await _gained(asking, shape) == []
                rounds += 1
            return rounds

        watching = asyncio.create_task(watch())
        store = KetoGrantStore(client)
        assert (await store.rebuild(shape.registry, shape.statements)).status is (
            OutcomeStatus.COMPLETE)
        published.set()
        assert await watching >= 2

        answers = await store.ask(shape.questions, shape.registry)
        assert {answer.verdict for answer in answers} == {Verdict.ALLOWED, Verdict.DENIED}
        assert {q for q, answer in zip(shape.questions, answers, strict=True)
                if answer.allowed} == shape.allowed
        held = await client.all_tuples()
        assert isinstance(held, frozenset)
        assert not [row for row in held if "orkspace" in f"{row.namespace} {row.relation}"]
