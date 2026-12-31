"""Nobody can say which rooms are allowed: the event is dropped, but never without a trace."""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.obs.metrics import Metrics
from nora.platform.bridge.admission import AdmissionList, unknown_reason
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.journal import Journal
from nora.web.v1.services import Services
from tests.unit import test_bridge_capture_review as review

ROOM, SENDER, BODY = "g-generated-room", "+00000000002", "generated body"
WITHHELD = {"revision": 2, "enabled": False, "rooms": [], "access_unknown": "settings_unloaded"}
DENIED = {"revision": 3, "enabled": True, "rooms": ["another"]}


def _signal(tmp_path: Path, metrics: Metrics) -> Any:
    spec = importlib.util.spec_from_file_location(
        "signal_wrapper_unknown_access", review.ROOT / "deploy/signal-bridge/wrapper.py")
    assert spec and spec.loader
    wrapper = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = wrapper
    spec.loader.exec_module(wrapper)
    cfg = wrapper.BridgeConfig(
        account_key="generated-leg", services=Services(),
        signal_http="http://127.0.0.1:9", signal_account="+00000000001", port=0,
        database_url="", journal_path=tmp_path / "j.jsonl",
        attach_dir=tmp_path / "att", projection_dir=tmp_path, correlation_key=b"k", key_version=1,
        intake=IntakeSettings("http://127.0.0.1:9", "unused"))
    return wrapper.Bridge(cfg, store=SimpleNamespace(), metrics=metrics)


def _signal_event(ts: int) -> dict[str, Any]:
    return {"envelope": {
        "source": SENDER, "sourceNumber": SENDER, "sourceUuid": "", "sourceName": "Ash",
        "timestamp": ts, "dataMessage": {
            "timestamp": ts, "message": BODY,
            "groupInfo": {"groupId": ROOM, "type": "DELIVER"}}}, "account": "+00000000001"}


class _Signal:
    platform, room = "signal", ROOM

    def __init__(self, tmp_path: Path, metrics: Metrics) -> None:
        self._path, self._bridge, self._ts = (
            tmp_path / "signal.json", _signal(tmp_path, metrics), 1700000000000)
        self.journal: Journal = self._bridge.journal

    def publish(self, proj: dict[str, Any]) -> None:
        self._path.write_text(json.dumps(proj))

    async def arrive(self) -> None:
        self._ts += 1
        await self._bridge._handle(_signal_event(self._ts))


class _Discord:
    platform, room = "discord", review.CONV

    def __init__(self, tmp_path: Path, metrics: Metrics) -> None:
        self._path = tmp_path / "discord.json"
        self._bridge, self.journal, *_ = review._bridge(tmp_path, metrics=metrics)
        admission = AdmissionList(self._path)
        self._bridge._projection, self._bridge._first_account = (
            admission.read, admission.first_account)

    def publish(self, proj: dict[str, Any]) -> None:
        self._path.write_text(json.dumps(proj))

    async def arrive(self) -> None:
        raw = review._message(content=BODY)
        raw.channel.type = 0  # a text channel, as the Gateway delivers it
        await self._bridge._capture_message(raw)


def _drops(metrics: Metrics) -> dict[str, float]:
    head = "nora_bridge_access_unknown_drops_total{"
    return {line[len(head):].split("}")[0]: float(line.split()[-1])
            for line in metrics.render().splitlines() if line.startswith(head)
            and float(line.split()[-1])}


@pytest.mark.parametrize("world", [_Signal, _Discord])
async def test_what_nobody_can_judge_is_counted_and_told_once_for_each_outage(
        world: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture):
    metrics = Metrics()
    bridge = world(tmp_path, metrics)
    told = lambda: [r for r in caplog.records if r.name == "nora.bridge.admission"]  # noqa: E731
    with caplog.at_level(logging.INFO):
        await bridge.arrive()  # no list was ever read
        bridge.publish(WITHHELD)
        await bridge.arrive()
        await bridge.arrive()
        assert len(told()) == 1
        counted = {f'platform="{world.platform}",reason="list_unreadable"': 1.0,
                   f'platform="{world.platform}",reason="settings_unloaded"': 2.0}
        assert _drops(metrics) == counted

        bridge.publish(DENIED)
        await bridge.arrive()  # a denied room leaves nothing, as ever
        assert _drops(metrics) == counted

        bridge.publish(WITHHELD)
        await bridge.arrive()
        assert len(told()) == 2
    assert bridge.journal.recover() == []
    assert BODY not in caplog.text and bridge.room not in caplog.text

    bridge.publish({"revision": 4, "enabled": True, "rooms": [bridge.room]})
    await bridge.arrive()
    assert len(bridge.journal.recover()) == 1


def test_a_list_that_cannot_be_read_again_keeps_the_last_good_one(tmp_path: Path):
    path = tmp_path / "signal.json"
    held = AdmissionList(path)
    assert unknown_reason(held.read()) == "list_unreadable"
    path.write_text(json.dumps(DENIED))
    assert held.read() == DENIED
    path.write_text('{"revision": 4, "enab')
    assert held.read() == DENIED
    path.unlink()
    assert held.read() == DENIED
