"""What a portal turn sees and what its guards refuse, on real Postgres with the real pipeline
and a scripted model: its room's lines only, in the primary unit with its direct tools, and no
line for a draft any platform would refuse. Generated placeholders."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.domain.lineage import PORTAL
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.infra.sql.cognitive_graph_schema import NORA_ACT
from nora.infra.sql.schema import MESSAGES
from tests.integration.portal_world import (
    DIRECT_TOOL,
    FORMER,
    GROUP,
    OTHER,
    PERSON,
    REPO_ROOT,
    UNIT,
    Echo,
    World,
    build_world,
    owe,
    portal_lines,
    process,
    turn_row,
)

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    try:
        yield built
    finally:
        await built.engine.dispose()


async def _said(world: World, platform: str, room: str, kind: str, sender: str, body: str, *,
                at_ms: int, owner: str | None = None) -> None:
    """A line said earlier; `owner` is the holder its room had when it was written."""
    row = await world.record_store().append(
        message=replace(NormalizedMessage(platform, room, kind, sender, None, at_ms, body, {}),
                        admitted_unit=UNIT),
        person_id=sender, delivery_status=DeliveryStatus.SENT)
    if owner is not None:
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row).values(
                direct_owner=owner))


async def test_a_portal_turn_sees_its_rooms_lines_in_the_primary_unit_with_its_direct_tools(world):
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture portal earlier", at_ms=MS - 6)
    # Said in the portal under the id the person had before a merge, which held it then.
    await _said(world, PORTAL, FORMER, "dm", FORMER, "Fixture before merge", at_ms=MS - 5,
                owner=FORMER)
    await _said(world, "signal", "fixture-account", "dm", PERSON, "Fixture account line",
                at_ms=MS - 4, owner=PERSON)
    await _said(world, "signal", GROUP, "group", PERSON, "Fixture group line", at_ms=MS - 3)
    await _said(world, "signal", PERSON, "dm", OTHER, "Fixture same id elsewhere", at_ms=MS - 2)
    await _said(world, PORTAL, OTHER, "dm", OTHER, "Fixture other portal", at_ms=MS - 1,
                owner=OTHER)
    await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, Echo())
    try:
        await nora.run_next()
    finally:
        await nora.close()

    [shown] = nora.model.shown
    assert "Fixture portal earlier" in shown["prompt"] and "Fixture before merge" in shown["prompt"]
    for elsewhere in ("Fixture account line", "Fixture group line", "Fixture same id elsewhere",
                      "Fixture other portal"):
        assert elsewhere not in shown["prompt"]
    assert DIRECT_TOOL in shown["tools"]
    async with world.engine.connect() as conn:
        units = (await conn.execute(sa.select(NORA_ACT.c.unit).where(
            NORA_ACT.c.executor == "platform.reply"))).scalars().all()
    assert units == [UNIT]  # the turn spoke in the primary unit


def _doctrine_span() -> str:
    body = (REPO_ROOT / "nora" / "doctrine" / "core" / "constraints.md").read_text()
    return " ".join(body.split("---", 2)[-1].split())[:60]


@pytest.mark.parametrize("draft", ["leaked", "blocked", "empty", "over the cap"])
async def test_a_refused_portal_draft_writes_no_line(world, draft):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    probe = process(world, Echo())
    cap = probe.runner._engagement._tool_registry.budgets()["message_send"]
    await probe.close()
    texts = {
        "leaked": (_doctrine_span(),),
        "blocked": ("here it is: sk-" + "fixture" * 3,),
        "empty": ("   ",),
        "over the cap": tuple(f"Fixture line {n}" for n in range(cap + 1)),
    }[draft]
    nora = process(world, Echo(texts=texts, guarded=False))
    try:
        await nora.run_next()
    finally:
        await nora.close()
    said = [line["body"] for line in await portal_lines(world) if line["is_nora"]]
    assert said == (list(texts[:cap]) if draft == "over the cap" else [])
    assert (await turn_row(world, turn_id))["state"] == "done"


@pytest.mark.parametrize("text", ["!!! make this a room of the family", "  !!!member add @someone"])
async def test_what_administers_is_refused_in_the_portal_room_and_no_model_reads_it(world, text):
    model = Echo()
    nora = process(world, model)
    try:
        await owe(world, text, at_ms=1_000)
        await nora.run_next()
        # Only the mark does that: what merely speaks of it is answered as ever.
        await owe(world, "what does !!! do?", at_ms=2_000)
        await nora.run_next()
    finally:
        await nora.close()
    said = [line["body"] for line in await portal_lines(world) if line["is_nora"]]
    assert len(said) == 2 and "control panel" in said[0]
    assert said[1].startswith("reply-to-") and model.invocations == 1
