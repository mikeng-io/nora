from __future__ import annotations

import logging
from types import SimpleNamespace

from nora.agent.catalog.groups import TRANSCRIPT_READ_DEFAULT, TRANSCRIPT_READ_MAX
from nora.agent.toolkit.clock import _HKT
from nora.agent.toolkit.results import _memory_result, _record
from nora.agent.toolkit.rooms import _asked_about, _name_rows, note_this_room
from nora.agent.toolkit.transcript import (
    _BEFORE_UNREADABLE,
    _REACTIONS_NOTE,
    _before_bound,
    _file_handles,
    _older_note,
    _read_window,
    _transcript_messages,
)
from nora.agent.turn_recording import record_requirement
from nora.domain.lineage import (
    ROW,
    Lineage,
    room_key,
)
from nora.domain.lineage import message as message_lineage
from nora.domain.media import TranscriptKind
from nora.domain.observation_render import SourceEvent
from nora.domain.observations import SourceScope
from nora.domain.turn_record import DisclosureRequirement
from nora.memory import ending_note, note_beside, note_sources, remember_tool_words
from nora.obs.tracing import annotate, span

log = logging.getLogger("nora.tools")


def _make_transcript_search(deps):
    async def transcript_search(words: str) -> dict:
        """Check who said something in this room's recorded history. Call this
        BEFORE you put words in somebody's mouth.

        Give it the words as written, not a paraphrase. Returns `status`: ok
        (`said_by`, oldest first), partial, nothing_found or unavailable, with
        a `note` on how to report the last three.

        Args:
            words: The words you are about to put in somebody's mouth, as they
                were written.
        """
        c = SimpleNamespace(
            words=words,
            content_checks=deps.content_checks,
            display_name=deps.display_name,
            metrics=deps.metrics,
            graph_retrieval=deps.graph_retrieval,
            pass_scope=deps.pass_scope,
            room=deps.room,
            bound_conversation_id=deps.bound_conversation_id,
            now_fn=deps.now_fn,
        )
        k_, _, v_ = await _transcript_search__query(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return transcript_search


def _make_transcript_read(deps):
    from nora.conversation.adapters.tools.rooms import _read_other_transcript

    async def transcript_read(
        limit: int = TRANSCRIPT_READ_DEFAULT,
        before: str | None = None,
        thread: str | None = None,
        kind: TranscriptKind = "all",
        room: str | None = None,
    ) -> dict:
        """Read messages in this room or another accessible room. Call this
        when you need more conversation context.

        You already have the most recent messages. Returns `messages`, oldest
        first, each with `sender`, `body` and `when` it was sent.

        Args:
            room: A room ID from room_list. Omit for this room.
            kind: Match messages by content or attachment. Text includes captions.
            thread: Legacy thread handle. Returns unavailable.
            limit: How many messages to fetch (max 60).
            before: Read the messages sent before this ISO time with offset,
                or use a date alone for the end of that day. Copy a page cursor to continue.
                Leave it out for the latest ones.
        """
        from nora.conversation.adapters.tools.query import _make__room_source_events

        if room is None:
            note_this_room(deps)
        else:
            note_beside()  # Until that room is opened, nothing is told of it.
        if thread is not None:
            _record(deps.metrics, "transcript_read", "unavailable")
            return {"status": "unavailable", "messages": [], "note": "Thread history was retired."}
        if room is not None:
            if deps.subagent_job:
                _record(deps.metrics, "transcript_read", "unavailable", reason="worker_scope")
                return {"status": "unavailable", "note": "A worker only reads its launching room."}
            return await _read_other_transcript(
                deps, room, limit, before, kind, _make__room_source_events(deps),
            )
        c = SimpleNamespace(
            limit=limit,
            before=before,
            kind=kind,
            closed_lines=deps.closed_lines,
            display_name=deps.display_name,
            media_join=deps.media_join,
            metrics=deps.metrics,
            observations=deps.observations,
            on_rows=deps.on_rows,
            persons=deps.persons,
            room=deps.room,
            store=deps.store,
            _room_source_events=_make__room_source_events(deps),
            bound_conversation_id=deps.bound_conversation_id,
            now_fn=deps.now_fn,
        )
        k_, _, v_ = await _transcript_read__window(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return transcript_read


async def _transcript_search__query(c):
    with span("tool.transcript_search", **{"nora.tool": "transcript_search"}):
        graph = c.graph_retrieval
        if not c.words.strip():
            result = {
                "status": "nothing_found", "coverage": "complete", "match_count": 0,
                "note": "I did not find those words in the recorded history I can read.",
            }
        elif graph is None or c.room is None:
            result = {
                "status": "unavailable", "cause": "unwired",
                "note": "I couldn't check the recorded conversation.",
            }
        else:
            result = await graph.transcript_history(
                c.room, c.bound_conversation_id, c.pass_scope, c.now_fn(), c.words,
                self_name=c.display_name,
            )
        status = result.get("status", "unavailable")
        if c.room is not None:  # It searches the record of this room alone.
            note_sources(Lineage.of({ROW: (
                message_lineage(room_key(c.room.platform, c.bound_conversation_id)),)}))
        hits = [
            {"who": hit["who"], "line": _file_handles(hit["line"])}
            for hit in result.get("said_by", ())
        ]
        matches = len(hits)
        annotate(**{
            "nora.tool.status": status, "nora.transcript_search.matches": matches,
        })
        _record(c.metrics, "transcript_search", status, matches=matches)
        ended = ending_note(filter(None, (result.get("limit"),)), result.get("cause"))
        asked = _asked_about(c.words, content_checks=c.content_checks)
        if status == "unavailable":
            note = (
                "I couldn't check the recorded conversation. Say you couldn't check, "
                "and never say nobody said it."
            )
        elif status == "partial":
            note = " ".join(filter(None, (ended, (
                "This is only part of the record. Say what you found or couldn't check, "
                "never that nobody said it."))))
        elif status == "nothing_found":
            note = (
                "I did not find those words in the recorded history I can read. Do not put "
                "them in anyone's mouth; say you did not find them, not that they were never said."
            )
        else:
            note = ended or None
        payload = {"status": status, **asked}
        if hits:
            payload["said_by"] = hits
        if note is not None:
            payload["note"] = note
        for key in ("coverage", "match_count", "match_count_at_least"):
            if result.get(key) is not None:
                payload[key] = result[key]
        return True, None, _memory_result(payload)


async def _transcript_read__window(c):
    c.now = c.now_fn().astimezone(_HKT)
    c.as_of_ms = int(c.now.timestamp() * 1000)
    try:
        c.before_ts = _before_bound(c.before, c.now)
    except (ValueError, OverflowError):
        _record(c.metrics, "transcript_read", "unavailable", reason="before")
        return (True, None, {"status": "unavailable", "messages": [], "note": _BEFORE_UNREADABLE})
    c.asked = TRANSCRIPT_READ_DEFAULT
    try:
        c.asked = max(1, min(int(c.limit), TRANSCRIPT_READ_MAX))
        closed = await c.closed_lines()
        c.rows, c.older = await _read_window(
            c.store,
            conversation_id=c.bound_conversation_id,
            asked=c.asked,
            before_ts=c.before_ts,
            as_of_ms=c.as_of_ms,
            kind=c.kind,
            closed=closed,
        )
        if any(row.id in closed for row in c.rows):
            raise LookupError("a line that is closed here was found")
        c.rows = await _name_rows(c.persons, c.room, c.rows, platform=c.room.platform,
                                  conversation_id=c.bound_conversation_id)
    except Exception:
        log.exception("transcript_read failed")
        _record(c.metrics, "transcript_read", "unavailable")
        return (
            True,
            None,
            _memory_result(
                {
                    "status": "unavailable",
                    "messages": [],
                    "note": (
                        "The conversation could not be read; this does not mean it was empty."
                    ),
                }
            ),
        )
    c.origin = room_key(c.room.platform, c.bound_conversation_id)
    record_requirement(DisclosureRequirement(c.origin, (message_lineage(c.origin),)))
    if c.media_join is not None:
        c.rows = list(await c.media_join.enrich(
            c.rows, path="transcript_read", chat=(c.room.platform, c.bound_conversation_id)))
        remember_tool_words(*(row.body for row in c.rows))
    c.this_events: tuple[SourceEvent, ...] | None = None
    c.this_events_more = 0
    if c.observations is not None and c.rows:
        c.found = await c._room_source_events(
            SourceScope(
                platform=c.room.platform, account_key="", conversation_id=c.bound_conversation_id
            ),
            since_ms=min(r.ts for r in c.rows),
            as_of_ms=c.as_of_ms,
        )
        if c.found is not None:
            c.this_events, c.this_events_more = c.found
    c.out, c.threaded = _transcript_messages(
        c.rows,
        now=c.now,
        with_ids=c.on_rows is not None,
        display_name=c.display_name,
        source_events=c.this_events,
        on_rows=c.on_rows,
    )
    _record(
        c.metrics,
        "transcript_read",
        "ok",
        limit=c.asked,
        rows=len(c.out),
        threaded=c.threaded,
        before=c.before_ts is not None,
        older=c.older,
    )
    c.result: dict = {"messages": c.out}
    c.notes = []
    if c.observations is not None and c.rows and (c.this_events is None):
        c.notes.append(
            "The room's recorded source events could not be read; the messages below are complete."
        )
    if c.this_events_more:
        c.notes.append("More source events are recorded for this window than are interleaved here.")
    if any("was" in m for m in c.out):
        c.notes.append(
            "A message with `was` was edited after sending: `body` is what it says "
            "now, `was` what it first said, and `edited` when it changed."
        )
    if any("reactions_source" in m for m in c.out):
        c.notes.append(_REACTIONS_NOTE)
    if c.older:
        c.notes.append(_older_note(c.rows, filtered=c.kind != "all"))
    if not c.out and c.kind != "all":
        c.notes.append("No matching messages are on record in the requested scope.")
    elif not c.out and c.before_ts is not None:
        c.notes.append("Nothing in this conversation is on record before that time.")
    if c.notes:
        c.result["note"] = " ".join(c.notes)
    return (True, None, _memory_result(c.result))
