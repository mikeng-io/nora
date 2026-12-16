"""Poll because signal-cli emits no membership deltas. Pair number and UUID for one account. The
group defines the audience. Accept bare senders only as E.164 or RFC 4122 because guessing a kind
could misidentify a person."""

from __future__ import annotations

import logging
import uuid as uuid_module
from collections.abc import Awaitable, Callable
from typing import Any

from nora.domain.identity import Identifier
from nora.domain.managed import (
    CollectionSnapshot,
    DiscoveryCapabilities,
    ObservedMember,
    ObservedRows,
)

log = logging.getLogger("nora.signal.discovery")


def _typed_ids(row: dict[str, Any]) -> frozenset[Identifier]:
    """The daemon's field names → identifier kinds (`username` is metadata, never matchable)."""
    ids = set()
    number, aci = row.get("number"), row.get("uuid")
    if isinstance(number, str) and number.strip():
        ids.add(Identifier("signal", "phone", number))
    if isinstance(aci, str) and aci.strip():
        ids.add(Identifier("signal", "uuid", aci))
    return frozenset(ids)


def _sender_kind(value: str) -> str | None:
    if value.startswith("+") and value[1:].isdigit():
        return "phone"
    try:
        uuid_module.UUID(value)
    except ValueError:
        return None
    return "uuid"


class SignalDiscovery:
    """Retain the upstream observation time and service account so the roster cannot onboard Nora
    herself."""

    platform = "signal"

    capabilities = DiscoveryCapabilities(
        roster=True,
        member_events=False,
        sender_typing=True,
        room_audience=True,
    )

    def __init__(
        self,
        *,
        fetch: Callable[[str], Awaitable[ObservedRows | None]],
        own_account: str,
    ) -> None:
        self._fetch = fetch
        self._own = own_account

    def collection_of(self, *, conversation_id: str) -> str | None:
        # A Signal group's conversation_id IS the group's base64 id — a
        # DM's id shares the space but never equals a group id, so it
        # simply matches no rule.
        return conversation_id or None

    def collection_ref(self, *, object_ref: str) -> str | None:
        kind, _, ref = object_ref.partition(":")
        return ref if kind == "group" and ref else None

    async def members(self, *, collection: str) -> CollectionSnapshot:
        result = await self._fetch(collection)
        if result is None:
            return CollectionSnapshot(
                available=False, detail="group-unavailable")
        if not result.rows:
            # signal-cli can report a group it could not refresh with an
            # empty member list; empty is then a broken read, not proof
            # everyone left, and must never stand in as a complete roster.
            return CollectionSnapshot(
                available=False, detail="empty-roster")
        members = []
        for row in result.rows:
            ids = _typed_ids(row)
            if self._own and self._own in {i.value for i in ids}:
                continue  # the service's own account is not a person
            members.append(
                ObservedMember(ids, "person" if ids else "unknown"))
        return CollectionSnapshot(
            available=True,
            members=tuple(members),
            complete=True,
            # The producer's own read instant — `0` when the transport
            # could not establish one, never a re-stamp of delivery time.
            observed_ms=result.observed_ms or 0,
        )

    async def sender_identifiers(
        self, *, collection: str, value: str
    ) -> frozenset[Identifier] | None:
        # Sealed sender means one account reaches us as `number` on one
        # message and `uuid` on the next — a value naming a member row
        # yields that row's whole paired set; else type by shape.
        result = await self._fetch(collection)
        if result is not None:
            for row in result.rows:
                raw = {str(row[k]) for k in ("number", "uuid") if row.get(k)}
                if value in raw:
                    ids = _typed_ids(row)
                    if ids:
                        return ids
        kind = _sender_kind(value)
        return frozenset({Identifier("signal", kind, value)}) if kind else None
