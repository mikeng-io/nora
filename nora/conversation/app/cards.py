"""Make the card of a line of hers (docs/design/web/cards.md): judged as a document is, its records
named by the ids their own routes read them by, its pictures and places grounded in the room."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID

from nora.documents.check import Checked, Finding, check_card
from nora.domain.cards import Card, NamedRecord, named_records
from nora.domain.documents import is_handle

log = logging.getLogger("nora.conversation.cards")


class CardGround(Protocol):
    """What a card stands on in one room (`DocumentService`)."""

    async def read(
        self, *, platform: str, conversation_id: str, document_id: UUID | None = None,
        handle: str = "", person_id: str | None = None,
    ) -> Any: ...

    async def ground_card(
        self, *, platform: str, conversation_id: str, card: dict[str, Any],
        person_names: frozenset[str] | None, live_addresses: frozenset[str],
    ) -> tuple[dict[str, Any], tuple[str, ...], tuple[Finding, ...]] | None: ...


#: The API's id of the thread or person a handle shown in this pass names, or None.
ShownRecord = Callable[[Literal["thread", "person"], str], str | None]


@dataclass(frozen=True, slots=True)
class CardFault:
    """Why there is no card. Without `reasons` nothing she writes would help."""

    reasons: tuple[str, ...] = ()


class _Unread(Exception):  # noqa: N818 — becomes a fault without reasons
    """Whether a record is there could not be read."""


def _told(findings: tuple[Finding, ...]) -> CardFault:
    return CardFault(tuple(
        f"{f.path}: {f.message}" if f.path else f.message for f in findings))


def _unmade(checked: Checked) -> CardFault:
    return _told(checked.findings) if checked.status == "refused" else CardFault()


class CardMaker:
    """Makes cards for one person in their portal room, in one pass."""

    def __init__(
        self, *, ground: CardGround, shown: ShownRecord, platform: str, conversation_id: str,
        person_id: str | None, person_names: frozenset[str] | None,
        live_addresses: Callable[[], frozenset[str]],
    ) -> None:
        self._ground = ground
        self._shown = shown
        self._room = {"platform": platform, "conversation_id": conversation_id}
        self._person_id = person_id
        self._person_names = person_names
        self._live_addresses = live_addresses

    async def _document(self, name: str) -> str | None:
        """The id of the document of this room that `name` names and this person may read."""
        handle = name.strip().lower()
        try:
            document_id = UUID(handle)
        except ValueError:
            document_id = None
        if self._person_id is None or (document_id is None and not is_handle(handle)):
            return None
        found = await self._ground.read(
            **self._room, document_id=document_id, person_id=self._person_id,
            handle="" if document_id is not None else handle)
        if found.status == "unavailable":
            raise _Unread
        return str(found.document_id) if found.status == "ok" else None

    async def _name(self, record: NamedRecord) -> Finding | None:
        """Put the record's id where its handle stood, or say why it cannot be named."""
        if record.kind == "thread" or record.kind == "person":
            found = self._shown(record.kind, record.name)
        elif record.kind == "document":
            found = await self._document(record.name)
        else:
            return Finding(record.path, "record_kind",
                           f"a card cannot name this kind of record yet: {record.kind}")
        if found is None:
            return Finding(record.path, "record_unknown", (
                "no document of this room has that id" if record.kind == "document"
                else f"no {record.kind} was shown to you under that handle"))
        record.held[record.key] = found
        return None

    async def make(self, raw: Any) -> Card | CardFault:
        checked = check_card(raw)
        if checked.document is None:
            return _unmade(checked)
        spec = checked.document
        try:
            faults = [await self._name(record) for record in named_records(spec)]
            if found := tuple(fault for fault in faults if fault is not None):
                return _told(found)
            grounded = await self._ground.ground_card(
                **self._room, card=spec, person_names=self._person_names,
                live_addresses=self._live_addresses())
        except Exception as exc:  # noqa: BLE001 — a store that is down leaves the words alone
            log.warning("a card could not be grounded: error=%s", type(exc).__name__)
            return CardFault()
        if grounded is None:
            return CardFault()
        spec, media, findings = grounded
        if findings:
            return _told(findings)
        # Ids and coordinates are longer than what she wrote: what is kept is judged again.
        final = check_card(spec)
        return _unmade(final) if final.document is None else Card(final.document, media)
