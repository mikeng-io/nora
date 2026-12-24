"""Find the stored claims and intentions that are stricter than their sources explain.

A row once took its exposure from the pointer entity it is about too, so nearly every claim about a
person was stored `internal`. This applies the rule admission writes with now to the rows already
stored, and only ever lowers one. A row stays when any doubt is left about its sources.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from graphlib import TopologicalSorter
from typing import Literal, cast

from nora.domain.graph_registration import (
    EXPOSURE_ORDER,
    Exposure,
    InputScope,
    aggregate_minimum_exposure,
    inherited_scope,
)
from nora.domain.lineage import Lineage
from nora.memory.domain.admission import row_lineage
from nora.memory.domain.admission_proposals import RowFacts, restricting_inputs

#: Lessons and skills rest on Nora's own acts, a grade on its judge, a sighting on a picture.
REPAIRED_PARTS = frozenset({"fact", "trait", "guess", "situation"})

Outcome = Literal[
    "lowered", "external_already", "operator", "other_part", "not_admitted",
    "source_unavailable", "no_evidence", "source_demands", "unexplained",
]


@dataclass(frozen=True, slots=True)
class StoredLinks:
    """What a stored row was written from, beside its own planes."""

    base: str | None
    targets: tuple[str, ...]
    #: A pass proposed it. An imported reminder was made internal on purpose, by no pass.
    admitted: bool
    #: Every link it was written with is still live.
    whole: bool = True


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Outcome
    stored: Exposure
    exposure: Exposure


def _strictest(exposures: Iterable[str], minimum: Exposure = "external") -> Exposure:
    return inherited_scope(
        (InputScope(cast(Exposure, exposure), Lineage()) for exposure in exposures),
        build_lineage=Lineage(), minimum=minimum,
    ).exposure


def demanded(row: RowFacts, parents: Iterable[str] = ()) -> RowFacts:
    """The source, never less strict than its kind or the exposure of its parents demands."""
    minimum: Exposure = "external"
    if row.kind == "aggregate" and row.table is not None:
        minimum = aggregate_minimum_exposure(row.table, row_lineage(row, unit_pass=True))
    return replace(row, exposure=_strictest((row.exposure, *parents), minimum))


def decide_exposures(
    facts: Mapping[str, RowFacts], links: Mapping[str, StoredLinks],
) -> dict[str, Decision]:
    """Decide each row of `links`, its sources first. A row or source missing from `facts` could
    not be read, or was revoked or forgotten."""
    order: TopologicalSorter[str] = TopologicalSorter({
        id_: [ref for ref in (link.base, *link.targets) if ref is not None and ref in links]
        for id_, link in links.items()
    })
    decided: dict[str, Decision] = {}
    for id_ in order.static_order():
        if (row := facts.get(id_)) is not None:
            decided[id_] = _decide(row, links[id_], facts, decided)
    return decided


def _decide(
    row: RowFacts, link: StoredLinks, facts: Mapping[str, RowFacts],
    decided: Mapping[str, Decision],
) -> Decision:
    stored = cast(Exposure, row.exposure)

    def kept(outcome: Outcome) -> Decision:
        return Decision(outcome, stored, stored)

    if stored == "external":
        return kept("external_already")
    if stored == "operator":
        return kept("operator")
    if row.kind == "claim" and row.part not in REPAIRED_PARTS:
        return kept("other_part")
    if not link.admitted:
        return kept("not_admitted")
    refs = (*link.targets, *((link.base,) if link.base is not None else ()))
    held = tuple(facts[ref] for ref in refs if ref in facts and facts[ref].state != "tombstoned")
    if not link.whole or len(held) != len(refs):
        return kept("source_unavailable")
    inputs = restricting_inputs(held)
    if not any(source.pointer_kind is None for source in inputs):
        return kept("no_evidence")
    exposure = _strictest(
        decided[source.id].exposure if source.id in decided else source.exposure
        for source in inputs
    )
    # With what a base and the pointers held, the exposure the older rule wrote.
    explained = _strictest(source.exposure for source in held)
    if EXPOSURE_ORDER.index(exposure) >= EXPOSURE_ORDER.index(stored):
        return kept("source_demands")
    if EXPOSURE_ORDER.index(explained) < EXPOSURE_ORDER.index(stored):
        # Not even the pointers explain it: something asked for this on purpose.
        return kept("unexplained")
    return Decision("lowered", stored, exposure)
