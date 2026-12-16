"""Render scoped Cognitive Graph rows consistently across presentations."""

import json
import re
from collections.abc import Iterable, Mapping, Sequence, Set
from datetime import datetime

from nora.agent.egress import LOCATION_WITHHELD, mask_coordinates, text_fragments
from nora.domain.blocks import RowStyle, render_rows
from nora.domain.graph_registration import may_disclose
from nora.domain.lineage import RoomFacts
from nora.domain.prompt import escape, evidence_time
from nora.memory.app.act_scope import graph_handles, remember_internal
from nora.memory.domain.exchanges import clip_exchange_text
from nora.memory.domain.presentations import OpenIntention
from nora.memory.domain.registration import EPISODE_SOURCES
from nora.memory.domain.retrieval import RetrievedRow, edge_cause
from nora.memory.domain.time_trigger import aware_instant


def when(at: datetime | None, now: datetime) -> str:
    """A fixed event date so a later read of the same evidence reuses its prefix."""
    return "unknown" if at is None else evidence_time(at, now)


_COORD_KEYS = frozenset({"lat", "lng", "latitude", "longitude", "lon"})


def _without_coordinates(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            key: LOCATION_WITHHELD if str(key).casefold() in _COORD_KEYS
            else _without_coordinates(member)
            for key, member in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_without_coordinates(member) for member in value]
    return value


def render_graph_content(value: object) -> str:
    """Render a graph value with structured coordinates masked."""
    if value is None or value == {}:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(_without_coordinates(value), ensure_ascii=False, default=str, sort_keys=True)


def _item(row: RetrievedRow, _now: datetime) -> tuple[str, ...]:
    return (render_graph_content(row.content),)


def _claim(row: RetrievedRow, now: datetime) -> tuple[str, ...]:
    support = row.support
    evidence = (
        "support=unknown" if support is None else
        f"support={support.count}, last evidenced={when(support.last_evidenced_at, now)}"
    )
    if row.part == "lesson":
        tally = row.lesson_tally
        evidence = (
            f"support={tally.support}, contradiction={tally.contradiction}"
            if tally is not None else "support=unknown, contradiction=unknown"
        )
    staleness = ""
    if row.part == "situation":
        count = row.items_since if row.items_since is not None else "unknown"
        staleness = f"items_since={count}"
    grade = f"grade={row.grade}" if (
        row.part == "grade"
        or (row.part == "guess" and row.grade in ("confirmed", "refuted", "expired"))
    ) else ""
    prediction = f"predicts={row.prediction}" if row.part == "guess" and row.prediction else ""
    window = aware_instant(row.close_when.get("window_end")) if prediction else None
    return (
        f"part={row.part}", evidence, staleness, grade, render_graph_content(row.content),
        prediction, f"by={when(window, now)}" if window else "",
        f"until={when(row.valid_to, now)}" if row.valid_to else "",
    )


def _condition(value: object, now: datetime) -> str:
    if isinstance(value, Mapping):
        if value == {"own_delivery": True}:
            return "your delivery"
        if (value.get("kind") == "time" and aware_instant(value.get("at"))
                and not value.get("recurrence")):
            value = {k: v for k, v in value.items() if k not in ("kind", "zone")}
        return ", ".join(
            f"{key.replace('_', ' ')} {_condition(member, now)}"
            for key, member in sorted(value.items()) if member is not None
        ) or "unknown"
    if isinstance(value, (list, tuple)):
        return ", ".join(_condition(entry, now) for entry in value) or "unknown"
    if at := aware_instant(value):
        return evidence_time(at, now)
    return str(value)


def _intention(row: RetrievedRow, _now: datetime) -> tuple[str, ...]:
    labels = {"done_when": "closes when", "holds_while": "holds while",
              "drop_when": "drop when", "trigger": "trigger"}
    conditions = tuple(
        f"{labels.get(key, key.replace('_', ' '))}: {_condition(_without_coordinates(value), _now)}"
        for key, value in sorted(row.close_when.items()) if value is not None
    )
    return (
        f"content={render_graph_content(row.content) or 'unknown'}",
        *(conditions or ("closes when: unknown",)),
    )


def _entity(row: RetrievedRow, _now: datetime) -> tuple[str, ...]:
    if row.pointer_kind is not None:
        return (render_graph_content(row.content),)
    return (render_graph_content(row.content),)


def _still_open(row: RetrievedRow) -> bool:
    """An episode read at a clock before its end, so shown without one."""
    return row.source in EPISODE_SOURCES and row.valid_from is not None and row.valid_to is None


def _aggregate(row: RetrievedRow, _now: datetime) -> tuple[str, ...]:
    if row.valid_from is not None and row.valid_to is not None:
        return (
            f"{when(row.valid_from, _now)} to {when(row.valid_to, _now)}",
            render_graph_content(row.content),
        )
    if _still_open(row):
        return (f"open since {when(row.valid_from, _now)}", render_graph_content(row.content))
    return (render_graph_content(row.content),)


def _edge(row: RetrievedRow, _now: datetime) -> tuple[str, ...]:
    if not isinstance(row.content, dict):
        return ()
    return (
        f"type={row.content['type']}",
        f"source={row.content['src_id']}",
        f"target={row.content['dst_id']}",
    )


_DETAILS = {
    "item": _item, "claim": _claim, "intention": _intention,
    "entity": _entity, "aggregate": _aggregate, "edge": _edge,
}


def partial_note(reasons: str) -> str:
    return f"Graph read is partial: {reasons}."


def with_edge_note(body: str, rows: Iterable[RetrievedRow]) -> str:
    if body and (cause := edge_cause(rows)):
        return f"{partial_note(cause)}\n{body}"
    return body


def origin_marker(row: RetrievedRow, room: RoomFacts, dm_rooms: Set[str]) -> str:
    """`origin=DM` for a row born in a direct chat the reading room is not."""
    return "origin=DM" if row.origin_room in dm_rooms and not room.is_room(row.origin_room) else ""


def _line(
    row: RetrievedRow, now: datetime, room: RoomFacts, dm_rooms: Set[str],
    show_distance: bool, due: Set[str], handles: Mapping[str, str],
    names: Mapping[str, str],
) -> str:
    basis = (
        f"inferred ({row.reasoning}, {row.confidence} confidence)"
        if row.basis == "inferred" else ""
    )
    people = ", ".join(
        f"{identity.role}={names.get(identity.id, identity.id) if identity.id else 'unknown'}"
        for identity in sorted(row.identities, key=lambda i: (i.role, i.id or ""))
    )
    edges = ", ".join(
        f"{edge.type} to {handles[edge.target]}" if edge.source == row.graph_id
        else f"{edge.type} from {handles[edge.source]}"
        for edge in sorted(row.edges, key=lambda e: (e.type, e.source, e.target))
        if not (edge.type == "rests_on" and edge.source == row.graph_id and row.state == "ended")
    )
    citations = ", ".join(
        f"{handles[handle.graph_id]} (deleted-source)" if handle.deleted_source
        else handles[handle.graph_id]
        for handle in sorted(row.evidence, key=lambda h: h.graph_id)
    )
    details = _DETAILS[row.kind](row, now)
    references = []
    for ref in sorted(row.references, key=lambda r: (r.label, r.graph_id or "")):
        label = "closing_evidence" if ref.label == "witness" else ref.label
        if ref.withheld:
            references.append(f"{label}=withheld")
        elif ref.graph_id is None:
            references.append("no record closed this intention")
        else:
            value = render_graph_content(ref.content)
            if value and not may_disclose(ref.exposure, room.location):
                for text in (*text_fragments(ref.content), value):
                    remember_internal(mask_coordinates(text))
            reference = f"{label}={handles[ref.graph_id]}"
            if value or ref.label == "intention":
                reference += f" ({value or 'content unknown'})"
            references.append(reference)
    event = when(row.occurred_at or row.asserted_at, now)
    assertion = when(row.asserted_at, now)
    internal = not may_disclose(row.exposure, room.location)
    if internal:
        for text in (*text_fragments(row.content), render_graph_content(row.content), *details):
            remember_internal(mask_coordinates(text))
    line = " | ".join(field for field in (
        handles[row.graph_id],
        f"basis={basis}" if basis else "",
        event if row.kind != "aggregate" or row.valid_from is None
        or (row.valid_to is None and not _still_open(row)) else "",
        f"asserted={assertion}" if assertion != event else "",
        f"state={row.state}" if row.state != "live" else "",
        "exposure=internal" if internal else "",
        "due" if row.graph_id in due else "",
        f"distance={row.distance}" if show_distance else "",
        origin_marker(row, room, dm_rooms),
        people,
        f"edges={edges}" if edges else "",
        f"citations={citations}" if citations else "",
        f"unavailable={row.unavailable}" if row.unavailable else "",
        *details,
        *references,
    ) if field)
    return mask_coordinates(_GRAPH_ID.sub(lambda match: handles.get(match[0], "[reference]"), line))


_GRAPH_ID = re.compile(r"(?<![\w:])(?:[a-zA-Z0-9_-]+:)*(?:[0-9a-f]{64}|[0-9a-f]{32})(?![0-9a-f])")


def row_handles(rows: Sequence[RetrievedRow], *, reserve: bool = True) -> dict[str, str]:
    ids = {key for row in rows for key in row.shown_ids()}
    ids.update(row.graph_id for row in rows)
    ids.update(cite.graph_id for row in rows for cite in row.evidence)
    ids.update(key for row in rows for edge in row.edges for key in (edge.source, edge.target))
    return graph_handles(ids, reserve=reserve)


def render_graph_rows(
    rows: Sequence[RetrievedRow], *, now: datetime, reading_room: RoomFacts, dm_rooms: Set[str],
    show_distance: bool = False, due: Set[str] = frozenset(),
    names: Mapping[str, str] | None = None,
    handles: Mapping[str, str] | None = None, citable: Set[str] | None = None,
) -> str:
    """Render the rows selected for the reading room, in the reader's time zone."""
    labels = row_handles(rows) if handles is None else handles
    if citable is not None:
        labels = {
            key: handle if key in citable else f"{handle} (read-only)"
            for key, handle in labels.items()
        }
    rendered = render_rows(
        rows, style=RowStyle(), speaker=lambda row: row.kind,
        body=lambda row: _line(
            row, now, reading_room, dm_rooms, show_distance, due, labels, names or {},
        ),
    )
    if not any(row.source == "graph_exchange" for row in rows):
        return rendered
    return "\n".join(
        _clip_escaped_exchange(line) if row.source == "graph_exchange" else line
        for row, line in zip(rows, rendered.split("\n"), strict=True)
    )


def _clip_escaped_exchange(line: str) -> str:
    clipped = clip_exchange_text(line)
    if clipped != line and clipped.rfind("&") > clipped.rfind(";"):
        clipped = clipped.rsplit("&", 1)[0]
    return clipped


def render_graph_row(
    row: RetrievedRow, *, now: datetime, reading_room: RoomFacts, dm_rooms: Set[str],
) -> str:
    return render_graph_rows((row,), now=now, reading_room=reading_room, dm_rooms=dm_rooms)


def render_open_intention(
    entry: OpenIntention, *, now: datetime, reading_room: RoomFacts, dm_rooms: Set[str],
    names: Mapping[str, str] | None = None,
) -> str:
    """Render an intention with the due judgment made by Standing."""
    due = frozenset({entry.row.graph_id}) if entry.due else frozenset()
    return render_graph_rows(
        (entry.row,), now=now, reading_room=reading_room, dm_rooms=dm_rooms, due=due, names=names,
    )


# The shortest measured aggregate fits intact. Longer rows retain their scoped read handle.
_RELATED_AGGREGATE_CHARS = 280


def aggregate_preview(line: str, handle: str) -> str:
    if len(line) <= _RELATED_AGGREGATE_CHARS:
        return line
    suffix = f"… [full text: graph_read(id={escape(handle)})]"
    prefix = line[:max(0, _RELATED_AGGREGATE_CHARS - len(suffix))]
    if prefix.rfind("&") > prefix.rfind(";"):
        prefix = prefix.rsplit("&", 1)[0]
    return prefix + suffix


def render_related_rows(
    rows: Sequence[RetrievedRow], *, now: datetime, reading_room: RoomFacts, dm_rooms: Set[str],
    names: Mapping[str, str] | None = None, previewed: set[str] | None = None,
) -> str:
    """Shorten only engagement previews, after masking and escaping the complete row."""
    handles = row_handles(rows)
    rendered = render_graph_rows(
        rows, now=now, reading_room=reading_room, dm_rooms=dm_rooms,
        show_distance=True, names=names, handles=handles,
    )
    if previewed is None or not rows:
        return rendered
    lines = rendered.split("\n")
    for i, row in enumerate(rows):
        if row.kind == "aggregate":
            preview = aggregate_preview(lines[i], handles[row.graph_id])
            if preview != lines[i]:
                previewed.add(row.graph_id)
                lines[i] = preview
    return "\n".join(lines)
