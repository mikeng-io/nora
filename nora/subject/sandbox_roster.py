"""Approximate a restored room roster from the speakers in its record.

A silent member can be missing and a recent speaker may have since left.
Use this only in full restores, where the record precedes the subject's clock.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from unittest.mock import patch

import sqlalchemy as sa

from nora.domain.ports import Roster
from nora.infra.sql import create_readonly_sql_engine
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import MESSAGES

#: How far back a speaker still counts as a member. `location_query`'s own cap.
WINDOW = timedelta(days=90)


class RecordedRoster:
    """`RosterSource` for one platform, over the restored `messages` rows."""

    def __init__(self, *, platform: str, database_url: str, now: datetime) -> None:
        self.platform = platform
        self._url = database_url
        self._end_ms = int(now.timestamp() * 1000)
        self._start_ms = int((now - WINDOW).timestamp() * 1000)

    async def roster(self, *, conversation_id: str) -> Roster:
        """Never raises (the port's contract): any failure is `available=False`."""
        try:
            engine = create_readonly_sql_engine(self._url)
            try:
                async with engine.connect() as conn:
                    rows = (await conn.execute(
                        sa.select(MESSAGES.c.sender_id, MESSAGES.c.person_id)
                        .where(
                            MESSAGES.c.platform == self.platform,
                            MESSAGES.c.conversation_id == conversation_id,
                            MESSAGES.c.is_nora == 0,
                            MESSAGES.c.hidden_at.is_(None),
                            graph_visible(MESSAGES),
                            MESSAGES.c.ts >= self._start_ms,
                            MESSAGES.c.ts <= self._end_ms,
                        )
                        .distinct()
                    )).all()
            finally:
                await engine.dispose()
        except Exception:  # noqa: BLE001 - the port never raises; ERROR reads as unavailable
            return Roster(available=False)
        if not rows:
            # Nobody spoke here in the window: «I could not look», never «empty».
            return Roster(available=False)
        by_person: dict[str, set[str]] = {}
        alone: list[frozenset[str]] = []
        for sender_id, person_id in rows:
            if person_id:
                by_person.setdefault(person_id, set()).add(sender_id)
            else:
                alone.append(frozenset({sender_id}))
        members = tuple(frozenset(ids) for _, ids in sorted(by_person.items()))
        return Roster(available=True, members=members + tuple(sorted(alone, key=sorted)))


@contextmanager
def recorded_rosters(*, database_url: str, now: datetime) -> Iterator[None]:
    """Use one restored record while composing. Refuse overlapping subjects."""
    from nora.app import composition_platforms
    from nora.platform.discord import roster as discord_roster
    from nora.platform.instagram import roster as instagram_roster
    from nora.platform.signal.roster import SignalRoster

    if composition_platforms.SignalRoster is not SignalRoster:
        raise RuntimeError("recorded_rosters is already active for another subject")

    def recorded(platform: str, *_: Any, **__: Any) -> RecordedRoster:
        return RecordedRoster(platform=platform, database_url=database_url, now=now)

    with ExitStack() as stack:
        for owner, name, platform in (
            (composition_platforms, "SignalRoster", "signal"),
            (composition_platforms, "BridgeDiscordRoster", "discord"),
            (discord_roster, "DiscordRoster", "discord"),
            (instagram_roster, "InstagramRoster", "instagram"),
        ):
            stack.enter_context(patch.object(owner, name, partial(recorded, platform)))
        stack.enter_context(patch.object(composition_platforms, "BridgeRoster", recorded))
        yield
