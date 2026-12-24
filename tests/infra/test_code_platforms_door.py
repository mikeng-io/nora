"""Where the public door offers a sign-in code, and where it takes the request for one, by what
Nora last recorded of each platform (docs/design/web/sign-in.md#a-sign-in-code)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_routes
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.domain.authentication import SessionBinding
from nora.domain.identity import Identifier
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.obs.metrics import Metrics
from nora.people import AccountSessions, CodeSignIn, FreshProof, OwnProofs
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.session_opener import FakeSessionOpener
from nora.testing.sign_in_codes import FakeSignInCodes
from nora.testing.statement_record import FakeStatementRecord
from tests.builders import override_config

ORIGIN = "https://portal.example"
KNOWN, STRANGER = "+15550101111", "+15550102222"
MINUTE = 60_000


@dataclass
class Door:
    client: Any
    engine: Any
    codes: FakeSignInCodes

    async def read(self, platform: str, outcome: str, *, minutes_ago: float) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [{
                "source": platform, "scope": "", "event": "poll", "outcome": outcome,
                "detail": "generated error text",
                "at_ms": int(time.time() * 1000 - minutes_ago * MINUTE)}])

    async def ways(self) -> tuple[list[str], bool]:
        response = await self.client.post(
            "/v1/sign-in/ways", json={}, headers={"Origin": ORIGIN})
        assert response.status == 200
        body = await response.json()
        return body["code_platforms"], body["codes_unavailable"]

    async def ask(self, platform: str, account: str) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(
            "/v1/sign-in/code", json={"platform": platform, "account": account},
            headers={"Origin": ORIGIN})
        return response.status, await response.json()


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, example_config: Any,
) -> AsyncIterator[Door]:
    engine = create_sql_engine(clean_pg_url)
    cfg = override_config(example_config, {
        "platforms.signal.enabled": True, "platforms.whatsapp.enabled": True})
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    codes = FakeSignInCodes({("signal", KNOWN): (
        Identifier("signal", "phone", KNOWN), SessionBinding("ada", "0", "acct-ada", "0"))})
    sign_in = CodeSignIn(
        codes=codes, opener=FakeSessionOpener(sessions),
        account_sessions=AccountSessions(bindings, FakeIdentityRegistry()),
        platforms=[name for name, platform in cfg.platforms if platform.enabled],
        well=RecordedHealth(recorded_parts(cfg), SqlHealthHistory(engine)).platforms_well,
        well_for_seconds=0)
    statements = FakeStatementRecord()
    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions), metrics=Metrics(),
        bindings=bindings, sessions=sessions, sign_in=sign_in, portal_origin=ORIGIN,
        proofs=OwnProofs(
            bindings=bindings, proofs=FakeProofAuthority(), statements=statements,
            sessions=sessions, portal_origin=ORIGIN, fresh_proof=FreshProof(
                bindings=bindings, sessions=sessions, statements=statements,
                window=timedelta(seconds=300))))
    try:
        yield Door(await aiohttp_client(app), engine, codes)
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("outcome", "minutes_ago", "offered"), [
    ("up", 0, True), ("stale", 0, True), ("up", 4, True), ("up", 6, False),
    ("down", 0, False), ("degraded", 0, False), ("unknown", 0, False),
], ids=["up", "quiet", "a-gap", "too-old", "down", "degraded", "unread"])
async def test_a_platform_is_offered_and_taken_only_on_a_good_reading_that_is_not_too_old(
    door: Door, outcome: str, minutes_ago: float, offered: bool,
) -> None:
    await door.read("whatsapp", "up", minutes_ago=0)
    await door.read("signal", "up", minutes_ago=10)
    await door.read("signal", outcome, minutes_ago=minutes_ago)
    assert await door.ways() == (["signal", "whatsapp"] if offered else ["whatsapp"], False)
    assert (await door.ask("signal", KNOWN))[0] == (202 if offered else 503)
    assert (await door.ask("whatsapp", KNOWN))[0] == 202


async def test_a_known_and_an_unknown_number_are_answered_alike_while_no_code_can_go_out(
    door: Door,
) -> None:
    await door.read("signal", "up", minutes_ago=1)
    status, body = await door.ask("signal", KNOWN)
    assert (status, set(body)) == (202, {"challenge_id"})
    assert len(door.codes.deliveries) == 1
    await door.read("signal", "down", minutes_ago=0)
    known, stranger = [await door.ask("signal", account) for account in (KNOWN, STRANGER)]
    assert known == stranger == (503, {"error": "unavailable"})
    assert len(door.codes.deliveries) == 1


async def test_a_record_that_is_empty_or_cannot_be_read_offers_no_code_and_says_so(
    door: Door,
) -> None:
    assert await door.ways() == ([], True)
    await door.read("signal", "up", minutes_ago=0)
    assert await door.ways() == (["signal"], False)
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE source_health RENAME TO source_health_away"))
    assert await door.ways() == ([], True)
    assert (await door.ask("signal", KNOWN))[0] == 503
