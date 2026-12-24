"""In-memory `PresencePositionsStore` fake matching `PresenceStore.read_positions`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from nora.domain.presence import (
    MemberPositionData,
    PositionTarget,
    PresenceFix,
    WireState,
)
from nora.domain.presence_events import ADMITTED_FIX_ACCURACY_M, ADMITTED_FIX_WIRE_STATE


@dataclass(frozen=True, slots=True)
class _StoredFix:
    fix_id: int
    unit: str | None
    fix: PresenceFix


@dataclass(frozen=True, slots=True)
class _StoredState:
    state_id: int
    circle_id: str
    person_id: str
    state: WireState
    at_ms: int


class FakePresenceStore:
    """In-memory fake for `PresencePositionsStore`; shares its contract suite with Postgres."""

    def __init__(self) -> None:
        self._fixes: list[_StoredFix] = []
        self._states: list[_StoredState] = []
        self._hidden: set[tuple[str, int]] = set()
        self._next_fix_id = 1
        self._next_state_id = 1

    async def record_fix(self, *, fix: PresenceFix, unit: str | None) -> int:
        fix_id = self._next_fix_id
        self._next_fix_id += 1
        self._fixes.append(_StoredFix(fix_id=fix_id, unit=unit, fix=fix))
        return fix_id

    async def record_member_state(
        self, *, circle_id: str, person_id: str, state: str, at_ms: int,
    ) -> bool:
        parsed = WireState(state)
        state_id = self._next_state_id
        self._next_state_id += 1
        self._states.append(
            _StoredState(
                state_id=state_id,
                circle_id=circle_id,
                person_id=person_id,
                state=parsed,
                at_ms=at_ms,
            )
        )
        return True

    def hide_fix(self, *, unit: str, fix_id: int) -> None:
        self._hidden.add((unit, fix_id))

    async def read_positions(
        self, targets: Sequence[PositionTarget],
    ) -> dict[str, MemberPositionData]:
        out: dict[str, MemberPositionData] = {}
        for target in targets:
            family = frozenset(target.identity_ids)
            units = frozenset(u for u in target.units if u)
            states: dict[str, WireState] = {}
            fixes: dict[str, PresenceFix] = {}
            for circle_id in target.circles:
                matching_states = [
                    row
                    for row in self._states
                    if row.circle_id == circle_id and row.person_id in family
                ]
                if matching_states:
                    newest_state = max(matching_states, key=lambda r: (r.at_ms, r.state_id))
                    states[circle_id] = newest_state.state
                matching_fixes = [
                    row
                    for row in self._fixes
                    if row.unit is not None
                    and row.unit in units
                    and (row.unit, row.fix_id) not in self._hidden
                    and ("", row.fix_id) not in self._hidden
                    and row.fix.circle_id == circle_id
                    and row.fix.person_id in family
                    and row.fix.wire_state.value == ADMITTED_FIX_WIRE_STATE
                    and row.fix.accuracy_m is not None
                    and row.fix.accuracy_m <= ADMITTED_FIX_ACCURACY_M
                ]
                if matching_fixes:
                    newest_fix = max(matching_fixes, key=lambda r: (r.fix.ts, r.fix_id))
                    fx = newest_fix.fix
                    fixes[circle_id] = PresenceFix(
                        circle_id=fx.circle_id,
                        person_id=fx.person_id,
                        ts=fx.ts,
                        lat=fx.lat,
                        lng=fx.lng,
                        wire_state=fx.wire_state,
                        recorded_at=fx.recorded_at,
                        accuracy_m=fx.accuracy_m,
                        is_driving=fx.is_driving,
                        arrived_ms=fx.arrived_ms,
                    )
            out[target.person_id] = MemberPositionData(states=states, fixes=fixes)
        return out

    async def aclose(self) -> None:
        return None
