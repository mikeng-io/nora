"""Change notices: what a write publishes, how it crosses Postgres, and what a stream asks.

A published change names its contract, its collections, the scope of the feed it belongs to and,
when it is a loss, its kind. Whoever listens learns only that something changed there; the feed's
audience decides who is told.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, Protocol, get_args

from nora.domain.access_contract import Action, ResourceAddress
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
#: What people sent in rooms: its pictures and videos are in the gallery, beside the posts.
AttachmentsCollection = Literal["attachments", "media"]
PostsCollection = Literal["media"]
ReferencesCollection = Literal["references"]
LinesCollection = Literal["messages"]
DraftsCollection = Literal["drafts"]
HoldingsCollection = Literal["holdings", "threads"]
MusicCollection = Literal["lists", "songs"]
PlacesCollection = Literal["places"]
ManagementCollection = Literal[
    "identities", "rooms", "accounts", "links", "proofs", "notified-devices", "client-sign-ins",
    "resources", "statements", "subjects", "people", "changes",
]

#: The most audience keys one holdings change names: a NOTIFY payload holds fewer.
MAX_HOLDING_KEYS = 4000


class ChangeFeed(StrEnum):
    """One stream of a contract's changes, with its own collections, scope and audience. A
    contract's first feed is named by the contract."""

    FILES = ContractName.FILES.value
    POSTS = "files.media"
    ATTACHMENTS = "files.attachments"
    REFERENCES = "files.references"
    LINES = ContractName.GRAPH.value
    DRAFTS = "graph.drafts"
    HOLDINGS = "graph.holdings"
    MUSIC = ContractName.MUSIC.value
    PLACES = ContractName.PRESENCE.value
    PEOPLE = ContractName.MANAGEMENT.value
    OWN = "management.own"
    MANAGED = "management.managed"


class Told(StrEnum):
    """Who is told of a change in a `management` collection."""

    SEERS = "whoever sees the person"
    VIEWERS = "whoever may view the room"
    HOLDER = "the person alone"
    MANAGERS = "whoever reads such a statement on the resource"


#: Every `management` collection that is told of, and to whom: the one place that decides it.
MANAGEMENT_TOLD: Mapping[ManagementCollection, Told] = MappingProxyType({
    "identities": Told.SEERS,
    "rooms": Told.VIEWERS,
    "accounts": Told.HOLDER,
    "links": Told.HOLDER,
    "proofs": Told.HOLDER,
    "notified-devices": Told.HOLDER,
    "client-sign-ins": Told.HOLDER,
    "resources": Told.MANAGERS,
    "statements": Told.MANAGERS,
    "subjects": Told.MANAGERS,
    "people": Told.MANAGERS,
    "changes": Told.MANAGERS,
})


def _told(*whom: Told) -> frozenset[str]:
    return frozenset(name for name, told in MANAGEMENT_TOLD.items() if told in whom)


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


# Any role may NOTIFY, so a payload outside these shapes is unreadable. Scopes: files (platform,
# conversation id); posts and music, a unit; references, lines and drafts, whose; places, a unit or
# a circle and a unit; holdings, as `holding_notices` says; the rest, as `management_notice` does.
CHANGE_SHAPES: Mapping[ChangeFeed, ChangeShape] = MappingProxyType({
    ChangeFeed.FILES: ChangeShape(
        ContractName.FILES, frozenset(get_args(FilesCollection)), range(2, 3)),
    ChangeFeed.POSTS: ChangeShape(
        ContractName.FILES, frozenset(get_args(PostsCollection)), range(1, 2),
        frozenset(ChangeKind)),
    # A unit, with a group room's platform and id or the holder of a direct one.
    ChangeFeed.ATTACHMENTS: ChangeShape(
        ContractName.FILES, frozenset(get_args(AttachmentsCollection)), range(2, 4),
        frozenset(ChangeKind)),
    ChangeFeed.REFERENCES: ChangeShape(
        ContractName.FILES, frozenset(get_args(ReferencesCollection)), range(1, 2)),
    ChangeFeed.LINES: ChangeShape(
        ContractName.GRAPH, frozenset(get_args(LinesCollection)), range(1, 2)),
    ChangeFeed.DRAFTS: ChangeShape(
        ContractName.GRAPH, frozenset(get_args(DraftsCollection)), range(1, 2)),
    ChangeFeed.HOLDINGS: ChangeShape(
        ContractName.GRAPH, frozenset(get_args(HoldingsCollection)),
        range(2, MAX_HOLDING_KEYS + 2), frozenset(ChangeKind)),
    ChangeFeed.MUSIC: ChangeShape(
        ContractName.MUSIC, frozenset(get_args(MusicCollection)), range(1, 2)),
    ChangeFeed.PLACES: ChangeShape(
        ContractName.PRESENCE, frozenset(get_args(PlacesCollection)), range(1, 3)),
    ChangeFeed.PEOPLE: ChangeShape(
        ContractName.MANAGEMENT, _told(Told.SEERS, Told.VIEWERS), range(2, 3)),
    ChangeFeed.OWN: ChangeShape(
        ContractName.MANAGEMENT, _told(Told.HOLDER), range(1, 2)),
    ChangeFeed.MANAGED: ChangeShape(
        ContractName.MANAGEMENT, _told(Told.MANAGERS), range(2, 3 + len(Action))),
})


def feed_of(change: Change) -> ChangeFeed | None:
    """The one feed whose shape admits `change`. Two feeds of a contract may share a collection, and
    are then told apart by their scopes."""
    return next((feed for feed, shape in CHANGE_SHAPES.items() if shape.admits(change)), None)


def line_change(owner: str) -> Change:
    """The change a new line of `owner`'s portal room publishes; the owner is the scope."""
    return Change(ContractName.GRAPH, ("messages",), (owner,))


def management_notice(
    *collections: ManagementCollection, person: str | None = None, room: str | None = None,
    resource: ResourceAddress | None = None, actions: Iterable[Action] = (),
) -> Change:
    """A change in `management`, told as `MANAGEMENT_TOLD` says: of a `person` by current id, a
    `room` by its id in `rooms`, or a `resource` with the `actions` whose statements changed there.
    What no registered resource holds, as a statement on a direct room, is told to nobody."""
    told = {MANAGEMENT_TOLD[name] for name in collections}
    named = sorted({action.value for action in actions})
    scope: tuple[str, ...] | None = None
    if len(told) == 1 and (person, room, resource).count(None) == 2:
        whom, = told
        if resource is not None:
            # Whose statements changed decides who is told: only the place itself needs no action.
            if whom is Told.MANAGERS and (named or set(collections) == {"resources"}):
                scope = (resource.kind.value, resource.key, *named)
        elif person is not None and whom in (Told.SEERS, Told.HOLDER) and not named:
            scope = ("person", person) if whom is Told.SEERS else (person,)
        elif room is not None and whom is Told.VIEWERS and not named:
            scope = ("room", room)
    if scope is None:
        raise ValueError("a notice names one place, and collections told to the same people")
    return Change(ContractName.MANAGEMENT, tuple(sorted(set(collections))), scope)


def draft_change(asker: str) -> Change:
    """The change a new or changed draft publishes; whoever asked for it is the scope."""
    return Change(ContractName.GRAPH, ("drafts",), (asker,))


def export_change(platform: str, conversation_id: str) -> Change:
    """The change a file Nora's computer sent in a room publishes."""
    return Change(ContractName.FILES, ("exports",), (platform, conversation_id))


def media_changed(unit: str) -> Change:
    """Something the gallery of `unit` shows is new: a post, a name, a reading or small copies."""
    return Change(ContractName.FILES, ("media",), (unit,))


def media_lost(unit: str) -> Change:
    """A post or a name that the gallery of `unit` showed may be shown no more."""
    return Change(ContractName.FILES, ("media",), (unit,), ChangeKind.ACCESS_CHANGED)


def references_changed(person_id: str) -> Change:
    """What Nora learned the face of `person_id` from is not what it was."""
    return Change(ContractName.FILES, ("references",), (person_id,))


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
