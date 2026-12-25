"""Shared authority for durable outbound actions. Delivery, bridge fencing and storage must
agree on the owner without importing each other's wire types.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: Work cites an id and generation, receipts a journaled intent, OTP a live challenge and live
#: invocations a reserved outbound message.
OWNER_KINDS = frozenset(
    {"work", "event_receipt", "otp_challenge", "live_invocation"})


@dataclass(frozen=True)
class ActionOwner:
    """Who may run this action. `work` owners carry the fenced work id +
    generation the bridge re-validates against bridge_work before executing."""
    kind: str
    id: str
    generation: int | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind, "id": self.id}
        if self.generation is not None:
            d["generation"] = self.generation
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ActionOwner:
        if d.get("kind") not in OWNER_KINDS:
            raise ValueError(f"unknown owner kind {d.get('kind')!r}")
        return cls(kind=d["kind"], id=str(d["id"]),
                   generation=d.get("generation"))


class NeverSentError(RuntimeError):
    """A send that raised before anything could reach anybody: a failure, not a send in doubt."""
