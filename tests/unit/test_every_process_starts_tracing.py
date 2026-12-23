"""Each process's composition root starts tracing, under its own service name."""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest


class _Started(Exception):
    """Ends the start-up where tracing starts, before anything opens."""


@pytest.mark.parametrize(("module", "start", "service"), [
    ("nora.__main__", "build_app", "nora"),
    ("nora.presence.__main__", "_run", "presence"),
    ("nora.analytics.__main__", "_run", "analytics"),
])
async def test_a_process_starts_tracing_before_it_opens_anything(
    example_config, example_config_path, monkeypatch, module, start, service,
):
    def started(settings: Any, *, service_name: str, **_: Any) -> None:
        assert settings == example_config.obs.tracing
        raise _Started(service_name)

    root = import_module(module)
    monkeypatch.setattr(root, "start_tracing", started)
    with pytest.raises(_Started, match=f"^{service}$"):
        await getattr(root, start)(example_config_path)
