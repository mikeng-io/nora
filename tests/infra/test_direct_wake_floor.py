"""A direct wake reads its own conversation, and only a direct wake does."""

import re
from dataclasses import replace
from datetime import timedelta

from nora.memory import WakeClaim, WakeClosed, WakeGroup
from nora.memory.app.act_scope import pass_shown
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import AT, DM, OTHER, UNIT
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
    assert dict(re.findall(r'<m [^>]*item="([^"]+)"[^>]*>([^<]+)</m>', transcript)) == {
        "a": "Generated private follow-up.", "c": "Generated private answer.",
    }
    assert "Generated private question." in transcript
    assert "Generated room message." not in transcript
    assert answered in shown
    assert "The transcript has 1 new message" in _block(model.prompt(), "agenda")


async def test_a_shared_room_wake_never_shows_direct_lines(scenario):
    await _direct_and_room_exchange(scenario)
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("fixture-room-new"))) \
        == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert "Generated room message." in transcript
    assert "Generated private" not in transcript
