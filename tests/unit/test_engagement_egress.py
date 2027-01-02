"""The act envelope and the graph renderer hold the pass's egress boundary."""

import ast
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest

from nora.agent import egress
from nora.agent.delivery_acts import DeliveryActs
from nora.agent.egress import internal_span
from nora.agent.guards import Deliverer
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.doctrine.loader import Doctrine
from nora.domain.cards import Card, card_record
from nora.domain.models import ConversationTarget, DeliveryStatus, NormalizedMessage
from nora.memory import ActAuthority, ActEnvelope, ActRefused, PassContext, act_event, declare_act
from nora.memory.app.acts import ActStore
from nora.memory.domain.act_executors import EXECUTORS
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import FakeRecordStore
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.test_relay import _policy, _relay, _send
from tests.unit.test_card_checker import block, card
from tests.unit.test_document_tools import _doc, _service, _tools
from tests.unit.test_graph_row_render import ITEM, RENDER, render_graph_row

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = "The lighthouse committee meets beside the blue cabinet after sunrise."
PUBLIC = "The committee has an early meeting."
TARGET = ConversationTarget("signal", "room", "group")


def _authority(occasion):
    context = PassContext(
        "unit", "signal:room", False, occasion, "fixture", "pass-1", "", "model",
        "", "", "", "", "", "",
    )
    return ActAuthority("unit", "person", room=context.room, pass_context=context)


def _declare(executor, *, from_pass=True):
    return declare_act(
        executor, "signal:room", event="timer-1", authority=ActAuthority("unit"),
        from_pass=from_pass,
        key="request-1" if EXECUTORS[executor].guarantee == "idempotent_effect" else None,
    )


def test_act_construction_has_one_declaration_and_one_store_reader():
    sites = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "nora").rglob("*.py")
        for call in ast.walk(ast.parse(path.read_text()))
        if isinstance(call, ast.Call) and (
            (isinstance(call.func, ast.Name) and call.func.id == "Act")
            or (isinstance(call.func, ast.Attribute) and call.func.attr == "Act")
        )
    ]
    assert sorted(sites) == [
        "nora/memory/adapters/act_store.py", "nora/memory/app/act_scope.py",
    ]


@pytest.mark.parametrize("occasion", ["wake", "review"])
def test_non_engagement_refuses_every_executor_a_person_could_notice(occasion):
    own_computer = {name for name in EXECUTORS if name.split(".")[0] in ("computer", "browser")}
    assert own_computer
    with act_event("pass-1", _authority(occasion)):
        for executor in own_computer if occasion == "wake" else ():
            assert _declare(executor).identity.executor == executor
        for executor in EXECUTORS.keys() - (own_computer if occasion == "wake" else set()):
            with pytest.raises(ActRefused, match=r"^non_engagement_pass$"):
                _declare(executor)


@pytest.mark.parametrize("occasion", ["called", "proactive"])
def test_engagement_admits_every_executor(occasion):
    authority = _authority(occasion)
    with act_event("pass-1", authority):
        for executor, spec in EXECUTORS.items():
            act = _declare(executor)
            assert (act.identity.executor, act.identity.ordinal) == (executor, 0)
            assert act.authority == authority
            assert (act.kind, act.guarantee) == (spec.kind, spec.guarantee)


def test_deterministic_act_inside_wake_keeps_its_own_authority():
    with act_event("pass-1", _authority("wake")):
        act = _declare("platform.otp", from_pass=False)
    assert act == _declare("platform.otp")
    assert act.identity.trigger_id == "timer-1"
    assert act.authority.pass_context is None


def _delivery(*, delivery_acts=None):
    sink = SinkSender()
    store = FakeRecordStore()
    store.delivery_acts = delivery_acts
    metrics = Metrics()
    delivery = Deliverer(
        store=store, adapter=sink, target=TARGET, doctrine=Doctrine((), "", "", "", "", 0),
        canary="", tag_id="pass-1", nora_sender_id="nora", message_cap=2,
        audience="tag", metrics=metrics, content_checks=False,
    )
    return delivery, sink, metrics


@pytest.mark.parametrize("reflection", ["wake", "review"])
async def test_only_engagement_can_compose_a_delivery(reflection):
    store = create_autospec(ActStore, instance=True, spec_set=True)
    store.reserve.side_effect = lambda act: act.identity.executor == "platform.reply"
    scope = SimpleNamespace(
        room_unit=lambda platform, room: "unit" if (platform, room) == ("signal", "room") else None,
        person_id=AsyncMock(side_effect=lambda _platform, author: author),
    )
    delivery, sink, metrics = _delivery(delivery_acts=DeliveryActs(ActEnvelope(store), scope, dict))
    persons = Persons(by_person={}, index={})
    tools = {
        tool.name: tool.call
        for tool in build_tool_specs(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=None,
                    conversation_id="room",
                    conversation_type="group",
                    persons=persons,
                    deliverer=delivery,
                    metrics=metrics,
                    room=Room(
                        platform="signal",
                        conversation_id="room",
                        roster_source=None,
                        persons=persons,
                    ),
                ),
            ),
        )
    }
    with act_event("pass-1", _authority(reflection)):
        result = await tools["message_send"](text=PUBLIC)
        assert result["status"] == "unavailable"
    store.reserve.assert_not_awaited()
    assert sink.sent == []
    with act_event("pass-1", _authority("called")):
        assert await tools["message_send"](text=PUBLIC) == {"status": "ok"}
    store.reserve.assert_awaited_once()
    assert sink.sent == [(TARGET, PUBLIC)]


def _show(content=PRIVATE, *, exposure="internal"):
    return render_graph_row(replace(ITEM, content=content, exposure=exposure), **RENDER)


def test_internal_row_is_marked_and_external_row_is_not():
    assert "Do not share." in _show()
    assert "Do not share." not in _show(exposure="external")


@pytest.mark.parametrize(
    ("exposure", "draft", "sent"),
    [
        pytest.param("internal", PRIVATE, False, id="internal"),
        pytest.param("internal", PRIVATE.replace("blue", "b\u200blue"), False, id="canonical"),
        pytest.param("internal", PUBLIC, True, id="paraphrase"),
        pytest.param("external", PRIVATE, True, id="external"),
    ],
)
async def test_delivery_checks_internal_spans_independent_of_content_checks(exposure, draft, sent):
    delivery, sink, metrics = _delivery()
    with act_event("pass-1", _authority("called")):
        assert PRIVATE in _show(exposure=exposure)
        assert await delivery.deliver(draft) is sent
    assert sink.sent == ([(TARGET, draft)] if sent else [])
    assert metrics.get("nora_egress_blocks_total", kind="internal_exposure") == int(not sent)


ANSWER = "The *lighthouse committee* meets beside the blue cabinet: 17 people, 4 lamps each."


def _own_record(text=ANSWER, more=""):
    """The record of the `message_send` call that sent `text`, as a later pass is shown it."""
    call = json.dumps({"tool": "message_send", "arguments": {"text": text, "note": more}})
    return render_graph_row(replace(
        ITEM, content=[call], exposure="internal", source="nora_pass_output"), **RENDER)


async def test_what_nora_said_in_a_room_may_be_said_there_again(caplog):
    delivery, sink, metrics = _delivery()
    with act_event("pass-1", _authority("called")):
        assert await delivery.deliver(ANSWER)
    with act_event("pass-2", _authority("called")):
        assert "Do not share." in _own_record()
        assert await delivery.deliver(ANSWER)
    assert len(sink.sent) == 2
    assert metrics.get("nora_egress_blocks_total", kind="internal_exposure") == 0
    assert "may not be shared" not in caplog.text


@pytest.mark.parametrize("said", ["elsewhere", "never sent", "by a person", "hidden", "unreadable",
                                  "beside a damaged card", "as a search"])
async def test_only_a_line_the_room_can_read_counts_as_said(said, caplog):
    delivery, sink, _ = _delivery()
    store = delivery._store
    await store.append(
        message=NormalizedMessage(
            platform="signal", conversation_id="other" if said == "elsewhere" else "room",
            conversation_type="group", sender_id="nora", sender_name=None, timestamp=1,
            body="Ha [GIF: " * (said == "as a search") + ANSWER.replace("*", ""),
            raw={"card": {"spec": {}}} if said == "beside a damaged card" else {}),
        is_nora=said != "by a person",
        delivery_status=(DeliveryStatus.WITHHELD if said == "never sent" else DeliveryStatus.SENT))
    if said == "hidden":
        await store.hide_message(message_id=1, now_ms=2)
    store.fail_on_recent = said == "unreadable"
    with act_event("pass-2", _authority("called")):
        _own_record()
        assert not await delivery.deliver(ANSWER)
    assert sink.sent == []
    assert f"rows={ITEM.graph_id}" in caplog.text and "lighthouse" not in caplog.text


async def test_her_own_lines_are_read_only_once_a_draft_repeats_a_row():
    delivery, _, _ = _delivery()
    delivery._store.recent = AsyncMock(return_value=[])
    with act_event("pass-2", _authority("called")):
        _own_record()
        assert await delivery.deliver(PUBLIC)
        delivery._store.recent.assert_not_awaited()
        assert not await delivery.deliver(ANSWER)
        delivery._store.recent.assert_awaited_once()


async def test_the_end_of_one_line_and_the_start_of_the_next_were_never_said():
    delivery, sink, _ = _delivery()
    with act_event("pass-1", _authority("called")):
        for half in (PRIVATE[:PRIVATE.index("the blue")], PRIVATE[PRIVATE.index("the blue"):]):
            assert await delivery.deliver(half.strip())
    again = Deliverer(
        store=delivery._store, adapter=sink, target=TARGET,
        doctrine=Doctrine((), "", "", "", "", 0), canary="", tag_id="pass-2",
        nora_sender_id="nora", message_cap=2, audience="tag", metrics=Metrics(),
        content_checks=False)
    with act_event("pass-2", _authority("called")):
        _show()
        assert not await again.deliver(PRIVATE)
    assert len(sink.sent) == 2


async def test_a_reply_of_several_texts_may_repeat_what_was_said():
    delivery, _, _ = _delivery()
    with act_event("pass-1", _authority("called")):
        assert await delivery.deliver(ANSWER)
    with act_event("pass-2", _authority("called")):
        _own_record(), _show()
        assert await delivery._admit((ANSWER, "Yes", "No"))
        assert not await delivery._admit((PRIVATE, "Yes", "No"))


async def test_a_card_may_repeat_a_card_the_room_has_read(caplog):
    delivery, _, _ = _delivery()
    shown = card(block("Note", title=ANSWER))
    with act_event("pass-1", _authority("called")):
        assert await delivery.deliver("Here it is.", record_metadata=card_record(Card(shown)))
    with act_event("pass-2", _authority("called")):
        _own_record(), _show()
        assert await delivery.card_fault("Here it is.", shown) == ""
        assert await delivery.card_fault(ANSWER, card(block("Note", title="fine"))) == ""
        assert not caplog.records
        assert await delivery.card_fault("Hm", card(block("Note", title=PRIVATE)))
    assert f"rows={ITEM.graph_id}" in caplog.text


async def test_her_lines_are_compared_only_with_the_rows_a_draft_repeats(monkeypatch):
    asked = []
    exposed = egress._exposed
    monkeypatch.setattr(egress, "_exposed", lambda *args, own="", **kwargs: (
        asked.append(own), exposed(*args, own=own, **kwargs))[1])
    with act_event("pass-2", _authority("called")):
        for number in range(30):
            _show(f"{number} pages about nothing that anybody in the room has asked for.")
        _own_record()
        assert egress.rows_behind(ANSWER, said="Her earlier line.") == (ITEM.graph_id,)
    assert 0 < sum(own != "" for own in asked) <= 3


async def test_words_beside_what_was_said_are_still_held_back():
    delivery, sink, _ = _delivery()
    with act_event("pass-1", _authority("called")):
        assert await delivery.deliver(ANSWER)
    with act_event("pass-2", _authority("called")):
        _own_record(more=PRIVATE.replace("blue cabinet", "green door"))
        assert not await delivery.deliver(
            f"{ANSWER} {PRIVATE.replace('blue cabinet', 'green door')}")
    assert len(sink.sent) == 1


async def test_relay_refuses_an_internal_quote_before_speaking():
    relay, fire, _ = _relay(_policy())
    with act_event("pass-1", _authority("called")):
        _show()
        assert (await _send(relay, text=PRIVATE))["status"] == "refused"
        assert (await _send(relay, text=PUBLIC))["status"] == "ok"
    assert len(fire.spoken) == 1
    assert fire.spoken[0][2].endswith(PUBLIC)


@pytest.mark.parametrize("written", [
    PRIVATE, "".join(f"&#{ord(letter)};" for letter in PRIVATE),
    PRIVATE.replace(" ", "_"), PRIVATE.replace("blue", "&#98;_lue_"),
], ids=["as it is", "in character references", "joined by marks", "a mark beside a reference"])
async def test_document_publish_returns_a_finding_for_an_internal_quote(written: str):
    publish = _tools(_service())["document_publish"]
    spec = _doc(PUBLIC)
    spec["root"]["children"] = [{"type": "Markdown", "props": {"text": written}}]
    with act_event("pass-1", _authority("called")):
        _show()
        refused = await publish(spec=spec)
        assert refused["status"] == "bad_arguments"
        assert refused["findings"] == ["Remove the quoted internal material."]
        assert (await publish(spec=_doc(PUBLIC)))["status"] == "ok"


async def test_a_document_quotes_nothing_internal_in_a_diagram_whatever_its_marks():
    said = "Ada's key, Ben's key: both hang in the hall's cupboard, on Cleo's hook."
    label = "".join(f"#{ord(letter)};" for letter in said)
    spec = _doc(PUBLIC)
    spec["root"]["children"] = [{"type": "Mermaid", "props": {
        "caption": "c", "source": f'flowchart LR\n  A["{label}"]'}}]
    with act_event("pass-1", _authority("called")):
        _show(said)
        assert (await _tools(_service())["document_publish"](spec=spec))["findings"] == [
            "Remove the quoted internal material."]


def test_internal_corpus_exists_only_in_the_pass_that_rendered_the_row():
    _show()
    assert internal_span(PRIVATE) is None
    with act_event("pass-1", _authority("called")):
        assert internal_span(PRIVATE) is None
        _show()
        assert internal_span(PRIVATE) == "internal_exposure"
        with act_event("nested", ActAuthority("unit")):
            assert internal_span(PRIVATE) is None
        assert internal_span(PRIVATE) == "internal_exposure"
    assert internal_span(PRIVATE) is None


@pytest.mark.parametrize(
    ("content", "location_visible"),
    [
        pytest.param({"lat": 22, "lng": 114}, False, id="structured"),
        pytest.param("https://geo.example/?lat=22.41&lng=114.12", False, id="url"),
        pytest.param("Meet at 22.41, 114.12.", False, id="pair"),
        pytest.param("The report costs 22.41 credits.", True, id="ordinary-number"),
    ],
)
def test_graph_render_preserves_numbers_and_masks_coordinates(content, location_visible):
    line = _show(content)
    if location_visible:
        assert content in line
        assert "[location withheld]" not in line
    else:
        assert "[location withheld]" in line
        assert "22" not in line and "114" not in line
