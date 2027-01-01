"""Mint graph readers from trusted entry points and hold their read snapshots."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime
from time import monotonic

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.first_account import PrivateChat
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_member import SqlMemberRead, member_read
from nora.memory.adapters.query_engine_member_scope import MemberAccess, member_scope
from nora.memory.adapters.query_engine_ranges import private_line_said
from nora.memory.adapters.query_engine_session import SqlGraphRead, _Audience
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.app.read_turns import ReadTurns
from nora.memory.domain.query_engine import (
    GraphReadBudget,
    GraphReadTime,
    ReadAuthority,
)
from nora.memory.domain.retrieval import (
    Meaning,
    QuerySearch,
    ReaderAuthority,
    ReadingRoom,
    RetrievalUnavailableError,
)

log = logging.getLogger("nora.memory.query_engine")

#: How long a query waits for the meaning of its words before it goes on without.
_MEANING_SECONDS = 3.0
_REQUIRED_TABLES = ("registry", "claim", "entity", "edge", "intention")
_bound_snapshot: ContextVar[tuple[asyncio.Task, AsyncConnection] | None] = ContextVar(
    "graph_read_snapshot", default=None,
)


class SqlGraphQueryEngine:
    def __init__(
        self,
        engine: AsyncEngine,
        access: IdentityAccess,
        lineage: LineagePolicy,
        *,
        viewer_access: MemberAccess | None = None,
        turns: ReadTurns | None = None,
        search: QuerySearch | None = None,
    ) -> None:
        self._search = search or QuerySearch()
        self._engine = engine
        self._turns = turns
        self._access = RetrievalAccess(access, lineage)
        self._viewer_access = viewer_access

    @asynccontextmanager
    async def request_snapshot(self) -> AsyncIterator[None]:
        task = asyncio.current_task()
        if task is None:
            raise RetrievalUnavailableError("snapshot_unavailable")
        started = monotonic()
        try:
            async with _read_snapshot(self._engine) as conn:
                token = _bound_snapshot.set((task, conn))
                try:
                    yield
                finally:
                    _bound_snapshot.reset(token)
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            cause = statement_failure("request_snapshot", exc, started)
            raise RetrievalUnavailableError(cause) from exc

    async def determine(self, room: ReadingRoom, as_of: datetime | None) -> ReaderAuthority:
        """The reader of a whole search, asked once inside its request snapshot, so that no row
        is newer than the answer that admits it. It serves reads of that snapshot alone."""
        if (snapshot := _held_snapshot(self._engine)) is None:
            raise RetrievalUnavailableError("request_snapshot_unavailable")
        return ReaderAuthority(
            room, *await self._access.authority(room, frozenset(), as_of), snapshot)

    @asynccontextmanager
    async def open_audience(
        self,
        room: ReadingRoom,
        concerns: frozenset[str],
        time: GraphReadTime,
        budget: GraphReadBudget,
        *,
        consume_request_snapshot: bool = False,
        held: ReaderAuthority | None = None,
    ) -> AsyncIterator[SqlGraphRead]:
        """An audience read. `held` is the reader as its search determined it, taken only inside
        the request snapshot it was asked in; otherwise the reader is determined here."""
        deadline = asyncio.get_running_loop().time() + budget.seconds
        started = monotonic()
        try:
            if held is not None:
                snapshot = _held_snapshot(self._engine)
                if snapshot is None or snapshot is not held.snapshot:
                    # Another snapshot could hold rows newer than the answer.
                    raise RetrievalUnavailableError("request_snapshot_unavailable")
                target, scope, dm_rooms = self._access.reuse(held, room, concerns, time.system_at)
            else:
                async with asyncio.timeout_at(deadline):
                    target, scope, dm_rooms = await self._access.authority(
                        room, concerns, time.system_at
                    )
            if target.room is None:
                raise RetrievalUnavailableError("reading_room_unavailable")
            aliases = (
                (scope.search_rooms or frozenset()) if scope.whole_unit else target.room.references
            )
            authority = _Audience(self._access.access, target, scope, dm_rooms, aliases, room)
            async with _read_snapshot(self._engine, consume_bound=consume_request_snapshot) as conn:
                session = SqlGraphRead(
                    conn, scope.unit, "audience", time, budget, deadline, authority
                )
                try:
                    yield session
                finally:
                    session.close()
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            cause = statement_failure("audience_snapshot", exc, started)
            raise RetrievalUnavailableError(cause) from exc

    async def _meaning(self, words: str | None) -> Meaning:
        """The vector of `words`; where it cannot be had in time, words alone find."""
        if words is None or self._search.embedder is None:
            return Meaning()
        try:
            async with asyncio.timeout(_MEANING_SECONDS):
                return Meaning(await self._search.embedder.embed_query(words))
        except Exception as exc:  # noqa: BLE001 — never log the words
            log.warning("graph query meaning not asked: error=%s", type(exc).__name__)
            return Meaning(asked=False)

    @asynccontextmanager
    async def open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget, *,
        outside: bool = False, words: str | None = None,
    ) -> AsyncIterator[SqlMemberRead]:
        """A read for one signed-in person; its authority is asked here, never passed in, and
        `outside` only narrows it to what may leave Nora. Its time begins with its turn, so waiting
        for the person's other reads costs it none. `words` are what it will search for."""
        turn = nullcontext() if self._turns is None else self._turns.of(viewer)
        async with turn, self._open_member(unit, viewer, time, budget, outside, words) as read:
            yield read

    @asynccontextmanager
    async def _open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget, outside: bool,
        words: str | None,
    ) -> AsyncIterator[SqlMemberRead]:
        if self._viewer_access is None or not unit or not viewer:
            raise RetrievalUnavailableError("member_authority_unavailable")
        deadline = asyncio.get_running_loop().time() + budget.seconds
        try:
            async with asyncio.timeout_at(deadline):
                scope, snapshot = await member_scope(
                    self._viewer_access, self._access, unit, viewer, outside=outside,
                )
            # Only for a unit the person is in, in their turn, and before the read holds anything
            # of the database; the wait for another service is none of the read's own time.
            since = asyncio.get_running_loop().time()
            meaning = await self._meaning(words if unit in snapshot.units else None)
            deadline += asyncio.get_running_loop().time() - since
            async with _read_snapshot(self._engine) as conn:
                session = member_read(
                    conn, scope, snapshot, self._access.access, time, budget, deadline,
                    self._search, meaning,
                )
                try:
                    yield session
                finally:
                    session.close()
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            raise RetrievalUnavailableError("snapshot_unavailable") from exc

    @asynccontextmanager
    async def open_mechanical(
        self,
        unit: str,
        time: GraphReadTime,
        budget: GraphReadBudget,
        *,
        transaction: AsyncConnection | None = None,
    ) -> AsyncIterator[SqlGraphRead]:
        async with open_mechanical_graph(
            self._engine, unit, time, budget, transaction,
        ) as session:
            yield session

    @asynccontextmanager
    async def open_operator(
        self,
        unit: str,
        time: GraphReadTime,
        budget: GraphReadBudget,
        *,
        transaction: AsyncConnection | None = None,
    ) -> AsyncIterator[SqlGraphRead]:
        async with self._open_unit(unit, "operator", time, budget, transaction) as session:
            yield session

    @asynccontextmanager
    async def _open_unit(
        self,
        unit: str,
        authority: ReadAuthority,
        time: GraphReadTime,
        budget: GraphReadBudget,
        transaction: AsyncConnection | None = None,
        *,
        subject: str | None = None,
    ) -> AsyncIterator[SqlGraphRead]:
        async with _unit_session(
            self._engine, unit, authority, time, budget, transaction, subject=subject,
        ) as session:
            yield session

    @asynccontextmanager
    async def audience_in(
        self,
        transaction: AsyncConnection,
        unit: str,
        room: ReadingRoom,
        time: GraphReadTime,
        budget: GraphReadBudget,
    ) -> AsyncIterator[SqlGraphRead]:
        deadline = asyncio.get_running_loop().time() + budget.seconds
        async with asyncio.timeout_at(deadline):
            target, scope, rooms = await self._access.authority(room, frozenset(), time.system_at)
        if target.room is None or scope.unit != unit:
            raise RetrievalUnavailableError("reading_room_unavailable")
        aliases = target.room.references
        if scope.whole_unit:
            aliases = scope.search_rooms or frozenset()
        audience = _Audience(self._access.access, target, scope, rooms, aliases, room)
        async with _read_snapshot(self._engine, transaction) as conn:
            session = SqlGraphRead(conn, unit, "audience", time, budget, deadline, audience)
            try:
                yield session
            finally:
                session.close()


@asynccontextmanager
async def open_mechanical_graph(
    engine: AsyncEngine, unit: str, time: GraphReadTime, budget: GraphReadBudget,
    transaction: AsyncConnection | None = None,
) -> AsyncIterator[SqlGraphRead]:
    async with _unit_session(engine, unit, "mechanical", time, budget, transaction) as session:
        yield session


async def talked_privately(
    engine: AsyncEngine, chat: PrivateChat, holder: Collection[str], own: Collection[str],
) -> bool:
    """`private_line_said` on a snapshot of its own. Raises when it cannot be read."""
    try:
        async with _read_snapshot(engine) as conn:
            return await private_line_said(conn, chat, holder, own)
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        raise RetrievalUnavailableError("snapshot_unavailable") from exc


@asynccontextmanager
async def _unit_session(
    engine: AsyncEngine, unit: str, authority: ReadAuthority,
    time: GraphReadTime, budget: GraphReadBudget, transaction: AsyncConnection | None,
    *, subject: str | None = None,
) -> AsyncIterator[SqlGraphRead]:
    if not unit or authority in ("audience", "member") or (authority == "subject" and not subject):
        raise RetrievalUnavailableError("reading_authority_unavailable")
    deadline = asyncio.get_running_loop().time() + budget.seconds
    try:
        async with _read_snapshot(engine, transaction) as conn:
            session = SqlGraphRead(conn, unit, authority, time, budget, deadline, subject=subject)
            try:
                yield session
            finally:
                session.close()
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        raise RetrievalUnavailableError("snapshot_unavailable") from exc


def _held_snapshot(engine: AsyncEngine) -> AsyncConnection | None:
    """The request snapshot this task holds open on `engine`."""
    if (bound := _bound_snapshot.get()) is None:
        return None
    task, conn = bound
    held = task is asyncio.current_task() and conn.engine is engine and conn.in_transaction()
    return conn if held else None


@asynccontextmanager
async def _read_snapshot(
    engine: AsyncEngine,
    transaction: AsyncConnection | None = None,
    *,
    consume_bound: bool = False,
) -> AsyncIterator[AsyncConnection]:
    if transaction is None and (conn := _held_snapshot(engine)) is not None:
        if consume_bound:
            # The anchors and first retrieval are one read. Another acquisition
            # in this request must see forgets committed since that read began.
            _bound_snapshot.set(None)
        yield conn
        return
    if transaction is not None:
        isolation = await transaction.get_isolation_level()
        if (
            transaction.engine is not engine
            or not transaction.in_transaction()
            or isolation not in ("REPEATABLE READ", "SERIALIZABLE")
        ):
            raise RetrievalUnavailableError("transaction_snapshot_unavailable")
        yield transaction
        return
    async with engine.connect() as raw:
        read = await raw.execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True,
        )
        async with read.begin():
            snapshot = sa.select(
                sa.func.pg_current_snapshot(),
                *(sa.func.to_regclass(table).is_not(None) for table in _REQUIRED_TABLES),
            )
            ready = (await read.execute(snapshot)).one()
            if not all(ready[1:]):
                raise RetrievalUnavailableError("graph_schema_unavailable")
            yield read
