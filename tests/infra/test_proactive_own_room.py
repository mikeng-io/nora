"""A reminder that names the room it is already in is a plain reply there."""

from types import SimpleNamespace

from nora.domain.identity import room_handle
from nora.domain.rollup import room_key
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
