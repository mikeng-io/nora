"""How a saved place is named outside: by an id that is the same in every read of `presence`."""

from __future__ import annotations

from nora.domain.observations import object_handle


def place_handle(circle_id: str, place_id: str) -> str:
    """A saved place's opaque id, the same in every unit's copy, never the provider's own."""
    return object_handle("place", f"{circle_id}/{place_id}")
