"""The shapes every contract of Nora's API gives a person and a room in."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person by their id; `name` is null when it cannot be told."""

    id: str
    name: str | None


class RoomRef(BaseModel):
    """A room by its id; `name` is null when it cannot be told."""

    id: str
    name: str | None
