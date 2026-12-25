"""Answer Telegram rosters without the members: a bot cannot list a group's.

A group's roster is unavailable, never an empty list and never its administrators,
so everything that needs the full audience fails closed there; only its title is read. A
private chat's id is its one person's user id. Telegram gives users positive ids and groups
negative ones."""

from __future__ import annotations

from nora.domain.ports import Roster, RosterSource


class TelegramRoster:
    platform = "telegram"

    def __init__(self, bridge: RosterSource | None = None) -> None:
        self._bridge = bridge

    async def roster(self, *, conversation_id: str) -> Roster:
        if conversation_id.isdigit() and int(conversation_id) > 0:
            return Roster(available=True, members=(frozenset({conversation_id}),))
        if self._bridge is None:
            return Roster(available=False)
        told = await self._bridge.roster(conversation_id=conversation_id)
        return Roster(available=False, room_name=told.room_name)
