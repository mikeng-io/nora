"""Name what talks, pictures and posts are about, and join each to the things in it. One short
request for each group of people who may read them (docs/design/cognition/loop.md, link)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from nora.agent.room import _key, find_by_name
from nora.domain.blocks import ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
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

if TYPE_CHECKING:
    from nora.access import IdentityAccess
    from nora.memory.app.admission import AdmissionService
    from nora.memory.domain.retrieval import ReadingRoom
    from nora.obs.metrics import Metrics

log = logging.getLogger("nora.memory.named_things")

#: In one request, and requests in one run: a group's first comes before any group's second.
MOST_ITEMS, MOST_REQUESTS = 45, 8
MOST_NAMES, MOST_KNOWN = 4, 60
ITEM_CHARS, NAME_CHARS = 2000, 80
#: Fewer characters than this, without who said them and the marks of files, are about nothing.
FEWEST_CHARS = 6
_NO_WORDS = re.compile(r"(?m)^[^:\n]{0,80}: |\[[^\]\n]*\]")


class ThingsToName(Protocol):
    async def to_name(
        self, room: ReadingRoom, came_in: tuple[str, ...], now: datetime,
    ) -> Mapping[str, str]:
        """The text of each talk, picture and post of `came_in`, the newest first, as `room` may
        read it now. One that has not changed since it was joined is left out."""
        ...

    async def rows(self, unit: str, ids: frozenset[str]) -> Mapping[str, RowFacts]: ...

    async def held(self, like: RowFacts) -> Sequence[tuple[str, str, Sequence[str]]]:
        """The things with the very limits of `like`, the most used first: the ID, the name and
        what is joined to it. One with other limits may be known to others, and is none here."""
        ...


class ThingNaming:
    def __init__(
        self, things: ThingsToName, access: IdentityAccess, admission: AdmissionService,
        asked: Asked, metrics: Metrics, screen: Callable[[str], str | None],
    ) -> None:
        self._things, self._access, self._screen = things, access, screen
        self._admission, self._asked, self._metrics = admission, asked, metrics

    async def name(
        self, context: PassContext, room: ReadingRoom, came_in: tuple[str, ...], *,
        instruction: str, now: datetime,
    ) -> None:
        """Ask about what of `came_in` is not joined yet and write what is named. How each request
        went is counted, and none is sent again."""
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
        for _, like, batch in asking[:MOST_REQUESTS]:
            asked = {id_: texts[id_] for id_ in batch}
            try:
                outcome = await self._ask(context, instruction, like, asked, room, now)
            except Exception as exc:  # noqa: BLE001 — another group's request may go through
                log.warning("naming things: a request failed, error=%s", type(exc).__name__)
                outcome = "failed"
            self._metrics.inc("nora_thing_naming_total", outcome=outcome)

    async def _ask(
        self, context: PassContext, instruction: str, like: RowFacts, texts: Mapping[str, str],
        room: ReadingRoom, now: datetime,
    ) -> str:
        ids = tuple(texts)
        held = await self._things.held(like)
        answer = await self._asked.complete(system=instruction, prompt=render_things_asked(
            tuple(texts.values()), [name for _, name, _ in held[:MOST_KNOWN]]))
        entries = answer_entries(answer, len(ids), key="items")
        if entries is None:
            return "unreadable"
        people = await self._access.person_refs()
        # What was forgotten or went on while the model thought is not named by what it said.
        still = (await self._things.to_name(room, ids, now)).items() & texts.items()
        known = {_key(name): (id_, joined) for id_, name, joined in reversed(held)}
        joined = [await self._join(context, id_, name, known)
                  for n, id_ in enumerate(ids, 1) if (id_, texts[id_]) in still
                  for name in _names(entries.get(n, {}).get("things"))
                  if not find_by_name(people, name)]
        return "named" if any(joined) else "nothing"

    async def _join(
        self, context: PassContext, source: str, name: str,
        known: dict[str, tuple[str, Sequence[str]]],
    ) -> bool:
        held, joined = known.get(_key(name), (None, ()))
        if source in joined:
            return False
        edge, thing = _new(source, context.unit, name)
        proposals = (thing, edge) if held is None else (replace(edge, target=held),)
        result = await self._admission.admit(proposals, context, filter(None, (source, held)))
        if stored := all(isinstance(outcome, Stored) for outcome in result.outcomes):
            known.setdefault(_key(name), (thing.id, (source,)))
        return stored


def _limits(source: RowFacts, context: PassContext) -> RowFacts | None:
    """What a new thing that `source` names would be: only its limits count."""
    edge, thing = _new(source.id, context.unit, "any thing")
    choice = decide_admission(
        edge, context, {source.id}, {source.id: source}, ResolvedReferences({}, {}),
        topics=(thing,))
    return None if isinstance(choice, Refusal) else choice.topics[0].row


def _new(source: str, unit: str, name: str) -> tuple[AddEdge, CreateEntity]:
    thing = CreateEntity(
        id=f"entity:{uuid4().hex}", basis="inferred", scope=Scope(unit, exposure=None),
        reasoning="deduced", confidence="medium", citations=(source,), name=name)
    return AddEdge(
        id=f"edge:{uuid4().hex}", basis="inferred", scope=thing.scope, reasoning="deduced",
        confidence="medium", type="about", source=source, target=thing.id), thing


def _names(things: object) -> list[str]:
    """The names an answer gives one text, as far as they are any."""
    names = {_key(name): name.strip() for thing in (things if isinstance(things, list) else ())
             if isinstance(thing, dict) and thing.get("kind") in ("place", "game", "subject")
             and isinstance(name := thing.get("name"), str) and len(name) <= NAME_CHARS}
    names.pop("", None)
    return list(names.values())[:MOST_NAMES]


def render_things_asked(texts: Sequence[str], known: Sequence[str]) -> str:
    return assemble([
        ContextBlock(name="known_things", order=1, body=compose_body(render_elements(
            known, tag="thing", attrs=lambda name, _: (("name", name),), body=lambda _: None))),
        ContextBlock(name="texts_to_name", order=2, body=compose_body(render_elements(
            texts, tag="text", attrs=lambda _, n: (("n", str(n)),),
            body=lambda text: text[:ITEM_CHARS]))),
    ], sep="\n\n")
