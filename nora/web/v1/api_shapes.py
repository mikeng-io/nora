"""Shapes that more than one contract gives, each under one name."""

from __future__ import annotations

from pydantic import BaseModel


class PersonRef(BaseModel):
    """A person by Nora's own id; `name` is null when it cannot be told."""

    id: str
    name: str | None
