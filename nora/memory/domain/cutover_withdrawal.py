"""Decide what a withdrawal in production does to the imported graph, without any SQL.

Evidence has one standing. A claim or an intention is withdrawn when it cites withdrawn evidence and
nothing readable is left, or cites nothing and rests only on withdrawn claims.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from nora.memory.domain.cutover_rules import GraphImportError

#: `expired` evidence left by retention, and `replaced` evidence has another id now.
Standing = Literal["readable", "withdrawn", "expired", "replaced"]
ListKind = Literal["lost_row", "dispute", "revision", "intention", "person", "room"]
Verdict = Literal["expired", "withdrawn", "keep"]

_VERDICTS: Mapping[ListKind, frozenset[Verdict]] = MappingProxyType({
    "lost_row": frozenset({"expired", "withdrawn"}),
    "revision": frozenset({"keep", "withdrawn"}),
    "intention": frozenset({"keep", "withdrawn"}),
    "person": frozenset({"keep", "withdrawn"}),
    "room": frozenset({"keep", "withdrawn"}),
})


@dataclass(frozen=True, slots=True, order=True)
class ListedItem:
    """One case only the operator can decide: ids, never content."""

    kind: ListKind
    unit: str
    ref: str


@dataclass(frozen=True, slots=True)
class Rulings:
    """The operator's verdicts. A dispute names the claims it reaches, which may be none."""

    verdicts: Mapping[ListedItem, Verdict] = field(default_factory=dict)
    disputes: Mapping[ListedItem, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        wrong = [
            item for item, verdict in self.verdicts.items()
            if verdict not in _VERDICTS.get(item.kind, frozenset())
        ]
        wrong.extend(item for item in self.disputes if item.kind != "dispute")
        if wrong:
            raise GraphImportError(
                "invalid_ruling", f"{len(wrong)} ruling(s) don't fit the kind of their case",
                details=tuple(f"{i.kind}:{i.unit}:{i.ref}" for i in sorted(wrong)),
            )


@dataclass(frozen=True, slots=True)
class GraphNode:
    """A claim or an intention, with what it cites and the claims it rests on."""

    id: str
    state: str
    replaces: str | None = None
    cites: frozenset[str] = frozenset()
    rests: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class WithdrawalPlan:
    hide_claims: tuple[str, ...]
    tombstone_intentions: tuple[str, ...]
    recount_claims: tuple[str, ...]
    listed: tuple[ListedItem, ...]


class _Claims:
    """The claims of one unit, where a withdrawal reaches every revision of a claim."""

    def __init__(self, claims: Iterable[GraphNode], revoked: Iterable[str]) -> None:
        self.nodes = {node.id: node for node in claims}
        self._family: dict[str, str] = {}
        for node in self.nodes.values():
            if node.replaces in self.nodes:
                self._family[self._root(node.id)] = self._root(node.replaces)
        self.members: dict[str, list[GraphNode]] = defaultdict(list)
        for node in self.nodes.values():
            self.members[self._root(node.id)].append(node)
        self._withdrawn = {
            self._root(node.id) for node in self.nodes.values() if node.state == "hidden"
        }
        self.already = frozenset(self._withdrawn)
        for claim_id in revoked:
            self.withdraw(claim_id)

    def _root(self, claim_id: str) -> str:
        while (parent := self._family.get(claim_id, claim_id)) != claim_id:
            claim_id = parent
        return claim_id

    def withdraw(self, claim_id: str) -> None:
        if claim_id in self.nodes:
            self._withdrawn.add(self._root(claim_id))

    def withdrawn(self, claim_id: str) -> bool:
        return claim_id in self.nodes and self._root(claim_id) in self._withdrawn

    def readable(self, claim_id: str) -> bool:
        node = self.nodes.get(claim_id)
        return node is not None and node.state != "tombstoned" and not self.withdrawn(claim_id)

    def current(self, claim_id: str) -> list[GraphNode]:
        family = self.members[self._root(claim_id)]
        return [node for node in family if node.state not in ("superseded", "tombstoned")]

    def newly_withdrawn(self) -> list[str]:
        """The rows to hide: the current revisions, or every older one when there is no current."""
        out: list[str] = []
        for root in sorted(self._withdrawn - self.already):
            family = self.members[root]
            rows = self.current(root) or [n for n in family if n.state != "tombstoned"]
            out.extend(node.id for node in rows)
        return out


def _evidence(node: GraphNode, standing: Mapping[str, Standing]) -> set[Standing]:
    """A cited topic or pointer has no standing: it is no evidence."""
    return {standing[ref] for ref in node.cites if ref in standing}


def _lost_its_ground(
    node: GraphNode, standing: Mapping[str, Standing], claims: _Claims,
) -> bool:
    if evidence := _evidence(node, standing):
        return "withdrawn" in evidence and "readable" not in evidence
    return (
        any(claims.withdrawn(ref) for ref in node.rests)
        and not any(claims.readable(ref) for ref in node.rests)
    )


def plan_withdrawals(
    unit: str, *,
    claims: Iterable[GraphNode],
    intentions: Iterable[GraphNode],
    standing: Mapping[str, Standing],
    withdrawn: Iterable[str],
    rulings: Rulings,
) -> WithdrawalPlan:
    """Plan one unit. `withdrawn` names the claims and intentions a ruling withdraws outright.

    A revision or an intention that lost its ground is listed and, until it is ruled on, taken as
    withdrawn, so that a ruling nobody gave exposes nothing.
    """
    withdrawn = frozenset(withdrawn)
    graph = _Claims(claims, withdrawn)
    listed: set[ListedItem] = set()
    changed = True
    while changed:
        changed = False
        # Current claims settle first: an older revision is a question only if its claim stays.
        for older in (False, True):
            for node in graph.nodes.values():
                if (
                    (node.state == "superseded") != older or not graph.readable(node.id)
                    or not _lost_its_ground(node, standing, graph)
                ):
                    continue
                if older and graph.current(node.id):
                    item = ListedItem("revision", unit, node.id)
                    listed.add(item)
                    if rulings.verdicts.get(item) == "keep":
                        continue
                graph.withdraw(node.id)
                changed = True
            if changed:
                break
    gone = []
    for node in intentions:
        if node.state == "tombstoned":
            continue
        if node.id in withdrawn:
            gone.append(node.id)
        elif _lost_its_ground(node, standing, graph):
            item = ListedItem("intention", unit, node.id)
            listed.add(item)
            if rulings.verdicts.get(item) != "keep":
                gone.append(node.id)
    recount = [
        node.id for node in graph.nodes.values()
        if node.state in ("live", "awaiting_weighing") and graph.readable(node.id)
        and _evidence(node, standing) & {"withdrawn", "replaced"}
    ]
    return WithdrawalPlan(
        tuple(graph.newly_withdrawn()), tuple(sorted(gone)), tuple(sorted(recount)),
        tuple(sorted(listed)),
    )
