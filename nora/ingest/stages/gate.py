"""Fail closed on engagement policy errors, so a classifier outage cannot take down the listener."""

from __future__ import annotations

import logging
from typing import Any

from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision, EngagePolicy

log = logging.getLogger("nora.ingest.gate")


async def run(*, message: NormalizedMessage, policy: EngagePolicy, metrics: Any) -> EngageDecision:
    try:
        return await policy.should_engage(message=message)
    except Exception:
        log.exception("engage policy failed; declining to engage")
        metrics.inc("nora_errors_total", stage="engage_gate", platform=message.platform)
        return EngageDecision(engage=False, reason="policy_error")
