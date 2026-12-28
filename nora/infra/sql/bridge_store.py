"""Persist bridge work with stable source identity and event aliases so key rotation and replay
cannot duplicate an event.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import line_change
from nora.domain.lineage import PORTAL, room_key
from nora.domain.turn_step import TurnStep
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.changes import publish
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.work_nudges import nudge_after_commit

from .schema import (
    BRIDGE_ACTION,
    BRIDGE_EVENT,
    BRIDGE_EVENT_ALIAS,
    BRIDGE_WORK,
    MEDIA_OBJECTS,
    ROOM_HOLD,
)

log = logging.getLogger("nora.infra.sql.bridge_store")

WORK_KINDS = frozenset({
    "ingest", "stimulus", "turn",
    "receipt",
})

#: SQLSTATE classes that condemn the data: data exception, program limit exceeded.
_DATA_REFUSED = frozenset({"22", "54"})
WORK_TERMINAL = frozenset({"done", "intentional_skip", "failed_retained",
                           "uncertain", "cancelled"})
#: Named positively so the claim reads the state index, never the finished history.
WORK_UNFINISHED = ("pending", "running", "retryable_failure")
EVENT_TERMINAL = frozenset({"done", "intentional_skip", "failed_retained",
                            "uncertain"})


class EventSourceConflictError(LookupError):
    """An event id already held for a different source; `event_ref` names the held event."""

    def __init__(self, event_ref: str) -> None:
        super().__init__("event id held for another source")
        self.event_ref = event_ref


#: The retained work that keeps a queue entry which was set aside.
_SET_ASIDE = sa.and_(
    BRIDGE_WORK.c.state == "failed_retained", BRIDGE_WORK.c.event_id.is_(None),
    BRIDGE_WORK.c.result.has_key("set_aside"))


@dataclass(frozen=True)
class BridgeWork:
    id: int
    event_id: str | None
    kind: str
    ordinal: int
    platform: str
    account_key: str
    conversation_id: str
    generation: int
    attempts: int
    payload: dict[str, Any]
    result: dict[str, Any] | None = None


def _work(row: sa.RowMapping | dict[str, Any]) -> BridgeWork:
    return BridgeWork(
        id=row["id"], event_id=row["event_id"], kind=row["kind"],
        ordinal=row["ordinal"], platform=row["platform"],
        account_key=row["account_key"], conversation_id=row["conversation_id"],
        generation=row["generation"], attempts=row["attempts"],
        payload=dict(row["payload"]),
        result=dict(row["result"]) if row["result"] else None,
    )


def refused_data(error: sa.exc.DBAPIError) -> str | None:
    """The SQLSTATE with which the store or its driver refused the data itself, or None when the
    error says nothing of it, as when the store is away."""
    state = getattr(error.orig, "sqlstate", None)
    return state if state is not None and state[:2] in _DATA_REFUSED else None


def request_hash(request: dict[str, Any]) -> str:
    """Canonical request identity — the reservation-equality check that makes a
    replayed operation idempotent and a mutated one a conflict."""
    return hashlib.sha256(
        json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def _tell_of_turns(conn: AsyncConnection, *changed: Mapping[Any, Any]) -> None:
    """Tell each portal turn's person, as a new line does, that where its answer stands changed."""
    for holder in {row["conversation_id"] for row in changed
                   if row["kind"] == "turn" and row["platform"] == PORTAL}:
        await publish(conn, line_change(holder))


def _nudge_room(conn: AsyncConnection, row: Mapping[Any, Any]) -> None:
    """Have the room's work looked at once this commits, at the row's own due time if it has one."""
    nudge_after_commit(conn, WorkKind.ROOM, room_key(row["platform"], row["conversation_id"]),
                       row.get("due_at"))


def _first_in_line() -> sa.ColumnElement[bool]:
    # Arrivals of one conversation are taken in order: a later one waits, unclaimed and with no
    # attempt spent, until every earlier one has ended. A portal room's turns are its arrivals: no
    # ingest row stands before them.
    work, earlier = BRIDGE_WORK.c, sa.alias(BRIDGE_WORK, name="earlier_work").c
    return ~sa.exists(sa.select(sa.literal(1)).where(
        sa.or_(work.kind == "ingest", work.platform == PORTAL),
        earlier.kind == work.kind, earlier.platform == work.platform,
        earlier.account_key == work.account_key,
        earlier.conversation_id == work.conversation_id,
        earlier.id < work.id, earlier.state.in_(WORK_UNFINISHED),
    ))


class SqlBridgeStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    # ---- events ---------------------------------------------------------

    async def register_event(
        self, conn: AsyncConnection, *, event_id: str, platform: str,
        account_key: str, source_key: str, source_digest: str, kind: str,
        stream: str, stream_id: str, conversation_id: str,
        conversation_type: str, sender_id: str, received_ms: int,
        queued_ms: int, time_quality: str, payload: dict[str, Any],
        admission_rev: int | None,
    ) -> tuple[str, bool]:
        """Check the id first, then the source digest because key rotation can give an
        existing event a new alias. Register both within the caller's transaction. An id held
        for another source raises `EventSourceConflictError` before anything is written."""
        alias = await conn.execute(sa.select(BRIDGE_EVENT_ALIAS.c.event_ref).where(
            BRIDGE_EVENT_ALIAS.c.event_id == event_id))
        ref = alias.scalar_one_or_none()
        held = (await conn.execute(sa.select(BRIDGE_EVENT.c.source_digest).where(
            BRIDGE_EVENT.c.id == (ref or event_id)))).scalar_one_or_none()
        if held is not None and held != source_digest:
            raise EventSourceConflictError(ref or event_id)
        if ref is not None:
            return ref, False
        stmt = pg_insert(BRIDGE_EVENT).values(
            id=event_id, platform=platform, account_key=account_key,
            source_key=source_key, source_digest=source_digest, kind=kind,
            stream=stream, stream_id=stream_id, conversation_id=conversation_id,
            conversation_type=conversation_type, sender_id=sender_id,
            received_ms=received_ms, queued_ms=queued_ms,
            time_quality=time_quality, payload=payload,
            admission_rev=admission_rev,
        ).on_conflict_do_nothing(
            constraint="uq_bridge_event_source")
        await conn.execute(stmt)
        row = await conn.execute(
            sa.select(BRIDGE_EVENT.c.id).where(
                BRIDGE_EVENT.c.platform == platform,
                BRIDGE_EVENT.c.account_key == account_key,
                BRIDGE_EVENT.c.source_digest == source_digest))
        existing = row.scalar_one()
        if existing != event_id:
            # A different alias of the same canonical source (key rotation) —
            # map the new alias to the original id.
            await conn.execute(pg_insert(BRIDGE_EVENT_ALIAS).values(
                event_id=event_id, event_ref=existing).on_conflict_do_nothing())
            return existing, False
        return existing, True

    @staticmethod
    async def _event_ref(conn: AsyncConnection, alias: str) -> str | None:
        """The canonical id an alias names: itself when it is the first-seen id."""
        found = await conn.execute(sa.select(BRIDGE_EVENT_ALIAS.c.event_ref).where(
            BRIDGE_EVENT_ALIAS.c.event_id == alias).union_all(
            sa.select(BRIDGE_EVENT.c.id).where(BRIDGE_EVENT.c.id == alias)))
        return found.scalars().first()

    async def event_by_alias(self, alias: str) -> sa.RowMapping | None:
        """The recorded event either of its ids names, or None."""
        async with self._engine.connect() as conn:
            ref = await self._event_ref(conn, alias)
            if ref is None:
                return None
            row = await conn.execute(sa.select(BRIDGE_EVENT).where(BRIDGE_EVENT.c.id == ref))
            return row.mappings().one_or_none()

    async def set_event_state(self, conn: AsyncConnection, event_id: str,
                              state: str, *, reason: str | None = None,
                              tag_id: str | None = None,
                              admission: dict[str, Any] | None = None) -> None:
        if state not in EVENT_TERMINAL | {"open"}:
            raise ValueError(f"bad event state {state!r}")
        values: dict[str, Any] = {"state": state,
                                  "updated_at": sql_clock(conn, sa.func.now())}
        if reason is not None:
            values["outcome_reason"] = reason
        if tag_id is not None:
            values["tag_id"] = tag_id
        if admission is not None:
            values["admission"] = admission
        await conn.execute(sa.update(BRIDGE_EVENT).where(
            BRIDGE_EVENT.c.id == event_id).values(**values))

    async def patch_event(
        self, conn: AsyncConnection, event_id: str, patch: dict[str, Any],
    ) -> None:
        await conn.execute(sa.update(BRIDGE_EVENT).where(BRIDGE_EVENT.c.id == event_id).values(
            payload=BRIDGE_EVENT.c.payload.concat(sa.cast(patch, pg.JSONB)),
            updated_at=sql_clock(conn, sa.func.now()),
        ))

    async def event(self, event_id: str) -> sa.RowMapping | None:
        async with self._engine.connect() as conn:
            row = await conn.execute(sa.select(BRIDGE_EVENT).where(
                BRIDGE_EVENT.c.id == event_id))
            return row.mappings().one_or_none()

    async def unfinished_sources(self, *, platform: str, account_key: str) -> frozenset[str]:
        """The digests of the arrivals of an account whose recording is not over."""
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(sa.select(BRIDGE_EVENT.c.source_digest).where(
                BRIDGE_EVENT.c.platform == platform, BRIDGE_EVENT.c.account_key == account_key,
                ~BRIDGE_EVENT.c.state.in_(tuple(EVENT_TERMINAL)))))

    async def arrivals(self) -> frozenset[tuple[str, str]]:
        """The platform and source digest of every arrival Nora has a record of."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(BRIDGE_EVENT.c.platform, BRIDGE_EVENT.c.source_digest))
            return frozenset((platform, digest) for platform, digest in rows)

    async def arrivals_with_files(
        self,
    ) -> list[tuple[str, list[dict[str, Any]], list[dict[str, Any]], str]]:
        """Of each arrival with files: its platform, what its bridge said of them in the message and
        beside it, and the words it was recorded with; empty where it was not recorded."""
        payload = BRIDGE_EVENT.c.payload
        inside, outside = ("envelope", "message", "media"), ("envelope", "attachments")
        words = BRIDGE_EVENT.c.payload[("handoff", "message", "body")].astext
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(
                BRIDGE_EVENT.c.platform, payload[inside], payload[outside], words).where(sa.or_(
                    payload[(*inside, "0")].is_not(None), payload[(*outside, "0")].is_not(None))))
            return [(platform, media or [], others or [], body or "")
                    for platform, media, others, body in rows]

    async def stored_files(self) -> frozenset[str]:
        """The digest of every file Nora ever took a note of storing."""
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(sa.select(MEDIA_OBJECTS.c.sha256)))

    async def event_open_work(self, conn: AsyncConnection,
                              event_id: str) -> list[BridgeWork]:
        rows = await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.event_id == event_id,
            ~BRIDGE_WORK.c.state.in_(tuple(WORK_TERMINAL))).order_by(BRIDGE_WORK.c.ordinal))
        return [_work(r) for r in rows.mappings()]

    # ---- work obligations -----------------------------------------------

    async def enqueue_work(
        self, conn: AsyncConnection, *, event_id: str | None, kind: str,
        ordinal: int, platform: str, account_key: str, conversation_id: str,
        payload: dict[str, Any], due_at: Any | None = None,
    ) -> None:
        """Persist an obligation inside the caller's transaction — the call
        that makes an intent durable BEFORE any detached execution can be
        lost by a deploy."""
        if kind not in WORK_KINDS:
            raise ValueError(f"unknown work kind {kind!r}")
        values: dict[str, Any] = {
            "event_id": event_id, "kind": kind, "ordinal": ordinal,
            "platform": platform, "account_key": account_key,
            "conversation_id": conversation_id, "payload": payload,
        }
        if due_at is not None:
            values["due_at"] = due_at
        await conn.execute(pg_insert(BRIDGE_WORK).values(
            **values).on_conflict_do_nothing(constraint="uq_bridge_work_obligation"))
        _nudge_room(conn, values)

    async def retain_obligation(
        self, conn: AsyncConnection, *, event_id: str | None, kind: str,
        ordinal: int, platform: str, account_key: str, conversation_id: str,
        payload: dict[str, Any], result: dict[str, Any] | None = None,
    ) -> None:
        """Record terminal failures directly as retained work because no retry remains but
        operators still need the evidence.
        """
        if kind not in WORK_KINDS:
            raise ValueError(f"unknown work kind {kind!r}")
        await conn.execute(pg_insert(BRIDGE_WORK).values(
            event_id=event_id, kind=kind, ordinal=ordinal,
            platform=platform, account_key=account_key,
            conversation_id=conversation_id, payload=payload,
            state="failed_retained", result=result or {},
            completed_at=sql_clock(conn, sa.func.now()),
        ).on_conflict_do_nothing(constraint="uq_bridge_work_obligation"))

    async def set_aside_entry(
        self, *, platform: str, account_key: str, stream: str, stream_id: str,
        fields: Mapping[bytes, bytes], reason: str, error: str,
    ) -> None:
        """Keep, once, a queue entry that cannot be registered: its bytes in base64, as neither
        text nor JSONB holds every byte, on retained work that names no event."""
        place = {"stream": stream, "stream_id": stream_id}
        kept = [[base64.b64encode(part).decode() for part in field] for field in fields.items()]
        async with self._engine.begin() as conn:
            if not await conn.scalar(sa.select(sa.exists().where(
                    _SET_ASIDE, BRIDGE_WORK.c.payload.contains(place)))):
                await self.retain_obligation(
                    conn, event_id=None, kind="ingest", ordinal=0, platform=platform,
                    account_key=account_key, conversation_id="",
                    payload={**place, "fields": kept},
                    result={"set_aside": reason, "error": error})

    async def set_aside_report(self) -> dict[str, tuple[int, float]]:
        """Per platform, how many queue entries are set aside and the oldest's age in seconds."""
        age = sa.func.extract("epoch", sa.func.now() - sa.func.min(BRIDGE_WORK.c.created_at))
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(
                BRIDGE_WORK.c.platform, sa.func.count(), age,
            ).where(_SET_ASIDE).group_by(BRIDGE_WORK.c.platform))
            return {platform: (count, float(oldest)) for platform, count, oldest in rows}

    async def claim_next(self, *, owner: str, lease_seconds: int = 300,
                         platform: str | None = None,
                         conversation_id: str | None = None,
                         kinds: frozenset[str] | tuple[str, ...] | None = None,
                         platforms: frozenset[str] | None = None,
                         portal: bool | None = None,
                         ) -> BridgeWork | None:
        """Claim the earliest unlocked due work, of the portal alone or without it as `portal`
        says. Carry its generation through completions and actions because a reclaimed lease
        invalidates its prior owner."""
        cond = [BRIDGE_WORK.c.state.in_(("pending", "retryable_failure")),
                BRIDGE_WORK.c.due_at <= sa.func.now(), _first_in_line()]
        if platforms is not None:
            # Only LIVE platforms' rows (platform-liveness.md): a degraded
            # platform's work waits, pending, for its promotion.
            cond += [BRIDGE_WORK.c.platform.in_(tuple(sorted(platforms)))]
        if portal is not None:
            cond += [(BRIDGE_WORK.c.platform == PORTAL) if portal
                     else (BRIDGE_WORK.c.platform != PORTAL)]
        if platform is not None:
            cond += [BRIDGE_WORK.c.platform == platform]
        if conversation_id is not None:
            cond += [BRIDGE_WORK.c.conversation_id == conversation_id]
        if kinds is not None:
            cond += [BRIDGE_WORK.c.kind.in_(tuple(kinds))]
        async with self._engine.begin() as conn:
            row = (await conn.execute(
                sa.select(BRIDGE_WORK).where(*cond)
                .order_by(BRIDGE_WORK.c.id)
                .limit(1).with_for_update(skip_locked=True))).mappings().one_or_none()
            if row is None:
                return None
            new_generation = row["generation"] + 1
            await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == row["id"]).values(
                state="running", generation=new_generation,
                attempts=BRIDGE_WORK.c.attempts + 1, lease_owner=owner,
                leased_until=sa.func.now() + sa.text(
                    f"interval '{int(lease_seconds)} seconds'"),
                updated_at=sql_clock(conn, sa.func.now())))
            await _tell_of_turns(conn, row)
            return _work({**row, "generation": new_generation})

    async def next_due(self, platform: str, conversation_id: str) -> datetime | None:
        """When the room's next unfinished work can be taken: when it is due, or, taken already,
        once its lease and the room's hold have run out. None when nothing is unfinished."""
        work = BRIDGE_WORK.c
        held = sa.select(ROOM_HOLD.c.held_until).where(
            ROOM_HOLD.c.room == room_key(platform, conversation_id)).scalar_subquery()
        free = sa.case((work.state == "running", sa.func.greatest(work.leased_until, held)),
                       else_=work.due_at)
        async with self._engine.connect() as conn:
            due: datetime | None = await conn.scalar(sa.select(sa.func.min(free)).where(
                work.platform == platform, work.conversation_id == conversation_id,
                work.state.in_(WORK_UNFINISHED), _first_in_line()))
            return due

    async def repark_work(self, work_id: int, *, generation: int,
                          seconds: float | None, waiting_for: str | None = None) -> None:
        """Advance the generation so stale attempts cannot finish. Waiting is not failing: with
        `seconds=None` (half the row's age, 1 to 60 s) or a `waiting_for`, which the row keeps for
        its next claim, the claim's attempt is handed back."""
        async with self._engine.begin() as conn:
            parked = await conn.execute(sa.text(
                "UPDATE bridge_work SET state='pending',"
                " generation = generation + 1,"
                " attempts = attempts - CAST(:waiting AS int),"
                " due_at = now() + make_interval(secs => coalesce(CAST(:s AS float8),"
                "  least(60, greatest(1, extract(epoch FROM now() - created_at) / 2)))),"
                " lease_owner=NULL, leased_until=NULL,"
                " result = CASE WHEN CAST(:waiting_for AS text) IS NULL THEN result"
                "  ELSE coalesce(result, '{}'::jsonb)"
                "   || jsonb_build_object('waiting_for', CAST(:waiting_for AS text)) END,"
                " updated_at = coalesce(CAST(:observed_at AS timestamptz), now())"
                " WHERE id = :id AND generation = :g"
                " AND state = 'running' RETURNING kind, platform, conversation_id, due_at"),
                {"s": seconds, "id": work_id, "g": generation,
                 "waiting": int(seconds is None or waiting_for is not None),
                 "waiting_for": waiting_for,
                 "observed_at": sql_clock(conn, None)})
            rows = parked.mappings().all()
            await _tell_of_turns(conn, *rows)
            for row in rows:
                _nudge_room(conn, row)

    async def finish_work(self, conn: AsyncConnection, work_id: int, *,
                          generation: int, state: str,
                          result: dict[str, Any] | None = None,
                          again_in: float | None = None) -> bool:
        """Fenced completion — a stale generation writes nothing and answers
        False so the caller knows ownership was lost rather than completed.
        `again_in`: seconds until a retry is due."""
        # "retryable_failure" is a named non-terminal state (claimable again
        # after `due_at`), "pending" the plain re-park; both leave
        # `completed_at` unset, which is what non-terminal means on the row.
        if state not in WORK_TERMINAL | {"pending", "retryable_failure"}:
            raise ValueError(f"bad work state {state!r}")
        # `result` MERGES into the existing JSONB — a persisted admission
        # verdict or an earlier failure's record must survive the final
        # disposition write, not be clobbered by it.
        res = await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work_id,
            BRIDGE_WORK.c.generation == generation).values(
            state=state,
            **({} if again_in is None else
               {"due_at": sa.func.now() + sa.func.make_interval(0, 0, 0, 0, 0, 0, again_in)}),
            result=sa.func.coalesce(BRIDGE_WORK.c.result, sa.cast({}, pg.JSONB))
            .concat(sa.cast(result or {}, pg.JSONB)),
            lease_owner=None, leased_until=None,
            updated_at=sql_clock(conn, sa.func.now()),
            completed_at=sql_clock(conn, sa.func.now()) if state in WORK_TERMINAL else None)
            .returning(BRIDGE_WORK.c.kind, BRIDGE_WORK.c.platform, BRIDGE_WORK.c.conversation_id,
                       BRIDGE_WORK.c.due_at))
        ended = res.mappings().one_or_none()
        if ended is None:
            return False
        await _tell_of_turns(conn, ended)
        # A retry is due again, and an ended arrival lets the room's next one be taken.
        _nudge_room(conn, ended if again_in is not None else {**ended, "due_at": None})
        return True

    async def record_admission(self, conn: AsyncConnection, work_id: int, *,
                               generation: int, admission: dict[str, Any]) -> bool:
        """Persist the admission verdict on the turn row — a recovered tag
        reuses it instead of re-running debounce against itself. It is written before the turn
        does anything, so the turn is owed again until `set_owed_again` says otherwise."""
        res = await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work_id,
            BRIDGE_WORK.c.generation == generation).values(
            result=sa.func.coalesce(BRIDGE_WORK.c.result, sa.cast({}, pg.JSONB))
            .concat(sa.cast({"admission": admission, "owed_again": True}, pg.JSONB)),
            updated_at=sql_clock(conn, sa.func.now())))
        return res.rowcount == 1

    async def set_owed_again(self, work_id: int, *, generation: int, owed: bool) -> bool:
        """Keep on the turn's row whether its next run finds nothing of it but a progress mark.
        False, and nothing written, where another has taken the turn over."""
        async with self._engine.begin() as conn:
            written = await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == work_id, BRIDGE_WORK.c.generation == generation,
                BRIDGE_WORK.c.state == "running").values(
                result=sa.func.coalesce(BRIDGE_WORK.c.result, sa.cast({}, pg.JSONB))
                .concat(sa.cast({"owed_again": owed}, pg.JSONB))))
            return written.rowcount == 1

    async def record_step(self, work_id: int, generation: int, step: TurnStep | None) -> bool:
        """Keep the step of the run that holds this turn, and tell its person. False, and nothing
        written, once that run has ended or another has taken over."""
        work = BRIDGE_WORK.c
        async with self._engine.begin() as conn:
            held = await conn.execute(sa.update(BRIDGE_WORK).where(
                work.id == work_id, work.generation == generation, work.state == "running").values(
                result=sa.func.coalesce(work.result, sa.cast({}, pg.JSONB)).concat(
                    sa.cast({"step": {"at": step, "generation": generation}}, pg.JSONB)))
                .returning(work.kind, work.platform, work.conversation_id))
            told = held.mappings().all()
            await _tell_of_turns(conn, *told)
            return bool(told)

    async def nonterminal_work(self, *, limit: int = 500) -> list[BridgeWork]:
        """Boot-scan + sweep source: work a dead owner left non-terminal.
        `running` rows whose lease expired are re-claimable."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(BRIDGE_WORK).where(
                ~BRIDGE_WORK.c.state.in_(tuple(WORK_TERMINAL))).order_by(
                BRIDGE_WORK.c.id).limit(limit))
            return [_work(r) for r in rows.mappings()]

    async def expire_leases(self) -> int:
        """Require both lease expiry and no live hold on the room because delayed heartbeats
        can make an active turn look dead.
        """
        async with self._engine.begin() as conn:
            res = await conn.execute(sa.text(
                "UPDATE bridge_work SET state='pending',"
                " generation = generation + 1,"
                " lease_owner=NULL, leased_until=NULL,"
                " updated_at = coalesce(CAST(:observed_at AS timestamptz), now())"
                " WHERE state='running' AND leased_until < now()"
                " AND NOT EXISTS ("
                "   SELECT 1 FROM room_hold h"
                "   WHERE h.room = bridge_work.platform || ':' || bridge_work.conversation_id"
                "     AND h.held_until >= now()"
                " ) RETURNING kind, platform, conversation_id"),
                {"observed_at": sql_clock(conn, None)})
            expired = res.mappings().all()
            await _tell_of_turns(conn, *expired)
            for row in expired:
                _nudge_room(conn, row)
            return len(expired)

    async def renew_lease(self, work_id: int, *, generation: int,
                          owner: str, lease_seconds: int) -> bool:
        """Extend a live lease for its current owner only. False means ownership is lost and
        must not be revived by a late heartbeat.
        """
        async with self._engine.begin() as conn:
            res = await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == work_id,
                BRIDGE_WORK.c.generation == generation,
                BRIDGE_WORK.c.lease_owner == owner,
                BRIDGE_WORK.c.state == "running",
                BRIDGE_WORK.c.leased_until > sa.func.now()).values(
                leased_until=sa.func.now() + sa.text(
                    f"interval '{int(lease_seconds)} seconds'"),
                updated_at=sql_clock(conn, sa.func.now())))
        return res.rowcount == 1

    # ---- actions (bridge-side writes, app-side reads) ---------------------

    async def reserve_action(
        self, conn: AsyncConnection, *, action_id: str, platform: str,
        account_key: str, owner_kind: str, owner_id: str,
        owner_generation: int | None, op: str, request: dict[str, Any],
        message_id: int | None = None,
        request_stored: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Grant execution only on the atomic prepared-to-started transition because separate
        reads can admit two executors. Hash what is stored: an OTP send's text is redacted from
        both, or the hash would give its code back. One challenge has one code and one send."""
        stored = request if request_stored is None else request_stored
        digest = request_hash(stored)
        await conn.execute(pg_insert(BRIDGE_ACTION).values(
            action_id=action_id, platform=platform, account_key=account_key,
            owner_kind=owner_kind, owner_id=owner_id,
            owner_generation=owner_generation, op=op,
            request=stored, request_hash=digest, message_id=message_id,
        ).on_conflict_do_nothing())
        # The reservation IS the start: immutable binding fields ride the CAS
        # predicate so a stale owner or a different account/op/request can
        # never take a prepared row the first caller still owns.
        taken = (await conn.execute(sa.update(BRIDGE_ACTION).where(
            BRIDGE_ACTION.c.action_id == action_id,
            BRIDGE_ACTION.c.state == "prepared",
            BRIDGE_ACTION.c.request_hash == digest,
            BRIDGE_ACTION.c.platform == platform,
            BRIDGE_ACTION.c.account_key == account_key,
            BRIDGE_ACTION.c.owner_kind == owner_kind,
            BRIDGE_ACTION.c.owner_id == owner_id,
            BRIDGE_ACTION.c.owner_generation == owner_generation,
            BRIDGE_ACTION.c.op == op,
        ).values(state="started", started_at=sql_clock(conn, sa.func.now())))).rowcount
        if taken == 1:
            return "execute", None
        row = (await conn.execute(sa.select(BRIDGE_ACTION).where(
            BRIDGE_ACTION.c.action_id == action_id))).mappings().one()
        if (row["request_hash"] == digest and row["owner_kind"] == owner_kind
                and row["owner_id"] == owner_id):
            return "replay", dict(row)
        return "conflict", dict(row)

    async def settled_action(
        self, conn: AsyncConnection, *, action_id: str, platform: str, account_key: str,
        owner_kind: str, owner_id: str, request: dict[str, Any],
    ) -> dict[str, Any] | None:
        """The row of this very action when it was begun before, so a repeat changes nothing."""
        row = (await conn.execute(sa.select(BRIDGE_ACTION).where(
            BRIDGE_ACTION.c.action_id == action_id, BRIDGE_ACTION.c.state != "prepared",
            BRIDGE_ACTION.c.platform == platform, BRIDGE_ACTION.c.account_key == account_key,
            BRIDGE_ACTION.c.owner_kind == owner_kind, BRIDGE_ACTION.c.owner_id == owner_id,
            BRIDGE_ACTION.c.request_hash == request_hash(request)))).mappings().one_or_none()
        return None if row is None else dict(row)

    async def action_state(self, conn: AsyncConnection, action_id: str,
                           state: str, *, expected: str | None = "started",
                           platform_ref: str | None = None,
                           platform_ms: int | None = None,
                           error: dict[str, Any] | None = None,
                           platform_refs: list[str] | None = None) -> str:
        """Terminal CAS: moves `expected → state` in one update. An already-
        terminal row is never overwritten — its persisted state wins and is
        returned, so a late/duplicate completion cannot rewrite the outcome."""
        if state not in {"started", "confirmed", "rejected", "uncertain"}:
            raise ValueError(f"bad action state {state!r}")
        pred = BRIDGE_ACTION.c.action_id == action_id
        if expected is not None:
            pred &= BRIDGE_ACTION.c.state == expected
        res = await conn.execute(sa.update(BRIDGE_ACTION).where(pred).values(
            state=state, platform_ref=platform_ref, platform_ms=platform_ms,
            platform_refs=platform_refs,
            error=error, started_at=sa.func.coalesce(
                BRIDGE_ACTION.c.started_at, sql_clock(conn, sa.func.now())),
            completed_at=sql_clock(conn, sa.func.now()) if state != "started" else None))
        if res.rowcount:
            return state
        row = (await conn.execute(sa.select(BRIDGE_ACTION.c.state).where(
            BRIDGE_ACTION.c.action_id == action_id))).one_or_none()
        if row is None:
            raise LookupError(action_id)
        current: str = row[0]
        return current

    async def action(self, action_id: str) -> dict[str, Any] | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(BRIDGE_ACTION).where(
                BRIDGE_ACTION.c.action_id == action_id))).mappings().one_or_none()
            return dict(row) if row else None

    async def owner_actions(self, owner_kind: str,
                            owner_id: str) -> list[dict[str, Any]]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(BRIDGE_ACTION).where(
                BRIDGE_ACTION.c.owner_kind == owner_kind,
                BRIDGE_ACTION.c.owner_id == owner_id))
            return [dict(r) for r in rows.mappings()]

    async def vote_count(self, platform: str, account_key: str, poll: str) -> int:
        """Votes this account has started on one poll, the one being cast included."""
        async with self._engine.connect() as conn:
            return int((await conn.execute(sa.select(sa.func.count()).where(
                BRIDGE_ACTION.c.platform == platform,
                BRIDGE_ACTION.c.account_key == account_key,
                BRIDGE_ACTION.c.op == "vote",
                BRIDGE_ACTION.c.request["poll"].astext == poll,
                BRIDGE_ACTION.c.state.in_(("started", "confirmed", "uncertain"))))).scalar_one())

    async def work_generation(self, conn: AsyncConnection,
                              work_id: str) -> int | None:
        row = (await conn.execute(sa.select(BRIDGE_WORK.c.generation).where(
            BRIDGE_WORK.c.id == int(work_id)))).one_or_none()
        return row[0] if row else None

    # ---- advisory locks --------------------------------------------------

    @asynccontextmanager
    async def advisory_lock(self, namespace: str, *key_parts: str
                            ) -> AsyncIterator[bool]:
        """`pg_try_advisory_lock` scoped to a held connection. Yields whether
        the lock was taken; the caller decides what 'not taken' means."""
        conn = await self._engine.connect()
        try:
            acquired = (await conn.execute(sa.text(
                "SELECT pg_try_advisory_lock("
                "hashtext(:ns), hashtext(:k))"),
                {"ns": namespace, "k": ":".join(key_parts)})).scalar_one()
            try:
                yield bool(acquired)
            finally:
                # Unlock even on exceptions because session locks survive pool return and would
                # block every later claim.
                if acquired:
                    await conn.execute(sa.text(
                        "SELECT pg_advisory_unlock("
                        "hashtext(:ns), hashtext(:k))"),
                        {"ns": namespace, "k": ":".join(key_parts)})
        finally:
            await conn.close()
