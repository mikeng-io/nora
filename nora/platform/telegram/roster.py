"""Answer Telegram rosters without a read: a bot cannot list a group's members.

A group's roster is unavailable, never an empty list and never its administrators,
so everything that needs the full audience fails closed there. A private chat's id
is its one person's user id, so its roster is that person. Telegram gives users
positive ids and groups negative ones."""

from __future__ import annotations

from nora.domain.ports import Roster


class TelegramRoster:
    platform = "telegram"

    async def roster(self, *, conversation_id: str) -> Roster:
        if conversation_id.isdigit() and int(conversation_id) > 0:
            return Roster(available=True, members=(frozenset({conversation_id}),))
        return Roster(available=False)
