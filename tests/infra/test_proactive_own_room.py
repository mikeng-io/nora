"""A reminder is said in its own room, by whichever id it or the room is named."""

from dataclasses import replace
from types import SimpleNamespace

from nora.domain.identity import room_handle
from nora.domain.rollup import room_key
from nora.policy import Policy
from tests.infra.test_proactive_claims import claim_rows, seed_due
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import ROOM
from tests.infra.test_retrieval_scope import scenario as scenario


class GuardedRunner(ScriptedRunner):
    """Passes each call through the turn's guard first, as the agent loop does."""

    async def invoke(self, **call):
        def guarded(name, arguments):
            event = SimpleNamespace(
                cancel_tool=None, tool_use={"name": name, "input": dict(arguments)})
            call["guard"]._before_tool(event)
            assert event.cancel_tool is None
            return name, event.tool_use["input"]

        self.scripts = iter([[guarded(*step) for step in next(self.scripts)]])
        return await super().invoke(**call)


async def test_a_reminder_that_names_its_own_room_is_sent_there(scenario):
    await seed_due(scenario)
    here = room_handle(room_key("signal", ROOM))
    runner = GuardedRunner((
        ("message_send", {"text": "Generated reminder", "room": here}),
    ))
    worker, sender, _ = setup(scenario, runner)

    await worker.poll()

    assert here in runner.calls[0]["tag_message"]
    [(target, text)] = sender.sent
    assert (target.conversation_id, text) == (ROOM, "Generated reminder")
    [claim] = await claim_rows(scenario)
    assert claim["state"] == "closed"


async def test_a_reminder_stored_under_its_rooms_former_id_is_sent_to_the_room(scenario):
    rooms = tuple(
        replace(room, ids=room.ids | {"former-room"}) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()
    )
    renamed = replace(scenario, policy=Policy(rooms))
    await seed_due(renamed, origin_room=room_key("signal", "former-room"))
    worker, sender, _ = setup(
        renamed, ScriptedRunner((("message_send", {"text": "Generated reminder"}),)),
    )

    await worker.poll()

    [(target, text)] = sender.sent
    assert (target.conversation_id, text) == (ROOM, "Generated reminder")
    [claim] = await claim_rows(renamed)
    assert claim["state"] == "closed"
