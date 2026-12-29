"""Name what talks, pictures and posts are about, and join each to the entities in it. One short
request for each group of people who may read them (docs/design/cognition/loop.md, link)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from nora.agent.room import _key, find_by_name
from nora.domain.blocks import ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.domain.models import PersonRef
from nora.domain.provenance import instruction_sha256
from nora.domain.usage import usage_of_unit
from nora.memory.app.reviser import Asked, answer_entries
from nora.memory.domain.admission import Refusal, ResolvedReferences, decide_admission
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateEntity,
    PassContext,
    RowFacts,
    Scope,
)
from nora.obs.tracing import failed, span

if TYPE_CHECKING:
    from nora.access import IdentityAccess
    from nora.memory.app.admission import AdmissionService
    from nora.memory.domain.retrieval import ReadingRoom
    from nora.obs.metrics import Metrics

log = logging.getLogger("nora.memory.named_entities")

#: What an answer may name. The instruction says what each is.
KINDS = ("place", "game", "subject")
#: In one request, and requests in one run: a group's first comes before any group's second.
MOST_ITEMS, MOST_REQUESTS = 45, 8
MOST_NAMES, MOST_OTHER_NAMES, MOST_KNOWN = 4, 2, 60
ITEM_CHARS, NAME_CHARS = 2000, 80
#: Fewer characters than this, without who said them and the marks of files, are about nothing.
FEWEST_CHARS = 6
_NO_WORDS = re.compile(r"(?m)^[^:\n]{0,80}: |\[[^\]\n]*\]")


class EntitiesToName(Protocol):
    async def to_name(
        self, room: ReadingRoom, came_in: tuple[str, ...], now: datetime,
    ) -> Mapping[str, str]:
        """The text of each talk, picture and post of `came_in`, the newest first, as `room` may
        read it now. One that has not changed since it was joined is left out."""
        ...

    def rows(self, unit: str, ids: frozenset[str], /) -> Awaitable[Mapping[str, RowFacts]]: ...

    async def held(
        self, like: RowFacts,
    ) -> Sequence[tuple[str, str, Sequence[str] | None, Sequence[str]]]:
        """The entities with the very limits of `like`, the most used first: ID, name, other names
        and what is joined to it. One with other limits may be known to others, and is none here."""
        ...


class EntityNaming:
    def __init__(
        self, entities: EntitiesToName, access: IdentityAccess, admission: AdmissionService,
        asked: Asked, metrics: Metrics, screen: Callable[[str], str | None],
        instruction: Callable[[], str],
    ) -> None:
        self._things, self._access, self._screen = entities, access, screen
        self._instruction = instruction
        self._admission, self._asked, self._metrics = admission, asked, metrics

    async def name(
        self, context: PassContext, room: ReadingRoom, came_in: Sequence[str], *, now: datetime,
        most: int = MOST_REQUESTS, seconds: float | None = None,
    ) -> None:
        """Ask about what of `came_in` is not joined yet and write what is named, in so many
        requests and seconds. It raises nothing, counts how each went and sends none again."""
        with span("name_entities"), usage_of_unit(None if context.room else context.unit):
            try:
                async with asyncio.timeout(seconds):
                    await self._name(context, room, tuple(dict.fromkeys(came_in)), now, most)
            except Exception as exc:  # noqa: BLE001 — whoever asked goes on without it
                self._count("timeout" if isinstance(exc, TimeoutError) else "failed", exc)

    def _count(self, outcome: str, exc: Exception | None = None) -> None:
        self._metrics.inc("nora_entity_naming_total", outcome=outcome)
        if exc is not None:
            log.warning("naming entities: %s, error=%s", outcome, type(exc).__name__)
            failed(outcome)

    async def _name(
        self, context: PassContext, room: ReadingRoom, came_in: tuple[str, ...], now: datetime,
        most: int,
    ) -> None:
        instruction = self._instruction()
        # Written at the time the wake reads at: what came later than that it would not see.
        context = replace(
            context, rev_instruction=instruction_sha256(instruction), clock=now)
        texts = {id_: text for id_, text in (
            await self._things.to_name(room, came_in, now)).items()
            if len(_NO_WORDS.sub("", text).strip()) >= FEWEST_CHARS and self._screen(text) is None}
        rows = await self._things.rows(context.unit, frozenset(texts))
        groups: dict[tuple[object, ...], tuple[RowFacts, list[str]]] = {}
        for id_ in texts:
            if id_ in rows and (like := _limits(rows[id_], context)) is not None:
                key = like.origin_room, like.exposure, like.lineage
                groups.setdefault(key, (like, []))[1].append(id_)
        asking = sorted(((turn, like, batch) for like, ids in groups.values()
                         for turn, batch in enumerate(batched(ids, MOST_ITEMS))),
                        key=lambda one: one[0])
        for _, like, batch in asking[:most]:
            asked = {id_: texts[id_] for id_ in batch}
            try:
                self._count(await self._ask(context, instruction, like, asked, room, now))
            except Exception as exc:  # noqa: BLE001 — another group's request may go through
                self._count("failed", exc)

    async def _ask(
        self, context: PassContext, instruction: str, like: RowFacts, texts: Mapping[str, str],
        room: ReadingRoom, now: datetime,
    ) -> str:
        ids = tuple(texts)
        held = await self._things.held(like)
        answer = await self._asked.complete(system=instruction, prompt=render_entities_asked(
            tuple(texts.values()), [name for _, name, *_ in held[:MOST_KNOWN]]))
        entries = answer_entries(answer, len(ids), key="items")
        if entries is None:
            return "unreadable"
        people = await self._access.person_refs()
        # What was forgotten or went on while the model thought is not named by what it said.
        still = (await self._things.to_name(room, ids, now)).items() & texts.items()
        # An entity's own name is worth more than what another is also called.
        known: dict[str, tuple[str, set[str]]] = {}
        ours = [(name, aliases or (), (id_, set(joined))) for id_, name, aliases, joined in held]
        for called, one in (*((name, one) for name, _, one in ours),
                            *((other, one) for _, also, one in ours for other in also)):
            known.setdefault(_key(called), one)
        joined = [await self._join(context, id_, names, known)
                  for n, id_ in enumerate(ids, 1) if (id_, texts[id_]) in still
                  for names in _names(entries.get(n, {}).get("entities"), people)]
        return "named" if any(joined) else "nothing"

    async def _join(
        self, context: PassContext, source: str, names: tuple[str, ...],
        known: dict[str, tuple[str, set[str]]],
    ) -> bool:
        keys = [_key(name) for name in names]
        edge, entity = _new(source, context.unit, *names)
        held = next((known[key] for key in keys if key in known), None)
        id_, joined = held or (entity.id, set())
        if source in joined:
            return False
        proposals = (entity, edge) if held is None else (replace(edge, target=id_),)
        result = await self._admission.admit(proposals, context, (source, *(held or ())[:1]))
        if stored := all(isinstance(outcome, Stored) for outcome in result.outcomes):
            joined.add(source)
            if held is None:
                known.update(dict.fromkeys(keys, (id_, joined)))
        return stored


def _limits(source: RowFacts, context: PassContext) -> RowFacts | None:
    """What a new entity that `source` names would be: only its limits count."""
    edge, entity = _new(source.id, context.unit, "any entity")
    choice = decide_admission(
        edge, context, {source.id}, {source.id: source}, ResolvedReferences({}, {}),
        topics=(entity,))
    return None if isinstance(choice, Refusal) else choice.topics[0].row


def _new(source: str, unit: str, name: str, *aliases: str) -> tuple[AddEdge, CreateEntity]:
    entity = CreateEntity(
        id=f"entity:{uuid4().hex}", basis="inferred", scope=Scope(unit, exposure=None),
        reasoning="deduced", confidence="medium", citations=(source,), name=name,
        aliases=aliases)
    return AddEdge(
        id=f"edge:{uuid4().hex}", basis="inferred", scope=entity.scope, reasoning="deduced",
        confidence="medium", type="about", source=source, target=entity.id), entity


def _names(entities: object, people: Sequence[PersonRef]) -> list[tuple[str, ...]]:
    """What an answer calls each entity of one text, its name first, as far as that is any name."""
    def fit(name: object) -> str:
        fits = (isinstance(name, str) and len(name) <= NAME_CHARS and _key(name) != ""
                and not find_by_name(people, name))
        return str(name).strip() if fits else ""

    found = []
    for entity in entities if isinstance(entities, list) else ():
        if (isinstance(entity, dict) and entity.get("kind") in KINDS
                and (name := fit(entity.get("name")))):
            also = entity.get("also")
            others = [other for one in (also if isinstance(also, list) else ())
                      if (other := fit(one)) and _key(other) != _key(name)]
            found.append((name, *others[:MOST_OTHER_NAMES]))
    return found[:MOST_NAMES]


def render_entities_asked(texts: Sequence[str], known: Sequence[str]) -> str:
    return assemble([
        ContextBlock(name="known_entities", order=1, body=compose_body(render_elements(
            known, tag="entity", attrs=lambda name, _: (("name", name),), body=lambda _: None))),
        ContextBlock(name="texts_to_name", order=2, body=compose_body(render_elements(
            texts, tag="text", attrs=lambda _, n: (("n", str(n)),),
            body=lambda text: text[:ITEM_CHARS]))),
    ], sep="\n\n")
