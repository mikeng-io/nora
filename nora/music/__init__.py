"""A group's music: one list per unit that one device plays and every member changes, the songs
Nora found for it, and their sound."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.music import wire as wire
    from nora.music.adapters.api import music_blob_route as music_blob_route
    from nora.music.adapters.api import music_operations_route as music_operations_route
    from nora.music.adapters.api import music_routes as music_routes
    from nora.music.wire import DoorMusic as DoorMusic

_API_EXPORTS = frozenset({"music_blob_route", "music_operations_route", "music_routes"})


def __getattr__(name: str) -> Any:
    import importlib

    if name == "wire":
        return importlib.import_module(f"{__name__}.wire")
    if name in _API_EXPORTS:
        return getattr(importlib.import_module(f"{__name__}.adapters.api"), name)
    if name == "DoorMusic":
        return importlib.import_module(f"{__name__}.wire").DoorMusic
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
