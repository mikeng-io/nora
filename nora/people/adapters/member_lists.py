"""Member lists in Postgres, from what `room_roster` recorded of each room's reads."""

from __future__ import annotations

from collections.abc import Collection, Mapping

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.managed import AccountState
from nora.infra.sql.room_roster import ROOM_ROSTER
from nora.infra.sql.schema_managed import MANAGED_ACCOUNT, MANAGED_IDENTIFIER
from nora.people.domain.member_lists import ListKey, MemberList, list_key

_R = ROOM_ROSTER.c


class SqlMemberLists:
    """Satisfies `nora.people.domain.member_lists.MemberListReads`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def newest(self, asked: Collection[ListKey]) -> Mapping[ListKey, MemberList]:
        """A server's list was recorded under whichever channel it was read for, so the newest
        whole one of any of them counts."""
        if not asked:
            return {}
        # A rebuilt row was worked out from messages, so it is no list.
        chat = sa.func.split_part(_R.conversation_id, "/", 1)
        last = sa.select(
            _R.id, _R.platform, _R.conversation_id, _R.status, _R.observed_at,
        ).ext(distinct_on(_R.platform, _R.conversation_id)).where(
            _R.rebuilt.is_(False), sa.or_(*(
                sa.and_(_R.platform == platform,
                        (chat if platform == "discord" else _R.conversation_id) == chat_id)
                for platform, chat_id in sorted(asked)))
        ).order_by(_R.platform, _R.conversation_id, _R.observed_at.desc(), _R.id.desc())
        async with self._engine.connect() as conn:
            chosen: dict[ListKey, tuple[object, int]] = {}
            for row in (await conn.execute(last)).all():
                key = list_key(row.platform, row.conversation_id)
                if row.status == "ok" and (
                        key not in chosen or chosen[key] < (row.observed_at, row.id)):
                    chosen[key] = (row.observed_at, row.id)
            ids = {row_id: key for key, (_, row_id) in chosen.items()}
            lists = {
                ids[row.id]: [frozenset(member) for member in row.members]
                for row in (await conn.execute(
                    sa.select(_R.id, _R.members).where(_R.id.in_(ids)))).all()
            }
            owner = await _owners(conn, lists)
        return {key: _told(key[0], members, owner) for key, members in lists.items()}


async def _owners(
    conn: AsyncConnection, lists: Mapping[ListKey, list[frozenset[str]]],
) -> dict[tuple[str, str], str]:
    """The person each listed form belongs to, where an account is bound to one."""
    forms: dict[str, set[str]] = {}
    for (platform, _), members in lists.items():
        forms.setdefault(platform, set()).update(form for member in members for form in member)
    if not any(forms.values()):
        return {}
    account, held = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c
    rows = (await conn.execute(
        sa.select(account.platform, held.value, account.person_id)
        .select_from(MANAGED_IDENTIFIER.join(
            MANAGED_ACCOUNT, account.account_id == held.account_id))
        .where(account.state == AccountState.BOUND.value, sa.or_(*(
            sa.and_(account.platform == platform, held.value.in_(sorted(values)))
            for platform, values in forms.items() if values)))
    )).all()
    return {(row.platform, row.value): row.person_id for row in rows}


def _told(
    platform: str, members: list[frozenset[str]], owner: Mapping[tuple[str, str], str],
) -> MemberList:
    people: set[str] = set()
    strangers = []
    for member in members:
        known = {owner[platform, form] for form in member if (platform, form) in owner}
        people |= known
        if not known:
            strangers.append(member)
    return MemberList(frozenset(people), tuple(strangers))
