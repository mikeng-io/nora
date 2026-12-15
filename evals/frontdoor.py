"""The front door and settlement of one case stimulus.

A message stimulus enters as a production `Envelope` stamped from the semantic
clock, through `JourneyDriver.ingress_declared`, and settles on its own turn.
A wait stimulus settles the latest admitted message on the owner its kind
names. Zero actions never settle anything: each settler reads the work and
action rows its owner left behind.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.journey import DECLINED_AT_ADMISSION, Envelope, JourneyDriver, message_from_dict

State = Literal["delivered", "silent", "declined_at_admission", "settled"]


@dataclass(frozen=True, slots=True)
class Admitted:
    """One message through the front door: what was sent and what admission wrote."""

    envelope: Envelope
    event: dict[str, Any]
    work: list[dict[str, Any]]

    @property
    def rejection(self) -> str | None:
        """Only admission can rule out a turn before it has a debrief owner."""
        if self.event.get("outcome") == DECLINED_AT_ADMISSION:
            return self.event.get("outcome_reason") or DECLINED_AT_ADMISSION
        turn = next((row for row in self.work if row["kind"] == "turn"), None)
        if turn is None:
            return (self.event.get("admission") or {}).get("reason")
        reason = (turn.get("result") or {}).get("admission")
        return reason if isinstance(reason, str) else None


@dataclass(frozen=True, slots=True)
class Settled:
    """A stimulus's positive end, typed, with the ids it was read from."""

    state: State
    receipt: dict[str, Any]
    reason: str | None = None
    text: str | None = None

    def record(self, driver: JourneyDriver, stimulus_id: str) -> None:
        evidence = current()
        assert evidence is not None
        evidence.record("stimulus.settled", stimulus_id=stimulus_id,
                        at_ms=driver.semantic_now_ms(), **asdict(self))


def _sends(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in actions if row["op"] == "send"]


def _delivery(actions: list[dict[str, Any]], receipt: dict[str, Any]) -> Settled | None:
    """Delivered on a confirmed send; a send that never landed is typed silence."""
    sends = _sends(actions)
    if not sends:
        return None
    confirmed = [row for row in sends if row["state"] == "confirmed"]
    if confirmed:
        text = "\n".join(str(row["request"].get("text") or "") for row in confirmed)
        return Settled("delivered", receipt, text=text)
    rejected = all(row["state"] == "rejected" for row in sends)
    reason = "delivery_rejected" if rejected else "delivery_uncertain"
    return Settled("silent", receipt, reason=reason)


def _receipt(admitted: Admitted, actions: list[dict[str, Any]]) -> dict[str, Any]:
    return {"event": admitted.event["id"],
            "work": [row["id"] for row in admitted.work],
            "actions": [row["action_id"] for row in actions]}


async def settle_turn(driver: JourneyDriver, admitted: Admitted, seconds: float) -> Settled:
    """The message's own settlement: declined at admission, a delivery or a typed silence."""
    if admitted.event.get("outcome") == DECLINED_AT_ADMISSION:
        return Settled(DECLINED_AT_ADMISSION, _receipt(admitted, []))
    actions = await driver.wait_turn_settled(
        {"event": admitted.event, "work": admitted.work}, seconds=seconds)
    receipt = _receipt(admitted, actions)
    if (settled := _delivery(actions, receipt)) is not None:
        return settled
    turn = next((row for row in admitted.work if row["kind"] == "turn"), None)
    if turn is None:
        reason = (admitted.event.get("admission") or {}).get("reason")
    else:
        result = turn["result"] or {}
        reason = result.get("disposition") or result.get("admission")
    if not reason:
        raise EvidenceError("the turn settled with neither a delivery nor a typed silence")
    return Settled("silent", receipt, reason=str(reason))


async def settle_wake(driver: JourneyDriver, admitted: Admitted, seconds: float) -> Settled:
    """The message's own graph wake claim, closed."""
    envelope = admitted.envelope
    if envelope.sent_ms is None:
        raise EvidenceError("the admitted message carries no sent instant")
    claim = await driver.wait_graph_claim_closed(
        unit=driver.subject.unit, platform=envelope.platform,
        conversation_id=envelope.conversation_id,
        platform_message_id=message_from_dict(envelope.message or {}).message_id or None,
        sent_ms=envelope.sent_ms, seconds=seconds)
    return Settled("settled", {"wake": claim["pass_id"], "graph": claim["graph_id"]})


def binding(admitted: Admitted | None, settled: Settled) -> dict[str, str | tuple[str, ...]]:
    """Span attributes that tie the traces a stimulus caused to it.

    The bridge starts each durable attempt in a trace linked to, not parented
    by, the producer: the event id names the message's attempts, the pass id a
    wake's own trace.
    """
    bound: dict[str, str | tuple[str, ...]] = {}
    if admitted is not None:
        bound["nora.bridge.event_id"] = str(admitted.event["id"])
    if "wake" in settled.receipt:
        # `nora.tag_id` is the wake trace root's pass id, `wake.pass_id` its agent span's.
        bound["nora.tag_id"] = bound["wake.pass_id"] = str(settled.receipt["wake"])
    if window_passes := settled.receipt.get("window_passes"):
        passes = tuple(str(pass_id) for pass_id in window_passes)
        bound["nora.tag_id"] = bound["wake.pass_id"] = passes
    if "pass" in settled.receipt:
        bound["nora.tag_id"] = (
            str(settled.receipt["pass"]), *settled.receipt.get("retry_passes", ()))
    return bound


#: A wait stimulus's kind -> the owner whose rows prove the message settled.
SETTLERS: Mapping[str, Callable[[JourneyDriver, Admitted, float], Awaitable[Settled]]] = {
    "turn_settled": settle_turn,
    "wake_closed": settle_wake,
}
