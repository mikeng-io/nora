"""What a claim is about besides people, by the names its writer gave. Nothing is looked up here."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

from nora.domain.graph_registration import Exposure, InputScope
from nora.domain.names import name_key
from nora.memory.domain.admission import Admitted, Refusal, fields, row_lineage
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    CreateEntity,
    Link,
    Proposal,
    Revise,
    RowFacts,
)
from nora.memory.domain.deeds import is_self_act_record
from nora.memory.domain.events import places_from_json
from nora.memory.domain.told_of import acquaintances_in


def given_in(proposals: Iterable[Proposal], shown: Collection[str]) -> dict[str, str]:
    """The shown ID that the notes of a call give each name with."""
    return {key: one.same_as for claim in map(fields, proposals) if isinstance(claim, CreateClaim)
            for one in claim.entities if one.same_as and one.same_as in shown for key in one.keys}


def with_given(proposal: Proposal, given: Mapping[str, str]) -> Proposal:
    """The proposal with the ID that another one of its call gives a name, or made for it."""
    claim = fields(proposal)
    if not isinstance(claim, CreateClaim) or not given:
        return proposal
    claim = replace(claim, entities=tuple(
        replace(one, same_as=one.same_as or next(filter(None, map(given.get, one.keys)), None))
        for one in claim.entities))
    return replace(proposal, replacement=claim) if isinstance(proposal, Revise) else claim


def with_named(
    choice: Admitted, shown: Collection[str], rows: Mapping[str, RowFacts],
    members: Collection[str],
) -> Admitted | Refusal:
    """The claim linked to each thing given by its ID and to a new one for every other name, or the
    question which of the things held is meant. The claim keeps its limits."""
    claim, note = cast(CreateClaim, fields(choice.proposal)), choice.row
    kept = {name_key(place.name) for place in (
        places_from_json(choice.base.parts.get("places")) if choice.base else ())}
    said: dict[str, Any] = {
        "basis": "inferred", "reasoning": claim.reasoning, "confidence": claim.confidence}
    cites = [id_ for id_ in claim.citations if not is_self_act_record(rows[id_])]
    linked = {link.target for link in choice.links if link.type == "about"}
    topics, about, unlinked = [], [], []
    like: list[tuple[int, str]] = []
    made: dict[str, str] = {}
    for one in claim.entities:
        id_, limits = one.same_as, InputScope(cast(Exposure, note.exposure), note.lineage)
        if id_ is None and one.place and name_key(one.name) in kept:
            continue
        thing = rows.get(id_) if id_ is not None and id_ in shown else None
        if (one.name in members or not cites) if id_ is None else (
                thing is None or (thing.kind, thing.state) != ("entity", "admitted")
                or thing.pointer_kind is not None or id_ in acquaintances_in(thing.lineage)):
            unlinked.append(one.name)
            continue
        if thing is not None:
            id_, limits = thing.id, InputScope(
                cast(Exposure, thing.exposure), row_lineage(thing, unit_pass=True))
        else:
            like += enumerate(claim.alike.get(name_key(one.name), ()))
            id_ = f"entity:{uuid4().hex}"
            aliases = tuple(name for name in one.aliases if name not in members)
            topics.append(Admitted(
                CreateEntity(id=id_, scope=claim.scope, name=one.name, aliases=aliases, **said),
                replace(note, id=id_, kind="entity", state="admitted", identities=()),
                tuple(Link(type="cites", source=id_, target=cited, **said) for cited in cites)))
            made |= {name_key(name): id_ for name in (one.name, *aliases)}
        if id_ not in linked:
            linked.add(id_)
            about.append((Link(type="about", source=note.id, target=id_, **said), limits))
    if like:  # Nothing is stored before its writer has said whether it is one of these.
        first = dict.fromkeys(id_ for _, id_ in sorted(like, key=lambda found: found[0]))
        return Refusal("entity_like", "entities", " ".join([*first][:3]))
    return replace(choice, topics=(*choice.topics, *topics), about=tuple(about),
                   unlinked=tuple(unlinked), made=made)
