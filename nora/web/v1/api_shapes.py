"""Shapes that every contract shares, so one thing has one form whoever serves it."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person as another resource names them; `name` is null when it cannot be told."""

    id: str
    name: str | None


class RoomRef(BaseModel):
    """A room as another resource names it; `name` is null when it cannot be told."""

    id: str
    name: str | None
