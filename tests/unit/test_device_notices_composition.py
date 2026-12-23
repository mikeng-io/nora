"""When Nora composes the sender of device notices, and what stops her start instead."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nora.app.composition_loops import area_loops
from nora.app.startup import StartupError
from nora.config_api import ApiConfig
from nora.conversation import DeviceNotices, new_key_pair
from nora.obs.metrics import Metrics
from tests.builders import override_config

NAME = "FIXTURE_NOTIFICATIONS_KEY"
MANAGED = SimpleNamespace(services=SimpleNamespace(bindings=None), session=object())


def _loops(cfg: Any, managed: Any = MANAGED) -> tuple[Any, ...]:
    return area_loops(cfg, None, None, None, managed, Metrics(), None)


def _on(example_config: Any, public: str, private: str | None) -> Any:
    cfg = override_config(example_config, {"api": ApiConfig.model_validate({
        "public": {"portal_origin": "https://portal.example"},
        "notifications": {"enabled": True, "public_key": public, "private_key_env": NAME}})})
    cfg._credentials = {} if private is None else {NAME: private}
    return cfg


def test_nora_runs_the_sender_only_while_notifications_are_on(example_config: Any) -> None:
    public, private = new_key_pair()
    running = _loops(_on(example_config, public, private))
    off = _loops(example_config)
    assert [type(loop) for loop in running if isinstance(loop, DeviceNotices)] == [DeviceNotices]
    assert not any(isinstance(loop, DeviceNotices) for loop in off)
    assert len(running) == len(off) + 1


def test_a_missing_or_foreign_private_key_stops_the_start_and_is_not_told(
    example_config: Any,
) -> None:
    public, foreign = new_key_pair()[0], new_key_pair()[1]
    for private in (None, foreign):
        with pytest.raises(StartupError, match=NAME) as refused:
            _loops(_on(example_config, public, private))
        assert foreign not in str(refused.value)


def test_notifications_without_managed_identity_stop_the_start(example_config: Any) -> None:
    file_backed = SimpleNamespace(services=object(), session=None)
    with pytest.raises(StartupError, match="managed"):
        _loops(_on(example_config, *new_key_pair()), file_backed)
