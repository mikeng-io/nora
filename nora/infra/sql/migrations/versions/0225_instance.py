"""The instance takes the place of the workspaces, and two actions stand on it alone.

What stood on the one workspace of policy.toml moves to the instance. Whoever migrates without
having read that file changes the schema alone and leaves the move to Nora or `nora migrate`
(`nora.infra.sql.migrations.to_instance`).
"""

from __future__ import annotations

import logging
from collections.abc import Collection

import sqlalchemy as sa
from alembic import context, op

from nora.infra.sql.migrations import to_instance

revision = "0225_instance"
down_revision = "0224_source_health_stretch"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

_ACTIONS = "'speak','view','direct','manage_members','manage_grants'"
_OWN_ACTIONS = "'manage_settings','manage_credentials'"


def _workspaces() -> Collection[str] | None:
    return context.config.attributes.get("workspaces")


def _checks(top: str, actions: str, *, not_valid: bool) -> None:
    for table in to_instance.CHECKS:
        if table != "access_statement":
            op.create_check_constraint(
                f"ck_{table}_scope_kind", table, f"scope_kind IN ('{top}','unit','space','room')",
                postgresql_not_valid=not_valid)
    for name, said in (
        ("action", f"action IN ({actions},'delegate')"),
        ("resource_kind", f"resource_kind IN ('{top}','unit','space','group_room')"),
        ("direct_resource",
         "action <> 'direct' OR (effect = 'allow' AND resource_kind = 'unit') "
         f"OR (effect = 'deny' AND resource_kind IN ('unit','{top}'))"),
    ):
        op.create_check_constraint(
            f"ck_access_statement_{name}", "access_statement", said,
            postgresql_not_valid=not_valid)


def _drop_checks(*, but: str = "") -> None:
    for table, names in to_instance.CHECKS.items():
        for name in names:
            if name != but:
                op.drop_constraint(name, table, type_="check")


def upgrade() -> None:
    _drop_checks(but="ck_access_statement_instance_action")
    _checks("instance", f"{_ACTIONS},{_OWN_ACTIONS}", not_valid=True)
    op.create_check_constraint(
        "ck_access_statement_instance_action", "access_statement",
        f"action NOT IN ({_OWN_ACTIONS}) OR resource_kind = 'instance'",
        postgresql_not_valid=True)
    bind, declared = op.get_bind(), _workspaces()
    if declared is not None:
        to_instance.settle(bind, declared)
    elif not to_instance.named_anywhere(bind, to_instance.WORKSPACE):
        to_instance.settled(bind)
    else:
        log.warning("what stands on a workspace waits for Nora, who reads policy.toml, to move it")


def downgrade() -> None:
    """What stands on the instance goes back to every workspace: together they hold the same units.
    Going back needs Nora stopped and an emptied Keto (docs/operations/backup-and-upgrade.md)."""
    bind = op.get_bind()
    if bind.execute(sa.text(
        f"SELECT EXISTS (SELECT FROM access_statement WHERE action IN ({_OWN_ACTIONS}))"  # noqa: S608
    )).scalar_one():
        raise RuntimeError(
            "somebody holds manage_settings or manage_credentials, which the release before knows "
            "nothing of: take them back first")
    held = to_instance.standing(bind, "instance")
    if any(table == "managed_operation" for table, _, _ in held):
        raise RuntimeError("a change on the instance is unfinished: let Nora finish it first")
    declared = sorted(_workspaces() or ())
    if (not declared or "" in declared) and to_instance.named_anywhere(bind, "instance"):
        raise RuntimeError(
            f"something stands on the instance, now or before ({to_instance.told(held)}), and "
            "nobody said which workspaces policy.toml names")
    _drop_checks()
    for workspace in declared[1:]:
        to_instance.copy(bind, to_instance.INSTANCE, (to_instance.WORKSPACE, workspace))
    if declared:
        to_instance.rename(bind, to_instance.INSTANCE, (to_instance.WORKSPACE, declared[0]))
    _checks("workspace", _ACTIONS, not_valid=False)
