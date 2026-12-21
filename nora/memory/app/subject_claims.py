"""Read use case for `GET /v1/graph/claims`: claims Nora holds about the signed-in viewer."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, TypeVar

from nora.agent.egress import mask_coordinates
from nora.domain.api import (
    MAX_PAGE_LIMIT,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.lineage import split_room
from nora.domain.managed import CheckResult, PersonLifecycle
from nora.domain.managed_ports import BindingStore

log = logging.getLogger("nora.memory.subject_claims")

T = TypeVar("T")

DEFAULT_READ_TIMEOUT_SECONDS = 5.0

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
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
TextScreen = Callable[[str], str | None]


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


@dataclass(frozen=True)
class ClaimSourceAuthorView:
    """An active person who authored a visible message source."""

    id: str
    name: str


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


class _NotVisible(Exception):  # noqa: N818 — becomes the `nothing_found` answer
    """The unit does not exist or the viewer may not read it: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Authority could not be reached or changed while the read was in flight."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _to_utc_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        return value.astimezone(UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    raise ValueError(f"unsupported timestamp value: {type(value).__name__}")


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
        clock: Callable[[], datetime] = _now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._read = read
        self._bindings = bindings
        self._viewer_access = viewer_access
        self._screen = screen
        self._room_label = room_label
        self._clock = clock
        self._read_timeout = read_timeout

    async def _access(self, viewer: str) -> ViewerScopeSnapshot:
        result = await self._viewer_access(viewer)
        if isinstance(result, CheckResult):
            raise _Unsettled
        return result

    async def _answer(self, work: Callable[[], Awaitable[T]]) -> Read[T]:
        observed_at = self._clock()
        try:
            payload = await work()
        except _NotVisible:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=observed_at,
                source=_CLAIMS_SOURCE,
                scope=_SELF_SCOPE,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed; never log unit, viewer or text
            log.error("%s read failed: error=%s", _CLAIMS_SOURCE, type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE,
                payload=None,
                observed_at=observed_at,
                source=_CLAIMS_SOURCE,
                scope=_SELF_SCOPE,
                failed_sources=(_CLAIMS_SOURCE,),
                complete=False,
            )
        return Read(
            outcome=ReadOutcome.OK,
            payload=payload,
            observed_at=observed_at,
            source=_CLAIMS_SOURCE,
            scope=_SELF_SCOPE,
        )

    def _safe_text(self, raw: str) -> str | None:
        # Mask coordinates regardless of content_checks, then apply the reply + canary screen.
        masked = mask_coordinates(raw)
        return None if self._screen(masked) else masked

    def _room_name(self, origin_room: str | None, rooms: frozenset[RoomKey]) -> str | None:
        if self._room_label is None or not origin_room:
            return None
        platform, conversation_id = split_room(origin_room)
        if platform is None or (platform, conversation_id) not in rooms:
            return None
        label = self._room_label(platform, conversation_id)
        return self._safe_text(label) if label else None

    async def _active_authors(
        self, raw_ids: set[str],
    ) -> dict[str, ClaimSourceAuthorView]:
        authors: dict[str, ClaimSourceAuthorView] = {}
        for raw_id in raw_ids:
            if not raw_id:
                continue
            canonical = await self._bindings.canonical_person(raw_id)
            if canonical is None:
                continue
            person = await self._bindings.person(canonical)
            if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
                continue
            if await self._bindings.identity_held(canonical) is not False:
                continue
            name = self._safe_text(person.display_name or canonical)
            if name is None:
                continue
            authors[raw_id] = ClaimSourceAuthorView(id=canonical, name=name)
        return authors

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
            said_at = _to_utc_datetime(entry["said_at"])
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
        asserted_at = _to_utc_datetime(claim["asserted_at"])
        raw_disputed = claim.get("disputed_at")
        disputed_at = _to_utc_datetime(raw_disputed) if raw_disputed is not None else None

        prediction: str | None = None
        window_end: datetime | None = None
        verdict: ClaimVerdict | None = None
        if part == "guess":
            raw_prediction = claim.get("prediction")
            if isinstance(raw_prediction, str):
                prediction = self._safe_text(raw_prediction)
            raw_window = claim.get("window_end")
            if raw_window is not None:
                window_end = _to_utc_datetime(raw_window)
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
                raise _NotVisible
            raw_claims = await asyncio.wait_for(
                self._read(unit=unit, viewer=viewer, viewer_rooms=before.rooms),
                timeout=self._read_timeout,
            )
            eligible = [claim for claim in raw_claims if claim.get("part") in _SHOWN_PARTS]
            eligible.sort(key=lambda row: str(row["id"]))
            eligible.sort(key=lambda row: _to_utc_datetime(row["asserted_at"]), reverse=True)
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
                raise _Unsettled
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

        return await self._answer(_work)
