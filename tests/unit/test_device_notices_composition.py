"""When Nora composes the sender of device notices and the sweep, and what she does without."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.app.composition_loops import area_loops
from nora.config import Config
from nora.config.api import ApiConfig
from nora.conversation import DeviceNotices, DeviceSweep
from nora.infra.push_keys import new_key_pair
from nora.obs.metrics import Metrics
from tests.builders import override_config

NAME = "FIXTURE_NOTIFICATIONS_KEY"
MANAGED = SimpleNamespace(services=SimpleNamespace(bindings=None), ory=object())

FILE_BACKED = SimpleNamespace(services=object(), ory=None)


def _kinds(loops: tuple[Any, ...]) -> list[type]:
    return [type(loop) for loop in loops if isinstance(loop, (DeviceNotices, DeviceSweep))]


def _loops(cfg: Any, managed: Any = MANAGED) -> tuple[Any, ...]:
    return area_loops(cfg, None, None, None, managed, Metrics(), None, None, None)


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
    assert _kinds(running) == [DeviceSweep, DeviceNotices]
    assert _kinds(off) == [DeviceSweep]  # what was stored before is still forgotten
    assert _kinds(_loops(example_config, FILE_BACKED)) == []


def test_with_a_missing_or_foreign_private_key_she_runs_without_the_sender_and_says_so_once(
    example_config: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    public, foreign = new_key_pair()[0], new_key_pair()[1]
    for private in (None, foreign):
        caplog.clear()
        loops = _loops(_on(example_config, public, private))
        assert _kinds(loops) == [DeviceSweep]
        # It is given no key, so that it forgets nobody's device for being another key's.
        assert [loop._public_key for loop in loops if isinstance(loop, DeviceSweep)] == [None]
        (said,) = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert NAME in said and foreign not in said


def test_the_check_before_a_start_refuses_notifications_without_managed_identity(
    example_config: Any,
) -> None:
    raw = example_config.model_dump(mode="python", exclude_unset=True)
    raw["api"] = {"public": {"portal_origin": "https://portal.example"}, "notifications": {
        "enabled": True, "public_key": new_key_pair()[0], "private_key_env": NAME}}
    assert example_config.identity.backend == "file"
    with pytest.raises(ValueError, match=r"\[api\.notifications\] needs \[identity\]"):
        Config.model_validate(raw, context={"base": Path.cwd()})
