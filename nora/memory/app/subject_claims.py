"""Read use case for `GET /v1/graph/claims`: claims Nora holds about the signed-in viewer."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, get_args

from nora.domain.api import MAX_PAGE_LIMIT, NamedRoom, Page, Read
from nora.domain.managed import CheckResult
from nora.domain.managed_ports import BindingStore
from nora.domain.sent import SentThing, words_and_sent
from nora.memory.app.api_reads import DEFAULT_READ_TIMEOUT_SECONDS as DEFAULT_READ_TIMEOUT_SECONDS
from nora.memory.app.api_reads import (
    ActivePerson,
    NotVisible,
    ReleaseGuard,
    RoomKey,
    Unsettled,
    in_turns,
    now_utc,
    to_utc,
)
from nora.memory.app.api_reads import PrimaryRoom as PrimaryRoom
from nora.memory.app.api_reads import RoomLabel as RoomLabel
from nora.memory.app.api_reads import TextScreen as TextScreen
from nora.memory.app.sent_things import screened
from nora.memory.domain.graph import Confidence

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
_CONFIDENCES: dict[str, Confidence] = {level: level for level in get_args(Confidence)}
_GUESS_VERDICTS: dict[str, ClaimVerdict] = {
    "confirmed": "confirmed",
    "refuted": "refuted",
    "expired": "expired",
    "holds": "holds",
    "weakened": "weakened",
}


class SubjectClaimsRead(Protocol):
    """Pinned subject-claim reader (`SqlSubjectClaims.read`)."""

    def __call__(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[RoomKey],
        newest: int | None = None, outside: bool = False,
    ) -> Awaitable[tuple[dict[str, Any], ...]]: ...


class ViewerScopeSnapshot(Protocol):
    """One viewer's readable units and viewable rooms from managed authority."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def rooms(self) -> frozenset[RoomKey]: ...


ViewerAccess = Callable[[str], Awaitable[ViewerScopeSnapshot | CheckResult]]


@dataclass(frozen=True)
class ClaimSourceView:
    """One visible message cited by a claim, with coordinates masked and screen applied."""

    text: str | None
    said_at: datetime
    said_by: ActivePerson | None
    attached: tuple[SentThing, ...] = ()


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
    #: The span it holds in, as Nora was told; a guess's ends with its window.
    since: datetime | None
    until: datetime | None
    verdict: ClaimVerdict | None
    disputed_at: datetime | None
    room: NamedRoom | None
    from_direct_room: bool
    sources: tuple[ClaimSourceView, ...]
    confidence: Confidence | None
    #: The parts beside its text; none where that is withheld.
    title: str | None
    summary: str | None
    attribute: str | None
    value: str | None
    #: The matter in the same list that it is a part of.
    under: str | None = None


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
        primary_room: PrimaryRoom | None = None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._read = read
        self._viewer_access = viewer_access
        self._room_label = room_label
        self._primary_room = primary_room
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

    async def _active_authors(self, raw_ids: set[str]) -> dict[str, ActivePerson]:
        return await self._guard.active_people(raw_ids)

    def _shape_sources(
        self,
        evidence: list[dict[str, Any]],
        authors: dict[str, ActivePerson],
    ) -> tuple[ClaimSourceView, ...]:
        sources: list[ClaimSourceView] = []
        for entry in evidence:
            if entry.get("kind") != "message":
                continue
            raw_text = entry.get("text")
            if not isinstance(raw_text, str):
                continue
            words, things = words_and_sent(raw_text)
            text = self._safe_text(words) if words else None
            shows = entry.get("shows") or {}
            attached = screened((
                replace(thing, description=shows.get(thing.handle) or thing.description)
                for thing in things), self._safe_text)
            if text is None and (words or not attached):
                continue
            said_at = to_utc(entry["said_at"])
            raw_person = entry.get("person_id")
            said_by = authors.get(raw_person) if isinstance(raw_person, str) else None
            sources.append(ClaimSourceView(
                text=text, said_at=said_at, said_by=said_by, attached=attached))
        return tuple(sources)

    def _shape_claim(
        self,
        claim: dict[str, Any],
        *,
        unit: str,
        rooms: frozenset[RoomKey],
        authors: dict[str, ActivePerson],
    ) -> ShownClaim:
        part = _SHOWN_PARTS[claim["part"]]
        state = _CLAIM_STATES[claim["state"]]
        raw_reasoning = claim.get("reasoning")
        reasoning = _REASONING_MODES[raw_reasoning] if raw_reasoning is not None else None
        asserted_at = to_utc(claim["asserted_at"])
        raw_disputed = claim.get("disputed_at")
        disputed_at = to_utc(raw_disputed) if raw_disputed is not None else None

        prediction: str | None = None
        raw_since, raw_until = claim.get("valid_from"), claim.get("valid_to")
        verdict: ClaimVerdict | None = None
        if part == "guess":
            raw_prediction = claim.get("prediction")
            if isinstance(raw_prediction, str):
                prediction = self._safe_text(raw_prediction)
            raw_until = claim.get("window_end")
            raw_grade = claim.get("grade")
            if raw_grade is not None:
                verdict = _GUESS_VERDICTS[raw_grade]

        text = self._safe_text(str(claim["content"]))
        title, summary, value = (
            self._safe_text(said) if text is not None and isinstance(said, str) else None
            for said in (claim.get("title"), claim.get("summary"), claim.get("value"))
        )
        return ShownClaim(
            id=str(claim["id"]),
            unit=unit,
            part=part,
            text=text,
            state=state,
            reasoning=reasoning,
            asserted_at=asserted_at,
            prediction=prediction,
            since=to_utc(raw_since) if raw_since is not None else None,
            until=to_utc(raw_until) if raw_until is not None else None,
            verdict=verdict,
            disputed_at=disputed_at,
            room=self._guard.room(claim.get("origin_room"), rooms, self._room_label,
                                  self._primary_room),
            from_direct_room=bool(claim.get("dm_origin")),
            sources=self._shape_sources(claim.get("evidence") or [], authors),
            confidence=_CONFIDENCES.get(claim.get("confidence") or ""),
            title=title,
            summary=summary,
            attribute=claim.get("attribute") if value else None,
            value=value,
            under=claim.get("under"),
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
                self._read(unit=unit, viewer=viewer, viewer_rooms=before.rooms,
                           newest=MAX_PAGE_LIMIT + 1),  # one more says whether there are any
                timeout=self._read_timeout,
            )
            eligible = [claim for claim in raw_claims if claim.get("part") in _SHOWN_PARTS]
            eligible.sort(key=lambda row: (row.get("under") is not None, str(row["id"])))
            eligible.sort(key=lambda row: to_utc(row.get("last_said") or row["asserted_at"]),
                          reverse=True)
            complete = len(eligible) <= MAX_PAGE_LIMIT
            selected = eligible[:MAX_PAGE_LIMIT]
            selected.sort(key=lambda row: str(row["id"]))
            selected.sort(key=lambda row: to_utc(row["asserted_at"]), reverse=True)
            source_authors = {
                entry["person_id"]
                for claim in selected
                for entry in (claim.get("evidence") or ())
                if entry.get("kind") == "message" and isinstance(entry.get("person_id"), str)
            }
            authors = await self._active_authors(source_authors)
            items = await in_turns(selected, functools.partial(
                self._shape_claim, unit=unit, rooms=before.rooms, authors=authors))
            after = await self._access(viewer)
            if after.units != before.units or after.rooms != before.rooms:
                raise Unsettled
            return Page(
                items=items,
                order="asserted_at desc,id",
                next_cursor=None,
                complete=complete,
            )

        return await self._guard.answer(_work)
