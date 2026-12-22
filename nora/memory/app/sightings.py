"""Write what recognition found as claims, through the one admission every claim takes."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from uuid import uuid4

from nora.domain.sightings import Sighting
from nora.memory.app.admission import AdmissionService
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import PassContext, Proposal
from nora.memory.domain.sightings import (
    RECOGNITION,
    SightingStore,
    sighting_claim,
    sighting_ending,
)


class SightingsUnavailableError(RuntimeError):
    """A sighting could be neither written nor refused."""


class AdmittedSightings:
    """Recognition's sightings, each admitted on its own as an inferred claim."""

    def __init__(
        self, admission: AdmissionService, store: SightingStore,
        revisions: Callable[[], Mapping[str, str | None]],
    ) -> None:
        self._admission = admission
        self._store = store
        self._revisions = revisions

    async def record(self, unit: str, sightings: Sequence[Sighting]) -> int:
        new = 0
        for entry in sightings:
            new += await self._admit(
                unit, sighting_claim(unit, entry), entry.item, matcher=entry.matcher)
        return new

    async def retire_unsupported(self, unit: str, person_id: str, *, still: Collection[str]) -> int:
        ended = 0
        for held in await self._store.of(unit, person_id):
            if held.reference not in still:
                ended += await self._admit(
                    unit, sighting_ending(unit, held.graph_id), held.graph_id)
        return ended

    async def people(self, unit: str) -> frozenset[str]:
        return await self._store.people(unit)

    async def _admit(
        self, unit: str, proposal: Proposal, shown: str, *, matcher: str = "",
    ) -> int:
        """1 when written, 0 when refused: held already, or a person who may not be named."""
        revisions = {key: value or "" for key, value in self._revisions().items()}
        context = PassContext(
            unit, None, False, RECOGNITION, RECOGNITION, f"{RECOGNITION}:{uuid4()}", "", matcher,
            revisions.get("rev_code", ""), "", "", revisions.get("rev_config", ""),
            revisions.get("rev_identity", ""), revisions.get("rev_policy", ""),
        )
        [outcome] = (await self._admission.admit((proposal,), context, (shown,))).outcomes
        if isinstance(outcome, Stored):
            return 1
        if isinstance(outcome, Refusal):
            return 0
        raise SightingsUnavailableError("a sighting could not be written")
