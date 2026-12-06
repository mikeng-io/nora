"""Spike only: deselect tests the last complete run recorded at 0.1 s or more."""

from __future__ import annotations

import json
import os
from pathlib import Path

_SLOW = {tuple(row) for row in json.loads(Path(os.environ["NORA_FAST_PROBE"]).read_text())}


def pytest_collection_modifyitems(config, items) -> None:
    keep, drop = [], []
    for item in items:
        slow = (item.nodeid.split("::", 1)[0], item.name) in _SLOW
        (drop if slow else keep).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
