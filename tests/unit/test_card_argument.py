"""`message_send` in a portal turn while `[cards]` is on (docs/design/web/cards.md): what it takes,
what it refuses with a reason, and when the words go alone. Off, nothing she is told differs by a
word. Generated placeholders."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.agent.guards import Deliverer
from nora.agent.links import LinkCarry
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ConversationDeps,
    ToolCollaborators,
)
from nora.app.documents_service import DocumentService
from nora.config.api import CardsConfig, check_cards
from nora.conversation.adapters.tools.cards import with_cards
from nora.domain.actions import ActionOwner
from nora.domain.cards import Card, card_record, read_card
from nora.domain.documents import RevisionIn, handle_of
from nora.domain.lineage import PORTAL
from nora.domain.models import ConversationTarget, DeliveryStatus, PersonRef, TranscriptRow
from nora.engagement.portal_records import with_card
from nora.memory import ActAuthority, act_event
from nora.memory.domain.threads import parse_address
from nora.obs.metrics import Metrics
from nora.platform.portal import PortalSurface
from nora.testing import FakeDocumentStore, FakeMediaObjectStore
from nora.testing.documents import FakeDocumentReaders
from tests.builders import HONG_KONG
from tests.fakes import answering
from tests.unit.test_card_checker import block, card
from tests.unit.test_documents_service import _Transcript
from tests.unit.test_tool_registry import _doctrine, _FakePersons, _FakeStore

ADA, UNIT = "generated-ada", "generated-unit"
THREAD, PERSON = f"intention:{'1' * 32}", f"{UNIT}:identity:generated-ben"
PHOTO = "a3f2c1" + "0" * 58
ORIGIN = "https://portal.example.test"
LAT, LNG = round(11 + 1 / 3, 4), round(111 + 1 / 3, 4)  # nowhere anybody is
WORDS = "Two ways to spend Saturday."
#: How each pass asks for its tools, in the portal unless it says otherwise.
PASSES: dict[str, dict[str, Any]] = {
    "called": {"engagement": True}, "called, tools deferred": {"engagement": True, "defer": True},
    "proactive": {"fire_turn": True, "engagement": True},
    "relay": {"fire_turn": True, "relay_turn": True}, "reflection": {"dream_adaptor": "generated"},
    "worker": {"subagent_job": "generated-job"},
}


class _Records(_FakeStore):
    """Keeps the lines she writes in the portal room."""

    def __init__(self) -> None:
        self.lines: list[Any] = []

    async def append(self, *, message: Any, **_: Any) -> int:
        self.lines.append(message)
        return len(self.lines)


class Turn:
    """One called turn of Ada's portal room, with the real deliverer and document service."""

    def __init__(self, *, down: bool = False, content_checks: bool = True) -> None:
        self.records, self.documents = _Records(), FakeDocumentStore()
        self.ground = DocumentService(
            readers=FakeDocumentReaders(),
            store=self.documents, records=_Transcript({ADA: [[PHOTO]]}, fail=down),  # type: ignore[arg-type]
            media=FakeMediaObjectStore(), media_window=60,
            room_ids=lambda _platform, cid: frozenset({cid}),
            is_person=answering(lambda _person: True))
        links = LinkCarry()
        links.claim_documents(ORIGIN)
        deliverer = self.deliverer = Deliverer(
            store=self.records,
            adapter=PortalSurface(action_owner=ActionOwner(kind="work", id="w-7")),
            target=ConversationTarget(PORTAL, ADA, "dm"), doctrine=_doctrine(), canary="CANARY",
            tag_id="t1", nora_sender_id="nora", message_cap=6, audience="tag", metrics=Metrics(),
            links=links, content_checks=content_checks)
        [self.send] = [t for t in told(ToolRegistry(
                                        zone=HONG_KONG,
                                        collaborators=ToolCollaborators(conversation=ConversationDeps(cards=self.ground)),
                                    ), deliverer,
                                       engagement=True).tools if t.tool_name == "message_send"]

    async def __call__(self, given: Any = None, text: str | None = WORDS, **more: Any) -> dict:
        arguments = {"text": text, **more, **({} if given is None else {"card": given})}
        authority = ActAuthority(UNIT, ADA)
        with act_event("t1", authority, shown=frozenset({THREAD, PERSON}),
                       handles={THREAD: "1111", PERSON: "gen"}):
            return await self.send(**arguments)

    async def document(self, room: str = ADA) -> UUID:
        document_id = uuid4()
        await self.documents.create(
            document_id=document_id, platform=PORTAL, conversation_id=room, created_by=ADA,
            revision=RevisionIn(title="T", spec={}, text="T", sha256="1" * 64, media=(),
                                written_by="tag:1"))
        return document_id

    @property
    def said(self) -> list[tuple[str, dict[str, Any] | None]]:
        """Each line's words, and the specification of its card."""
        cards = [read_card(json.dumps(line.raw)) for line in self.records.lines]
        return [(line.body, None if c is None else c.spec)
                for line, c in zip(self.records.lines, cards, strict=True)]


def told(registry: ToolRegistry, deliverer: Any = None, *, platform: str = PORTAL,
         **asked: Any) -> Any:
    return registry.surface(
        store=_FakeStore(), conversation_id=ADA, conversation_type="dm", persons=_FakePersons(),
        deliverer=deliverer, metrics=Metrics(),
        room=Room(platform=platform, conversation_id=ADA, roster_source=None,
                  persons=_FakePersons(), tagger=PersonRef(ADA, "Ada")), **asked)


def _specs(registry: ToolRegistry, **asked: Any) -> tuple[dict[str, Any], str]:
    surface = told(registry, **asked)
    return {t.tool_name: t.tool_spec for t in surface}, surface.prompt_catalogue


# ------------------------------------------------------------------ the setting
@pytest.mark.parametrize("platform", [PORTAL, "signal", "discord"])
@pytest.mark.parametrize("asked", PASSES.values(), ids=PASSES)
def test_the_setting_adds_one_argument_to_a_portal_turn_and_changes_nothing_else(asked, platform):
    off, catalogue = _specs(ToolRegistry(zone=HONG_KONG), platform=platform, **asked)
    on, on_catalogue = _specs(ToolRegistry(
                                zone=HONG_KONG,
                                collaborators=ToolCollaborators(conversation=ConversationDeps(cards=object())),
                            ), platform=platform, **asked)
    called = asked.get("engagement", False) and not asked.get("fire_turn", False)
    if platform == PORTAL and called:
        taken = on["message_send"]["inputSchema"]["json"]["properties"].pop("card")
        assert "First send {}" in taken["description"]
        # An object without named fields reaches Gemini as one that holds a reason and no card.
        assert taken["type"] == "string"
    assert (on, on_catalogue) == (off, catalogue)
    assert "card" not in off.get("message_send", {}).get("inputSchema", {}).get(
        "json", {}).get("properties", {})


def test_the_guard_takes_the_argument_only_where_it_is_offered():
    on, off = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(conversation=ConversationDeps(cards=object())),
            ), ToolRegistry(zone=HONG_KONG)
    assert on.param_names_in(PORTAL)["message_send"] - off.param_names_in(PORTAL)[
        "message_send"] == {"card"}
    assert on.param_names_in("signal") == off.param_names_in("signal") == off.tool_param_names()


def test_cards_are_off_until_set_and_need_the_door_that_serves_them():
    assert CardsConfig().enabled is False
    check_cards(CardsConfig(), public_api=False)
    check_cards(CardsConfig(enabled=True), public_api=True)
    with pytest.raises(ValueError, match=r"api\.public"):
        check_cards(CardsConfig(enabled=True), public_api=False)


# ------------------------------------------------------------------ a card that goes
async def test_the_blocks_are_read_first_and_the_card_goes_with_its_words():
    turn = Turn()
    blocks = await turn({})
    assert blocks["status"] == "refused" and "**Compare**" in blocks["blocks"]
    assert turn.said == []
    given = card(block("Note", title="a"), block("Pictures", items=[
        {"media": PHOTO[:8], "alt": "x"}]))
    assert await turn(given) == {"status": "ok"}
    [(words, spec)] = turn.said
    assert words == WORDS
    assert spec["root"]["children"][1]["props"]["items"][0]["media"] == PHOTO
    [line] = turn.records.lines
    assert line.raw["card"]["media"] == [PHOTO]


async def test_a_record_is_kept_by_its_own_id_and_nothing_is_copied_from_it():
    turn = Turn()
    document = await turn.document()
    given = card(block("Open", kind="thread", id="1111"), block("Open", kind="person", id="gen"),
                 block("Open", kind="document", id=handle_of(document)),
                 block("Map", at="2026-12-22T10:00:00Z", people=["[gen]"]))
    assert await turn(given) == {"status": "ok"}
    [(_, spec)] = turn.said
    thread, person, opened, moment = (c["props"] for c in spec["root"]["children"])
    assert parse_address(thread.pop("id")) == (UNIT, THREAD)
    assert (thread, person) == ({"kind": "thread"}, {"kind": "person", "id": "generated-ben"})
    assert opened == {"kind": "document", "id": str(document)}
    assert moment["people"] == ["generated-ben"]


# ------------------------------------------------------------------ a card that does not
@pytest.mark.parametrize(("child", "says"), [
    (block("Button", text="Pay"), "not allowed"),
    (block("Open", kind="thread", id="1111", title="Paid"), "unknown key: title"),
    (block("Open", kind="thread", id="2222"), "no thread was shown"),
    (block("Open", kind="person", id="1111"), "no person was shown"),
    (block("Open", kind="thread", id=f"intention:{'2' * 32}"), "no thread was shown"),
    (block("Open", kind="person", id="other-unit:identity:generated-ben"), "no person was shown"),
    (block("Open", kind="document", id=str(uuid4())), "no document of this room"),
    (block("Open", kind="place", id="home"), "this kind of record yet: place"),
    (block("Offer", id="o1"), "this kind of record yet: offer"),
    (block("Draft", id="d1"), "this kind of record yet: draft"),
    (block("Pictures", items=[{"media": "ffffff", "alt": "x"}]), "no matching picture"),
    (block("Text", text="CANARY"), "a guard blocked"),
    (block("Note", title=f"{ORIGIN}/documents/{'a' * 12}"), "a document link no tool gave you"),
    (block("Text", text=f"[x]({ORIGIN}/a)"), "a card holds no link"),
    (block("Note", title=f"{LAT}, {LNG}"), "what reads as coordinates"),
    (block("Chart", kind="bar", caption="c", data=[
        {"label": "lat", "value": LAT}, {"label": "lng", "value": LNG}]),
     "what reads as coordinates"),
    (block("Note", title="call +85200000001"), "a guard blocked"),
], ids=lambda value: value if isinstance(value, str) else None)
async def test_a_refused_card_comes_back_with_a_reason_and_then_the_words_go_alone(child, says):
    turn = Turn()
    first = await turn(card(child))
    assert first["status"] == "refused" and "Nothing was sent" in first["note"]
    assert says in " ".join(first["card"])
    assert turn.said == []
    second = await turn(card(child))
    assert second["status"] == "ok" and "without its card" in second["note"]
    assert turn.said == [(WORDS, None)]


async def test_a_card_written_before_its_blocks_were_read_comes_back_with_them_once():
    turn = Turn()
    assert "**Compare**" in (await turn(card(block("Button", text="Pay"))))["blocks"]
    read = Turn()
    await read({})
    assert "blocks" not in await read(card(block("Button", text="Pay")))


async def test_a_card_written_as_text_goes_like_one_given_as_an_object():
    turn = Turn()
    assert await turn(json.dumps(card(block("Note", title="a")))) == {"status": "ok"}
    [(words, spec)] = turn.said
    assert words == WORDS and spec["root"]["children"][0]["props"] == {"title": "a"}


async def test_a_repaired_card_goes():
    turn = Turn()
    await turn(card(block("Button", text="Pay")))
    assert await turn(card(block("Note", title="a"))) == {"status": "ok"}
    [(words, spec)] = turn.said
    assert words == WORDS and spec is not None


async def test_a_document_of_another_room_is_one_that_was_never_shown():
    turn = Turn()
    theirs = await turn.document(room="another-room")
    answer = await turn(card(block("Open", kind="document", id=str(theirs))))
    unknown = await Turn()(card(block("Open", kind="document", id=str(uuid4()))))
    assert answer == unknown


async def test_the_words_go_at_once_when_nothing_she_writes_could_help():
    turn = Turn(down=True)
    given = card(block("Pictures", items=[{"media": PHOTO, "alt": "x"}]))
    answer = await turn(given)
    assert answer["status"] == "ok" and "without its card" in answer["note"]
    assert turn.said == [(WORDS, None)]


@pytest.mark.parametrize("arguments", [
    {"text": None}, {"text": "  "}, {"room": "room:generated"},
    {"text": None, "reaction": "👍", "reply_to": 1}, {"text": None, "media": "abcdef"},
])
async def test_a_card_never_goes_without_words_said_here(arguments: dict[str, Any]):
    """The rest of the call is answered as it would be without a card."""
    turn = Turn()
    answer = await turn(card(block("Note", title="a")), **arguments)
    if arguments == {"text": None}:
        assert answer["status"] == "refused" and "goes under a text" in answer["note"]
    else:
        assert answer == await Turn()(**arguments)
    assert turn.said == [] and not turn.deliverer.unsent.held


async def test_words_for_another_room_go_there_at_once_and_are_not_kept_for_this_one():
    sent: list[dict[str, Any]] = []

    async def act(**given: Any) -> dict[str, Any]:
        sent.append(given)
        return {"status": "ok", "note": "Sent there."}

    async def message_send(text: str | None = None, room: str | None = None) -> dict[str, Any]:
        raise AssertionError("the wrapped act runs instead")

    deps = SimpleNamespace(
        cards=object(), room=SimpleNamespace(platform=PORTAL, tagger=None), fire_turn=False,
        dream_adaptor=None, subagent_job=None, deliverer=SimpleNamespace(), metrics=Metrics(),
        bound_conversation_id=ADA, _route_person_names=None)
    carrying = with_cards(deps, message_send, act)
    assert carrying is not None
    answer = await carrying(text=WORDS, room="room:generated", card={})
    assert answer["status"] == "ok" and "sent without its card" in answer["note"]
    assert sent == [{"text": WORDS, "room": "room:generated"}]
    assert not deps.deliverer.unsent.held


async def test_the_blocks_are_read_without_a_text_too():
    turn = Turn()
    assert "**Compare**" in (await turn({}, text=None))["blocks"]
    assert not turn.deliverer.unsent.held


async def test_kept_words_go_with_the_message_they_answer():
    turn = Turn()
    await turn(card(block("Button", text="Pay")), reply_to=1)
    [held] = turn.deliverer.unsent._held.values()
    assert held.send.keywords == {"text": WORDS, "reply_to": 1}


def test_with_the_setting_off_nothing_keeps_words():
    deliverer = Turn().deliverer
    deliverer.unsent = None
    told(ToolRegistry(zone=HONG_KONG), deliverer, engagement=True)
    assert deliverer.unsent is None


async def test_words_a_guard_blocks_are_refused_as_ever_with_or_without_a_card():
    turn = Turn()
    alone = await turn(text="CANARY")
    assert await turn(card(block("Note", title="a")), text="CANARY") == alone
    assert alone["status"] == "refused"
    assert turn.said == []


async def test_a_line_without_a_card_is_kept_as_it_was():
    turn = Turn()
    assert await turn() == {"status": "ok"}
    [line] = turn.records.lines
    assert set(line.raw) == {"tag_id", "source", "doctrine_sha256", "message_id", "fulfils"}


@pytest.mark.parametrize("before", ["", "x" * 780 + " "], ids=["short", "at-the-cut"])
def test_a_file_link_of_a_card_never_reaches_a_later_turn_raw(before: str) -> None:
    file_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"
    url = f"https://docs.google.com/spreadsheets/d/{file_id}/edit"
    made = Card(spec=card(block("Text", text=f"{before}{url}")), media=())
    line = TranscriptRow(
        id=7, sender_id="nora", sender_name="Nora", ts=1_000, body=f"See {url}", is_nora=True,
        delivery_status=DeliveryStatus.SENT, raw_json=json.dumps(card_record(made)))

    body = with_card(line).body

    assert "[card: " in body and "google.com" not in body and file_id[:6] not in body


async def test_a_turn_that_ends_while_a_card_is_judged_still_has_her_words():
    turn, judging = Turn(), asyncio.Event()

    async def never(**_: Any) -> Any:
        judging.set()
        await asyncio.Event().wait()

    turn.ground.ground_card = never  # type: ignore[method-assign]
    call = asyncio.create_task(turn(card(block("Note", title="a"))))
    await judging.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert turn.deliverer.unsent.held
