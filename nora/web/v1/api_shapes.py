"""Shapes that every contract of Nora's API shares."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person by id, with their name, or null when it cannot be told."""

    id: str
    name: str | None = None


class RoomRef(BaseModel):
    """A room by id, with its name, or null when it cannot be told."""

    id: str
    name: str | None = None
