"""Render graph presentation selections as registered context blocks."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from nora.domain.blocks import ContextBlock, render_elements, render_group
from nora.domain.composed import compose_body
from nora.domain.identity import room_handle
from nora.domain.lineage import RoomFacts
from nora.domain.prompt import one_line, stamp
from nora.memory.adapters.graph_row_render import (
    from_direct_room,
    origin_marker,
    render_graph_rows,
    render_note_names,
    render_open_intention,
    render_related_rows,
    row_handles,
    when,
)
from nora.memory.adapters.matters import MATTERS_SHOWN, SUMMARY_CHARS, OpenMatter
from nora.memory.app.act_scope import graph_handles
from nora.memory.domain.matters import PLAN, overdue
from nora.memory.domain.presentations import EntityAnchor, OpenIntention, Profile, profile, standing
from nora.memory.domain.proactive import ConditionWitness
from nora.memory.domain.retrieval import RetrievalResult, RetrievedRow

#: How much of an open matter without a title is told in the list of them.


def _graph_block(
    result: RetrievalResult | Profile, body: str, *, name: str,
    attrs: tuple[tuple[str, str], ...] = (),
) -> ContextBlock:
    status: str = result.status
    if status == "unavailable":
        body = ""
    elif status != "partial":
        # That a block is empty is told only where there is no more than is shown.
        status = "" if body or result.limits else "empty"
    if status:
        attrs += (("status", status),)
    if result.limits:
        attrs += (("limit", ", ".join(result.limits)),)
    if result.cause:
        attrs += (("cause", result.cause),)
    return ContextBlock(name=name, body=compose_body(body), attrs=attrs, when_empty="self_close")


class GraphPresentationBlocks:
    def __init__(
        self, now: datetime, room: RoomFacts, dm_rooms: frozenset[str], zone: ZoneInfo,
    ) -> None:
        self._now = now.astimezone(zone)  # each row tells its time in the zone of `now`
        self._zone = zone
        self._room = room
        self._dm_rooms = dm_rooms

    def graph_rows(self, rows: Sequence[RetrievedRow]) -> str:
        return render_graph_rows(
            rows, now=self._now, zone=self._zone, reading_room=self._room,
            dm_rooms=self._dm_rooms,
        )

    def when(self, at: datetime) -> str:
        return when(at, self._now)

    def origin_marker(self, row: RetrievedRow) -> str:
        return origin_marker(row, self._room, self._dm_rooms)

    def from_direct_room(self, row: RetrievedRow) -> bool:
        return from_direct_room(row, self._dm_rooms)

    def due_intention(
        self, result: RetrievalResult, intention: str, eligible_at: datetime | None,
        witness: ConditionWitness | None,
    ) -> tuple[ContextBlock, frozenset[str]]:
        head = next((row for row in result.rows if row.graph_id == intention
                     and row.state == "open" and row.unavailable is None), None)
        related = {edge.target for edge in head.edges if edge.source == intention
                   and edge.type in ("rests_on", "serves")} if head is not None else set()
        if witness is not None:
            related.add(witness.graph_id)
        rows = () if head is None else (head, *(
            row for row in result.rows
            if row.graph_id in related and row.unavailable is None
        ))
        at = stamp(int(eligible_at.timestamp() * 1000), self._now) if eligible_at else "unknown"
        ids = frozenset(row.graph_id for row in rows)
        handles = row_handles(rows)
        attrs = [("at", at)]
        if witness is not None and witness.graph_id in ids:
            attrs.append(("evidence_that_made_it_due", handles[witness.graph_id]))
        body = render_graph_rows(rows, now=self._now, zone=self._zone, reading_room=self._room,
                                 dm_rooms=self._dm_rooms, handles=handles, due={intention})
        return _graph_block(result, body, name="intention_due_now", attrs=tuple(attrs)), ids

    def profiles_block(
        self, result: RetrievalResult, subjects: Sequence[EntityAnchor], names: Mapping[str, str],
    ) -> tuple[ContextBlock, tuple[str, ...]]:
        return self.render_profiles(result, tuple(
            (subject, profile(result, subject, names)) for subject in subjects
        ))

    def render_profiles(
        self, result: RetrievalResult | Profile, selected: Sequence[tuple[EntityAnchor, Profile]],
    ) -> tuple[ContextBlock, tuple[str, ...]]:
        """One block holding every subject, so its description and read status are said once."""
        elements: list[str] = []
        shown: list[str] = []
        for subject, entry in selected:
            sections = [(part, rows) for part, rows in entry.parts
                        if rows and entry.status != "unavailable"]
            shown.extend(row.graph_id for _, rows in sections for row in rows)
            # A subject with no graph node yet is named by its pointer kind and reference.
            handle = (graph_handles({subject.graph_id})[subject.graph_id] if subject.graph_id
                      else ":".join(filter(None, (subject.pointer_kind, subject.pointer_ref))))
            if not subject.graph_id and subject.pointer_kind == "room" and subject.pointer_ref:
                handle = room_handle(subject.pointer_ref)
            elements.append(render_group(
                "profile", (("subject_id", handle), ("kind", _subject_kind(subject))),
                "\n".join(f"{part}:\n{self.graph_rows(rows)}" for part, rows in sections),
            ))
        empty = not shown and result.status not in ("unavailable", "partial")
        return _graph_block(
            result, "\n".join(elements), name="profiles",
            attrs=(("status", "empty"),) if empty and elements and not result.limits else (),
        ), tuple(shown)

    def matters_block(self, matters: Sequence[OpenMatter], *, read: bool) -> ContextBlock:
        """The unit's open matters by name and day, with where each stands. Their handles open
        them; none is shown."""
        told, cut = matters[:MATTERS_SHOWN], len(matters) > MATTERS_SHOWN
        handles = graph_handles({matter.id for matter in told})
        status = "unavailable" if not read else "" if told else "empty"
        return ContextBlock(
            name="open_matters", when_empty="self_close",
            attrs=(("status", status),) if status else (("limit", "rows"),) if cut else (),
            body=compose_body(render_elements(
                told, tag="matter",
                attrs=lambda one, _: (
                    ("id", handles[one.id]), *((("sort", one.sort),) if one.sort else ()),
                    *((("begins", when(one.valid_from, self._now)),)
                      if one.valid_from and one.sort == PLAN else ()),
                    *((("until", when(one.valid_to, self._now)),) if one.valid_to else ()),
                    *((("due", f"{one.due:%a %Y-%m-%d}"),) if one.due else ()),
                    *((("overdue", "yes"),)
                      if overdue(one.due, self._now, self._zone) else ())),
                body=lambda one: ". ".join(said for said in (
                    one.title, one_line(one.summary or one.text)[:SUMMARY_CHARS]) if said),
            )))

    def entities_block(
        self, entities: Sequence[tuple[RetrievedRow, tuple[RetrievedRow, ...]]] | None,
    ) -> ContextBlock:
        status = "unavailable" if entities is None else "" if entities else "empty"
        lines = self.graph_rows([row for row, _ in entities or ()]).split("\n")
        return ContextBlock(
            name="entities", when_empty="self_close", attrs=(("status", status),) if status else (),
            body=compose_body("\n".join(
                line + (" Its newest notes: " + render_note_names(
                    notes, reading_room=self._room, dm_rooms=self._dm_rooms) if notes else "")
                for line, (_, notes) in zip(lines, entities or (), strict=False))))

    def standing_block(
        self, result: RetrievalResult, room: str, room_entities: Mapping[str, str],
        *, open_room_and_unit: bool = False, whole_unit: bool = False,
    ) -> tuple[ContextBlock, tuple[str, ...]]:
        selected = standing(result, room, room_entities, self._now,
                            open_room_and_unit=open_room_and_unit, whole_unit=whole_unit)
        rows: list[RetrievedRow] = []
        lines: list[str] = []

        def add_open(entry: OpenIntention, depth: int) -> None:
            rows.append(entry.row)
            lines.append("  " * depth + render_open_intention(
                entry, now=self._now, zone=self._zone, reading_room=self._room,
                dm_rooms=self._dm_rooms,
            ))
            for child in entry.children:
                add_open(child, depth + 1)

        for entry in selected.open:
            add_open(entry, 0)
        if selected.settled:
            lines.append("Recently settled:")
            for entry in selected.settled:
                row = entry.row
                rows.append(row)
                lines.append(self.graph_rows((row,)))
        if selected.deeds:
            lines.append("Recent deeds:")
            for row in selected.deeds:
                rows.append(row)
                lines.append(self.graph_rows((row,)))
        # A position written in a direct room stays there, whatever rooms it is about.
        situations = tuple(entry.row for entry in selected.situation
                           if not whole_unit or entry.row.origin_room not in self._dm_rooms)
        if situations:
            lines.append("Situation:")
            for row in situations:
                rows.append(row)
                subjects = dict.fromkeys(edge.target for edge in row.edges
                                         if edge.type == "about" and edge.target in room_entities)
                lines.append(self.graph_rows((row,)) + "".join(
                    f" About room {room_handle(room_entities[key])}."
                    for key in subjects if whole_unit and room_entities[key] != row.origin_room
                ))
        return (
            _graph_block(result, "\n".join(lines), name="intentions_and_situations"),
            tuple(key for row in rows for key in row.shown_ids()),
        )

    def lessons_block(self, result: RetrievalResult, rows: Sequence[RetrievedRow]) -> ContextBlock:
        return _graph_block(result, self.graph_rows(rows), name="lessons")

    def related_block(
        self, result: RetrievalResult, rows: Sequence[RetrievedRow], *,
        previewed: set[str] | None = None,
    ) -> ContextBlock:
        return _graph_block(
            result, render_related_rows(
                rows, now=self._now, zone=self._zone, reading_room=self._room,
                dm_rooms=self._dm_rooms, previewed=previewed,
            ), name="connected_records",
        )


@dataclass(frozen=True, slots=True)
class ProfileRead:
    subject: EntityAnchor
    profile: Profile
    renderer: GraphPresentationBlocks

    def origin_marker(self, row: RetrievedRow) -> str:
        return self.renderer.origin_marker(row)

    def from_direct_room(self, row: RetrievedRow) -> bool:
        return self.renderer.from_direct_room(row)

    def block(self) -> ContextBlock:
        return self.renderer.render_profiles(
            self.profile, ((self.subject, self.profile),),
        )[0]


_KINDS = {"identity": "person", "room": "room", "unit": "unit", "nora": "you"}


def _subject_kind(subject: EntityAnchor) -> str | None:
    """What a profile is about, read off its pointer ID (`unit:identity:…`) or pointer kind."""
    parts = subject.graph_id.split(":", 2)
    return _KINDS.get(parts[1] if len(parts) == 3 else subject.pointer_kind or "")
