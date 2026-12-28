"""The deployed Signal bridge's action ledger and executor, against a case-owned daemon."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from nora.platform.bridge.operations import BridgeActionRecords, Execute
from nora.platform.bridge.service import ActionReply, DurableActionService
from nora.platform.signal.react import SignalReactor
from nora.platform.signal.send import SignalSender
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError
from nora.subject.platform_bridge import LateRecords, signal_bridge


def _wrapper() -> Any:
    """The deployed signal-bridge wrapper, loaded the way the bridge tests load it."""
    if module := sys.modules.get("signal_bridge_wrapper"):
        return module
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "signal_bridge_wrapper", root / "deploy" / "signal-bridge" / "wrapper.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("deploy/signal-bridge/wrapper.py unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules["signal_bridge_wrapper"] = module
    spec.loader.exec_module(module)
    return module


def action_records(
    runtime: Any, environment: IsolatedServices,
) -> tuple[BridgeActionRecords, Execute]:
    """Signal's action ledger, and its real executor against the case-owned daemon address."""
    address = environment.urls["platforms.signal.base_url"]
    executor = _wrapper()._SignalExecutor(SignalSender(address), SignalReactor(address))
    return BridgeActionRecords(DurableActionService(
        store=runtime.store, platform="signal",
        account_key=runtime.readers[0]._account_key, execute=executor,
        receipt_intents=frozenset), source="signal-bridge"), executor


def signal_actions(owners: Mapping[str, Any], before: Callable[[], None] = lambda: None) -> Any:
    """The Signal bridge whose acts `owners["actions"]`, as `action_records` gives it once the
    runtime is composed, records and does; `before` runs ahead of each."""
    def _wired(which: int) -> Any:
        wired = owners.get("actions")
        if wired is None:
            raise EvidenceError("actions not wired")
        return wired[which]

    async def _do(action: Mapping[str, Any]) -> ActionReply:
        before()
        reply: ActionReply = await _wired(1)(action)
        return reply

    return signal_bridge(records=LateRecords(lambda: _wired(0)), reply=_do)
