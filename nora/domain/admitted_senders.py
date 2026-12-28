"""Whom one platform's bridge may answer: what its access list says of people, never of rooms."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

#: Everybody who writes in the room, resolved or not.
EVERY_SENDER = "*"


class SendersUnreadableError(RuntimeError):
    """The grants could not be read. The message is a fixed word, never an address or a person."""


@dataclass(frozen=True)
class AdmittedSenders:
    """The platform ids that may speak in each room, by the room's primary id, and those that may
    write to Nora directly. Until `link_until` anybody may send the command that claims a first
    account, and `unlink` may at any time send the one that undoes it."""

    rooms: Mapping[str, tuple[str, ...]]
    direct: tuple[str, ...]
    link_until: datetime | None = None
    unlink: tuple[str, ...] = ()
