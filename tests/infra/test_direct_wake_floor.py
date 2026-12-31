"""A direct wake reads its own conversation, and only a direct wake does."""

import json
import re
from dataclasses import replace
from datetime import timedelta
from uuid import NAMESPACE_DNS, uuid5

import sqlalchemy as sa

from nora.domain.spoken import spoken_envelope
from nora.infra.sql.schema import MESSAGES
from nora.memory import WakeClaim, WakeClosed, WakeGroup
from nora.memory.app.act_scope import pass_shown
from nora.policy import Conversation, Policy
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import (
    WakeModel,
    _block,
    _stored_message,
    claim,
    observation,
    runner,
)


async def _direct_and_room_exchange(scenario) -> tuple[str, str]:
    """A direct exchange, Nora's delivered reply included, beside one shared-room message."""
    earlier = AT - timedelta(minutes=2)
    asked, answered = "a" + "0" * 63, "c" + "0" * 63
    await _stored_message(scenario, "fixture-direct-earlier", "Generated private question.",
                          room=DM, dm=True, person=OTHER, at=earlier)
    await _stored_message(scenario, answered, "Generated private answer.", room=DM, dm=True,
                          person=OTHER, at=earlier, is_nora=1, delivery_status="sent")
    await _stored_message(scenario, asked, "Generated private follow-up.", room=DM, dm=True,
                          person=OTHER)
    await _stored_message(scenario, "fixture-room-new", "Generated room message.")
    return asked, answered


async def test_a_direct_wake_shows_its_exchange_with_citable_handles(scenario):
    asked, answered = await _direct_and_room_exchange(scenario)
    shown = set()
    model = WakeModel([], lambda: shown.update(pass_shown() or ()))
    batch = WakeClaim(WakeGroup(UNIT, f"signal:{DM}"),
                      (replace(observation(asked), room=DM, identity=OTHER),), NOW, "settled")
    assert await runner(scenario, model).run(batch) == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert dict(re.findall(r'<m [^>]* cite="([^"]+)"[^>]*>([^<]+)</m>',
                           transcript)) == {
        "a": "Generated private follow-up.", "c": "Generated private answer.",
    }
    assert "Generated private question." in transcript
    assert "Generated room message." not in transcript
    assert answered in shown
    assert "The transcript has 1 new message" in _block(model.prompt(), "changes")


async def test_a_wake_is_told_that_a_line_was_said_in_a_call_and_what_is_known_of_its_camera(
    scenario,
):
    lines = {"on": True, "off": False, "unknown": None}
    for n, (name, camera) in enumerate(lines.items()):
        await _stored_message(
            scenario, f"{n + 1:x}" + "0" * 63, f"Generated words, camera {name}.", room=DM, dm=True,
            person=OTHER, at=AT + timedelta(seconds=n),
            raw_json=json.dumps(spoken_envelope("generated", n, camera=camera)))
    await _stored_message(scenario, "f" + "0" * 63, "Generated written words.", room=DM, dm=True,
                          person=OTHER, at=AT + timedelta(seconds=9))
    model = WakeModel([])
    batch = WakeClaim(WakeGroup(UNIT, f"signal:{DM}"), (
        replace(observation("f" + "0" * 63), room=DM, identity=OTHER),), NOW, "settled")
    assert await runner(scenario, model).run(batch) == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert re.findall(r"<m [^>]*>([^<]+)</m>", transcript) == [
        "[live call, camera on] Generated words, camera on.",
        "[live call, camera off] Generated words, camera off.",
        "[live call] Generated words, camera unknown.",
        "Generated written words."]


async def test_a_shared_room_wake_never_shows_direct_lines(scenario):
    await _direct_and_room_exchange(scenario)
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("fixture-room-new"))) \
        == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert "Generated room message." in transcript
    assert "Generated private" not in transcript


async def test_the_conversation_type_alone_keeps_direct_and_group_rows_apart(scenario):
    """Rows whose room matches the wake but whose type does not: only the read's type check
    rejects them, in both directions."""
    await _stored_message(scenario, "group-positive", "Generated group positive.")
    await _stored_message(scenario, "dm-positive", "Generated direct positive.",
                          room=DM, dm=True, person=OTHER)
    for suffix, at in (("earlier", AT - timedelta(minutes=2)), ("current", AT)):
        await _stored_message(scenario, f"dm-type-{suffix}", f"Direct type canary {suffix}.",
                              room=ROOM, dm=True, at=at)
        await _stored_message(scenario, f"group-type-{suffix}", f"Group type canary {suffix}.",
                              room=DM, person=OTHER, at=at)

    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("group-positive"))) == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert "Generated group positive." in transcript
    assert "Direct type canary" not in transcript

    model = WakeModel([])
    stimulus = replace(observation("dm-positive"), room=DM, identity=OTHER)
    batch = WakeClaim(WakeGroup(UNIT, f"signal:{DM}"), (stimulus,), NOW, "settled")
    assert await runner(scenario, model).run(batch) == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert "Generated direct positive." in transcript
    assert "Group type canary" not in transcript


async def test_one_persons_direct_conversations_stay_apart_across_platforms(scenario):
    whatsapp_number = "+12025550119"
    whatsapp_dm = "12025550119@s.whatsapp.net"
    other_dm = str(uuid5(NAMESPACE_DNS, "direct-wake-unrelated-signal-dm"))
    added = (
        Conversation("whatsapp", frozenset({whatsapp_dm}), frozenset({OTHER}),
                     primary_id=whatsapp_dm, unit=UNIT),
        Conversation("signal", frozenset({other_dm}), frozenset({PERSON}),
                     primary_id=other_dm, unit=UNIT),
    )
    rooms = (*scenario.policy.rooms(), *added)
    scenario.policy = Policy(rooms, _by_id={
        (room.platform, alias): room for room in rooms for alias in room.ids
    })
    scenario.persons = replace(scenario.persons, index={
        **scenario.persons.index,
        ("whatsapp", whatsapp_number): OTHER,
        ("signal", other_dm): PERSON,
    })
    exchanges = (
        ("signal", DM, OTHER, "Signal same person"),
        ("whatsapp", whatsapp_dm, OTHER, "WhatsApp same person"),
        ("signal", other_dm, PERSON, "Signal different person"),
    )
    for platform, dm, person, label in exchanges:
        room = f"{platform}:{dm}"
        for suffix, at in (("earlier", AT - timedelta(minutes=2)), ("claimed", AT)):
            graph_id = f"{label}-{suffix}"
            await _stored_message(scenario, graph_id, f"{label} {suffix}", at=at,
                                  room=dm, dm=True, person=person, origin_room=room)
            if platform != "signal":
                async with scenario.engine.begin() as conn:
                    await conn.execute(sa.update(MESSAGES).where(
                        MESSAGES.c.graph_id == graph_id,
                    ).values(platform=platform))
    for platform, dm, person, label in exchanges:
        room = f"{platform}:{dm}"
        stimulus = replace(observation(f"{label}-claimed"), room=room, identity=person)
        model = WakeModel([])
        batch = WakeClaim(WakeGroup(UNIT, room), (stimulus,), NOW, "settled")
        assert await runner(scenario, model).run(batch) == WakeClosed()
        prompt = model.prompt()
        assert f"{label} earlier" in _block(prompt, "transcript")
        assert f"{label} claimed" in _block(prompt, "transcript")
        for _, _, _, other_label in exchanges:
            if other_label != label:
                assert f"{other_label} earlier" not in prompt
                assert f"{other_label} claimed" not in prompt
