"""Shapes every contract of Nora's API shares."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person the caller may see: Nora's id and the name they go by, null when untold."""

    id: str
    name: str | None


class RoomRef(BaseModel):
    """A room the caller may see: the id the rooms list gives it, and its name or null."""

    id: str
    name: str | None
