"""Read use case for `GET /v1/graph/claims`: claims Nora holds about the signed-in viewer."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from nora.domain.api import MAX_PAGE_LIMIT, Page, Read
from nora.domain.lineage import split_room
from nora.domain.managed import CheckResult
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import DEFAULT_READ_TIMEOUT_SECONDS as DEFAULT_READ_TIMEOUT_SECONDS
from nora.memory.app.api_reads import (
    ActivePerson,
    NotVisible,
    ReleaseGuard,
    Unsettled,
    now_utc,
    to_utc,
)
from nora.memory.app.api_reads import TextScreen as TextScreen

_CLAIMS_SOURCE = "graph.claims"

ClaimPart = Literal["fact", "trait", "guess", "situation"]
ClaimState = Literal["current", "disputed", "retired"]
ClaimReasoning = Literal["told", "deduced", "induced", "abduced"]
ClaimVerdict = Literal["confirmed", "refuted", "expired", "holds", "weakened"]

_SHOWN_PARTS: dict[str, ClaimPart] = {
    "fact": "fact",
    "trait": "trait",
    "guess": "guess",
    "situation": "situation",
}
_CLAIM_STATES: dict[str, ClaimState] = {
    "live": "current",
    "awaiting_weighing": "disputed",
    "retired": "retired",
}
_REASONING_MODES: dict[str, ClaimReasoning] = {
    "told": "told",
    "deduced": "deduced",
    "induced": "induced",
    "abduced": "abduced",
}
_GUESS_VERDICTS: dict[str, ClaimVerdict] = {
    "confirmed": "confirmed",
    "refuted": "refuted",
    "expired": "expired",
    "holds": "holds",
    "weakened": "weakened",
}

RoomKey = tuple[str, str]
RoomLabel = Callable[[str, str], str]


class SubjectClaimsRead(Protocol):
    """Pinned subject-claim reader (`SqlSubjectClaims.read`)."""

    def __call__(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[RoomKey],
    ) -> Awaitable[tuple[dict[str, Any], ...]]: ...


class ViewerScopeSnapshot(Protocol):
    """One viewer's readable units and viewable rooms from managed authority."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def rooms(self) -> frozenset[RoomKey]: ...


ViewerAccess = Callable[[str], Awaitable[ViewerScopeSnapshot | CheckResult]]


#: An active person who authored a visible message source.
ClaimSourceAuthorView = ActivePerson


@dataclass(frozen=True)
class ClaimSourceView:
    """One visible message cited by a claim, with coordinates masked and screen applied."""

    text: str
    said_at: datetime
    said_by: ClaimSourceAuthorView | None


@dataclass(frozen=True)
class ShownClaim:
    """One external claim about the viewer, shaped for release on Nora's v1 API."""

    id: str
    unit: str
    part: ClaimPart
    text: str | None
    state: ClaimState
    reasoning: ClaimReasoning | None
    asserted_at: datetime
    prediction: str | None
    window_end: datetime | None
    verdict: ClaimVerdict | None
    disputed_at: datetime | None
    room: str | None
    from_direct_room: bool
    sources: tuple[ClaimSourceView, ...]


class SubjectClaimReads:
    """List external claims Nora holds about one person in one unit under managed authority."""

    def __init__(
        self,
        *,
        read: SubjectClaimsRead,
        bindings: BindingStore,
        viewer_access: ViewerAccess,
        screen: TextScreen,
        room_label: RoomLabel | None = None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._read = read
        self._viewer_access = viewer_access
        self._room_label = room_label
        self._read_timeout = read_timeout
        self._guard = ReleaseGuard(
            source=_CLAIMS_SOURCE, bindings=bindings, screen=screen, clock=clock,
        )

    async def _access(self, viewer: str) -> ViewerScopeSnapshot:
        result = await self._viewer_access(viewer)
        if isinstance(result, CheckResult):
            raise Unsettled
        return result

    def _safe_text(self, raw: str) -> str | None:
        return self._guard.safe_text(raw)

    def _room_name(self, origin_room: str | None, rooms: frozenset[RoomKey]) -> str | None:
        if self._room_label is None or not origin_room:
            return None
        platform, conversation_id = split_room(origin_room)
        if platform is None or (platform, conversation_id) not in rooms:
            return None
        label = self._room_label(platform, conversation_id)
        return self._safe_text(label) if label else None

    async def _active_authors(self, raw_ids: set[str]) -> dict[str, ClaimSourceAuthorView]:
        return await self._guard.active_people(raw_ids)

    def _shape_sources(
        self,
        evidence: list[dict[str, Any]],
        authors: dict[str, ClaimSourceAuthorView],
    ) -> tuple[ClaimSourceView, ...]:
        sources: list[ClaimSourceView] = []
        for entry in evidence:
            if entry.get("kind") != "message":
                continue
            raw_text = entry.get("text")
            if not isinstance(raw_text, str):
                continue
            text = self._safe_text(raw_text)
            if text is None:
                continue
            said_at = to_utc(entry["said_at"])
            raw_person = entry.get("person_id")
            said_by = authors.get(raw_person) if isinstance(raw_person, str) else None
            sources.append(ClaimSourceView(text=text, said_at=said_at, said_by=said_by))
        return tuple(sources)

    def _shape_claim(
        self,
        claim: dict[str, Any],
        *,
        unit: str,
        rooms: frozenset[RoomKey],
        authors: dict[str, ClaimSourceAuthorView],
    ) -> ShownClaim:
        part = _SHOWN_PARTS[claim["part"]]
        state = _CLAIM_STATES[claim["state"]]
        raw_reasoning = claim.get("reasoning")
        reasoning = _REASONING_MODES[raw_reasoning] if raw_reasoning is not None else None
        asserted_at = to_utc(claim["asserted_at"])
        raw_disputed = claim.get("disputed_at")
        disputed_at = to_utc(raw_disputed) if raw_disputed is not None else None

        prediction: str | None = None
        window_end: datetime | None = None
        verdict: ClaimVerdict | None = None
        if part == "guess":
            raw_prediction = claim.get("prediction")
            if isinstance(raw_prediction, str):
                prediction = self._safe_text(raw_prediction)
            raw_window = claim.get("window_end")
            if raw_window is not None:
                window_end = to_utc(raw_window)
            raw_grade = claim.get("grade")
            if raw_grade is not None:
                verdict = _GUESS_VERDICTS[raw_grade]

        return ShownClaim(
            id=str(claim["id"]),
            unit=unit,
            part=part,
            text=self._safe_text(str(claim["content"])),
            state=state,
            reasoning=reasoning,
            asserted_at=asserted_at,
            prediction=prediction,
            window_end=window_end,
            verdict=verdict,
            disputed_at=disputed_at,
            room=self._room_name(claim.get("origin_room"), rooms),
            from_direct_room=bool(claim.get("dm_origin")),
            sources=self._shape_sources(claim.get("evidence") or [], authors),
        )

    async def list_claims(
        self, viewer: str, *, unit: str,
    ) -> Read[Page[ShownClaim]]:
        """Return at most `MAX_PAGE_LIMIT` newest-first claims about `viewer` in `unit`."""

        async def _work() -> Page[ShownClaim]:
            before = await self._access(viewer)
            if unit not in before.units:
                raise NotVisible
            raw_claims = await asyncio.wait_for(
                self._read(unit=unit, viewer=viewer, viewer_rooms=before.rooms),
                timeout=self._read_timeout,
            )
            eligible = [claim for claim in raw_claims if claim.get("part") in _SHOWN_PARTS]
            eligible.sort(key=lambda row: str(row["id"]))
            eligible.sort(key=lambda row: to_utc(row["asserted_at"]), reverse=True)
            complete = len(eligible) <= MAX_PAGE_LIMIT
            selected = eligible[:MAX_PAGE_LIMIT]
            source_authors = {
                entry["person_id"]
                for claim in selected
                for entry in (claim.get("evidence") or ())
                if entry.get("kind") == "message" and isinstance(entry.get("person_id"), str)
            }
            authors = await self._active_authors(source_authors)
            after = await self._access(viewer)
            if after.units != before.units or after.rooms != before.rooms:
                raise Unsettled
            items = tuple(
                self._shape_claim(claim, unit=unit, rooms=after.rooms, authors=authors)
                for claim in selected
            )
            return Page(
                items=items,
                order="asserted_at desc,id",
                next_cursor=None,
                complete=complete,
            )

        return await self._guard.answer(_work)
