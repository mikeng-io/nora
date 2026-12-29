"""The loops the areas own and the running Nora starts: fetching a group's music, and telling
devices that she wrote, reading who is in each room, and what she is connected to outside."""

from __future__ import annotations

import importlib
from typing import Any

import nora.music as music_area
from nora.app.composition_notifications import device_loops
from nora.app.connecting import connecting
from nora.app.given_keys import OutsideCustody
from nora.app.relink import relinking
from nora.app.room_names import RoomRounds


def area_loops(
    cfg: Any, engine: Any, access: Any, policy: Any, managed: Any, metrics: Any, blobs: Any,
    rosters: Any, registry: Any, custody: OutsideCustody | None = None,
) -> tuple[Any, ...]:
    """Each has a `run` that goes on until it is cancelled or has nothing more to do."""
    music = music_area.wire.fetching(engine, blobs=blobs)
    # A small copy goes with its original also where none are made any more, so that this one runs
    # hangs on custody alone.
    copies = None if blobs is None else importlib.import_module("nora.media").wire.small_copies(
        engine, blobs=blobs, social_off=access.social_off_ids, metrics=metrics,
        making=cfg.media.small_copies)
    return (music, RoomRounds(policy, rosters), connecting(cfg, engine, registry, custody),
            *filter(None, (copies, relinking(cfg, engine))),
            *device_loops(cfg, engine, access, policy, managed, metrics))
