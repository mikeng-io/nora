"""Rebuild `room_roster` rows for the time before a room's roster was recorded.

Membership at an instant is the distinct non-Nora senders, visible and not
hidden, who spoke in the 90 days up to it, grouped by person, each under the
last name they posted. Rows are marked `rebuilt`, end before the room's first
live row and are written only into an eval database.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.ports import Roster
from nora.infra.sql import create_sql_engine
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.room_roster import ROOM_ROSTER, roster_state
from nora.infra.sql.schema import MESSAGES

#: How far back a speaker still counts as a member.
WINDOW_MS = 90 * 86_400_000
#: Only Discord's live roster read returns member names; other rooms record ids only.
NAMED_PLATFORMS = frozenset({"discord"})


@dataclass(frozen=True, slots=True)
class Said:
    ts: int
    sender_id: str
    person_id: str | None
    name: str | None


def require_eval_database(url: str) -> None:
    """Refuse any database that is not an eval copy."""
    name = make_url(url).database or ""
    if not (name.endswith("_eval") or name.startswith("nora_e6_")):
        raise SystemExit(f"refusing {name!r}: only a *_eval or nora_e6_* database is rebuilt")


def changes(said: Sequence[Said], *, before: datetime) -> list[tuple[datetime, Roster]]:
    """The roster at each instant before `before` at which it changes.

    Instants are message times and the moments a sender leaves the window;
    a room everyone has left is unreadable, never empty."""
    instants = sorted({m.ts for m in said} | {m.ts + WINDOW_MS + 1 for m in said})
    last_seen: dict[str, tuple[str | None, int]] = {}
    names: dict[tuple[str, str], str] = {}
    out: list[tuple[datetime, Roster]] = []
    previous: object = None
    i = 0
    for ts in instants:
        at = datetime.fromtimestamp(ts / 1000, UTC)
        if at >= before:
            break
        while i < len(said) and said[i].ts <= ts:
            m = said[i]
            last_seen[m.sender_id] = (m.person_id, m.ts)
            if m.name and m.name.strip():
                names[_member(m.sender_id, m.person_id)] = m.name.strip()
            i += 1
        groups: dict[tuple[str, str], set[str]] = {}
        for sender_id, (person_id, seen) in last_seen.items():
            if seen >= ts - WINDOW_MS:
                groups.setdefault(_member(sender_id, person_id), set()).add(sender_id)
        roster = Roster(available=False) if not groups else Roster(
            available=True, members=tuple(frozenset(ids) for ids in groups.values()),
            member_names={min(ids): (names[key],) for key, ids in groups.items() if key in names},
        )
        if (state := roster_state(roster)) != previous:
            out.append((at, roster))
            previous = state
    return out


def _member(sender_id: str, person_id: str | None) -> tuple[str, str]:
    return ("person", person_id) if person_id else ("sender", sender_id)


async def rebuild(engine: AsyncEngine) -> int:
    """Write every room's rebuilt rows; a room that already has some is skipped."""
    async with engine.connect() as conn:
        rooms = (await conn.execute(
            _visible(sa.select(MESSAGES.c.platform, MESSAGES.c.conversation_id).distinct())
        )).all()
    written = 0
    for platform, conversation_id in rooms:
        async with engine.begin() as conn:
            written += await _rebuild_room(conn, platform, conversation_id)
    return written


async def _rebuild_room(conn: AsyncConnection, platform: str, conversation_id: str) -> int:
    room = (ROOM_ROSTER.c.platform == platform) & (ROOM_ROSTER.c.conversation_id == conversation_id)
    await conn.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                       {"key": f"room_roster:{platform}:{conversation_id}"})
    if await conn.scalar(sa.select(sa.exists().where(room, ROOM_ROSTER.c.rebuilt))):
        return 0
    first_live = await conn.scalar(
        sa.select(sa.func.min(ROOM_ROSTER.c.observed_at)).where(room, ~ROOM_ROSTER.c.rebuilt))
    said = [Said(*row) for row in (await conn.execute(_visible(
        sa.select(MESSAGES.c.ts, MESSAGES.c.sender_id, MESSAGES.c.person_id,
                  MESSAGES.c.sender_name if platform in NAMED_PLATFORMS else sa.null())
        .where(MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == conversation_id)
        .order_by(MESSAGES.c.ts, MESSAGES.c.id)
    ))).all()]
    if not said:
        return 0
    before = first_live or datetime.fromtimestamp((said[-1].ts + 1) / 1000, UTC)
    rows = []
    for at, roster in changes(said, before=before):
        status, members, names, outside = roster_state(roster)
        rows.append({"platform": platform, "conversation_id": conversation_id, "status": status,
                     "members": members, "member_names": names, "outside": outside,
                     "observed_at": at, "recorded_at": at, "rebuilt": True})
    if rows:
        await conn.execute(sa.insert(ROOM_ROSTER), rows)
    return len(rows)


def _visible(query: sa.Select) -> sa.Select:
    return query.where(MESSAGES.c.is_nora == 0, MESSAGES.c.hidden_at.is_(None),
                       graph_visible(MESSAGES))


async def main(url: str) -> int:
    require_eval_database(url)
    engine = create_sql_engine(url)
    try:
        written = await rebuild(engine)
    finally:
        await engine.dispose()
    print(f"rebuilt roster rows written: {written}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Rebuild rosters before recording began.")
    parser.add_argument("--database-url", required=True)
    raise SystemExit(asyncio.run(main(parser.parse_args().database_url)))
