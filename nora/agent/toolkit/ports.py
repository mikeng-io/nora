from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from nora.domain.self_presence import UnitRooms
from nora.domain.social_stream import RecordedItem


class RoomDirectory(Protocol):
    """Expose rooms in the turn's unit through the presence reader without importing engagement."""

    async def rooms(
        self,
        *,
        platform: str,
        conversation_id: str,
        direct: bool = False,
    ) -> UnitRooms: ...


class DocumentPublisher(Protocol):
    """Expose document operations without importing the application service into the agent."""

    def catalog(self) -> str: ...

    async def publish(
        self,
        *,
        platform: str,
        conversation_id: str,
        person_id: str,
        raw: Any,
        written_by: str,
        document_id: UUID | None = None,
        base_revision: int | None = None,
        person_names: frozenset[str] | None = None,
        live_addresses: frozenset[str] | None = None,
    ) -> Any: ...

    async def read(
        self,
        *,
        platform: str,
        conversation_id: str,
        document_id: UUID | None = None,
        handle: str = "",
        person_id: str | None = None,
    ) -> Any: ...

    async def set_state(
        self,
        *,
        platform: str,
        conversation_id: str,
        person_id: str,
        document_id: UUID | None = None,
        state: str,
        handle: str = "",
    ) -> Any: ...

    @property
    def link_base(self) -> str:
        """The public origin documents are linked under (`[documents] public_url`), or `""`."""
        ...


class SocialItemsSource(Protocol):
    """Read what one person gave to one unit through a storage-independent interface, under every
    current and retired id. Opted-out, gone and hidden items are not readable."""

    async def items_of(
        self,
        *,
        unit: str,
        persons: Sequence[str],
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[RecordedItem]: ...
