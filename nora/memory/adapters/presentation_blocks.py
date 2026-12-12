"""Render graph presentation selections as registered context blocks."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from nora.domain.blocks import ContextBlock
from nora.domain.composed import compose_body
from nora.domain.lineage import RoomFacts
from nora.domain.prompt import escape
from nora.memory.adapters.graph_row_render import (
    origin_marker,
    render_graph_rows,
    render_open_intention,
    render_related_rows,
)
from nora.memory.domain.presentations import EntityAnchor, OpenIntention, Profile, profile, standing
from nora.memory.domain.retrieval import RetrievalResult, RetrievedRow


def _graph_block(
    result: RetrievalResult | Profile, body: str, *, name: str,
    attrs: tuple[tuple[str, str], ...] = (),
) -> ContextBlock:
    if result.status == "unavailable":
        body = ""
        attrs += (("status", "unavailable"),)
    elif result.status == "partial":
        attrs += (("status", "partial"),)
        if result.limits:
            attrs += (("limit", ", ".join(result.limits)),)
    elif not body:
        attrs += (("status", "empty"),)
    if result.cause:
        attrs += (("cause", result.cause),)
    return ContextBlock(name=name, body=compose_body(body), attrs=attrs, when_empty="self_close")


class GraphPresentationBlocks:
    def __init__(
        self, now: datetime, room: RoomFacts, dm_rooms: frozenset[str],
        names: Mapping[str, str] | None = None,
    ) -> None:
        self._now = now
        self._room = room
        self._dm_rooms = dm_rooms
        self._names = names

    def graph_rows(self, rows: Sequence[RetrievedRow]) -> str:
        return render_graph_rows(
            rows, now=self._now, reading_room=self._room, dm_rooms=self._dm_rooms,
            names=self._names,
        )

    def room_label(self, ref: str | None) -> str:
        return (self._names or {}).get(ref, ref) if ref is not None else "unit"

    def origin_marker(self, row: RetrievedRow) -> str:
        return origin_marker(row, self._room, self._dm_rooms)

    def due_intention(
        self, result: RetrievalResult, intention: str,
    ) -> tuple[ContextBlock, frozenset[str]]:
        head = next((row for row in result.rows if row.graph_id == intention
                     and row.state == "open" and row.unavailable is None), None)
        related = {edge.target for edge in head.edges if edge.source == intention
                   and edge.type in ("rests_on", "serves")} if head is not None else set()
        rows = () if head is None else (head, *(
            row for row in result.rows if row.graph_id in related and row.unavailable is None
        ))
        block = _graph_block(result, self.graph_rows(rows), name="due_intention")
        return block, frozenset(row.graph_id for row in rows)

    def profile_block(
        self, result: RetrievalResult, subject: EntityAnchor, names: Mapping[str, str],
    ) -> tuple[ContextBlock, tuple[str, ...]]:
        selected = profile(result, subject, names)
        return self.render_profile(subject, selected)

    def render_profile(
        self, subject: EntityAnchor, selected: Profile,
    ) -> tuple[ContextBlock, tuple[str, ...]]:
        subject_id = subject.graph_id or subject.pointer_ref or ""
        attrs: tuple[tuple[str, str], ...] = (("of", subject_id),)
        if selected.name is not None:
            attrs += (("name", selected.name),)
        sections = [(part, rows) for part, rows in selected.parts
                    if rows and selected.status != "unavailable"]
        body = "\n".join(f"{part}:\n{self.graph_rows(rows)}" for part, rows in sections)
        block = _graph_block(selected, body, name="profile", attrs=attrs)
        return block, tuple(row.graph_id for _, rows in sections for row in rows)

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
                entry, now=self._now, reading_room=self._room, dm_rooms=self._dm_rooms,
                names=self._names if whole_unit else None,
            ) + (f" | room={escape(self.room_label(entry.row.origin_room))}"
                 if whole_unit and entry.row.origin_room else ""))
            for child in entry.children:
                add_open(child, depth + 1)

        for entry in selected.open:
            add_open(entry, 0)
        if selected.settled:
            lines.append("Recently settled:")
            for entry in selected.settled:
                row = entry.row
                rows.append(row)
                line = self.graph_rows((row,))
                if whole_unit and row.origin_room:
                    line += f" | room={escape(self.room_label(row.origin_room))}"
                lines.append(line)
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
                    f" | room={escape(self.room_label(room_entities[key]))}"
                    for key in subjects if whole_unit
                ))
        return (
            _graph_block(result, "\n".join(lines), name="standing"),
            tuple(key for row in rows for key in row.shown_ids()),
        )

    def lessons_block(self, result: RetrievalResult, rows: Sequence[RetrievedRow]) -> ContextBlock:
        return _graph_block(result, self.graph_rows(rows), name="lessons")

    def related_block(self, result: RetrievalResult, rows: Sequence[RetrievedRow]) -> ContextBlock:
        return _graph_block(
            result, render_related_rows(
                rows, now=self._now, reading_room=self._room, dm_rooms=self._dm_rooms,
                names=self._names,
            ), name="related",
        )


@dataclass(frozen=True, slots=True)
class ProfileRead:
    subject: EntityAnchor
    profile: Profile
    renderer: GraphPresentationBlocks

    def origin_marker(self, row: RetrievedRow) -> str:
        return self.renderer.origin_marker(row)

    def block(self) -> ContextBlock:
        return self.renderer.render_profile(self.subject, self.profile)[0]
