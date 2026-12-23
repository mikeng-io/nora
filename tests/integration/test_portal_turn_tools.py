"""What a portal turn's `transcript_read` shows, on real Postgres with the real pipeline and a
scripted model: its person's room by owner, as the prompt of the same turn shows it, and nothing
the prompt could not. Generated placeholders."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.external_files import ExternalFileRef
from nora.domain.lineage import PORTAL
from nora.domain.media import MediaBlob
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.engagement.portal_records import PortalRoomRecords
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from tests.integration.portal_world import (
    FORMER,
    GROUP,
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    owe,
    process,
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


class Reads(Echo):
    """Calls `transcript_read` once per given set of arguments (or a function of the answers so
    far) before it answers, and keeps what each call returned."""

    def __init__(self, calls: tuple[Any, ...], *, before_run: Any = None) -> None:
        super().__init__()
        self.calls, self.answers, self.before_run = calls, [], before_run

    async def invoke(self, *, tools, **kwargs):
        read = {t.tool_name: t for t in tools}["transcript_read"]
        if self.before_run is not None:
            self.before_run()
        for args in self.calls:
            result = read(**(args(self.answers) if callable(args) else args))
            self.answers.append(await result if hasattr(result, "__await__") else result)
        return await super().invoke(tools=tools, **kwargs)


async def _said(world: World, platform: str, room: str, kind: str, sender: str, body: str, *,
                at_ms: int, owner: str | None = None, nora: bool = False,
                unowned: bool = False, files: tuple[MediaBlob, ...] = (),
                links: tuple[ExternalFileRef, ...] = ()) -> None:
    """A line said earlier; `owner` is the holder its room had when it was written."""
    row = await world.record_store().append(
        message=replace(NormalizedMessage(platform, room, kind, sender, None, at_ms, body, {}),
                        admitted_unit=UNIT, media_blobs=files, external_files=links),
        person_id=None if nora else sender, is_nora=nora, delivery_status=DeliveryStatus.SENT)
    if owner is not None or unowned:
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row).values(
                direct_owner=owner))


def _bodies(answer: dict[str, Any]) -> list[str]:
    return [message["body"] for message in answer["messages"]]


async def _turn(world: World, model: Echo, *, access: Any = None) -> None:
    await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, model, access=access)
    try:
        await nora.run_next()
    finally:
        await nora.close()


async def test_a_portal_turn_reads_its_rooms_lines_by_owner(world):
    await _said(world, PORTAL, FORMER, "dm", FORMER, "Fixture before merge", at_ms=MS - 30,
                owner=FORMER)
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture asked", at_ms=MS - 20)
    await _said(world, PORTAL, PERSON, "dm", "fixture-nora", "Fixture she said", at_ms=MS - 10,
                nora=True)
    model = Reads(({"limit": 60}, {"limit": 60, "kind": "text"}, {"limit": 60, "kind": "image"}))
    await _turn(world, model)

    whole, text, image = model.answers
    assert _bodies(whole) == _bodies(text) == [
        "Fixture before merge", "Fixture asked", "Fixture she said", "Fixture question"]
    assert _bodies(image) == []  # the portal holds no media


async def test_paging_back_from_a_shown_line_reaches_the_lines_before_the_first_page(world):
    await _said(world, PORTAL, FORMER, "dm", FORMER, "Fixture before merge", at_ms=MS - 30,
                owner=FORMER)
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture asked", at_ms=MS - 20)
    await _said(world, PORTAL, PERSON, "dm", "fixture-nora", "Fixture she said", at_ms=MS - 10,
                nora=True)
    model = Reads(({"limit": 2}, lambda answers: {
        "limit": 2, "before": re.search(r"page-[0-9a-f]+", answers[0]["note"])[0]}))
    await _turn(world, model)

    first, older = model.answers
    assert _bodies(first) == ["Fixture she said", "Fixture question"]
    assert _bodies(older) == ["Fixture before merge", "Fixture asked"]


async def test_it_shows_no_line_the_prompt_could_not(world):
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture own", at_ms=MS - 60)
    await _said(world, PORTAL, OTHER, "dm", OTHER, "Fixture other portal", at_ms=MS - 50,
                owner=OTHER)
    await _said(world, "signal", "fixture-account", "dm", PERSON, "Fixture account line",
                at_ms=MS - 40, owner=PERSON)
    await _said(world, "signal", GROUP, "group", PERSON, "Fixture group line", at_ms=MS - 30)
    await _said(world, "signal", PERSON, "dm", OTHER, "Fixture same id elsewhere", at_ms=MS - 20)
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture unowned", at_ms=MS - 10,
                unowned=True)
    model = Reads(({"limit": 60},))
    await _turn(world, model)

    assert _bodies(model.answers[0]) == ["Fixture own", "Fixture question"]
    assert "Fixture unowned" not in model.shown[0]["prompt"]


async def test_when_the_owner_ids_cannot_be_read_the_tool_says_unavailable(world, caplog):
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture asked", at_ms=MS - 20)
    access = world.access()
    down = False

    async def former_persons(person):
        if down:
            raise ConnectionError(f"fixture: the identity read of {person} is down")
        return await real(person)

    real, access.former_persons = access.former_persons, former_persons

    def go_down() -> None:
        nonlocal down
        down = True

    model = Reads(({"limit": 60},), before_run=go_down)
    await _turn(world, model, access=access)

    [answer] = model.answers
    assert answer["status"] == "unavailable" and answer["messages"] == []
    failed = [r for r in caplog.records if r.getMessage() == "transcript_read failed"]
    assert len(failed) == 1
    assert PERSON not in caplog.handler.format(failed[0])


async def test_a_group_turn_reads_through_the_store_it_read_through_before(world):
    await _said(world, "signal", GROUP, "group", PERSON, "Fixture group line", at_ms=MS - 20)
    await _said(world, PORTAL, PERSON, "dm", PERSON, "Fixture portal line", at_ms=MS - 10)
    model = Reads(({"limit": 60},))
    nora = process(world, model)
    try:
        await nora.runner._engagement.run(EngagementRequest(
            message=replace(NormalizedMessage(
                "signal", GROUP, "group", PERSON, None, MS, "Fixture group question", {},
                message_id="fixture-group-question"), admitted_unit=UNIT),
            decision=EngageDecision(engage=True, reason="trigger_text"), tag_id="fixture-tag"))
    finally:
        await nora.close()

    assert _bodies(model.answers[0]) == ["Fixture group line"]


async def test_a_portal_turns_tools_find_its_rooms_files_by_owner_and_nobody_elses(world):
    """The room's files are its holder's, under any id of theirs; a room elsewhere with the same
    id, another person's room, and what she sent herself are not among them."""
    said = [(PORTAL, FORMER, "dm", FORMER, False), (PORTAL, PERSON, "dm", PERSON, False),
            (PORTAL, PERSON, "dm", "fixture-nora", True), (PORTAL, OTHER, "dm", OTHER, False),
            ("signal", PERSON, "group", PERSON, False)]
    for n, (platform, room, kind, sender, nora) in enumerate(said):
        await _said(world, platform, room, kind, sender, f"Fixture {n}", at_ms=MS - 90 + n,
                    owner=sender if sender == FORMER else None, nora=nora,
                    files=(MediaBlob(f"{n:064x}", "image/png", 3),),
                    links=(ExternalFileRef("google_drive", f"fixture-{n}", "u", label="link"),))
    records = PortalRoomRecords(
        world.record_store(), SqlTranscriptHistory(world.engine), world.access(), PERSON)
    window = {"since_ts": 0, "limit": 9}

    for read in (records.media_rows, records.external_file_rows):
        mine = await read(platform=PORTAL, conversation_id=PERSON, **window)
        assert [row.body for row in mine] == ["Fixture 1", "Fixture 0"]
        elsewhere = await read(platform="signal", conversation_id=PERSON, **window)
        assert [row.body for row in elsewhere] == ["Fixture 4"]
