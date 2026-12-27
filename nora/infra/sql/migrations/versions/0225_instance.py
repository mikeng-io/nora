"""The instance takes the place of the workspaces, and two actions stand on it alone.

What stood on the one workspace of policy.toml moves to the instance. With several, moving it would
widen it to the units of the others, so a statement, a member, a nickname or an unfinished change
on one of them stops the migration. Which there are comes from whoever migrates and has read
policy.toml (`run_migrations(workspaces=...)`); a process that has not stops only if it matters.
"""

from __future__ import annotations

from collections.abc import Collection

import sqlalchemy as sa
from alembic import context, op

revision = "0225_instance"
down_revision = "0224_source_health_stretch"
branch_labels = None
depends_on = None

#: `resource_registry.INSTANCE`, as the rows spell it.
_KEY = "instance"
_ACTIONS = "'speak','view','direct','manage_members','manage_grants'"
_OWN_ACTIONS = "'manage_settings','manage_credentials'"
#: Table, its two columns that name a place, and which of its rows still say something.
_PLACED = (
    ("access_statement", "resource_kind", "resource_key", "true"),
    ("managed_scoped_name", "scope_kind", "scope_id", "true"),
    ("managed_membership", "scope_kind", "scope_id", "state = 'member'"),
    ("managed_membership_support", "scope_kind", "scope_id", "false"),
    ("managed_observation", "scope_kind", "scope_id", "false"),
)
_SCOPE_CHECKED = ("managed_membership", "managed_observation", "managed_scoped_name")
#: Where a journaled change names a scope.
_SCOPES = ("target_scope", "scope", "profile_scope")


def _workspaces() -> Collection[str] | None:
    return context.config.attributes.get("workspaces")


def _count(sql: str, **values: object) -> int:
    return int(op.get_bind().execute(sa.text(sql), values).scalar_one())


def _open_changes(kind: str, but: str) -> int:
    named = " OR ".join(
        f"(snapshot->'{key}'->>'kind' = :kind AND snapshot->'{key}'->>'id' <> :but)"
        for key in _SCOPES)
    return _count(
        f"SELECT count(*) FROM managed_operation WHERE state <> 'complete' AND ({named})",  # noqa: S608
        kind=kind, but=but)


def _standing(kind: str, but: str, *, all_rows: bool = False) -> dict[str, int]:
    """How much stands on others than `but`; `all_rows` counts what says nothing any more too."""
    found = {
        table: _count(
            f"SELECT count(*) FROM {table} WHERE {of_kind} = :kind AND {key} <> :but "  # noqa: S608
            f"AND ({said} OR :all_rows)",
            kind=kind, but=but, all_rows=all_rows)
        for table, of_kind, key, said in _PLACED}
    found["managed_operation"] = _open_changes(kind, but)
    return {table: count for table, count in found.items() if count}


def _rename_in_journal(kind: str, key: str, to_kind: str, to_key: str) -> None:
    for name in _SCOPES:
        op.get_bind().execute(sa.text(
            f"UPDATE managed_operation SET snapshot = jsonb_set(snapshot, '{{{name}}}', "  # noqa: S608
            "jsonb_build_object('kind', CAST(:to_kind AS text), 'id', CAST(:to_key AS text))) "
            f"WHERE snapshot->'{name}'->>'kind' = :kind AND snapshot->'{name}'->>'id' = :key"),
            {"kind": kind, "key": key, "to_kind": to_kind, "to_key": to_key})


def _checks(top: str, actions: str) -> None:
    for table in _SCOPE_CHECKED:
        op.create_check_constraint(
            f"ck_{table}_scope_kind", table, f"scope_kind IN ('{top}','unit','space','room')")
    op.create_check_constraint(
        "ck_access_statement_action", "access_statement", f"action IN ({actions},'delegate')")
    op.create_check_constraint(
        "ck_access_statement_resource_kind", "access_statement",
        f"resource_kind IN ('{top}','unit','space','group_room')")
    op.create_check_constraint(
        "ck_access_statement_direct_resource", "access_statement",
        "action <> 'direct' OR (effect = 'allow' AND resource_kind = 'unit') "
        f"OR (effect = 'deny' AND resource_kind IN ('unit','{top}'))")


def _drop_checks() -> None:
    for table in _SCOPE_CHECKED:
        op.drop_constraint(f"ck_{table}_scope_kind", table, type_="check")
    for name in ("action", "resource_kind", "direct_resource"):
        op.drop_constraint(f"ck_access_statement_{name}", "access_statement", type_="check")


def upgrade() -> None:
    declared = _workspaces()
    one = next(iter(declared)) if declared is not None and len(declared) == 1 else ""
    if standing := _standing("workspace", one, all_rows=declared is None):
        kept = ", ".join(f"{count} in {table}" for table, count in standing.items())
        if declared is None:
            raise RuntimeError(
                f"something stands on a workspace ({kept}), and this process has not read "
                "policy.toml, which says how many there are: start Nora, or run `nora migrate`, "
                "with the policy.toml in use")
        raise RuntimeError(
            f"something stands on a workspace that is not the only one ({kept}). There are no "
            "workspaces any more, and moving it to the instance would widen it to every unit. "
            "Nothing was changed. With the release before this one, take it back there and give "
            "it on the units it is meant for, then migrate again")
    _drop_checks()
    for table, of_kind, key, _ in _PLACED:
        # What is left of the others says nothing: who has left, and how fresh their lists were.
        op.get_bind().execute(sa.text(
            f"DELETE FROM {table} WHERE {of_kind} = 'workspace' AND {key} <> :one"), {"one": one})  # noqa: S608
        op.get_bind().execute(sa.text(
            f"UPDATE {table} SET {of_kind} = 'instance', {key} = :key "  # noqa: S608
            f"WHERE {of_kind} = 'workspace'"), {"key": _KEY})
    _rename_in_journal("workspace", one, "instance", _KEY)
    _checks("instance", f"{_ACTIONS},{_OWN_ACTIONS}")
    op.create_check_constraint(
        "ck_access_statement_instance_action", "access_statement",
        f"action NOT IN ({_OWN_ACTIONS}) OR resource_kind = 'instance'")


def downgrade() -> None:
    """What stands on the instance goes back to every workspace: together they hold the same units.
    Going back needs an emptied Keto as well (docs/operations/backup-and-upgrade.md)."""
    if _count(f"SELECT count(*) FROM access_statement WHERE action IN ({_OWN_ACTIONS})"):  # noqa: S608
        raise RuntimeError(
            "somebody holds manage_settings or manage_credentials, which the release before knows "
            "nothing of: take them back first")
    declared = sorted(_workspaces() or ())
    if (standing := _standing("instance", "")) and not declared:
        raise RuntimeError(
            f"something stands on the instance ({', '.join(standing)}), and nobody said which "
            "workspaces policy.toml names")
    if len(declared) != 1 and "managed_operation" in standing:
        raise RuntimeError("a change on the instance is unfinished: let Nora finish it first")
    op.drop_constraint("ck_access_statement_instance_action", "access_statement", type_="check")
    _drop_checks()
    for table, of_kind, key, _ in _PLACED:
        columns = [column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)]
        others = ", ".join(name for name in columns if name not in (of_kind, key))
        for workspace in declared:
            op.get_bind().execute(sa.text(
                f"INSERT INTO {table} ({of_kind}, {key}, {others}) "  # noqa: S608
                f"SELECT 'workspace', :workspace, {others} FROM {table} "
                f"WHERE {of_kind} = 'instance'"), {"workspace": workspace})
        op.execute(f"DELETE FROM {table} WHERE {of_kind} = 'instance'")  # noqa: S608
    if len(declared) == 1:
        _rename_in_journal("instance", _KEY, "workspace", declared[0])
    _checks("workspace", _ACTIONS)
