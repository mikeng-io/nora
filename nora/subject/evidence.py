"""Grade recall against typed sandbox records at the case instant. Use open history versions and
append times because the turn can change heads. Missing or out-of-room or out-of-unit evidence
must fail grading. Exclude coordinates and readings containing identifiers. Use roster names or
unknown speakers' own profile names, never account IDs."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from nora.agent.egress import scan_identifiers
from nora.domain.media import without_media_markers
from nora.infra.sql import create_readonly_sql_engine
from nora.infra.sql.graph_revocations import revoked_media_digests

from .obtain import Subject

__all__ = [
    "Evidence",
    "EvidenceUnavailableError",
    "HeldMedia",
    "HeldMessage",
    "HeldOuting",
    "evidence_at",
]

_DAY_MS = 86_400_000


class EvidenceUnavailableError(ValueError):
    """A named record the sandbox did not hold at the instant, or one outside
    the case's room or unit. The case cannot be judged on it."""


@dataclass(frozen=True, slots=True)
class HeldMessage:
    id: int
    ts: int
    is_nora: bool
    #: The roster's person id, for the renderer to name; `None` when the row
    #: carried none.
    person_id: str | None
    #: The sender's SELF-SET profile name, the fallback `judge_source` uses.
    sender_name: str
    body: str
    #: `(sha256, media_type)` of each attachment, from `media_json`.
    media: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class HeldMedia:
    sha256: str
    media_type: str
    title: str
    description: str
    content: str
    #: The reading held an identifier and is not handed on.
    withheld: bool


@dataclass(frozen=True, slots=True)
class HeldOuting:
    id: int
    valid_from_ms: int
    valid_to_ms: int
    persons: tuple[str, ...]
    place_label: str | None


@dataclass(frozen=True, slots=True)
class Evidence:
    at: datetime
    messages: tuple[HeldMessage, ...] = ()
    media: tuple[HeldMedia, ...] = ()
    outings: tuple[HeldOuting, ...] = ()
    #: `None` when the case names no window; otherwise its length in days and
    #: every outing of the unit's current Rollup build inside it.
    window_days: int | None = None
    window_outings: tuple[HeldOuting, ...] = ()


_VISIBLE_HELD_ROWS = (
    " FROM row_history WHERE table_name = :t AND recorded_at <= :at "
    "AND (superseded_at IS NULL OR superseded_at > :at) AND op <> 'delete' "
    "AND NOT nora_graph_revoked(:unit, image->>'graph_id', :t, "
    "coalesce(image->>'id', image->>'sha256')) "
    "AND NOT nora_aggregate_unavailable(:unit, :t, image->>'id') "
    "AND (:t <> 'media_objects' OR NOT nora_media_revoked(:unit, image->>'sha256')) "
)
_HELD = sa.text(
    "SELECT image" + _VISIBLE_HELD_ROWS + "AND row_key = CAST(:k AS jsonb) "
    "ORDER BY recorded_at DESC, id DESC LIMIT 1"
)


async def evidence_at(
    subject: Subject,
    *,
    at: datetime,
    messages: Sequence[int] = (),
    media: Sequence[str] = (),
    outings: Sequence[int] = (),
    window_days: int | None = None,
) -> Evidence:
    """The named records as `subject`'s sandbox held them at `at`. Raises
    `EvidenceUnavailableError` for any it did not hold, or that lie outside
    the subject's room or unit."""
    if at.tzinfo is None:
        raise ValueError("`at` must be timezone-aware")
    platform, conversation_id = subject.room
    engine = create_readonly_sql_engine(subject.database_url)
    try:
        async with engine.connect() as conn:
            async def held(table: str, key: dict[str, Any]) -> dict[str, Any]:
                image = (await conn.execute(_HELD, {
                    "t": table, "k": json.dumps(key), "at": at, "unit": subject.unit,
                })).scalar_one_or_none()
                if image is None:
                    target = "matching media" if table == "media_objects" else f"{table} row"
                    raise EvidenceUnavailableError(f"sandbox held no {target} at {at.isoformat()}")
                return dict(image)

            out_messages = []
            for message_id in messages:
                row = await held("messages", {"id": int(message_id)})
                if (row.get("platform"), row.get("conversation_id")) != (platform, conversation_id):
                    raise EvidenceUnavailableError(
                        f"message {message_id} is not in the case's own room"
                    )
                out_messages.append(_message(row))
            out_messages = await _visible_attachments(conn, subject.unit, out_messages)

            out_media = []
            for sha in media:
                row = await held("media_objects", {"sha256": str(sha)})
                out_media.append(_media(row))

            out_outings = []
            if outings:
                current = await _current_build(conn, at=at)
            for outing_id in outings:
                row = await held("rollup_outing", {"id": int(outing_id)})
                if row.get("unit") != subject.unit:
                    raise EvidenceUnavailableError(
                        f"outing {outing_id} is not in the case's own unit"
                    )
                # An outing of a build that was not current at the instant is
                # one the Rollup had already replaced (or not yet switched to):
                # not what it recorded then.
                if int(row.get("build_id") or 0) != current:
                    raise EvidenceUnavailableError(
                        f"outing {outing_id} is of Rollup build {row.get('build_id')}, "
                        f"and build {current} was the current one at {at.isoformat()}"
                    )
                out_outings.append(_outing(row))

            window: tuple[HeldOuting, ...] = ()
            if window_days is not None:
                window = await _window(conn, unit=subject.unit, at=at, days=int(window_days))
    finally:
        await engine.dispose()
    return Evidence(
        at=at, messages=tuple(out_messages), media=tuple(out_media),
        outings=tuple(out_outings),
        window_days=window_days, window_outings=window,
    )


async def _current_build(conn: Any, *, at: datetime) -> int:
    """Require exactly one current build. Missing history cannot prove no outings."""
    builds = (await conn.execute(sa.text(
        "SELECT (row_key->>'id')::bigint AS build_id FROM row_history "
        "WHERE table_name = 'rollup_build' AND recorded_at <= :at "
        "AND (superseded_at IS NULL OR superseded_at > :at) AND op <> 'delete' "
        "AND image->>'status' = 'current'"
    ), {"at": at})).scalars().all()
    if len(builds) != 1:
        raise EvidenceUnavailableError(
            f"{len(builds)} Rollup builds were current at {at.isoformat()}; outings "
            "are read from exactly one"
        )
    return int(builds[0])


async def _window(conn: Any, *, unit: str, at: datetime, days: int) -> tuple[HeldOuting, ...]:
    """Return unit outings overlapping the lookback in the build current at the instant."""
    build_id = await _current_build(conn, at=at)
    since = _ms(at) - days * _DAY_MS
    rows = (await conn.execute(sa.text(
        "SELECT CASE WHEN nora_aggregate_unavailable(:u, :t, image->>'id') THEN NULL "
        "ELSE image END FROM row_history WHERE table_name = :t AND recorded_at <= :at "
        "AND (superseded_at IS NULL OR superseded_at > :at) AND op <> 'delete' "
        "AND image->>'unit' = :u AND (image->>'build_id')::bigint = :b "
        "AND (image->>'valid_to_ms')::bigint >= :since "
        "AND (image->>'valid_from_ms')::bigint <= :until "
        "AND NOT nora_graph_revoked(:u, image->>'graph_id', :t, image->>'id')"
    ), {"t": "rollup_outing", "at": at, "u": unit, "b": build_id,
        "since": since, "until": _ms(at)})).scalars().all()
    if any(row is None for row in rows):
        raise EvidenceUnavailableError("the outing evidence window is incomplete")
    held = [_outing(dict(r)) for r in rows]
    return tuple(sorted(held, key=lambda o: (o.valid_from_ms, o.id)))


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _message(row: dict[str, Any]) -> HeldMessage:
    raw = row.get("media_json")
    try:
        items = json.loads(raw) if isinstance(raw, str) and raw else (raw or [])
    except ValueError:
        items = []
    media = tuple(
        (str(m.get("sha256") or ""), str(m.get("media_type") or ""))
        for m in items if isinstance(m, dict) and m.get("sha256")
    )
    return HeldMessage(
        id=int(row["id"]), ts=int(row["ts"]), is_nora=bool(row.get("is_nora")),
        person_id=row.get("person_id") or None,
        sender_name=str(row.get("sender_name") or ""),
        body=str(row.get("body") or ""), media=media,
    )


async def _visible_attachments(
    conn: Any, unit: str, messages: list[HeldMessage],
) -> list[HeldMessage]:
    digests = tuple(dict.fromkeys(sha for row in messages for sha, _ in row.media))
    revoked = await revoked_media_digests(conn, unit=unit, digests=digests)
    if not revoked:
        return messages
    return [replace(
        row,
        body=without_media_markers(row.body, (sha for sha, _ in row.media if sha in revoked)) or "",
        media=tuple(pair for pair in row.media if pair[0] not in revoked),
    ) for row in messages]


def _media(row: dict[str, Any]) -> HeldMedia:
    title = str(row.get("title") or "")
    description = str(row.get("description") or "")
    content = str(row.get("content") or "")
    withheld = any(scan_identifiers(part) for part in (title, description, content) if part)
    return HeldMedia(
        sha256=str(row["sha256"]), media_type=str(row.get("media_type") or ""),
        title="" if withheld else title,
        description="" if withheld else description,
        content="" if withheld else content,
        withheld=withheld,
    )


def _outing(row: dict[str, Any]) -> HeldOuting:
    # Never read coordinates for a third-party judge.
    return HeldOuting(
        id=int(row["id"]), valid_from_ms=int(row["valid_from_ms"]),
        valid_to_ms=int(row["valid_to_ms"]),
        persons=tuple(str(p) for p in row.get("persons") or ()),
        place_label=row.get("place_label") or None,
    )
