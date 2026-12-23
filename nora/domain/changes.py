"""Change notices: what a write publishes, how it crosses Postgres, and what a stream asks.

A published change names its contract, its collections, the scope of the feed it belongs to and,
when it is a loss, its kind. Whoever listens learns only that something changed there; the feed's
audience decides who is told.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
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
    """One published change: a contract, the collections it touched, its feed's scope, and
    whether whoever is told of it may see less than before."""

    contract: ContractName
    collections: tuple[str, ...]
    scope: tuple[str, ...]
    kind: ChangeKind = ChangeKind.CONTENT_CHANGED

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ContractName):
            raise ValueError("a change names a known contract")
        if not self.collections or tuple(sorted(set(self.collections))) != self.collections:
            raise ValueError("a change names its collections once each, sorted")
        if any(not isinstance(part, str) or not part for part in (*self.collections, *self.scope)):
            raise ValueError("a change's collections and scope are non-empty strings")


FilesCollection = Literal["documents", "exports", "revisions"]
AttachmentsCollection = Literal["attachments"]
PostsCollection = Literal["media"]
LinesCollection = Literal["messages"]
HoldingsCollection = Literal["holdings", "threads"]
MusicCollection = Literal["lists", "songs"]

#: The most audience keys one holdings change names: a NOTIFY payload holds fewer.
MAX_HOLDING_KEYS = 4000


class ChangeFeed(StrEnum):
    """One stream of a contract's changes, with its own collections, scope and audience. A
    contract's first feed is named by the contract."""

    FILES = ContractName.FILES.value
    POSTS = "files.media"
    ATTACHMENTS = "files.attachments"
    LINES = ContractName.GRAPH.value
    HOLDINGS = "graph.holdings"
    MUSIC = ContractName.MUSIC.value


@dataclass(frozen=True)
class ChangeShape:
    """What one feed's changes may name: its contract, closed collections, scope's parts and the
    kinds it publishes."""

    contract: ContractName
    collections: frozenset[str]
    scope_parts: range
    kinds: frozenset[ChangeKind] = frozenset({ChangeKind.CONTENT_CHANGED})

    def admits(self, change: Change) -> bool:
        """Whether `change` names only this feed's collections and kinds, and a scope of its
        shape."""
        return (change.contract is self.contract and set(change.collections) <= self.collections
                and len(change.scope) in self.scope_parts and change.kind in self.kinds)


# Any role that can log in may NOTIFY, so a payload outside these shapes is unreadable. Scopes:
# files (platform, conversation id); attachments, a unit with a group room's platform and id, or
# with the holder of a direct one; posts, a unit; lines, the person whose direct line changed;
# music, a unit; holdings, a unit and the member rule's inputs of each row (`holding_notices`).
CHANGE_SHAPES: Mapping[ChangeFeed, ChangeShape] = MappingProxyType({
    ChangeFeed.FILES: ChangeShape(
        ContractName.FILES, frozenset(get_args(FilesCollection)), range(2, 3)),
    ChangeFeed.POSTS: ChangeShape(
        ContractName.FILES, frozenset(get_args(PostsCollection)), range(1, 2),
        frozenset(ChangeKind)),
    ChangeFeed.ATTACHMENTS: ChangeShape(
        ContractName.FILES, frozenset(get_args(AttachmentsCollection)), range(2, 4),
        frozenset(ChangeKind)),
    ChangeFeed.LINES: ChangeShape(
        ContractName.GRAPH, frozenset(get_args(LinesCollection)), range(1, 2)),
    ChangeFeed.HOLDINGS: ChangeShape(
        ContractName.GRAPH, frozenset(get_args(HoldingsCollection)),
        range(2, MAX_HOLDING_KEYS + 2), frozenset(ChangeKind)),
    ChangeFeed.MUSIC: ChangeShape(
        ContractName.MUSIC, frozenset(get_args(MusicCollection)), range(1, 2)),
})


def feed_of(change: Change) -> ChangeFeed | None:
    """The one feed whose shape admits `change`; feeds of a contract share no collection."""
    return next((feed for feed, shape in CHANGE_SHAPES.items() if shape.admits(change)), None)


def line_change(owner: str) -> Change:
    """The change a new line of `owner`'s portal room publishes; the owner is the scope."""
    return Change(ContractName.GRAPH, ("messages",), (owner,))


def export_change(platform: str, conversation_id: str) -> Change:
    """The change a file Nora's computer sent in a room publishes."""
    return Change(ContractName.FILES, ("exports",), (platform, conversation_id))


def media_changed(unit: str) -> Change:
    """Something the gallery of `unit` shows is new: a post, a name, a reading or small copies."""
    return Change(ContractName.FILES, ("media",), (unit,))


def media_lost(unit: str) -> Change:
    """A post or a name that the gallery of `unit` showed may be shown no more."""
    return Change(ContractName.FILES, ("media",), (unit,), ChangeKind.ACCESS_CHANGED)


def encode_change(change: Change) -> str:
    """The NOTIFY payload; one too long to send becomes the marker that notices were missed."""
    body: dict[str, Any] = {"contract": change.contract.value,
                            "collections": list(change.collections), "scope": list(change.scope)}
    if change.kind is not ChangeKind.CONTENT_CHANGED:
        body["kind"] = change.kind.value
    payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    if len(payload.encode("utf-8")) >= NOTIFY_PAYLOAD_LIMIT:
        return MISSED_PAYLOAD
    return payload


def decode_change(payload: str) -> Change | None:
    """The change a payload names, in one feed's shape; None when it cannot be read, so
    notices count as missed."""
    try:
        raw: Any = json.loads(payload)
        if not isinstance(raw, dict) or not {"contract", "collections", "scope"} <= set(raw) or (
                set(raw) - {"contract", "collections", "scope", "kind"}):
            return None
        collections, scope = raw["collections"], raw["scope"]
        if not isinstance(collections, list) or not isinstance(scope, list):
            return None
        kind = ChangeKind(raw.get("kind", ChangeKind.CONTENT_CHANGED.value))
        change = Change(ContractName(raw["contract"]), tuple(collections), tuple(scope), kind)
    except (ValueError, TypeError):
        return None
    return change if feed_of(change) is not None else None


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


@dataclass(frozen=True)
class SharedAudience:
    """A feed told from another audience's answer: whoever serves both asks `source` once."""

    source: ChangeAudience
    seen_as: Callable[[Any], ChangeView]

    async def reach(self, person_id: str) -> ChangeView | None:
        found = await self.source.reach(person_id)
        return None if found is None else self.seen_as(found)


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
