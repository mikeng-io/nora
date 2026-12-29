"""A link `same matter` between two equals, planted by hand: what it brings to each reading, what
it drags in and what it pushes out. No model is asked.

`run` plants each kind of link of `links.yaml` in a copy of its world and reads it as a reflection
and as an answer in each room do; `table` compares what they got with the same reading without one.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from random import Random
from typing import Any
from unittest.mock import patch

import sqlalchemy as sa
import yaml

from nora.domain.graph_registration import aggregate_graph_id
from nora.infra.sql import create_sql_engine
from nora.infra.sql.graph_writes import write_edges
from nora.memory import EDGES
from nora.memory.adapters import pass_assembly, wake_questions
from nora.memory.adapters.matters import unhang
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.app.retrieval import _Walk
from nora.memory.domain.graph import EdgeDeclaration
from nora.subject.eval_evidence import RunEvidence
from nora.subject.obtain import SemanticClock
from nora.subject.sandbox import eval_live_slot

from .story import HERE, SHOWS, ZONE, Note, Story, stories
from .turn import ask, tracer_provider
from .world import UNIT, Place, _Writer, copy, drop, subject

SAME = "same_matter"
_EQUALS = frozenset({"item", "aggregate"})
#: What may be an end: what happened, never what Nora made of it.
_FIRST_HAND = frozenset({"graph_exchange", "media_item", "rollup_outing", "rollup_colocation"})
#: How long after the later of its two ends a reflection would have made it.
_LATER = timedelta(minutes=20)
_END = {
    "talk": """SELECT x.graph_id FROM graph_exchange x JOIN edge e ON e.src_id = x.graph_id
               AND e.type = 'cites' JOIN messages m ON m.graph_id = e.dst_id
               WHERE m.ts BETWEEN :ms AND :until AND x.state = 'live'""",
    "picture": """SELECT i.graph_id FROM media_item i JOIN messages m ON m.id = i.message_id
                  WHERE m.ts BETWEEN :ms AND :until AND i.state = 'live'""",
    "evening": """SELECT graph_id FROM rollup_outing WHERE state = 'live'
                  AND valid_from_ms BETWEEN :ms AND :until""",
}


#: Within which time after the one it is named by an end began.
_WITHIN = {"talk": timedelta(0), "picture": timedelta(minutes=5), "evening": timedelta(minutes=30)}


def _found(end: str) -> Any:
    """The statement that finds an end by its name."""
    kind, at = end.split()[0], began(end)
    return sa.text(_END[kind]).bindparams(
        ms=int(at.timestamp() * 1000), until=int((at + _WITHIN[kind]).timestamp() * 1000))


@dataclass(frozen=True)
class Given:
    """What is planted in one story, by its kind, and what is asked there afterwards."""

    ask: str
    pairs: dict[str, list[list[str]]]
    undone: datetime | None

    def planted(self, kind: str, story: Story) -> list[list[str]]:
        """The pairs to join. `many` is the wrong one and ten more, `many3` three more: the same
        thing joined to others that have nothing to do with it."""
        wrong = self.pairs["wrong"]
        if not kind.startswith("many"):
            return {"undone": wrong}.get(kind, self.pairs.get(kind, []))
        named = {began(end) for pairs in self.pairs.values() for pair in pairs for end in pair}
        others = [talk.at for talk in story.talks if talk.at not in named
                  and talk.at < began(wrong[0][0]) and not talk.lines[0][1].startswith(SHOWS)]
        picked = Random(story.id).sample(  # noqa: S311 - the same ones each time
            others, int(kind.removeprefix("many") or 10))
        return [*wrong, *([wrong[0][0], f"talk {at.replace(tzinfo=None).isoformat()}"]
                          for at in picked)]

    def kinds(self) -> tuple[str, ...]:
        return ("none", *(kind for kind, pairs in self.pairs.items() if pairs), "many",
                *(("undone",) if self.undone else ()))


def given(file: Path) -> dict[str, Given]:
    return {story: Given(one["ask"], {kind: one[kind] for kind in ("right", "wrong")},
                         began(one["undone"]) if one.get("undone") else None)
            for story, one in yaml.safe_load(file.read_text(encoding="utf-8")).items()}


def began(end: str) -> datetime:
    return datetime.fromisoformat(end.split()[-1]).replace(tzinfo=ZONE)


async def _plant(place: Place, database: str, pairs: list[list[str]]) -> list[str]:
    """Join each pair at its own time in the story; answer the ids of the links."""
    engine, links = create_sql_engine(place.database(database)), []
    try:
        async with engine.begin() as conn:
            # The closed list of kinds, which this copy alone has one more of.
            await conn.exec_driver_sql("ALTER TABLE edge DROP CONSTRAINT ck_edge_type")
        for pair in pairs:
            at = max(map(began, pair)) + _LATER
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "SELECT set_config('nora.subject_clock', :at, true)"), {"at": at.isoformat()})
                ends = []
                for end in pair:
                    [found] = (await conn.scalars(_found(end))).unique().all()
                    ends.append(found)
                # Two equals: the one that is named first says nothing.
                first, second = sorted(ends)
                links.append(link := aggregate_graph_id(SAME, (first, second), None))
                await write_edges(conn, [{
                    "id": link, "kind": "edge", "type": SAME, "basis": "inferred", "unit": UNIT,
                    "reasoning": "deduced", "confidence": "medium",
                    # No limits of its own: whoever may see both its ends sees it.
                    "src_id": first, "dst_id": second, "exposure": "internal",
                    "writer": "reflection", "asserted_at": at, "state": "live"}],
                    dict.fromkeys(ends, "item"), registered_at=at)
    finally:
        await engine.dispose()
    return links


async def _undo(place: Place, story: Story, database: str, links: list[str],
                at: datetime) -> None:
    """Take the links back at that time, as a reflection does with anything it was wrong about."""
    clock = SemanticClock(at, stepped=True)
    async with subject(place, story, database, clock, place.workdir / f"{database}-undo") as nora:
        writer = _Writer(nora, clock, story)
        for link in links:
            await writer.propose(unhang(UNIT, link), (link,))


async def _note(place: Place, story: Story, database: str, pair: list[str]) -> None:
    """A note of Nora's that rests on both ends of a pair."""
    clock = SemanticClock(max(map(began, pair)) + _LATER, stepped=True)
    async with subject(place, story, database, clock, place.workdir / f"{database}-note") as nora:
        writer = _Writer(nora, clock, story)
        async with writer.engine.connect() as conn:
            said = (await conn.scalars(sa.text("SELECT graph_id FROM messages WHERE ts IN :ms")
                    .bindparams(sa.bindparam("ms", expanding=True)),
                    {"ms": [int(began(end).timestamp() * 1000) for end in pair]})).all()
        # About the one who asks: that profile is read in every room.
        await writer.note(Note("RESTS-ON-BOTH", story.people[0], "fact", "RESTS-ON-BOTH"),
                          tuple(said))


@contextmanager
def linking(places: bool) -> Iterator[list[dict[str, Any]]]:
    """Nora with the one more kind of link, which is read one step far; what each reading got.
    With `places` the other end of a link has a place before what was found last."""
    batch, notes = SqlGraphRead.edge_batch, wake_questions._Asked.notes
    expand = _Walk.expand
    related, got = pass_assembly.related, list[dict[str, Any]]()

    async def one_step(self: Any, endpoints: tuple[str, ...], types: Any = ()) -> Any:
        result, ends = await batch(self, endpoints, types)
        came, rows = vars(self).setdefault("came_by_a_link", set()), []
        for row in result.values:
            if row.edge and row.edge.type == SAME:
                pair = {row.edge.source, row.edge.target}
                if (starts := pair & set(endpoints)) <= came:
                    continue
                came |= pair - starts
            rows.append(row)
        return replace(result, values=tuple(rows)), ends

    async def leading_on(self: Any, read: Any) -> None:
        """What a search found leads on by its links, as the nearest notes do by what they cite."""
        await notes(self, read)
        found = self._ranked(lambda row: row.source in _FIRST_HAND)[
            :self.places if places else wake_questions.LEADING_NOTES]
        links, ends = await read.edge_batch(found, (SAME,))
        for key in found:
            pairs = [{link.edge.source, link.edge.target} for link in self.take(links)]
            if others := [ends[other] for pair in pairs if key in pair for other in pair - {key}]:
                self.led_to.append(others)

    async def places_first(self: Any, graph: Any, seeds: tuple[str, ...]) -> None:
        """A search may have taken every place before the first step is walked."""
        links, _ = await graph._read.edge_batch(seeds, (SAME,)) if places else (None, None)
        for link in links.values if links else ():
            for other in {link.edge.source, link.edge.target} - self.distances.keys():
                if len(self.distances) >= self.bounds.rows:
                    del self.distances[next(
                        key for key in reversed(self.distances) if not self.distances[key])]
                self.distances[other] = 1
        await expand(self, graph, tuple(self.distances))

    def recording(result: Any, shown: Any, **how: Any) -> Any:
        rows = related(result, shown, **how)
        got.append({"read": [_told(row) for row in result.rows],
                    "shown": [row.graph_id for row in rows]})
        return rows

    kind = EdgeDeclaration("relation", _EQUALS, _EQUALS, frozenset({"inferred"}))
    with (patch.dict(EDGES, {SAME: kind}), patch.object(SqlGraphRead, "edge_batch", one_step),
          patch.object(wake_questions._Asked, "notes", leading_on),
          patch.object(_Walk, "expand", places_first),
          patch.object(pass_assembly, "related", recording)):
        yield got


def _told(row: Any) -> dict[str, Any]:
    content = row.content if isinstance(row.content, dict) else {"text": row.content}
    return {"id": row.graph_id, "what": row.source or row.part or row.kind,
            "distance": row.distance, "at": str(row.valid_from or row.occurred_at)[:16],
            "words": str(content.get("text") or content.get("description") or content)[:90]}


def _words(story: Story, end: str) -> list[str]:
    """What tells that a prompt holds this talk or picture: how each of its lines begins."""
    talk = next(talk for talk in story.talks if talk.at == began(end))
    picture = end.startswith("picture")
    return [words.removeprefix(SHOWS)[:16] for _, words in talk.lines
            if words.startswith(SHOWS) or not picture]


async def _ends(place: Place, story: Story, database: str, pairs: list[list[str]],
                prompt: str, got: list[dict[str, Any]]) -> list[list[str]]:
    """Of both ends of each pair, whether the prompt tells it: whole, in part or not."""
    engine, told = create_sql_engine(place.database(database)), []
    shown = set(got[0]["shown"]) if got else set()
    try:
        async with engine.connect() as conn:
            for pair in pairs:
                states = []
                for end in pair:
                    if end.startswith("evening"):
                        found = set(await conn.scalars(_found(end)))
                        states.append("whole" if found & shown else "no")
                        continue
                    lines = [words in prompt for words in _words(story, end)]
                    states.append("whole" if all(lines) else "part" if any(lines) else "no")
                told.append(states)
    finally:
        await engine.dispose()
    return told


async def one(place: Place, story: Story, planned: Given, kind: str, out: Path,
              evidence: RunEvidence, places: bool) -> None:
    """Read one story with this kind of link in it: a reflection, and an answer in each room."""
    world = json.loads((place.workdir / f"six_{story.id}.json").read_text(encoding="utf-8"))
    database = f"{world['database']}_{kind}"
    pairs = planned.planted(kind, story)
    await copy(place, world["database"], database)
    try:
        with linking(places) as got:
            links = await _plant(place, database, pairs)
            if kind == "undone" and planned.undone is not None:
                await _undo(place, story, database, links, planned.undone)
            if kind == "note":
                await _note(place, story, database, planned.pairs["wrong"][0])
            for room in ("", *story.rooms):
                got.clear()
                asked = replace(story, asked_in=room, question=planned.ask,
                                asks=story.members(room)[0]) if room else story
                target = out / kind / (room or "reflection")
                report = await ask(place, asked, "now" if room else "wake",
                                   world | {"database": database}, evidence, target, live=False)
                name = f"{story.id}-{report['condition']}"
                prompt = (target / f"{name}.prompt.txt").read_text(encoding="utf-8")
                (target / f"{story.id}.links.json").write_text(json.dumps({
                    "story": story.id, "kind": kind, "room": room, "links": links,
                    "ends": {of: await _ends(place, story, database, those, prompt, got)
                             for of, those in planned.pairs.items()},
                    "named": len(re.findall("same matter", prompt)),
                    "characters": len(prompt), "outcome": report["outcome"],
                    "signs": {sign: len(found) for sign, found in report["signs"].items()},
                    "got": got[0] if got else None,
                }, ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"{story.id} {kind} {room or 'reflection'}: {len(prompt)} characters, "
                      f"{report['outcome']}", flush=True)
    finally:
        await drop(place, database)


def table(out: Path) -> str:
    """What each link changed, reading by reading, against the same reading without one."""
    short = {"whole": "all", "part": "part", "no": "-"}
    lines = ["| story | read in | ends without a link: right, wrong | link | rows in, out "
             "| lines of the case won | lost | says it | prompt |", "|---" * 9 + "|"]
    for path in sorted(out.glob("none/*/*.links.json"), key=lambda one: (one.name, one.parent)):
        bare = json.loads(path.read_text(encoding="utf-8"))
        ends = ", ".join(" ".join("/".join(short[end] for end in pair) for pair in bare["ends"][of])
                         or "none" for of in ("right", "wrong"))
        for other in sorted(out.glob(f"*/{path.parent.name}/{path.name}")):
            linked = json.loads(other.read_text(encoding="utf-8"))
            if linked["kind"] == "none":
                continue
            before, after = (set((one["got"] or {"shown": ()})["shown"]) for one in (bare, linked))
            won, lost = ("; ".join(sign for sign in bare["signs"] if a["signs"][sign]
                                   and not b["signs"][sign])
                         for a, b in ((linked, bare), (bare, linked)))
            same = [next(one.parent.glob(f"{bare['story']}-*.prompt.txt")).read_bytes()
                    for one in (path, other)]
            lines.append("| " + " | ".join((
                bare["story"], path.parent.name, ends, linked["kind"],
                f"{len(after - before)}, {len(before - after)}", won, lost,
                "yes" if linked["named"] else "", "the same" if same[0] == same[1] else "",
            )) + " |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m scripts.six_situations.links",
                                     description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("do", choices=("run", "table"))
    parser.add_argument("--workdir", type=Path, required=True, help="where the worlds were built")
    parser.add_argument("--situations", type=Path, required=True)
    parser.add_argument("--links", type=Path, default=HERE / "links.yaml")
    parser.add_argument("--only", nargs="*", default=())
    parser.add_argument("--kinds", nargs="*", default=(),
                        help="none, right, wrong, undone; many or many3 for ten or three more "
                             "wrong ones; note for a note on both ends; those the story has")
    parser.add_argument("--places", action="store_true",
                        help="give the other end of a link a place before what was found last")
    parser.add_argument("--run", default="links", help="what the results are kept under")
    args = parser.parse_args()
    planned, out = given(args.links), args.workdir / args.run
    if args.do == "table":
        print(table(out))
        return
    place = Place(os.environ["SIX_SITUATIONS_POSTGRES"], os.environ["SIX_SITUATIONS_EMBEDDER"],
                  args.workdir.resolve())
    private = args.workdir / "evidence"
    private.mkdir(mode=0o700, exist_ok=True)

    async def all_of_them(evidence: RunEvidence) -> None:
        for story in stories(tuple(args.only), args.situations):
            for kind in args.kinds or planned[story.id].kinds():
                await one(place, story, planned[story.id], kind, out, evidence, args.places)

    with eval_live_slot() as lock:
        evidence = RunEvidence(run_id=f"six-situations-{args.run}-{os.getpid()}", lock_fd=lock,
                               metadata={"mode": "links"}, private_root=private)
        with evidence.capture(tracer_provider()):
            asyncio.run(all_of_them(evidence))


if __name__ == "__main__":
    main()
