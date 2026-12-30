"""Reset a fresh saved trial's runtime state without discarding its replay inputs."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.history import CAPTURE_SETTING, NOT_RESTORED
from nora.infra.sql.schema import METADATA, ROW_HISTORY
from nora.infra.sql.snapshot_at import copied_tables
from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox_restore import harness_engine
from nora.subject.sandbox_trial import (
    _DELTA,
    _GRAPH_SOURCES,
    _moment,
    _prune,
    _refresh_graph,
    _remember_graph_keys,
    _restore,
    _stage,
    _stage_clock_updates,
    is_disposable_clone,
)
from nora.subject.trial_foreign_keys import apply_delete_actions, require_no_orphans
from nora.subject.trial_time_gate import cut_parameters, future_predicates
from nora.subject.window_hide import _delete_graph_keys

_GRAPH_HEADS = {"claim", "intention", "claim_support", "lesson_tally", "intention_verdict"}
# These are the registered window corpus, its placement and recorded delivery matching
# inputs. They must survive through later windows, including checkpoint followers.
_SAVED_INPUTS = (_GRAPH_SOURCES - _GRAPH_HEADS) | {
    "registry", "graph_replay_receipt", "media_objects", "blob_tombstone", "room_roster",
    "presence_fixes", "presence_member_state", "source_health", "rollup_build",
    "social_perception",
}
# No process lease, bridge deduplication or pending queue belongs to a fresh subject.
_RESET_ON_CLONE = (
    "bridge_action", "bridge_work", "bridge_event_alias", "bridge_event", "browser_tasks",
    "compute_job_lease", "computer_tasks", "room_hold", "work_hold",
)

# What a reflection reads of the tables that no restore holds. Each stays up to the cut.
_READ_AS_OF_THE_CUT = (
    "face_reference",  # A picture waits for a look only where somebody's face is known.
    "face_weighed",  # A picture says whether it was looked at.
    "tag_trace",  # A learned skill is admitted by what came of the turns it cites.
)


async def _head_keys(conn: AsyncConnection) -> set[tuple[str, str]]:
    """Registry keys owned by the mutable graph heads, independent of corpus size."""
    keys: set[tuple[str, str]] = set()
    for name in _GRAPH_HEADS:
        c = METADATA.tables[name].c
        key = c.graph_id if "graph_id" in c else c.id
        keys.update((unit, graph_id) for unit, graph_id in await conn.execute(
            sa.select(c.unit, key).where(key.is_not(None))))
    return keys


async def rewind_saved_state(url: str, before_ms: int) -> None:
    """Rewind runtime state on a fresh saved clone, leaving the window corpus in place."""
    if not is_disposable_clone(make_url(url).database or ""):
        raise EvidenceError("saved state rewind requires a disposable eval clone")
    at = _moment(before_ms)
    tables = tuple(t for t in copied_tables() if t not in _SAVED_INPUTS)
    engine = harness_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            clocks = {key: checks for key, checks in (await future_predicates(conn)).items()
                      if key[0] == "public" and key[1] in tables}
            params = cut_parameters(at, before_ms, at)
            await _stage(conn, at, datetime.max.replace(tzinfo=UTC), only=frozenset(tables))
            await _stage_clock_updates(conn, clocks, at, params, indexed=False)
            changed = set(await conn.scalars(sa.select(_DELTA.c.table_name).distinct()))
            heads = await _head_keys(conn)
            for table in changed & _GRAPH_HEADS:
                await _remember_graph_keys(conn, table)
            for table in _RESET_ON_CLONE:
                await conn.execute(sa.delete(METADATA.tables[table]))
            for table in reversed(tables):
                if table in changed:
                    await _prune(conn, table, before_ms)
            for table in tables:
                if table in changed:
                    await _restore(conn, table)
            for table in reversed(tables):
                # An update without a usable earlier image cannot seed a replay.
                predicate = clocks["public", table].observed_sql()
                if predicate:
                    await conn.execute(sa.text(
                        f'DELETE FROM "{table}" WHERE {predicate}'  # noqa: S608
                    ), params)
            if heads and (retired := heads - await _head_keys(conn)):
                await _delete_graph_keys(conn, retired, set())
            h = ROW_HISTORY.c
            runtime = h.table_name.in_(tables)
            await conn.execute(sa.delete(ROW_HISTORY).where(runtime, h.recorded_at > at))
            await conn.execute(sa.update(ROW_HISTORY).where(
                runtime, h.superseded_at > at,
            ).values(superseded_at=None, superseded_by=None))
            await apply_delete_actions(conn)
            await conn.execute(sa.text("SET LOCAL session_replication_role = origin"))
            if changed & _GRAPH_HEADS:
                await _refresh_graph(conn)
            await require_no_orphans(conn)
    finally:
        await engine.dispose()


async def drop_what_no_restore_holds(url: str, before_ms: int) -> None:
    """Leave a fresh saved clone what a restore leaves, and what a reflection reads besides."""
    if not is_disposable_clone(make_url(url).database or ""):
        raise EvidenceError("saved state rewind requires a disposable eval clone")
    at = _moment(before_ms)
    engine = harness_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            clocks = await future_predicates(conn)
            params = cut_parameters(at, before_ms, at)
            # The rewind itself trims the history and refreshes the search rows.
            for table in NOT_RESTORED.keys() - {"row_history", "graph_search"}:
                if not table.startswith("graph_") and table not in _READ_AS_OF_THE_CUT:
                    await conn.execute(sa.delete(METADATA.tables[table]))
                elif later := clocks["public", table].observed_sql():
                    await conn.execute(sa.text(
                        f'DELETE FROM "{table}" WHERE {later}'  # noqa: S608
                    ), params)
    finally:
        await engine.dispose()
