"""Compare original and edited decisions so only newly addressed edits can open a turn. Abstain on
unknown prior mentions because guessing could double-answer an existing reply."""

from __future__ import annotations

import dataclasses
from typing import Any

from nora.domain.models import EditedMessage, NormalizedMessage
from nora.domain.ports import EngageDecision, EngagePolicy

from . import gate as gate_stage


async def run(
    *, message: NormalizedMessage, previous: EditedMessage, policy: EngagePolicy,
    metrics: Any,
) -> EngageDecision:
    now = await gate_stage.run(message=message, policy=policy, metrics=metrics)
    if not now.engage:
        return now
    if previous.replies_to_nora:
        return EngageDecision(engage=False, reason="edit_already_addressed")
    if previous.mentions is None:
        return EngageDecision(engage=False, reason="edit_previous_unknown")
    if message.tags_everyone and previous.tags_everyone is None:
        # Whether the earlier version already tagged everyone was never kept, so adding the tag
        # cannot be told from keeping it: only what else the edit says can wake her.
        message = dataclasses.replace(message, tags_everyone=False)
        now = await gate_stage.run(message=message, policy=policy, metrics=metrics)
        if not now.engage:
            return EngageDecision(engage=False, reason="edit_previous_unknown")
    before = await gate_stage.run(
        message=dataclasses.replace(
            message, body=previous.body or "", mentions=previous.mentions,
            tags_everyone=bool(previous.tags_everyone),
        ),
        policy=policy, metrics=metrics,
    )
    if before.engage:
        return EngageDecision(engage=False, reason="edit_already_addressed")
    return now
