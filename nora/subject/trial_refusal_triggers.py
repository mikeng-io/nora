"""Suspend append-only mutation guards during a private trial rewind."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.subject.eval_evidence import EvidenceError

# BEFORE = 2, UPDATE/DELETE/TRUNCATE = 16/8/32. Discover guard instances by
# their refusal contract. The row-history TRUNCATE guard already respects the
# trim's local capture setting, and the rewind only issues UPDATE/DELETE.
_REFUSALS = sa.text("""
    SELECT n.nspname, c.relname, t.tgname, CAST(t.tgenabled AS text) AS tgenabled,
           t.tgtype & 24 <> 0 AS needs_suspend
    FROM pg_trigger t
    JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_proc p ON p.oid = t.tgfoid
    WHERE n.nspname = 'public' AND NOT t.tgisinternal
      AND t.tgtype & 2 <> 0 AND t.tgtype & 56 <> 0
      AND p.prosrc ~* 'raise[[:space:]]+exception'
      AND p.prosrc ~* '(append-only|bypass row_history|(mutation|delete|update) refused)'
    ORDER BY n.nspname, c.relname, t.tgname
""")
_ENABLE = {"O": "ENABLE", "A": "ENABLE ALWAYS", "R": "ENABLE REPLICA"}


@asynccontextmanager
async def trial_refusal_triggers(conn: AsyncConnection) -> AsyncIterator[None]:
    """On the clone, restore the exact guard modes before allowing commit."""
    guards = (await conn.execute(_REFUSALS)).all()
    if any(row.tgenabled not in _ENABLE for row in guards):
        raise EvidenceError("trial cut trim: a mutation guard was already disabled")
    quote = conn.dialect.identifier_preparer.quote_identifier
    targets = [(".".join((quote(row.nspname), quote(row.relname))), quote(row.tgname),
                _ENABLE[row.tgenabled]) for row in guards if row.needs_suspend]
    for table, trigger, _mode in targets:
        await conn.execute(sa.text(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}"))
    # Any error from the rewind propagates through engine.begin(), which rolls
    # back both its row changes and the transactional ALTER TABLE statements.
    yield
    for table, trigger, mode in targets:
        await conn.execute(sa.text(f"ALTER TABLE {table} {mode} TRIGGER {trigger}"))
    if (await conn.execute(_REFUSALS)).all() != guards:
        raise EvidenceError("trial cut trim: mutation guards were not restored")
