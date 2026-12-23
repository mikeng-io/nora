"""Who may use a direct room, and whose direct lines or drafts a person may be told of, each asked
in one question, for change notices and for notices to devices."""

from __future__ import annotations

import logging
from collections.abc import Callable

from nora.conversation.domain.changes import OwnLinesView
from nora.conversation.domain.direct_transcript import DirectAccess
from nora.domain.managed import Verdict
from nora.domain.management import Scope, ScopeKind

log = logging.getLogger("nora.conversation.audience")


async def holds_direct(access: DirectAccess, unit: str, person_id: str) -> bool:
    """Whether the person is allowed `direct` on `unit` now. Raises when that cannot be told."""
    found = await access.check(
        scope=Scope(ScopeKind.UNIT, unit), person_id=person_id, permit="direct")
    if found.verdict not in (Verdict.ALLOWED, Verdict.DENIED):
        raise LookupError("direct could not be asked")
    return found.verdict is Verdict.ALLOWED


class DirectChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for the graph contract: a person is told of
    their own lines, under their canonical or a former id, while `direct` is allowed on the
    primary unit. Denied reaches nothing; an access answer that is neither is no reach."""

    def __init__(self, access: DirectAccess, primary_unit: Callable[[], str | None]) -> None:
        self._access = access
        self._primary_unit = primary_unit

    async def reach(self, person_id: str) -> OwnLinesView | None:
        try:
            unit = self._primary_unit()
            if unit is None:
                return OwnLinesView(frozenset())
            result = await self._access.check(
                scope=Scope(ScopeKind.UNIT, unit), person_id=person_id, permit="direct",
            )
            if result.verdict is Verdict.DENIED:
                return OwnLinesView(frozenset())
            if result.verdict is not Verdict.ALLOWED:
                return None
            former = await self._access.former_persons(person_id)
            return OwnLinesView(frozenset({person_id, *former}))
        except Exception as exc:  # noqa: BLE001 — no answer is no reach; names no person
            log.info("direct audience unanswered: %s", type(exc).__name__)
            return None


class DraftChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for the drafts feed: a person is told of
    what they asked for, under their canonical or a former id."""

    def __init__(self, access: DirectAccess) -> None:
        self._access = access

    async def reach(self, person_id: str) -> OwnLinesView | None:
        try:
            former = await self._access.former_persons(person_id)
        except Exception as exc:  # noqa: BLE001 — no answer is no reach; names no person
            log.info("draft audience unanswered: %s", type(exc).__name__)
            return None
        return OwnLinesView(frozenset({person_id, *former}))
