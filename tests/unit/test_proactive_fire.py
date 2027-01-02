"""Task-deadline semantics of the proactive fire boundary."""

import asyncio
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from nora.app.proactive_fire import FireAgent, FireRoom, ProactiveFire, _ReplyAdmission
from nora.domain.identity import PlatformIdentity
from nora.domain.models import ConversationTarget
from nora.memory import (
    RECHECK_UNAVAILABLE,
    ActAuthority,
    ActEnvelope,
    DueIntention,
    ProactiveClaim,
    act_event,
    mark_social_act,
)
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG


class _Doctrine:
    sha256 = "generated-doctrine"


class _DoctrineStore:
    def get(self, **_kwargs: Any) -> _Doctrine:
        return _Doctrine()


class _Adapter:
    platform = "signal"

    def __init__(self) -> None:
        self.started = False

    async def resolve_identity(self) -> PlatformIdentity:
        self.started = True
        await asyncio.sleep(0)
        return PlatformIdentity("signal", "generated-self")


class _Claims:
    def __init__(self) -> None:
        self.settlements = 0

    async def asked_aloud(self, _due) -> bool:
        return False

    async def settle(
        self, _claim: ProactiveClaim, _now: datetime, *, lost: int = 0, room: str | None = None,
        unfinished: str = "",
    ) -> str:
        self.settlements += 1
        return "closed"


async def test_a_zero_fire_budget_times_out_before_settlement_starts() -> None:
    adapter = _Adapter()
    claims = _Claims()
    agent = FireAgent(
        cast(Any, None), cast(Any, None), cast(Any, _DoctrineStore()),
        "generated-canary", "Nora", 1, {}, False, 0, Metrics(),
        lambda: {}, None, None,
    )
    fire = ProactiveFire(
        cast(Any, FireRoom(
            cast(Any, None), cast(Any, None), cast(Any, None), cast(Any, None), None,
            cast(Any, None), {"signal": cast(Any, adapter)}, {}, None,
        )),
        agent, cast(Any, None), cast(Any, claims), AsyncMock(spec=ActEnvelope),
        cast(Any, None), lambda: datetime.now(UTC), cast(Any, None), zone=HONG_KONG,
    )
    now = datetime.now(UTC)
    claim = ProactiveClaim(
        DueIntention("generated-unit", "generated-intention", "generated-occurrence",
                     now, None, "generated-person"),
        now,
    )

    with pytest.raises(TimeoutError):
        await fire.run(claim, ConversationTarget("signal", "generated-room", "group"))

    assert adapter.started
    assert claims.settlements == 0


async def test_unreadable_owed_words_leave_the_occurrence_to_be_tried_again() -> None:
    recheck, acts = AsyncMock(), AsyncMock(spec=ActEnvelope)
    recheck.recheck.return_value.status = "deliver"
    recheck.owes_words.side_effect = RuntimeError("generated failure")
    authority = ActAuthority("generated-unit", intention="generated-intention")
    admission = _ReplyAdmission(
        recheck, acts, authority, ConversationTarget("signal", "generated-room", "group"),
        lambda: datetime.now(UTC), "generated-occurrence", AsyncMock(return_value="open"),
    )
    with act_event("generated-pass", authority):
        assert await admission.allowed()
        mark_social_act()
        assert [await admission.allowed(), await admission.allowed()] == [False, False]
    acts.record_silence.assert_awaited_once_with(
        authority, reason=RECHECK_UNAVAILABLE, recheck_reason="read_failed")
