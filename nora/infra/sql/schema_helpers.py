"""Shared column and SQL-check helpers for `nora.infra.sql.schema_*` modules."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa


def recorded_at() -> sa.Column[Any]:
    """Use insert time because now() is fixed at transaction start."""
    return sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    )


def in_list(values: tuple[str, ...]) -> str:
    """Derive the SQL list from the closed domain vocabulary."""
    return ", ".join(f"'{value}'" for value in values)
