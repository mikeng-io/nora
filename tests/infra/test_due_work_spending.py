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


@pytest.mark.parametrize(("occasion", "revised", "background"), [
    ("called", False, False),
    (None, False, False),
    ("wake", True, False),
    ("wake", False, True),
], ids=["asked in a turn", "of unknown origin", "asked, then revised by a reflection",
        "a reflection's own"])
async def test_only_a_reflections_own_idea_is_background(
        scenario, occasion, revised, background):
    fields = {"occasion": occasion}
    if revised:
        await intention(scenario, "asked", state="superseded", occasion="called")
        fields["replaces"] = "asked"
    await seed_due(scenario, **fields)
    runner = _Witness(())
    poller, _, _ = setup(scenario, runner)
    await poller.poll()
    assert runner.background is background and not in_background()
