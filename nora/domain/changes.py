"""Change notices: what a write publishes, how it crosses Postgres, and what a stream asks.

A published change names its contract, its collections and that contract's own scope. Whoever
listens learns only that something changed there; the contract's audience decides who is told.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, Protocol, get_args

from nora.domain.api import ContractName

CHANGES_CHANNEL = "nora_changes"
# Postgres refuses a NOTIFY payload of 8000 bytes or more, and the refusal aborts the write.
NOTIFY_PAYLOAD_LIMIT = 8000
MISSED_PAYLOAD = '{"missed":true}'


class ChangeKind(StrEnum):
    """What a notice says changed: something the person may see, or what they may see at all."""

    CONTENT_CHANGED = "content_changed"
    ACCESS_CHANGED = "access_changed"


@dataclass(frozen=True)
class Change:
    """One published change: a contract, the collections it touched and the contract's scope."""

    contract: ContractName
    collections: tuple[str, ...]
    scope: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ContractName):
            raise ValueError("a change names a known contract")
        if not self.collections or tuple(sorted(set(self.collections))) != self.collections:
            raise ValueError("a change names its collections once each, sorted")
        if any(not isinstance(part, str) or not part for part in (*self.collections, *self.scope)):
            raise ValueError("a change's collections and scope are non-empty strings")


FilesCollection = Literal["documents", "revisions"]
GraphCollection = Literal["messages"]
MusicCollection = Literal["lists", "songs"]


@dataclass(frozen=True)
class ChangeShape:
    """What one contract's changes may name: its closed collections and its scope's part count."""

    collections: frozenset[str]
    scope_parts: int

    def admits(self, change: Change) -> bool:
        """Whether `change` names only this contract's collections and a scope of its shape."""
        return set(change.collections) <= self.collections and len(change.scope) == self.scope_parts


# Every contract that publishes changes. Any role that can log in may NOTIFY, so a payload naming
# anything outside these shapes is unreadable; a files scope is (platform, conversation id),
# a graph scope is the one person whose direct line changed, a music scope the unit.
CHANGE_SHAPES: Mapping[ContractName, ChangeShape] = MappingProxyType({
    ContractName.FILES: ChangeShape(frozenset(get_args(FilesCollection)), 2),
    ContractName.GRAPH: ChangeShape(frozenset(get_args(GraphCollection)), 1),
    ContractName.MUSIC: ChangeShape(frozenset(get_args(MusicCollection)), 1),
})


def line_change(owner: str) -> Change:
    """The change a new line of `owner`'s portal room publishes; the owner is the scope."""
    return Change(ContractName.GRAPH, ("messages",), (owner,))


def encode_change(change: Change) -> str:
    """The NOTIFY payload; one too long to send becomes the marker that notices were missed."""
    payload = json.dumps(
        {"contract": change.contract.value, "collections": list(change.collections),
         "scope": list(change.scope)},
        separators=(",", ":"), ensure_ascii=False,
    )
    if len(payload.encode("utf-8")) >= NOTIFY_PAYLOAD_LIMIT:
        return MISSED_PAYLOAD
    return payload


def decode_change(payload: str) -> Change | None:
    """The change a payload names, in its contract's shape; None when it cannot be read, so
    notices count as missed."""
    try:
        raw: Any = json.loads(payload)
        if not isinstance(raw, dict) or set(raw) != {"contract", "collections", "scope"}:
            return None
        collections, scope = raw["collections"], raw["scope"]
        if not isinstance(collections, list) or not isinstance(scope, list):
            return None
        change = Change(ContractName(raw["contract"]), tuple(collections), tuple(scope))
    except (ValueError, TypeError):
        return None
    shape = CHANGE_SHAPES.get(change.contract)
    return change if shape is not None and shape.admits(change) else None


class ChangeView(Protocol):
    """One person's current reach in one contract, asked in one question."""

    def sees(self, change: Change) -> bool:
        """Whether this person may be told that `change` happened."""
        ...

    def lost_since(self, earlier: ChangeView) -> bool:
        """Whether something `earlier` reached is gone now; a view it cannot compare is a loss."""
        ...

    def gained_since(self, earlier: ChangeView) -> bool:
        """Whether something is reached now that `earlier` did not reach."""
        ...


class ChangeAudience(Protocol):
    """A contract's rule for who is told about its changes."""

    async def reach(self, person_id: str) -> ChangeView | None:
        """The person's reach now, or None when it cannot be answered."""
        ...


class ChangeReceiver(Protocol):
    """Where the listener hands what it hears; every method returns at once."""

    def received(self, change: Change) -> None:
        """A change was published."""
        ...

    def missed(self) -> None:
        """A payload could not be read, so notices may have been missed."""
        ...

    def listening(self, on: bool) -> None:
        """The listener began or stopped listening; stopping means notices may have been missed."""
        ...
