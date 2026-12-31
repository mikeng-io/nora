"""The shapes every route of Nora's v1 API shares (docs/design/api/conventions.md#names)."""

from __future__ import annotations

from pydantic import BaseModel

from .outside import open_to_mcp


@open_to_mcp("id", "name")
class PersonRef(BaseModel):
    """A person by Nora's id and the name they go by; null when the name cannot be told."""

    id: str
    name: str | None


@open_to_mcp("id", "name")
class RoomRef(BaseModel):
    """A shared room the reader may view, under the id `management` `rooms` gives it; the name is
    null when it cannot be told."""

    id: str
    name: str | None
