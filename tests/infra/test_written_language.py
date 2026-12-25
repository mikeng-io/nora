"""The language of a unit and of a direct room, read from the messages people wrote there."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.written_language import SqlWrittenLanguage
from nora.memory import WakeClaim, WakeGroup
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_graph_propose import claim_payload
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import AT, DM, OTHER, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, _prompt_blocks, claim, observation, runner
from tests.unit.test_written_language import CANTONESE, ENGLISH

DIRECT = "direct-room"


async def _write(scenario, name, body, count, **fields):
    for n in range(count):
        await scenario.item(f"{name}-{n}", body, **fields)


@pytest.mark.parametrize("told", [True, False], ids=["enough", "too little"])
async def test_a_group_is_told_by_what_its_people_write_and_a_direct_room_by_its_own(
    scenario, told,
):
    count = 12 if told else 1
    await _write(scenario, "group", CANTONESE, count)
    await _write(scenario, "direct", ENGLISH, count, room=DIRECT, dm=True)
    # None of these is what the people of the group write: a bot, Nora, what was
    # taken back and what came later.
    await _write(scenario, "bot", ENGLISH, 20, person="some-bot")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.person_id == "some-bot").values(person_id=None))
    await _write(scenario, "nora", ENGLISH, 20, is_nora=1)
    await _write(scenario, "withdrawn", ENGLISH, 20, hidden_at=1)
    await _write(scenario, "later", ENGLISH, 20, at=AT + timedelta(days=1))
    language = SqlWrittenLanguage(scenario.engine, "fr")
    group = await language(UNIT, now=AT)
    assert group == ("yue-Hant" if told else "fr")
    assert await language(UNIT, f"signal:{DIRECT}", now=AT) == ("en" if told else "fr")
    assert await language(UNIT, f"signal:{ROOM}", now=AT) == group
    assert await language(UNIT, now=AT + timedelta(days=1)) == "en"
    assert await language("another-unit", now=AT) == "fr"


@pytest.mark.parametrize(("body", "language"), [(CANTONESE, "yue-Hant"), (ENGLISH, "en")])
async def test_a_pass_notes_in_the_language_its_group_writes_whatever_the_operator_set(
    scenario, body, language,
):
    await _write(scenario, "said", body, 12)
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": [
        claim_payload(citations=["said-0"], content="Dinner is on Saturday.")]})])])
    await runner(scenario, model).run(claim(observation("said-0")))  # its fallback is Cantonese
    assert _prompt_blocks(model).find("rooms").get("language") == language
    assert ("not in the language `<rooms>` gives" in str(model.seen[1])) is (language != "en")


async def test_a_direct_rooms_pass_goes_by_what_is_written_there(scenario):
    await _write(scenario, "group", CANTONESE, 12)
    await _write(scenario, "direct", ENGLISH, 12, room=DM, dm=True, person=OTHER)
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": [
        claim_payload(citations=["direct-0"], content="Dinner is on Saturday.")]})])])
    await runner(scenario, model).run(WakeClaim(
        WakeGroup(UNIT, f"signal:{DM}"),
        (replace(observation("direct-0"), room=DM, identity=OTHER),), NOW, "settled"))
    # An English note in a direct room of a Cantonese group is in the right language.
    assert "All operations were admitted." in str(model.seen[1])
