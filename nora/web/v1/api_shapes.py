"""The shapes in which every contract of Nora's API gives the same thing."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person by Nora's own id; `name` is null when it cannot be told."""

    id: str
    name: str | None


class RoomRef(BaseModel):
    """A room by its id, as `GET /v1/management/rooms` gives it; `name` is null when it cannot be
    told."""

    id: str
    name: str | None
