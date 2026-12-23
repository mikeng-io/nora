"""The shapes every contract of Nora's API shares: a person and a room, each by id and name."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person by their id and the name the reader may see, null when it cannot be told."""

    id: str
    name: str | None = None


class RoomRef(BaseModel):
    """A room by the id the `rooms` list gives it and its name, null when it cannot be told."""

    id: str
    name: str | None = None
