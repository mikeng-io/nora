"""Close open intentions when observed or computed evidence settles a condition."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from nora.memory.domain.admission import Refusal
from nora.memory.domain.conditions import (
    ConditionValue,
    Ending,
    IdentityEvent,
    OwnDelivery,
    Truth,
    decode_condition,
    decode_condition_trigger,
    ending_for,
)
from nora.memory.domain.retrieval import ReadingRoom


@dataclass(frozen=True, slots=True)
class Witness:
    graph_id: str
    recorded_at: datetime
    scope: Mapping[str, object]
    source: str


@dataclass(frozen=True, slots=True)
class Evaluation:
    truth: Truth
    witness: Witness | None = None


class DeliveryAudiences(Protocol):
    async def audience(self, unit: str, room: str) -> ReadingRoom | None:
        """The delivery room as a background read sees it: its configured roster stands in for
        the live one, which delivery reads again. None when it is not a room of the unit;
        raises when it cannot tell."""


class IntentionBatch(Protocol):
    async def open(self) -> Iterable[Mapping[str, object]]: ...

    async def evaluate(
        self, intention: Mapping[str, object], condition: ConditionValue, *, trigger: bool = False,
    ) -> Evaluation: ...

    async def named_answer(
        self, intention: Mapping[str, object], condition: IdentityEvent, witness_id: str,
    ) -> Witness | None: ...

    async def named_message(
        self, intention: Mapping[str, object], witness_id: str, *, own: bool,
    ) -> Witness | None:
        """A message sent after the intention opened that keeps no other one: with `own` Nora's,
        in the intention's room when it names one; else a person's."""

    async def end(
        self, intention: Mapping[str, object], ending: Ending, witness: Witness,
    ) -> bool:
        """End the intention, or return False: a recurring series cannot achieve while owed."""

    async def publish_due(self, intention: Mapping[str, object], witness: Witness) -> None: ...


class ConditionMatcher:
    async def observe(self, *, batch: IntentionBatch) -> None:
        for intention in await batch.open():
            ending, witness = await self._ending(batch, intention)
            ended = ending is not None and witness is not None and await batch.end(
                intention, ending, witness)
            if ending == "achieved" and not ended:
                # A series that may not achieve yet can still drop or cease.
                ending, witness = await self._ending(batch, intention, achievable=False)
                ended = ending is not None and witness is not None and await batch.end(
                    intention, ending, witness)
            if not ended and intention["delivery_mode"] == "choose_moment":
                trigger = decode_condition_trigger(intention["trigger"])
                if trigger is not None:
                    result = await batch.evaluate(intention, trigger, trigger=True)
                    if result.truth == "true" and result.witness is not None:
                        await batch.publish_due(intention, result.witness)

    async def close(
        self, batch: IntentionBatch, intention: Mapping[str, object], witness_id: str,
    ) -> Refusal | None:
        if intention["state"] == "superseded":
            return Refusal("stale_base", "base")
        if intention["state"] != "open":
            return Refusal("not_open", "base")
        if intention.get("holds_while_form") == "untyped":
            return Refusal("untyped_condition", "base")
        loose = intention.get("done_when_form") == "untyped"
        if loose or self._said_in_passing(intention):
            # Code cannot tell by itself, so a pass names the message. Nora's own word shows only
            # that she said it, so it keeps a plan to say something and nothing else.
            witness = await batch.named_message(intention, witness_id, own=not loose)
            if witness is None or not await batch.end(intention, "achieved", witness):
                return Refusal("closing_evidence_not_met", "closing_evidence")
            return None
        if intention.get("done_when_form") == "identity_event":
            answer = decode_condition("identity_event", intention.get("done_when"))
            if isinstance(answer, IdentityEvent) and answer.text is None:
                witness = await batch.named_answer(intention, answer, witness_id)
                if witness is None or not await batch.end(intention, "achieved", witness):
                    return Refusal("closing_evidence_not_met", "closing_evidence")
                return None
        ending, witness = await self._ending(batch, intention)
        if (ending not in ("achieved", "ceased") or witness is None
                or witness.graph_id != witness_id
                or not await batch.end(intention, ending, witness)):
            return Refusal("closing_evidence_not_met", "closing_evidence")
        return None

    @staticmethod
    def _said_in_passing(intention: Mapping[str, object]) -> bool:
        """Done when sent, and never sent by itself: the turn that says it is no delivery of it."""
        return intention["delivery_mode"] == "when_it_comes_up" and isinstance(
            decode_condition(
                "act_event" if intention.get("done_when_form") == "act_event" else None,
                intention.get("done_when"),
            ), OwnDelivery)

    async def _ending(
        self, batch: IntentionBatch, intention: Mapping[str, object], *, achievable: bool = True,
    ) -> tuple[Ending | None, Witness | None]:
        done = (await self._evaluate(batch, intention, "done_when") if achievable
                else Evaluation("unknown"))
        holds = await self._evaluate(batch, intention, "holds_while")
        drop = await self._evaluate(batch, intention, "drop_when")
        ending = ending_for(done.truth, holds.truth, drop.truth)
        if ending is None:
            return None, None
        return ending, {"achieved": done, "ceased": holds, "dropped": drop}[ending].witness

    async def _evaluate(
        self, batch: IntentionBatch, intention: Mapping[str, object], role: str,
    ) -> Evaluation:
        form = intention.get(f"{role}_form")
        condition = decode_condition(form if isinstance(form, str) else None, intention.get(role))
        if condition is None:
            return Evaluation("unknown")
        return await batch.evaluate(intention, condition)
