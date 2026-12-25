"""What becomes of the session a browser held when somebody signs in there again."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest

from nora.domain.authentication import PersonSession
from nora.people import ReplacedSessions
from nora.testing.session_authority import FakeSessionAuthority

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


def _authority(*sessions: tuple[str, str]) -> FakeSessionAuthority:
    authority = FakeSessionAuthority()
    for token, person in sessions:
        authority.mint(token, PersonSession(
            session_id=f"id-of-{token}", external_id=person, authenticated_at=NOW,
            expires_at=NOW + timedelta(days=30), methods=("code_recovery",), active=True))
    return authority


def _live(authority: FakeSessionAuthority) -> set[str]:
    return {token for token, session in authority.by_token.items() if session.active}


async def test_only_the_session_of_the_browser_ends_and_never_another_of_its_person() -> None:
    authority = _authority(("old", "alpha"), ("phone", "alpha"), ("other", "beta"))
    await ReplacedSessions(authority).end("old")
    assert _live(authority) == {"phone", "other"}
    # One that is over, or was never one, asks for nothing more.
    replaced = ReplacedSessions(authority, pauses=(0.0,))
    await replaced.end("old")
    await replaced.end("made-up")
    assert _live(authority) == {"phone", "other"} and not replaced._later


async def test_one_that_cannot_be_ended_now_spoils_nothing_and_is_ended_later() -> None:
    authority, slept = _authority(("old", "alpha")), []
    authority.down = True

    async def _sleep(seconds: float) -> None:
        slept.append(seconds)
        authority.down = len(slept) < 3

    replaced = ReplacedSessions(authority, pauses=(1.0, 2.0, 3.0, 4.0), sleep=_sleep)
    await replaced.end("old")
    assert _live(authority) == {"old"}
    await asyncio.gather(*replaced._later)
    assert (slept, _live(authority)) == ([1.0, 2.0, 3.0], set())


async def test_a_service_that_hangs_holds_a_sign_in_only_for_a_moment(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Hangs(FakeSessionAuthority):
        async def whoami(self, session_token: str):  # type: ignore[no-untyped-def]
            await asyncio.Event().wait()

    replaced = ReplacedSessions(_Hangs(), pauses=(60.0,), patience_seconds=0.01)
    with caplog.at_level(logging.DEBUG):
        await asyncio.wait_for(replaced.end("a-token-nobody-may-read"), timeout=5)
    waiting = tuple(replaced._later)
    await replaced.close()
    assert len(waiting) == 1 and waiting[0].cancelled()
    await replaced.end("a-token-nobody-may-read")
    assert not replaced._later  # a door that is going down starts nothing
    assert "a-token-nobody-may-read" not in caplog.text
