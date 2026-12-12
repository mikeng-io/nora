"""Set-based foreign-key verification for a rewound eval clone."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.subject.eval_evidence import EvidenceError

_FOREIGN_KEYS = sa.text("""
    SELECT fk.conname, child.relname AS child, parent_ns.nspname AS parent_schema,
           parent.relname AS parent, fk.confmatchtype::text AS match_type,
           fk.confdeltype::text AS delete_action,
           array_agg(c.attname ORDER BY keys.ord) AS child_keys,
           array_agg(p.attname ORDER BY keys.ord) AS parent_keys,
           array_agg(c.attname ORDER BY keys.ord) FILTER (
               WHERE fk.confdelsetcols IS NULL OR c.attnum = ANY(fk.confdelsetcols)
           ) AS null_keys
      FROM pg_constraint fk
      JOIN pg_class child ON child.oid = fk.conrelid
      JOIN pg_namespace child_ns ON child_ns.oid = child.relnamespace
      JOIN pg_class parent ON parent.oid = fk.confrelid
      JOIN pg_namespace parent_ns ON parent_ns.oid = parent.relnamespace
      CROSS JOIN LATERAL unnest(fk.conkey, fk.confkey)
           WITH ORDINALITY AS keys(child_key, parent_key, ord)
      JOIN pg_attribute c ON c.attrelid = child.oid AND c.attnum = keys.child_key
      JOIN pg_attribute p ON p.attrelid = parent.oid AND p.attnum = keys.parent_key
     WHERE fk.contype = 'f' AND child_ns.nspname = 'public' AND fk.conparentid = 0
     GROUP BY fk.oid, child.relname, parent_ns.nspname, parent.relname
     ORDER BY child.relname, fk.conname
""")


def _orphan_query(
    key: Any, conn: AsyncConnection, *, fully_bound: bool = False,
) -> tuple[str, str]:
    quote = conn.dialect.identifier_preparer.quote_identifier
    child = f"public.{quote(key.child)}"
    parent = f"{quote(key.parent_schema)}.{quote(key.parent)}"
    child_cols = [f"c.{quote(name)}" for name in key.child_keys]
    nullable = " OR " if key.match_type == "f" and not fully_bound else " AND "
    present = nullable.join(f"{col} IS NOT NULL" for col in child_cols)
    match = " AND ".join(f"p.{quote(name)} = {col}" for name, col in
                         zip(key.parent_keys, child_cols, strict=True))
    if key.match_type not in ("s", "f"):
        raise EvidenceError(f"trial FK gate: unsupported match type for {key.conname}")
    return child, f"({present}) AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE {match})"  # noqa: S608


async def apply_delete_actions(conn: AsyncConnection) -> None:
    """Apply the declared CASCADE and SET NULL actions suppressed in replica mode."""
    quote = conn.dialect.identifier_preparer.quote_identifier
    statements = []
    for key in await conn.execute(_FOREIGN_KEYS):
        if key.delete_action not in ("c", "n"):
            continue
        child, orphan = _orphan_query(key, conn, fully_bound=True)
        if key.delete_action == "c":
            statements.append(sa.text(f"DELETE FROM {child} c WHERE {orphan}"))  # noqa: S608
        else:
            null = ", ".join(f"{quote(name)} = NULL" for name in key.null_keys)
            statements.append(sa.text(f"UPDATE {child} c SET {null} WHERE {orphan}"))  # noqa: S608
    # A cascade can remove a parent for another cascade. Each pass either
    # removes rows/references or reaches the fixed point.
    while True:
        changed = 0
        for stmt in statements:
            changed += (await conn.execute(stmt)).rowcount
        if not changed:
            return


async def foreign_key_orphans(
    conn: AsyncConnection, *, columns: bool = False,
) -> dict[str, int]:
    """Count failures of every public FK, including MATCH FULL null semantics."""
    failures = {}
    for key in await conn.execute(_FOREIGN_KEYS):
        child, orphan = _orphan_query(key, conn)
        count = await conn.scalar(sa.text(
            f"SELECT count(*) FROM {child} c WHERE {orphan}"  # noqa: S608
        ))
        if count:
            identifier = f"{key.child}.{key.conname}"
            if columns:
                identifier += f" ({', '.join(key.child_keys)})"
            failures[identifier] = count
    return failures


async def require_no_orphans(conn: AsyncConnection) -> None:
    failures = await foreign_key_orphans(conn)
    if failures:
        detail = ", ".join(f"{key}={count}" for key, count in failures.items())
        raise EvidenceError(f"trial FK gate: orphaned rows ({detail})")
