"""The loops the areas own and the running Nora starts: fetching a group's music, and telling
devices that she wrote."""

from __future__ import annotations

import importlib
from typing import Any

from nora.app.composition_notifications import device_loops


def area_loops(
    cfg: Any, engine: Any, access: Any, policy: Any, managed: Any, metrics: Any, blobs: Any,
) -> tuple[Any, ...]:
    """Each has a `run` that goes on until it is cancelled or has nothing more to do."""
    music = importlib.import_module("nora.music").wire.fetching(engine, blobs=blobs)
    return (music, *device_loops(cfg, engine, access, policy, managed, metrics))
