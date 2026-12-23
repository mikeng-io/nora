"""The loops the areas own and the running Nora starts: fetching a group's music, and telling
devices that she wrote."""

from __future__ import annotations

import importlib
from typing import Any

from nora.app.composition_notifications import device_notices


def area_loops(
    cfg: Any, engine: Any, access: Any, policy: Any, managed: Any, metrics: Any, blobs: Any,
) -> tuple[Any, ...]:
    """Each has a `run` that ends only when it is cancelled."""
    notices = device_notices(cfg, engine, access, policy, managed, metrics)
    music = importlib.import_module("nora.music").wire.fetching(engine, blobs=blobs)
    return (music,) if notices is None else (music, notices)
