"""After a wake has ended well, name the things in what came in with it. Its outcome is settled
by then, and nothing that happens here changes it."""

import asyncio
import logging
from dataclasses import replace

import nora.memory as memory
from nora.domain.provenance import instruction_sha256
from nora.domain.usage import usage_of_unit
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import WakeClaim, WakeClosed
from nora.obs.metrics import Metrics
from nora.obs.tracing import failed, span

log = logging.getLogger(__name__)

#: The unit's next reflection waits for no more than this.
NAMING_SECONDS = 180.0


class WakeThings:
    def __init__(
        self, naming: memory.wire.ThingNaming, instructions: DreamerInstructions,
        metrics: Metrics, *, seconds: float = NAMING_SECONDS,
    ) -> None:
        self._naming, self._instructions, self._metrics = naming, instructions, metrics
        self._seconds = seconds

    async def name(self, claim: WakeClaim, closed: WakeClosed) -> None:
        """What is missed here is asked about again only when it comes in again."""
        if (context := closed.context) is None or closed.room is None:
            return
        shown = [one for one in claim.stimuli if one not in (*closed.left_out, *closed.unreadable)]
        came_in = dict.fromkeys(id_ for one in shown for id_ in (one.graph_id, *one.item_refs))
        with span("name_things"), usage_of_unit(None if context.room else context.unit):
            try:
                async with asyncio.timeout(self._seconds):
                    instruction = self._instructions.objective_body("name-things")
                    await self._naming.name(
                        replace(context, rev_instruction=instruction_sha256(instruction)),
                        closed.room, tuple(came_in), instruction=instruction, now=claim.claimed)
            except Exception as exc:  # noqa: BLE001 — the wake is over and stays as it ended
                outcome = "timeout" if isinstance(exc, TimeoutError) else "failed"
                log.warning("naming things ended early, error=%s", type(exc).__name__)
                self._metrics.inc("nora_thing_naming_total", outcome=outcome)
                failed(outcome)
