"""Project Standing with source coverage. A missing store means unrequested, distinct from an
unavailable read. No room selects the whole unit. Check other rooms' entries against the permit and
reveal only existence when withheld."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from nora.domain.lineage import BODY, HOLD_OPEN, I_OWE, WORKING_SET
from nora.domain.shared_state import SharedEntry, SharedView, ViewStatus
from nora.domain.standing import WORKING_SET_TTL_HOURS

log = logging.getLogger("nora.agent.shared_state")

#: An ungated section map — the unit read and the lineage-off answer alike.
_ALL_SECTIONS = {BODY: True, HOLD_OPEN: True, I_OWE: True, WORKING_SET: True}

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
    ledger: Any = None,
    transcript_history: Any = None,
    standing: Any = None,
    traces: Any = None,
    wakes: Sequence[Any] | None = None,
    permit: Callable[[Any], bool] | None = None,
    permit_req: Callable[[Any], bool] | None = None,
    standing_permits: Callable[[Any], dict[str, bool]] | None = None,
    send_limit: int = 6,
    history_limit: int = 50,
) -> SharedView:
    """Read each source independently so an outage cannot masquerade as missing knowledge. Apply
    destination disclosure permissions to ledger entries."""
    entries: list[SharedEntry] = []
    sources: list[tuple[str, str]] = []
    partial = False

    def scoped(entry_scope: str, entry_room: tuple[str, str] | None = None,
               *, ledger_entry: Any = None) -> bool:
        """Whether THIS read may show the entry's content to its audience:
        the unit read sees everything; a destination read sees unit-scoped
        entries, its own room's, and ledger entries the permit admits."""
        if room is None:
            return True
        # The unit shares internal knowledge except for ledger entries that require individual
        # permission.
        if ledger_entry is not None:
            return True if permit is None else permit(ledger_entry)
        return True

    if ledger is not None:
        try:
            raw: dict[str, Any] = {}
            for platform, conversation_id in rooms:
                for e in await ledger.read(
                    unit=unit, platform=platform, conversation_id=conversation_id,
                ):
                    raw.setdefault(e.id, e)
            sources.append(("ledger", "ok" if raw else "nothing_found"))
            for e in sorted(raw.values(), key=lambda e: e.last_revised_at,
                            reverse=True):
                scope = (
                    "unit" if e.scope == "unit"
                    else f"{e.platform}:{e.conversation_id}"
                )
                entries.append(SharedEntry(
                    kind=e.kind, id=e.id, scope=scope,
                    status=e.status, subject=e.subject,
                    detail=e.body,
                    revision=str(e.revision),
                    refs=(e.id, *(f"note:{i}" for i in e.note_ids)),
                    at_ms=e.last_revised_at,
                    provenance="cognition",
                    permitted=scoped(
                        scope, (e.platform, e.conversation_id),
                        ledger_entry=e,
                    ),
                ))
        except Exception:
            log.exception("shared view: ledger read failed for %s", unit)
            sources.append(("ledger", "unavailable"))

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
                        permitted=scoped(scope, (platform, conversation_id)),
                    ))
        except Exception:
            log.exception("shared view: sends read failed for %s", unit)
            sources.append(("sends", "unavailable"))

    if standing is not None:
        try:
            findings = 0
            for platform, conversation_id in rooms:
                # Keep position and working set room-local because another room's activity cannot
                # establish this room's state.
                if room is not None and (platform, conversation_id) != room:
                    continue
                position = await standing.read(
                    platform=platform, conversation_id=conversation_id)
                scope = f"{platform}:{conversation_id}"
                if position is None:
                    continue
                # Apply the destination section gate: a withheld section is dropped whole, never an
                # existence hint. None for room selects the whole unit.
                allowed_sections = (
                    standing_permits(position)
                    if room is not None and standing_permits is not None
                    else _ALL_SECTIONS
                )
                sections_present = (
                    position.hold_open and allowed_sections[HOLD_OPEN],
                    position.i_owe and allowed_sections[I_OWE],
                )
                if allowed_sections[BODY] or any(sections_present):
                    detail = " · ".join(
                        part for part in (
                            position.hold_open and allowed_sections[HOLD_OPEN]
                            and f"open: {position.hold_open}",
                            position.i_owe and allowed_sections[I_OWE]
                            and f"owe: {position.i_owe}",
                        ) if part
                    )
                    entries.append(SharedEntry(
                        kind="standing", id=f"pos#{scope}", scope=scope,
                        status="open",
                        # A withheld BODY never swallows permitted sibling
                        # sections — each renders on its own gate, exactly as
                        # `render_standing` dropped them section-wise.
                        subject=(
                            position.body if allowed_sections[BODY]
                            else "a position is held, body withheld"
                        ),
                        detail=detail, at_ms=position.updated_at,
                        provenance="fold",
                    ))
                if allowed_sections[WORKING_SET]:
                    ttl_ms = int(WORKING_SET_TTL_HOURS * 3_600_000)
                    for item in getattr(position, "working_set", ()) or ():
                        # The 48-hour TTL `render_standing_working_set`
                        # applies: an expired finding is not knowledge.
                        if now_ms - item.found_at > ttl_ms:
                            continue
                        findings += 1
                        detail = item.source
                        if item.bears_on:
                            detail += f" (for {item.bears_on})"
                        entries.append(SharedEntry(
                            kind="finding", id=f"{scope}#{item.found_at}",
                            scope=scope, status="open",
                            subject=item.what, detail=detail,
                            at_ms=item.found_at,
                            provenance=f"fold:{item.source}",
                        ))
            sources.append(("findings", "ok" if findings else "nothing_found"))
        except Exception:
            log.exception("shared view: findings read failed for %s", unit)
            sources.append(("findings", "unavailable"))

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
    ledger: Any = None,
    transcript_history: Any = None,
    standing: Any = None,
    traces: Any = None,
    ai_peer: str,
    rooms_of_unit: Callable[[str], Sequence[tuple[str, str]]],
) -> Callable[..., Awaitable[SharedView]]:
    """Bind assembly reads to canonical stores and the selected unit."""

    async def read(
        *, unit: str, now_ms: int,
        room: tuple[str, str] | None = None,
        permit: Callable[[Any], bool] | None = None,
        permit_req: Callable[[Any], bool] | None = None,
        standing_permits: Callable[[Any], dict[str, bool]] | None = None,
        wakes: Sequence[Any] | None = None,
    ) -> SharedView:
        return await read_shared(
            unit=unit, rooms=rooms_of_unit(unit), ai_peer=ai_peer,
            now_ms=now_ms, room=room, ledger=ledger,
            transcript_history=transcript_history,
            standing=standing, traces=traces, wakes=wakes,
            permit=permit, permit_req=permit_req,
            standing_permits=standing_permits,
        )

    return read
