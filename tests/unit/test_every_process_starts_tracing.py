"""Each process's composition root starts tracing, under its own service name."""

from __future__ import annotations

import sys
from importlib import import_module
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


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


@pytest.mark.parametrize(("entry", "service"), [
    ("signal-bridge/wrapper.py", "signal-bridge"), ("telegram-bridge/entry.py", "telegram-bridge"),
])
def test_a_bridge_without_a_config_file_starts_tracing_from_its_environment(
    monkeypatch, entry, service,
):
    def started(_env: Any, *, service_name: str) -> None:
        raise _Started(service_name)

    spec = spec_from_file_location("_bridge_entry", ROOT / "deploy" / entry)
    bridge = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "_bridge_entry", bridge)
    spec.loader.exec_module(bridge)
    monkeypatch.setattr(bridge, "setup_logging", lambda **_: None)
    monkeypatch.setattr(bridge, "_bootstrap_secrets", list, raising=False)
    monkeypatch.setattr(bridge, "start_tracing_from_environment", started)
    with pytest.raises(_Started, match=f"^{service}$"):
        bridge.main()
