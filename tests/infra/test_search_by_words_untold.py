"""What a reader is not told shows itself nowhere in a search by words: not in the order, not in
what counts as found, and not in whether more lies outside the time that was searched."""

from __future__ import annotations

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, SOCIAL, Lineage, LineageEntry, message
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    FORGET_REQUEST,
    GRAPH_DEED,
    GRAPH_RESTORE_REVOCATION,
    REGISTRY,
)
from nora.infra.sql.schema import MESSAGES
from nora.memory import GraphReadBudget, GraphReadTime, wire
from nora.memory.domain.query_engine import SeedWindow
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, PERSON, READ, ROOM, SPOKEN, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

HERE, ELSEWHERE = f"signal:{ROOM}", f"signal:{OTHER_ROOM}"
SAID = "the violin"


def _from(*entries: LineageEntry) -> list:
    return Lineage.of({ROW: entries}).to_json()


async def _claim(scenario, key: str, text: str = SAID, **more) -> None:
    await scenario.claim(key, content={"text": text}, **({"lineage": SPOKEN} | more))


async def _forget(scenario, target: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=f"forget-{target}", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id=f"forget-{target}", unit=UNIT, author=PERSON, targets=[target],
            delete_now=False, asserted_at=AT))


async def _claim_of_another_room(scenario, key):
    await _claim(scenario, key, origin_room=ELSEWHERE, lineage=_from(message(ELSEWHERE)))


async def _claim_partly_of_another_room(scenario, key):
    # The search looks at its first source alone; only the check after it refuses the row.
    await _claim(scenario, key, origin_room=HERE,
                 lineage=_from(message(HERE), message("signal:zz-private")))


async def _hidden_claim(scenario, key):
    await _claim(scenario, key)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == key).values(state="hidden"))


async def _forgotten_claim(scenario, key):
    await _claim(scenario, key)
    await _forget(scenario, key)


async def _claim_that_is_over(scenario, key):
    await _claim(scenario, key, valid_from=AT - timedelta(days=2), valid_to=AT - timedelta(hours=1))


async def _sighting_of_no_post(scenario, key):
    await _claim(scenario, key, part="sighting")


async def _deed_on_something_forgotten(scenario, key):
    await scenario.item(f"{key}-asked")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="graph_deed"))
        await conn.execute(sa.insert(GRAPH_DEED).values(
            graph_id=key, unit=UNIT, pass_id=key, text=SAID, outcome="answered",
            items=[f"{key}-asked"], kind="aggregate", basis="computed", writer="fixture",
            origin_room=HERE, lineage=SPOKEN, exposure="internal", identities=[],
            occurred_at=AT, asserted_at=AT, valid_from=AT))
    await _forget(scenario, f"{key}-asked")


async def _talk_with_a_forgotten_message(scenario, key):
    # Nora folds the talk anew at once; a restored database holds it as it was.
    await _forget(scenario, await scenario.exchange(key, SAID))


async def _talk_with_a_hidden_message(scenario, key):
    said = await scenario.exchange(key, SAID)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id == said).values(hidden_at=1))


async def _denied(scenario, unit: str, kind: str, value: str) -> None:
    # What was withdrawn after the moment that a restored database holds.
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=unit, key_kind=kind, key_value=value))


async def _restored_talk_with_a_forgotten_message(scenario, key):
    await _denied(scenario, UNIT, "graph", await scenario.exchange(key, SAID))


async def _restored_talk_with_a_hidden_message(scenario, key):
    said = await scenario.exchange(key, SAID)
    async with scenario.engine.connect() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == said))
    await _denied(scenario, "", "messages", str(native))


async def _talk_with_a_message_that_is_gone(scenario, key):
    said = await scenario.exchange(key, SAID)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(REGISTRY).where(REGISTRY.c.id == said).values(
            state="tombstoned", content_hash=said, tombstoned_at=AT))


async def _talk_that_tells_a_post_of_nobody(scenario, key):
    await scenario.exchange(
        key, SAID, lineage=_from(message(HERE), LineageEntry(SOCIAL, None, HERE)))


async def _talk_partly_of_another_room(scenario, key):
    await scenario.exchange(
        key, SAID, lineage=_from(message(HERE), message("signal:zz-private")))


async def _talk_of_another_room(scenario, key):
    await scenario.exchange(key, SAID, room=OTHER_ROOM)


async def _talk_for_the_operator(scenario, key):
    await scenario.exchange(key, SAID, exposure="operator")


async def _told_talk(scenario, key):
    await scenario.exchange(key, SAID)


async def _found(scenario, query: str) -> list[str]:
    result = await specs(scenario)["graph_search"](query=query)
    return [key for _, key in result.get("keys", ()) if "closed" not in key]


async def _shown(scenario) -> tuple[list[str], list[str], str]:
    """The order, what counts as found, and whether more is said to lie outside the time."""
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = wire.graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access))
    time = GraphReadTime(AT, seed_window=SeedWindow(AT - timedelta(days=1), AT))
    async with engine.open_audience(
        READ, frozenset(), time, GraphReadBudget(20, 128, 4, 20, 40, 12),
    ) as read:
        near = await read.lexical("violin harmonica")
    assert near.status == "ok", near
    return (await _found(scenario, "violin guitar"), await _found(scenario, "violin harmonica"),
            near.outside_seed_window)


@pytest.mark.parametrize("closed", [
    _claim_of_another_room, _claim_partly_of_another_room, _hidden_claim, _forgotten_claim,
    _claim_that_is_over, _sighting_of_no_post, _deed_on_something_forgotten,
    _talk_with_a_forgotten_message, _talk_with_a_hidden_message, _talk_with_a_message_that_is_gone,
    _restored_talk_with_a_forgotten_message, _restored_talk_with_a_hidden_message,
    _talk_that_tells_a_post_of_nobody, _talk_partly_of_another_room, _talk_of_another_room,
    _talk_for_the_operator, _told_talk,
])
async def test_only_what_may_be_told_changes_what_a_search_shows(scenario, closed):
    for turn in range(30):
        await scenario.exchange(f"talk:day-{turn}", f"Ben and May: game on Friday {turn}")
    await scenario.exchange("talk:old", "a violin, a guitar", at=AT - timedelta(days=3))
    await _claim(scenario, "claim:a", "Tom sold the violin")
    await _claim(scenario, "claim:b", "Tom sold the guitar")
    before = await _shown(scenario)
    assert before == (
        ["talk:old", "claim:a", "claim:b"], before[1], "witness")
    assert set(before[1]) == {"claim:a", "talk:old"}
    for turn in range(12):
        await closed(scenario, f"closed-{turn}")
    after = await _shown(scenario)
    if closed is _told_talk:  # As many rows that may be told do change all three.
        assert after == (["talk:old", "claim:b"], [], "none")
    else:
        assert after == before
