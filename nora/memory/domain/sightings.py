"""A sighting: the claim that a held item shows one person, cited to the item and about them.

Only recognition writes or retires one. It says the person was recognised in a picture and
nothing more, and it is never part of a profile."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, Protocol
from uuid import uuid4

from nora.domain.sightings import Sighting
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    PassContext,
    Proposal,
    Retire,
    Revise,
    RowFacts,
    Scope,
)

SIGHTING_PART = "sighting"
RECOGNITION: Final = "recognition"
#: Beside an item, in place of who is in it: whoever hears this read may not be told.
NOT_TOLD: Final = "not_told"
#: What a sighting's provenance names in place of a trace: the reference it came nearest to.
_NEAREST = "face_reference:"

SightingRefusal = Literal["not_nameable", "already_sighted"]


@dataclass(frozen=True, slots=True)
class HeldSighting:
    """A standing sighting: its claim, and the picture of the reference it rests on."""

    graph_id: str
    reference: str


class SightingConsent(Protocol):
    """Whether a person may be named now, answered under the lock an off takes."""

    async def nameable(
        self, conn: Any, *, unit: str, person_id: str, reference: str, item: str,
        seen_in: Collection[str],
    ) -> tuple[str, ...] | None:
        """Lock the person, then every id they have, or None when they are off, refused a picture
        they were seen in, or no longer hold that reference in the unit."""
        ...


class SightingStore(Protocol):
    """The sightings a unit holds."""

    async def of(self, unit: str, person_id: str) -> tuple[HeldSighting, ...]: ...

    async def people(self, unit: str) -> frozenset[str]: ...

    async def ended(self, unit: str) -> str: ...


def nearest_key(picture: str) -> str:
    return _NEAREST + picture


def nearest_picture(key: str | None) -> str:
    return (key or "").removeprefix(_NEAREST)


def is_sighting(data: object) -> bool:
    """Whether a proposal is one. Its person tells it by the operation that writes it, so it cites
    no message of theirs."""
    return isinstance(data, CreateClaim) and data.part == SIGHTING_PART


def misplaced_sighting(
    proposal: Proposal, context: PassContext, base: RowFacts | None,
) -> bool:
    """Whether a sighting is touched by any other occasion, or recognition by any other part."""
    data = proposal.replacement if isinstance(proposal, Revise) else proposal
    part = data.part if isinstance(data, CreateClaim) else base.part if base is not None else None
    if context.occasion == RECOGNITION:
        return part != SIGHTING_PART or not isinstance(proposal, (CreateClaim, Retire))
    return part == SIGHTING_PART


def recognition_context(
    unit: str, revisions: Mapping[str, str | None], *, matcher: str = "",
    at: datetime | None = None,
) -> PassContext:
    """The occasion a sighting is written or ended on."""
    known = {key: value or "" for key, value in revisions.items()}
    return PassContext(
        unit, None, False, RECOGNITION, RECOGNITION, f"{RECOGNITION}:{uuid4()}", "", matcher,
        known.get("rev_code", ""), "", "", known.get("rev_config", ""),
        known.get("rev_identity", ""), known.get("rev_policy", ""), clock=at,
    )


def sighting_claim(unit: str, sighting: Sighting, *, told: bool = False) -> CreateClaim:
    """`told`: the person it names said so. Its words are the same, so they tell nobody."""
    return CreateClaim(
        id=f"claim:{uuid4().hex}", basis="inferred", reasoning="told" if told else "abduced",
        confidence="high",
        scope=Scope(unit, identities=(sighting.person_id,), exposure=None),
        citations=(sighting.item,), part=SIGHTING_PART,
        content=f"Nora recognised {sighting.person_id} in this picture",
        provenance={"trace": nearest_key(sighting.reference), "seen_in": sighting.seen_in},
    )


def sighting_ending(unit: str, claim: str) -> Retire:
    return Retire(
        id=f"claim:{uuid4().hex}", base=claim, basis="inferred", reasoning="abduced",
        confidence="high", scope=Scope(unit, exposure=None), expected_kind="claim",
    )
