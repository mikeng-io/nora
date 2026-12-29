"""Join a talk, picture or post to the things it names (docs/design/cognition/graph.md)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from uuid import uuid4

from nora.agent.room import find_by_name
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission import Refusal, row_lineage
from nora.memory.domain.admission_ports import AdmissionStore, HeldThing, Stored, Unavailable
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateEntity,
    LinkThings,
    PassContext,
    Proposal,
    RowFacts,
    Scope,
    Thing,
)
from nora.memory.domain.registration import NAMING_SOURCES
from nora.memory.domain.told_of import acquaintances_in

Outcome = Stored | Refusal | Unavailable
#: Admits one edge, with the entity it brings into being, for rows shown to the pass.
Admit = Callable[[Proposal, set[str], tuple[Proposal, ...]], Awaitable[Outcome]]


async def link_things(
    proposal: LinkThings, context: PassContext, shown: set[str], *,
    store: AdmissionStore, identity: AdmissionIdentity, admit: Admit,
) -> Outcome:
    """Each thing under its name: the one held, where all who may read the talk may know of it,
    else one made for them. That another is held elsewhere is told to nobody."""
    if proposal.source not in shown:
        return Refusal("citation_not_shown", "source")
    source = await store.talk_of(context.unit, proposal.source) or proposal.source
    talk = (await store.read(context.unit, frozenset({source}))).get(source)
    if talk is None or talk.table not in NAMING_SOURCES or talk.state != "live":
        return Refusal("illegal_endpoints", "source")
    people = await identity.people_of(talk)
    for thing in proposal.things:
        if any(find_by_name(people, name) for name in (thing.name, *thing.aliases)):
            return Refusal("names_a_person", "things", thing.name)
    things: list[tuple[str, str]] = []
    known: list[str] = []
    for thing in proposal.things:
        held = await _held(thing, talk, context, store, identity)
        outcome: Outcome | None = None
        if held is None:
            made = _entity(thing, source, context.unit)
            things.append((thing.name, made.id))
            outcome = await admit(_about(source, made.id, context.unit), shown | {source}, (made,))
        else:
            id_ = held.row.id
            if id_ in acquaintances_in(held.row.lineage):
                return Refusal("names_a_person", "things", thing.name)
            things.append((thing.name, id_))
            known.append(id_)
            if not held.linked:
                outcome = await admit(
                    _about(source, id_, context.unit), shown | {source, id_}, ())
        if isinstance(outcome, Unavailable):
            # Sent again, it finds whatever was written, so nothing has to be read back first.
            return replace(outcome, commit_uncertain=False)
        if isinstance(outcome, Refusal):
            return outcome
    return Stored(source, things=tuple(things), known=tuple(known))


async def _held(
    thing: Thing, talk: RowFacts, context: PassContext, store: AdmissionStore,
    identity: AdmissionIdentity,
) -> HeldThing | None:
    found = await store.things_called(context.unit, thing, talk.id)
    for one in sorted(found, key=lambda one: not one.linked):
        if _as_open(one.row, talk, context) or await identity.open_to_readers_of(one.row, talk):
            return one
    return None


def _as_open(held: RowFacts, talk: RowFacts, context: PassContext) -> bool:
    """Whether `held` has no source that the talk has not, as one made from the talk has none."""
    sources = set(held.lineage.entries())
    return bool(sources) and held.origin_room in (None, talk.origin_room) and sources <= set(
        row_lineage(talk, unit_pass=context.room is None).entries())


def _entity(thing: Thing, source: str, unit: str) -> CreateEntity:
    return CreateEntity(
        id=f"entity:{uuid4().hex}", basis="inferred", scope=Scope(unit, exposure=None),
        reasoning="deduced", confidence="medium", citations=(source,), name=thing.name,
        aliases=tuple(name for name in thing.aliases if name != thing.name))


def _about(source: str, thing: str, unit: str) -> AddEdge:
    return AddEdge(
        id=f"edge:{uuid4().hex}", basis="inferred", scope=Scope(unit, exposure=None),
        reasoning="deduced", confidence="medium", type="about", source=source, target=thing)
