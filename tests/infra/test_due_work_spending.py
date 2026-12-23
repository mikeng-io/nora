"""A due intention spends as conversation, unless a reflection thought of it by itself."""

from __future__ import annotations

import pytest

from nora.domain.model_spending import in_background
from tests.infra.test_proactive_claims import seed_due
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention


class _Witness(ScriptedRunner):
    async def invoke(self, **call):
        self.background = in_background()
        return await super().invoke(**call)


@pytest.mark.parametrize(("occasions", "background"), [
    (["called"], False),
    ([None], False),
    (["proactive"], False),
    (["called", "wake"], False),
    (["called", "wake", "wake"], False),
    (["wake", "called"], False),
    (["wake"], True),
    (["wake", "wake", "proactive"], True),
], ids=["asked in a turn", "of unknown origin", "begun by due work",
        "asked, then revised by a reflection", "asked, then revised twice",
        "a reflection's own, then changed in a turn", "a reflection's own",
        "a reflection's own, then revised by itself"])
async def test_only_a_reflections_own_idea_is_background(scenario, occasions, background):
    *earlier, last = occasions
    replaces = {}
    for index, occasion in enumerate(earlier):
        await intention(
            scenario, f"earlier-{index}", state="superseded", occasion=occasion, **replaces)
        replaces = {"replaces": f"earlier-{index}"}
    await seed_due(scenario, occasion=last, **replaces)
    runner = _Witness(())
    poller, _, _ = setup(scenario, runner)
    await poller.poll()
    assert runner.background is background and not in_background()
