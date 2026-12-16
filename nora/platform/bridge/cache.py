"""Shared guild-cache lookup mechanics for Discord's live presence readers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def find_members(
    client: Any,
    member_ids: frozenset[str],
    *,
    accepts: Callable[[Any], bool],
) -> dict[str, Any] | None:
    """Find the first acceptable cached guild member for each requested id."""
    if client is None:
        return None
    wanted = set(member_ids)
    found: dict[str, Any] = {}
    for guild in client.guilds:
        for member_id in sorted(wanted):
            try:
                member = guild.get_member(int(member_id))
            except ValueError:
                continue
            if member is None or not accepts(member):
                continue
            found[member_id] = member
            wanted.discard(member_id)
    return found
