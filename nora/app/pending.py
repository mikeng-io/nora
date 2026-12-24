"""Correlate unknown senders by account because sealed sender can expose multiple IDs per
registration."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from nora.domain.models import UnattributedRow
from nora.persons import Persons
from nora.platform.signal.directory import SignalContact, SignalGroup
from nora.platform.signal.parser import extract_envelope

UNKNOWN_NAME = "unknown"

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")

#: Why `nora persons pending` has nothing to answer under managed identity.
HELD_BY_THE_SERVICE = (
    "people here are held by the identity service, not by identity.toml, so there is no stanza "
    "to paste. An account is registered from its group's member list, or when it first speaks in "
    "a registered room; whoever holds it links it to themselves in the web app"
)


@dataclass(frozen=True)
class PendingAccount:
    """One account seen in the audit DB that maps to no person."""

    platform: str
    ids: tuple[str, ...]          # every id form seen or linked, sorted
    name: str                     # UNKNOWN_NAME when the daemon does not know it
    profile_names: tuple[str, ...]  # `sourceName`s seen — spoofable, never matched
    messages: int
    first_ts: int
    last_ts: int

    @property
    def known(self) -> bool:
        return self.name != UNKNOWN_NAME


class _Union:
    """Group related identifiers within one correlation pass."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def find(self, value: str) -> str:
        self._parent.setdefault(value, value)
        root = value
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[value] != root:      # path compression
            self._parent[value], value = root, self._parent[value]
        return root

    def link(self, values: frozenset[str] | tuple[str, ...]) -> None:
        it = iter(values)
        first = next(it, None)
        if first is None:
            return
        root = self.find(first)
        for other in it:
            self._parent[self.find(other)] = root


@dataclass
class _Seen:
    """Mutable accumulator for one root, discarded once `PendingAccount` is
    built. Local to `correlate`, so no shared state survives the call."""

    ids: set[str] = field(default_factory=set)
    profile_names: set[str] = field(default_factory=set)
    messages: int = 0
    first_ts: int = 0
    last_ts: int = 0


def envelope_ids(row: UnattributedRow) -> tuple[frozenset[str], str]:
    """Always include the audited sender ID so a missing or malformed envelope cannot hide the
    sender."""
    ids = {row.sender_id} if row.sender_id else set()
    profile_name = ""
    try:
        event = json.loads(row.raw_json) if row.raw_json else None
    except (TypeError, ValueError):
        event = None
    env = extract_envelope(event) if isinstance(event, dict) else None
    if isinstance(env, dict):
        ids |= {
            str(env[key])
            for key in ("source", "sourceNumber", "sourceUuid")
            if env.get(key)
        }
        profile_name = str(env.get("sourceName") or "")
    return frozenset(ids), profile_name


def correlate(
    *,
    rows: list[UnattributedRow],
    persons: Persons,
    contacts: list[SignalContact] | None = None,
    groups: list[SignalGroup] | None = None,
) -> list[PendingAccount]:
    """Merge before checking current mappings so one known alias resolves the whole account."""
    contacts, groups = contacts or [], groups or []
    union = _Union()
    for contact in contacts:
        union.link(contact.ids)
    for group in groups:
        for member in group.members:
            union.link(member)

    observed: list[tuple[UnattributedRow, frozenset[str], str]] = []
    for row in rows:
        ids, profile_name = envelope_ids(row)
        if not ids:
            continue
        union.link(ids)
        observed.append((row, ids, profile_name))

    seen: dict[tuple[str, str], _Seen] = {}
    for row, ids, profile_name in observed:
        key = (row.platform, union.find(min(ids)))
        entry = seen.setdefault(key, _Seen(first_ts=row.ts, last_ts=row.ts))
        entry.ids |= ids
        if profile_name:
            entry.profile_names.add(profile_name)
        entry.messages += 1
        entry.first_ts = min(entry.first_ts, row.ts)
        entry.last_ts = max(entry.last_ts, row.ts)

    # A contact or roster record may carry an id form that never arrived on a
    # message. Pasting it in is the whole point: it is the id Nora has not
    # seen YET, and it costs the operator a second adoption round when it does.
    by_root: dict[str, set[str]] = {}
    for linked in [c.ids for c in contacts] + [m for g in groups for m in g.members]:
        for value in linked:
            by_root.setdefault(union.find(value), set()).update(linked)

    accounts: list[PendingAccount] = []
    for (platform, root), entry in seen.items():
        account_ids: set[str] = entry.ids | by_root.get(root, set())
        if any(persons.resolve(platform, value) for value in account_ids):
            continue                      # mapped since — `nora.app.adoption`'s job
        accounts.append(PendingAccount(
            platform=platform,
            ids=tuple(sorted(account_ids)),
            name=_name_for(account_ids, contacts),
            profile_names=tuple(sorted(entry.profile_names)),
            messages=entry.messages,
            first_ts=entry.first_ts,
            last_ts=entry.last_ts,
        ))
    accounts.sort(key=lambda a: (-a.last_ts, a.ids))
    return accounts


def _name_for(ids: set[str], contacts: list[SignalContact]) -> str:
    """Use UNKNOWN_NAME without a daemon match because senders control sourceName."""
    for contact in contacts:
        if contact.ids & ids and contact.name:
            return contact.name
    return UNKNOWN_NAME


def id_kind(platform: str, value: str) -> str | None:
    """Classify Signal identifiers only. Other platforms return None."""
    if platform != "signal":
        return None
    if value.startswith("+"):
        return "phone"
    if _UUID_RE.match(value):
        return "uuid"
    # Mutable usernames cannot establish identity. None requests manual mapping.
    return None
