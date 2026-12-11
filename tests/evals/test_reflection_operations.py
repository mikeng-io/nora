"""A wake's receipt counts each operation of a write call, not the call."""

from datetime import UTC, datetime

from evals.reflection_replay import ObservedWake, ReflectionReceipt
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.run_budget import RunBudget, active_run_budget
from nora.memory.domain.wake import WakeClaim, WakeClosed, WakeGroup
from tests.evals.test_reflection_receipt import Evidence
from tests.infra.test_graph_propose import claim_payload, propose, wake_scope
from tests.infra.test_retrieval_scope import scenario as scenario

CLOCK = datetime(2026, 10, 2, tzinfo=UTC)


class ProposingWake:
    """Calls the real write tool once with a batch."""

    def __init__(self, scenario, operations) -> None:
        self.scenario, self.operations = scenario, operations

    async def run(self, claimed: WakeClaim) -> WakeClosed:
        await propose(self.scenario, self.operations)
        return WakeClosed(observed=(("item-1", "x"),))


async def test_receipt_counts_each_operation_of_a_mixed_batch(scenario):
    await scenario.item("observed-source")
    await scenario.item("hidden-source")  # real, but the pass is never shown it
    batch = [claim_payload(content="First generated fact"),
             claim_payload(content="Second generated fact"),
             claim_payload(citations=["hidden-source"])]
    stimulus = GraphStimulus("generated-unit", "new_item", "item-1", CLOCK, "messages")
    claim = WakeClaim(WakeGroup("generated-unit", None), "signal:room", (stimulus,), CLOCK, "batch")
    receipt = ReflectionReceipt("0" * 64)
    token = active_run_budget.set(RunBudget(max_requests=1, max_output_tokens=100))
    try:
        with wake_scope("observed-source"):
            await ObservedWake(ProposingWake(scenario, batch), receipt,
                               evidence=Evidence()).run(claim)
    finally:
        active_run_budget.reset(token)

    [wake] = receipt.wakes
    assert wake.operations == {"admitted": 2, "refused": 1, "unavailable": 0}
