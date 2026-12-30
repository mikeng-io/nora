"""The id a saved place has outside its provider."""

from nora.domain.observation_render import object_handle


def place_handle(circle_id: str, place_id: str) -> str:
    """A saved place's opaque id: the same in every unit's copy and after a rebuild."""
    return object_handle("place", f"{circle_id}/{place_id}")
