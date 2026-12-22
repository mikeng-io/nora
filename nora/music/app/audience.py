"""Who is told that a group's music changed: the members of its unit, asked in one question."""

from __future__ import annotations

import logging

from nora.music.domain.changes import UnitsView
from nora.music.domain.ports import MemberUnits

log = logging.getLogger("nora.music.audience")


class MusicChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for the music contract."""

    def __init__(self, member_units: MemberUnits) -> None:
        self._member_units = member_units

    async def reach(self, person_id: str) -> UnitsView | None:
        try:
            return UnitsView(frozenset(await self._member_units(person_id)))
        except Exception as exc:  # noqa: BLE001 — no answer is no reach; names no person
            log.info("music audience unanswered: %s", type(exc).__name__)
            return None
