"""Require bearer authentication on every bridge route. Confirm only platform success. If a call may
have reached the platform but its result is unknown, preserve uncertainty."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from nora.domain.actions import OWNER_KINDS, ActionOwner

# `ActionOwner`/`OWNER_KINDS` are re-exported: the type is domain vocabulary
# (nora.domain.actions) so layers below platform may share it; existing
# `wire.ActionOwner` references keep working.
__all__ = ["OWNER_KINDS", "ActionOwner", "ActionRequest", "ActionResponse",
           "ActionState", "Outcome", "attachment_key_ok"]

# Keep custody key characters aligned with WhatsApp and Instagram bridges. The charset excludes `/`
# and `attachment_key_ok` refuses `..`, so no key can name a path outside the custody dir.
ATTACHMENT_KEY_RE = re.compile(r"[A-Za-z0-9._~:-]{1,128}\Z")


def attachment_key_ok(key: str) -> bool:
    return bool(key) and bool(ATTACHMENT_KEY_RE.fullmatch(key)) \
        and ".." not in key

Outcome = Literal["confirmed", "rejected", "unsupported", "uncertain"]
ActionState = Literal["prepared", "started", "confirmed", "rejected", "uncertain"]


@dataclass(frozen=True)
class ActionRequest:
    action_id: str
    owner: ActionOwner
    op: str  # "send" | "react" | "edit" | "typing" | "poll" | "vote"
    request: dict[str, Any]  # op-specific, hashed for reservation equality

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ActionRequest:
        return cls(action_id=str(d["action_id"]),
                   owner=ActionOwner.from_dict(d["owner"]),
                   op=str(d["op"]), request=dict(d.get("request") or {}))


@dataclass(frozen=True)
class ActionResponse:
    action_id: str
    state: ActionState
    outcome: Outcome | None
    platform_ref: str | None = None
    platform_refs: tuple[str, ...] = ()
    # The pending outbound audit row the action bound at start — the
    # reconciliation handle a client uses to resolve ITS messages row when
    # the POST answer was lost; null on receipts and pre-binding rows.
    message_id: int | None = None
    error: dict[str, Any] | None = None  # classified, sanitized — never raw text

    def to_dict(self) -> dict[str, Any]:
        return {"action_id": self.action_id, "state": self.state,
                "outcome": self.outcome, "platform_ref": self.platform_ref,
                "platform_refs": list(self.platform_refs) or None,
                "message_id": self.message_id, "error": self.error}
