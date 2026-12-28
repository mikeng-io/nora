"""What Nora did lately in a unit, with the coverage of each source.

A missing store means unrequested, which is not an unavailable read. No room selects the whole unit.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from nora.domain.shared_state import SharedEntry, SharedView, ViewStatus

log = logging.getLogger("nora.agent.shared_state")

#: How far back the "said lately" and act-history reads reach.
_SEND_LOOKBACK_MS = 24 * 3600_000

#: The tool names whose toolUse/toolResult pairs the view reads as facts —
#: unresolved act attempts.
_TURN_FACT_TOOLS = ("remind",)


async def read_shared(
    *,
    unit: str,
    rooms: Sequence[tuple[str, str]],
    ai_peer: str,
    now_ms: int,
    room: tuple[str, str] | None = None,
    transcript_history: Any = None,
    traces: Any = None,
    wakes: Sequence[Any] | None = None,
    permit_req: Callable[[Any], bool] | None = None,
    send_limit: int = 6,
    history_limit: int = 50,
) -> SharedView:
    """Read each source by itself, so that an outage never looks like missing knowledge."""
    entries: list[SharedEntry] = []
    sources: list[tuple[str, str]] = []
    partial = False

    sends: dict[tuple[str, str], tuple[Any, ...]] = {}
    if transcript_history is not None:
        try:
            for platform, conversation_id in rooms:
                sends[(platform, conversation_id)] = tuple(await transcript_history.own_sends(
                    [(platform, conversation_id)],
                    start_ms=now_ms - _SEND_LOOKBACK_MS,
                    end_ms=now_ms, limit=send_limit,
                ))
            total = sum(len(hits) for hits in sends.values())
            sources.append(("sends", "ok" if total else "nothing_found"))
            if any(len(hits) >= send_limit for hits in sends.values()):
                partial = True
            for (platform, conversation_id), hits in sends.items():
                for h in hits:
                    scope = f"{platform}:{conversation_id}"
                    entries.append(SharedEntry(
                        kind="send", id=str(h.row.id), scope=scope,
                        status="sent",
                        subject=" ".join(str(h.row.body or "").split())[:140]
                        or "message without text",
                        at_ms=h.row.ts, provenance="nora",
                        permitted=True,
                    ))
        except Exception:
            log.exception("shared view: sends read failed for %s", unit)
            sources.append(("sends", "unavailable"))

    if wakes:
        sources.append(("wakes", "ok"))
        for w in wakes:
            entries.append(SharedEntry(
                kind="wake", id=str(w.wake_ref), scope="unit", status="pending",
                subject=" ".join(w.subject_rows)[:140],
                refs=tuple(w.subject_rows), at_ms=w.at_ms or 0,
                provenance="nora",
            ))

    unresolved_lines: list[str] = []
    if traces is not None:
        try:
            # Only a newer success for the same subject and action closes a reminder. Block order
            # breaks same-trace ties. Cap open identities after resolution so closed history cannot
            # crowd them out.
            facts = await traces.turn_facts(
                unit=unit, tool_names=_TURN_FACT_TOOLS)
            if facts.capped:
                partial = True
                sources.append(("turns", "partial"))
            else:
                sources.append(("turns", "ok"))
            for item in facts.open_items:
                allowed = (
                    room is None
                    or (permit_req is not None
                        and permit_req(item.requirements))
                )
                if not allowed:
                    continue
                args = item.arguments
                provenance = f"{item.occasion}:{item.tag_id}"
                record_ref = f"turn({item.handle})" if item.handle else provenance
                recorded_at = datetime.fromtimestamp(item.created_at / 1000, UTC).isoformat()
                evidence = f"source={record_ref}; recorded={recorded_at}"
                if item.name == "remind":
                    unresolved_lines.append(
                        f"remind {str(args.get('text'))[:80]!r} for "
                        f"{args.get('room') or 'the room'}: "
                        f"{str(args.get('subject') or '')[:80]!r} unresolved; "
                        f"action={args.get('action') or '?'}; "
                        f"requested_at={args.get('at') or '?'}; {evidence}"
                    )
                    continue
        except Exception:
            log.exception("shared view: turn records read failed for %s", unit)
            sources.append(("turns", "unavailable"))

    statuses = [s for _, s in sources]
    status: ViewStatus
    if "unavailable" in statuses:
        status = "unavailable"
    elif partial or "partial" in statuses:
        # Coverage comes before emptiness: a source that could not be fully
        # read is «unproven», never read as «nothing there».
        status = "partial"
    elif not entries and not unresolved_lines:
        status = "nothing_found"
    else:
        status = "ok"
    return SharedView(
        unit=unit, status=status, as_of_ms=now_ms,
        entries=tuple(entries), sources=tuple(sources),
        unresolved=tuple(unresolved_lines),
    )


def shared_reader(
    *,
    transcript_history: Any = None,
    traces: Any = None,
    ai_peer: str,
    rooms_of_unit: Callable[[str], Sequence[tuple[str, str]]],
) -> Callable[..., Awaitable[SharedView]]:
    """Bind assembly reads to canonical stores and the selected unit."""

    async def read(
        *, unit: str, now_ms: int,
        room: tuple[str, str] | None = None,
        permit_req: Callable[[Any], bool] | None = None,
        wakes: Sequence[Any] | None = None,
    ) -> SharedView:
        return await read_shared(
            unit=unit, rooms=rooms_of_unit(unit), ai_peer=ai_peer,
            now_ms=now_ms, room=room,
            transcript_history=transcript_history, traces=traces, wakes=wakes,
            permit_req=permit_req,
        )

    return read
