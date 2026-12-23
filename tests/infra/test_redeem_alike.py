"""Redeeming a sign-in code does the same work for every challenge id, so its time tells nobody
whether an account is registered: the statements, the lock and the commit are compared, never a
time. Generated placeholders, real Postgres."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.otp import GUESS_LOCK, SqlOtpStore
from nora.infra.sql.schema import OTP_ATTEMPT

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
RIGHT, WRONG = "a" * 64, "b" * 64
MOST = 3
KINDS = ("waiting for a guess", "unknown", "without a code", "expired", "superseded", "spent",
         "out of attempts", "for another purpose")


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    made = create_sql_engine(clean_pg_url)
    try:
        yield made
    finally:
        await made.dispose()


async def _guess(store: SqlOtpStore, challenge: uuid.UUID, code: str = WRONG) -> Any:
    return await store.attempt_account(
        challenge_id=challenge, purpose="sign_in", code_hash=code, now=NOW, max_attempts=MOST)


async def _challenge(store: SqlOtpStore, kind: str) -> uuid.UUID:
    challenge, person = uuid.uuid4(), f"person-{uuid.uuid4().hex[:8]}"
    if kind == "unknown":
        return challenge

    async def issue(challenge_id: uuid.UUID, code: str | None) -> None:
        asked = NOW - timedelta(minutes=9 if kind == "expired" else 1)
        assert await store.issue(
            challenge_id=challenge_id, person_id=person, platform="signal", code_hash=code,
            purpose="adopt" if kind == "for another purpose" else "sign_in",
            issued_at=asked, expires_at=asked + timedelta(minutes=5))

    await issue(challenge, None if kind == "without a code" else RIGHT)
    if kind == "superseded":
        await issue(uuid.uuid4(), RIGHT)
    if kind == "spent":
        assert await _guess(store, challenge, RIGHT) is not None
    if kind == "out of attempts":
        for _ in range(MOST):
            assert await _guess(store, challenge) is None
    return challenge


async def _attempts(engine: Any, challenge: uuid.UUID) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(OTP_ATTEMPT).where(
            OTP_ATTEMPT.c.challenge_id == challenge)))


async def _last_number(engine: Any) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.text("SELECT last_value FROM otp_attempt_id_seq")))


async def test_every_challenge_id_is_checked_by_the_same_statements_and_commit(
    engine: Any,
) -> None:
    store, ran = SqlOtpStore(engine), []
    made = {kind: await _challenge(store, kind) for kind in KINDS}
    before = {kind: await _attempts(engine, made[kind]) for kind in KINDS}
    numbers = await _last_number(engine)

    @sa.event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _ran(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        # Kept or not, the guess was written: the transaction has the same to commit.
        ended = re.match(r"(RELEASE|ROLLBACK TO) SAVEPOINT", statement)
        ran.append("END SAVEPOINT" if ended else re.sub(r"\s+", " ", statement))

    for name in ("commit", "rollback"):
        sa.event.listen(engine.sync_engine, name, lambda _conn, _name=name: ran.append(_name))

    did: dict[str, list[str]] = {}
    for kind in KINDS:
        ran.clear()
        assert await _guess(store, made[kind]) is None
        did[kind] = [step for step in ran if step != "rollback"]  # the pool's own, on return
    assert any("INSERT INTO otp_attempt" in step for step in did["unknown"])
    assert any("pg_advisory_xact_lock" in step for step in did["unknown"])
    assert [kind for kind in KINDS if did[kind] != did["unknown"]] == []

    # Only a guess at a live code counts, as before; no id leaves a row behind by being guessed.
    kept = {kind: await _attempts(engine, made[kind]) - before[kind] for kind in KINDS}
    assert kept == {kind: int(kind == "waiting for a guess") for kind in KINDS}
    # Anyone can guess at ids that do not exist; that may not use up the rows' numbers.
    assert await _last_number(engine) == numbers + 1


@pytest.mark.parametrize("kind", ["waiting for a guess", "unknown"])
async def test_guesses_at_one_id_take_turns_whether_or_not_it_exists(
    engine: Any, kind: str,
) -> None:
    store = SqlOtpStore(engine)
    challenge = await _challenge(store, kind)
    async with engine.connect() as holder, engine.connect() as watch:
        # An earlier guess at this id, not ended yet.
        await holder.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended(f"{GUESS_LOCK}{challenge}", 0))))
        guesses = [asyncio.ensure_future(_guess(store, challenge)) for _ in range(3)]
        # A guess at another id is not in this queue.
        assert await _guess(store, uuid.uuid4()) is None
        waiting = 0
        while waiting < len(guesses):
            assert not any(guess.done() for guess in guesses)
            waiting = int(await watch.scalar(sa.text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())")))
            await watch.rollback()
        await holder.rollback()
        assert await asyncio.gather(*guesses) == [None] * len(guesses)
