"""`nora persons recognition-check`: what including members, and naming them in group chats, would
mean here, in counts alone. It reads what is recorded and changes nothing."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.room import Room
from nora.domain.lineage import LiveRoom
from nora.domain.ports import Roster
from nora.infra.sql.room_roster import ROOM_ROSTER
from nora.infra.sql.schema import MESSAGES
from nora.people import SqlRecognitionChoice, answered

Chat = tuple[str, str]


@dataclass(frozen=True)
class RecognitionCheck:
    """Rooms by platform and what stands in the way of names there; active people by how they would
    stand, None where that could not be read."""

    rooms: Mapping[str, Counter[str]] = field(default_factory=dict)
    people: Counter[str] | None = None


class _LastSeen:
    """Each chat's member list as Nora last recorded it. Discord lists a whole server, so any
    channel of the server answers for the others."""

    def __init__(self, platform: str, lists: Mapping[str, Roster]) -> None:
        self.platform = platform
        self._lists = lists

    async def roster(self, *, conversation_id: str) -> Roster:
        return self._lists.get(_list_key(self.platform, conversation_id), Roster(available=False))


def _list_key(platform: str, conversation_id: str) -> str:
    return conversation_id.partition("/")[0] if platform == "discord" else conversation_id


async def _member_lists(engine: AsyncEngine) -> dict[str, dict[str, Roster]]:
    r = ROOM_ROSTER.c
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            r.platform, r.conversation_id, r.status, r.members, r.observed_at, r.id,
        ).distinct(r.platform, r.conversation_id).order_by(
            r.platform, r.conversation_id, r.observed_at.desc(), r.id.desc()))).all()
    found: dict[str, dict[str, Roster]] = {}
    for row in sorted(rows, key=lambda row: (row.observed_at, row.id)):  # The newest is kept.
        found.setdefault(row.platform, {})[_list_key(row.platform, row.conversation_id)] = Roster(
            available=row.status == "ok",
            members=tuple(frozenset(member) for member in row.members or ()))
    return found


async def _chats(engine: AsyncEngine) -> tuple[list[Chat], dict[str, frozenset[str]]]:
    """Every group room of a unit that anything was said in, and Nora's own accounts."""
    m = MESSAGES.c
    async with engine.connect() as conn:
        rooms = (await conn.execute(sa.select(m.platform, m.conversation_id).distinct().where(
            m.conversation_type == "group", m.unit.is_not(None)))).all()
        own = (await conn.execute(
            sa.select(m.platform, m.sender_id).distinct().where(m.is_nora == 1))).all()
    accounts: dict[str, set[str]] = {}
    for row in own:
        accounts.setdefault(row.platform, set()).add(row.sender_id)
    return sorted((row.platform, row.conversation_id) for row in rooms), {
        platform: frozenset(ids) for platform, ids in accounts.items()}


async def _rooms(engine: AsyncEngine, access: Any) -> dict[str, Counter[str]]:
    chats, own = await _chats(engine)
    lists = await _member_lists(engine)
    counts: dict[str, Counter[str]] = {}
    for platform, chat in chats:
        count = counts.setdefault(platform, Counter())
        count["all"] += 1
        try:
            closed = bool(await access.closed_rooms([(platform, chat)]))
        except Exception:  # noqa: BLE001 - its text may name a room
            count["access unread"] += 1
            continue
        if not closed:
            count["open to anyone"] += 1
            continue
        view = await Room(
            platform=platform, conversation_id=chat, access=access,
            roster_source=_LastSeen(platform, lists.get(platform, {})),
            self_ids=own.get(platform, frozenset())).scope()
        if LiveRoom(frozenset(p.person_id for p in view.people), view.unnamed,
                    view.available, view.degraded).everybody_known:
            count["everybody known"] += 1
        else:
            count["unregistered account" if view.unnamed else "list unread"] += 1
    return counts


async def _people(
    engine: AsyncEngine, access: Any, ways_in: Collection[tuple[str, str]],
) -> Counter[str] | None:
    try:
        families = [ids for ref in await access.person_refs()
                    if (ids := await access.identity_ids(ref.person_id))]
        included = await access.let_in(families, None, ways_in=ways_in)
        choices = await SqlRecognitionChoice(engine).choices([i for ids in families for i in ids])
    except Exception:  # noqa: BLE001 - its text may name a person
        return None
    count = Counter({"all": len(families)})
    for ids in families:
        said = answered(choices, ids)
        count[f"said {'yes' if said == 'on' else 'no'}" if said
              else "included" if ids in included else "still asked"] += 1
    return count


async def check(
    engine: AsyncEngine, access: Any, ways_in: Collection[tuple[str, str]],
) -> RecognitionCheck:
    """Count this installation's group rooms and active people as they are recorded now."""
    return RecognitionCheck(await _rooms(engine, access), await _people(engine, access, ways_in))


def render(found: RecognitionCheck) -> Sequence[str]:
    """Counts alone: no name, id or room."""
    total = sum(found.rooms.values(), Counter())
    lines = [f"group rooms with messages: {total['all']}"]
    for label, words in (
        ("everybody known", "everybody on the last member list is registered: names may be told"),
        ("unregistered account", "hold an unregistered account: no name is told"),
        ("list unread", "have no readable member list on record: no name is told"),
        ("open to anyone", "are open to anyone: nobody is looked for"),
        ("access unread", "could not be asked who may see them"),
    ):
        by = ", ".join(f"{platform} {count[label]}"
                       for platform, count in sorted(found.rooms.items()) if count[label])
        lines.append(f"  {total[label]} {words}" + (f" ({by})" if by else ""))
    if found.people is None:
        return [*lines, "active people: could not be read; nothing is known of who is included"]
    return [
        *lines, f"active people: {found.people['all']}",
        f'  {found.people["included"]} would be included by members = "included"',
        f"  {found.people['said yes']} said yes themselves",
        f"  {found.people['said no']} said no, and stay out",
        f"  {found.people['still asked']} would still be asked first: no way to sign in here, "
        "social reading off, or on no closed list",
    ]
