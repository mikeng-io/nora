"""What a portal turn is shown besides plain lines and rows is no part of a group's matter as it is
written there: a card on her earlier line, what a file holds, the place of another matter
(docs/design/cognition/boundaries.md «Scope»). Generated placeholders."""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from nora.app.documents_service import DocumentService
from nora.domain.media import MediaObject
from nora.domain.media_join import MediaJoin
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.schema import MESSAGES
from nora.location import wire as location_wire
from nora.memory import wire as memory_wire
from nora.obs.metrics import Metrics
from nora.testing import FakeBlobStore, FakeMediaObjectStore
from nora.testing.documents import FakeDocumentReaders
from tests.builders import HONG_KONG, override_config
from tests.fakes import answering
from tests.integration.portal_world import GROUP, Custody
from tests.integration.test_portal_turn_writes import (
    LATER,
    PRIVATE,
    SUPPER,
    Acts,
    _commit,
    _matter,
    _read,
    _refusal,
    web,
)
from tests.unit.test_card_checker import block, card

pytestmark = pytest.mark.integration

__all__ = ["web"]


async def _carded(web) -> None:
    """Nora answers with a card that says something of the private chat."""
    web.more["cards"] = DocumentService(
        readers=FakeDocumentReaders(),
        store=SqlDocumentStore(web.world.engine), records=web.world.record_store(),
        media=FakeMediaObjectStore(), media_window=60,
        room_ids=lambda _platform, cid: frozenset({cid}), is_person=answering(lambda _person: True))
    shows = Acts()
    shows.texts = ({"text": "Fixture two ways", "card": card(
        block("Compare", options=[{"title": "Fixture ferry"}, {"title": PRIVATE}]))},)
    await web.say("Fixture what now?", shows)


async def test_what_a_card_on_her_earlier_line_says_is_refused_in_the_groups_matter(web):
    key = await _matter(web, GROUP)
    await _carded(web)
    await web.say("Fixture thanks", Acts())  # so it is not the line the request answers
    before, moves = await web.matters(), Acts(
        _read(key), _commit("revise", f"{LATER}, because {PRIVATE}", base=key))

    _, answers = await web.say("Fixture move it an hour", moves)

    assert f"[card: Fixture ferry / {PRIVATE}]" in moves.shown[0]["prompt"]
    assert _refusal(answers[-1])[0] == "private_words"
    assert await web.matters() == before


async def test_what_is_picked_off_the_card_of_her_last_line_may_stand_in_the_matter(web):
    key = await _matter(web, GROUP)
    await _carded(web)

    _, answers = await web.say("Fixture the second one", Acts(
        _read(key), _commit("revise", f"{SUPPER}, {PRIVATE}", base=key)))

    assert answers[-1]["status"] == "ok", answers


@pytest.mark.parametrize("seen_in", ["transcript", "transcript_read"])
async def test_what_a_file_sent_in_private_holds_is_refused_in_the_groups_matter(web, seen_in):
    key, sha, engine = await _matter(web, GROUP), "a" * 64, web.world.engine
    said, _ = await web.say("Fixture look", Acts())
    async with engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == said).values(
            media_json=json.dumps([{"sha256": sha, "media_type": "image/png", "size": 24}])))
    held = SqlMediaObjectStore(engine)
    assert await held.save(obj=MediaObject(sha, "image/png", 24, "fixture", PRIVATE))
    if seen_in == "transcript":
        web.more["custody"] = Custody(FakeBlobStore())
    else:  # the prompt shows this turn's own line alone
        web.world.cfg = override_config(web.world.cfg, {
            "store.context_window": 1, "store.prompt_window": 1})
        web.tools["media_join"] = MediaJoin(
            store=held, screen=lambda _: None, metrics=Metrics())
    again = (("transcript_read", {"limit": 60}),) if seen_in == "transcript_read" else ()
    moves = Acts(*again, _read(key), _commit("revise", f"{LATER}, because {PRIVATE}", base=key))

    _, answers = await web.say("Fixture move it an hour", moves)

    assert PRIVATE in (str(answers[0]) if again else moves.shown[0]["prompt"])
    assert _refusal(answers[-1])[0] == "private_words"


async def test_a_place_is_refused_where_it_was_said_in_private_and_kept_where_it_is_the_matters(
    web,
):
    key = await _matter(web, GROUP)
    web.admission = lambda: _placing(web)
    await web.say(f"Fixture hello, {PRIVATE}", Acts())

    _, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", base=key, event={"places": [PRIVATE]})))
    reason, _ = _refusal(answers[-1])
    assert (reason, answers[-1]["operations"][0]["field"].split(".")[0]) == (
        "private_words", "event")

    own = "The long quay behind the old harbour office"
    _, answers = await web.say(f"Fixture it is at {own}", Acts(
        _read(key), _commit("revise", SUPPER, base=key, event={"places": [own]})))
    placed = answers[-1]["operations"][0]["id"]
    _, (read, moved) = await web.say("Fixture move it an hour", Acts(
        _read(placed), _commit("revise", base=placed, event={"places": [own]})))
    assert own in read and moved["status"] == "ok", moved


def _placing(web):
    from nora.agent.egress import LeakGuard
    from nora.testing.room_slots import FakeRoomSlots

    return memory_wire.admission(
        web.world.engine, None, web.world.policy,
        LeakGuard(web.world.doctrine.get(applies_to="tag"), web.world.cfg.doctrine.canary),
        content_checks=False, access=web.access, room_slots=FakeRoomSlots({}),
        event_places=location_wire.saved_place_names(web.world.engine, tz_name=HONG_KONG.key),
        zone=HONG_KONG)
