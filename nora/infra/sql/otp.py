"""Serialize code issuance and checking in PostgreSQL because competing callers cannot safely
decide redemption independently. Preserve append-only challenge, claim and attempt evidence. A
request is recorded without its code; the primary key of `otp_claim` lets one sender make it.
A unique partial index lets one right guess record ok; an advisory lock on the challenge id
serialises checks, so two wrong guesses at once cannot both count as the last.
"""

from __future__ import annotations

import hmac
import random
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.otp_account import CodeAccount, CodeAttempt, WaitingCode
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.schema import OTP_ATTEMPT, OTP_CHALLENGE, OTP_CLAIM
from nora.infra.sql.work_nudges import nudge_after_commit

#: The advisory lock one person's request takes while its caps are counted.
CAPS_LOCK = "otp_challenge:"
#: The advisory lock one challenge id's guesses take in turn, whether or not the id exists.
GUESS_LOCK = "otp_attempt:"
#: Compared with where there is no code; no guess hashes to it, and it would not count if it did.
_NO_CODE = "0" * 64


def _proof(raw: object) -> CodeAccount | None:
    return (None if raw is None else
            TypeAdapter(CodeAccount).validate_python(raw, extra="forbid"))


def _superseded() -> sa.ColumnElement[bool]:
    """A later request for the same person and purpose exists, with or without its code."""
    # The database's own insert time, not `issued_at`: two codes asked for within one tick of
    # the caller's clock must still be ordered, or neither would supersede the other.
    c, newer = OTP_CHALLENGE, OTP_CHALLENGE.alias("newer")
    return sa.exists().where(
        newer.c.person_id == c.c.person_id, newer.c.purpose == c.c.purpose,
        newer.c.recorded_at > c.c.recorded_at,
    )


class SqlOtpStore:
    """The `otp_challenge`, `otp_claim` and `otp_attempt` tables."""

    def __init__(self, engine: AsyncEngine, *, lock_timeout_ms: int = 2000) -> None:
        self._engine = engine
        self._lock_timeout = f"{lock_timeout_ms}ms"

    async def issue(
        self, *, challenge_id: uuid.UUID, person_id: str, purpose: str, platform: str,
        issued_at: datetime, expires_at: datetime, code_hash: str | None = None,
        account: CodeAccount | None = None, limits: Sequence[tuple[datetime, int]] = (),
    ) -> bool:
        """Record a request, without its code unless `code_hash` is given; it supersedes the
        person's earlier code. False, recording nothing, once a `(since, cap)` limit is reached:
        counted over every purpose, so a phone buzzes no more, under one lock per person."""
        c = OTP_CHALLENGE
        async with self._engine.begin() as conn:
            if limits:
                # A lock held too long raises instead of queueing every request behind it.
                await conn.execute(sa.select(sa.func.set_config(
                    "lock_timeout", self._lock_timeout, True)))
                await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(CAPS_LOCK + person_id, 0))))
            for since, cap in limits:
                issued = (await conn.execute(sa.select(sa.func.count()).select_from(c).where(
                    c.c.person_id == person_id, c.c.issued_at >= since))).scalar_one()
                if issued >= cap:
                    return False
            await conn.execute(sa.insert(c).values(
                challenge_id=challenge_id, person_id=person_id, purpose=purpose,
                platform=platform, code_hash=code_hash,
                account_proof=asdict(account) if account is not None else None,
                issued_at=issued_at, expires_at=expires_at,
            ))
            nudge_after_commit(conn, WorkKind.SIGN_IN_CODE, str(challenge_id))
        return True

    async def unclaimed(
        self, *, now: datetime, floor: timedelta, platforms: Sequence[str], limit: int,
    ) -> list[WaitingCode]:
        """Unsuperseded requests on `platforms` with more than `floor` left that no sender has
        claimed or closed, oldest first."""
        c = OTP_CHALLENGE
        stmt = (
            sa.select(c.c.challenge_id, c.c.person_id, c.c.purpose, c.c.platform,
                      c.c.account_proof, c.c.expires_at)
            .where(
                c.c.code_hash.is_(None), c.c.expires_at > now + floor,
                c.c.platform.in_(platforms),
                ~sa.exists().where(OTP_CLAIM.c.challenge_id == c.c.challenge_id),
                ~_superseded(),
            )
            .order_by(c.c.recorded_at).limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [WaitingCode(r.challenge_id, r.person_id, r.purpose, r.platform,
                            _proof(r.account_proof), r.expires_at) for r in rows]

    async def claim(
        self, *, challenge_id: uuid.UUID, code_hash: str | None, now: datetime,
    ) -> bool:
        """Record the hash of the code a sender made, or with None close the request without
        one, once: True for the one sender whose row went in, False when another decided it
        first or the request expired or was superseded."""
        c = OTP_CHALLENGE
        value = sa.null() if code_hash is None else sa.literal(code_hash, sa.Text)
        source = sa.select(c.c.challenge_id, value).where(
            c.c.challenge_id == challenge_id, c.c.code_hash.is_(None), c.c.expires_at > now,
            ~_superseded(),
        )
        stmt = (pg_insert(OTP_CLAIM).from_select(["challenge_id", "code_hash"], source)
                .on_conflict_do_nothing(index_elements=[OTP_CLAIM.c.challenge_id])
                .returning(OTP_CLAIM.c.challenge_id))
        async with self._engine.begin() as conn:
            return (await conn.execute(stmt)).one_or_none() is not None

    async def attempt(
        self, *, challenge_id: uuid.UUID, purpose: str, code_hash: str, now: datetime,
        max_attempts: int,
    ) -> str | None:
        receipt = await self.attempt_account(challenge_id=challenge_id, purpose=purpose,
            code_hash=code_hash, now=now, max_attempts=max_attempts)
        return receipt.person_id if receipt is not None else None

    async def attempt_account(
        self, *, challenge_id: uuid.UUID, purpose: str, code_hash: str, now: datetime,
        max_attempts: int,
    ) -> CodeAttempt | None:
        """Record both right and wrong attempts on live codes only. Return the person on success
        and None on every failure so callers cannot distinguish expired from unknown codes. Every
        id takes the same lock, statements and write, so the time does not tell them apart.
        """
        c, k, a = OTP_CHALLENGE, OTP_CLAIM, OTP_ATTEMPT
        async with self._engine.begin() as conn:
            # On the id, not on its row: guesses at an id that has none queue the same way.
            await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(f"{GUESS_LOCK}{challenge_id}", 0))))
            row = (await conn.execute(
                sa.select(c.c.person_id, c.c.purpose, c.c.expires_at, c.c.platform,
                          c.c.account_proof,
                          sa.func.coalesce(k.c.code_hash, c.c.code_hash).label("code_hash"),
                          _superseded().label("superseded"))
                .select_from(c.outerjoin(k, k.c.challenge_id == c.c.challenge_id))
                .where(c.c.challenge_id == challenge_id)
            )).one_or_none()
            spent, failed = (await conn.execute(
                sa.select(
                    sa.func.count().filter(a.c.ok),
                    sa.func.count().filter(sa.not_(a.c.ok)),
                ).where(a.c.challenge_id == challenge_id)
            )).one()
            # A code is good only for what it was asked for: an `adopt` code
            # does not sign anybody in. A request with no code yet has nothing
            # to guess, so a guess spends none of the attempts its code will have.
            live = (row is not None and row.purpose == purpose and row.expires_at > now
                    and row.code_hash is not None and not row.superseded
                    and not spent and failed < max_attempts)
            ok = hmac.compare_digest(
                row.code_hash if live and row is not None else _NO_CODE, code_hash) and live
            # Written for every id and taken back where there was nothing to guess: a commit
            # that writes nothing would be told by its speed. One taken back takes no number:
            # the sequence would not get it back, and anyone can guess at ids until it is used up.
            number = sa.case((sa.literal(live), sa.func.nextval("otp_attempt_id_seq")),
                             else_=sa.literal(-1 - random.getrandbits(31)))
            guess = await conn.begin_nested()
            result = await conn.execute(
                pg_insert(a)
                .values(id=number, challenge_id=challenge_id, ok=ok, attempted_at=now)
                .on_conflict_do_nothing(
                    index_elements=[a.c.challenge_id], index_where=a.c.ok,
                )
            )
            await (guess.commit() if live else guess.rollback())
        if row is None or not ok or not result.rowcount:
            return None
        return CodeAttempt(row.person_id, row.platform, _proof(row.account_proof))
