"""Execute a unit-window stimulus through the live writers and real wake poller."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from evals.case import Case, Replay, Stimulus
from evals.frontdoor import Settled
from evals.journey_graph import Cause, JourneyGraph
from evals.projection_schema import EvidenceItem
from nora.app.documents_service import room_label
from nora.domain.external_files import render_file_links
from nora.domain.media import without_media_markers
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.journey import JourneyDriver
from nora.subject.obtain import SemanticClock
from nora.subject.past_reflections import play_reflection, recorded_reflection
from nora.subject.sandbox_trial import trim_trial
from nora.subject.saved_state import drop_what_no_restore_holds, rewind_saved_state
from nora.subject.story_play import require_empty
from nora.subject.window_hide import (
    NamedDeliveries,
    hide_clone_recorded_deliveries,
    replace_called_exchange,
)
from nora.subject.window_mark import mark_window
from nora.subject.window_run import owning_wake_passes, run_window

_MEDIA_HANDLE_CHARS = 6
_WINDOW_MESSAGES_SQL = sa.text("""
    SELECT m.id, m.platform, m.conversation_id, m.ts, m.is_nora,
           m.person_id, m.sender_name, m.body, m.media_json
      FROM messages m
     WHERE m.state = 'live'
       AND m.hidden_at IS NULL
       AND (m.is_nora = 0 OR m.delivery_status = 'sent')
       AND m.conversation_id = ANY(:conversations)
       AND COALESCE(m.unit, :unit) = :unit
       AND NOT nora_graph_revoked(COALESCE(m.unit, :unit), m.graph_id, 'messages', m.id::text)
       AND (m.id = ANY(:ids) OR
            COALESCE(m.occurred_at, m.asserted_at, to_timestamp(m.ts / 1000.0)) > :since)
       AND COALESCE(m.occurred_at, m.asserted_at, to_timestamp(m.ts / 1000.0)) <= :until
     ORDER BY m.ts, m.id
""").bindparams(sa.bindparam("conversations", type_=sa.ARRAY(sa.Text)),
                sa.bindparam("ids", type_=sa.ARRAY(sa.Integer)))
_REVOKED_MEDIA_SQL = sa.text("""
    SELECT digest
      FROM unnest(:digests) AS digest
     WHERE nora_media_revoked(:unit, digest)
""").bindparams(sa.bindparam("digests", type_=sa.ARRAY(sa.Text)))


@dataclass(frozen=True, slots=True)
class WindowMessage:
    """One visible room message in the trial database."""

    id: int
    platform: str
    conversation_id: str
    ts: int
    is_nora: bool
    person_id: str | None
    sender_name: str
    body: str
    media: tuple[tuple[str, str], ...] = ()


def _parse_media(raw: Any) -> tuple[tuple[str, str], ...]:
    """Decode `media_json` into `(sha256, media_type)` pairs."""
    try:
        items = json.loads(raw) if isinstance(raw, str) and raw else (raw or [])
    except ValueError:
        return ()
    return tuple(
        (str(entry.get("sha256") or ""), str(entry.get("media_type") or ""))
        for entry in items if isinstance(entry, dict) and entry.get("sha256")
    )


def format_room_messages(
    messages: Sequence[WindowMessage],
    *,
    names: Mapping[str, str],
    display_name: str,
    tz: ZoneInfo,
    room_labels: Mapping[tuple[str, str], str],
    revoked_media: frozenset[str] = frozenset(),
) -> tuple[EvidenceItem, ...]:
    """Render visible window messages as chronological `facts` items tagged by room."""
    items: list[EvidenceItem] = []
    for msg in sorted(messages, key=lambda row: (row.ts, row.id)):
        revoked_here = tuple(sha for sha, _ in msg.media if sha in revoked_media)
        body = (
            without_media_markers(msg.body, revoked_here) or ""
            if revoked_here else msg.body
        )
        body = render_file_links(body)
        visible_media = tuple(pair for pair in msg.media if pair[0] not in revoked_media)
        media = "".join(
            f" [{kind.split('/')[0] or 'media'} {sha[:_MEDIA_HANDLE_CHARS]}]"
            for sha, kind in visible_media
        )
        speaker = (
            display_name if msg.is_nora
            else names.get(msg.person_id or "") or msg.sender_name or "unknown"
        )
        label = room_labels.get((msg.platform, msg.conversation_id)) or msg.platform
        local = datetime.fromtimestamp(msg.ts / 1000, tz=tz)
        when = f"{local:%Y-%m-%d %H:%M} ({local:%a} {tz.key})"
        text = f"message {msg.id}, {when}, in {label}, from {speaker}:{media} {body}".rstrip()
        items.append(EvidenceItem(
            citation=f"db:message:{msg.id}",
            text=text,
            fields=(("type", "room_message"), ("room", label), ("platform", msg.platform)),
            at_ms=msg.ts,
        ))
    return tuple(items)


def _room_labels(subject: Any, rooms: Sequence[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Resolve safe human room labels without exposing raw account IDs."""
    policy = subject.deps.config_reload.policy
    persons = subject.deps.persons
    labels: dict[tuple[str, str], str] = {}
    for platform, conversation_id in rooms:
        label = room_label(policy, platform, conversation_id)
        if not label:
            person = persons.resolve(platform, conversation_id)
            label = f"DM with {person.name}" if person is not None else platform
        labels[(platform, conversation_id)] = label
    return labels


async def window_room_messages(
    driver: JourneyDriver,
    rooms: Sequence[tuple[str, str]],
    *, until_ms: int, since_ms: int | None = None, ids: Sequence[int] = (),
) -> tuple[EvidenceItem, ...]:
    """Read visible room messages at or before the cutoff, by id or in (since, until]."""
    if not rooms or (since_ms is None and not ids):
        return ()
    since = datetime.fromtimestamp(since_ms / 1000, UTC) if since_ms is not None else None
    until = datetime.fromtimestamp(until_ms / 1000, UTC)
    room_set = set(rooms)
    conversations = sorted({conversation_id for _, conversation_id in room_set})
    unit = driver.subject.unit
    async with driver.engine.connect() as conn:
        rows = (await conn.execute(
            _WINDOW_MESSAGES_SQL,
            {"conversations": conversations, "unit": unit, "since": since, "until": until,
             "ids": list(ids)},
        )).mappings().all()
        messages = [
            WindowMessage(
                id=int(row["id"]),
                platform=str(row["platform"]),
                conversation_id=str(row["conversation_id"]),
                ts=int(row["ts"]),
                is_nora=bool(row["is_nora"]),
                person_id=row["person_id"] or None,
                sender_name=str(row["sender_name"] or ""),
                body=str(row["body"] or ""),
                media=_parse_media(row["media_json"]),
            )
            for row in rows
            if (str(row["platform"]), str(row["conversation_id"])) in room_set
        ]
        digests = list(dict.fromkeys(sha for msg in messages for sha, _ in msg.media))
        revoked: frozenset[str] = frozenset()
        if digests:
            revoked = frozenset(str(d) for d in (await conn.scalars(
                _REVOKED_MEDIA_SQL, {"digests": digests, "unit": unit},
            )).all())
    subject = driver.subject
    return format_room_messages(
        messages,
        names={pid: ref.name for pid, ref in subject.deps.persons.by_person.items()},
        display_name=str(subject.cfg.doctrine.display_name),
        tz=ZoneInfo(str(subject.cfg.analytics.tz_name)),
        room_labels=_room_labels(subject, rooms),
        revoked_media=revoked,
    )


# Only explicit message references can pull history into a judgement. Bare numbers
# in dates, times and other criteria are not evidence requests.
_MESSAGE_ID = r"#?[1-9][0-9]{0,9}\b(?![-:/.]\d)"
_MESSAGE_REFS = re.compile(
    rf"\bmessages?(?:\s+ids?)?\s+({_MESSAGE_ID}(?:(?:,\s*(?:and\s+)?|\s+and\s+){_MESSAGE_ID})*)",
    re.IGNORECASE,
)


def note_message_ids(note: str) -> tuple[int, ...]:
    """Read 'message 12' or 'messages 12, 13 and 14' in first-mention order."""
    ids = (int(value) for group in _MESSAGE_REFS.findall(note)
           for value in re.findall(r"[0-9]+", group))
    return tuple(dict.fromkeys(i for i in ids if i <= 2**31 - 1))


async def judge_message_facts(
    driver: JourneyDriver, rooms: Sequence[tuple[str, str]], case: Case, at: str, until_ms: int,
) -> dict[int, tuple[EvidenceItem, ...]]:
    """Resolve each note against its own settled clone, including checkpoint history."""
    facts = {}
    for index, row in enumerate(case.expect):
        if row.at == at and row.judge and (ids := note_message_ids(row.note or "")):
            facts[index] = await window_room_messages(
                driver, rooms, until_ms=until_ms, ids=ids)
    return facts


def case_window_spans(case: Case, cut: datetime) -> tuple[tuple[datetime, datetime | None], ...]:
    """Return `(since, until)` spans for each window stimulus declared in `case`."""
    spans: list[tuple[datetime, datetime | None]] = []
    for index, stimulus in enumerate(case.stimuli):
        window = stimulus.window
        if window is None:
            continue
        since = (
            datetime.fromtimestamp(window.since_ms / 1000, UTC)
            if window.since_ms is not None
            else cut
        )
        if window.until_ms is not None:
            until: datetime | None = datetime.fromtimestamp(window.until_ms / 1000, UTC)
        elif window.duration is not None and (window.since_ms is not None or index == 0):
            until = since + window.duration
        else:
            until = None
        spans.append((since, until))
    return tuple(spans)


async def prepare_called_replays(
    database_url: str, case: Case, cut: datetime, handles: dict[str, str],
) -> None:
    """Give the trial bridge the same identity the recorded request mentioned."""
    platform = case.anchor.platform
    for stimulus in case.stimuli:
        message = stimulus.message
        if isinstance(message, Replay) and message.replace_reply is not None:
            handle = await replace_called_exchange(
                database_url, platform=platform, room=case.anchor.conversation_id,
                cut=cut, request=message.source_id, reply=message.replace_reply,
            )
            if handles.setdefault(platform, handle) != handle:
                raise EvidenceError("called replay conflicts with the trial bridge identity")


async def hide_window_deliveries(database_url: str, case: Case, cut: datetime) -> int:
    """Hide recorded reminder deliveries for `case`'s windows and record the count."""
    spans = case_window_spans(case, cut)
    if not spans:
        return 0
    windows = [s.window for s in case.stimuli if s.window is not None]
    if any(w.recorded_deliveries is None for w in windows):
        raise EvidenceError("a window must name the recorded deliveries it hides, or none: []")
    named = [
        NamedDeliveries(since, until, frozenset(w.recorded_deliveries or ()),
                        frozenset(() if w.keep_delivery is None else (w.keep_delivery,)))
        for w, (since, until) in zip(windows, spans, strict=True)
    ]
    await hide_clone_recorded_deliveries(
        database_url, named, platform=case.anchor.platform, room=case.anchor.conversation_id)
    count = sum(len(window.hidden) for window in named)
    if (evidence := current()) is not None:
        evidence.record(
            "window.hidden_recorded_deliveries",
            count=count, kept_message_ids=sorted(i for window in named for i in window.kept),
            windows=[
                {
                    "since_ms": int(since.timestamp() * 1000),
                    "until_ms": int(until.timestamp() * 1000) if until is not None else None,
                }
                for since, until in spans
            ],
        )
    return count


def _window_bounds(
    case: Case, stimulus: Stimulus, index: int, clock: SemanticClock,
) -> tuple[datetime, datetime]:
    window = stimulus.window
    assert window is not None
    now = clock()
    if window.since_ms is not None:
        since = datetime.fromtimestamp(window.since_ms / 1000, UTC)
    elif index == 0:
        since = datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC)
    else:
        since = now
    if window.until_ms is not None:
        until = datetime.fromtimestamp(window.until_ms / 1000, UTC)
    elif window.duration is not None:
        until = since + window.duration
    else:
        raise EvidenceError("window requires until_ms or duration")
    clock.check_window("start", until=until)
    if until <= since:
        raise EvidenceError("window requires since < until")
    if until <= now:
        raise EvidenceError("window end precedes semantic clock")
    return since, until


async def prepare_saved_state(
    url: str, case: Case, cut: datetime, handles: dict[str, str],
) -> None:
    """Take a fresh copy back to the case's start."""
    if any(stimulus.story is not None for stimulus in case.stimuli):
        if case.from_checkpoint is None:
            await require_empty(url)
        return
    if any(stimulus.reflection is not None for stimulus in case.stimuli):
        # Everything as it was recorded at the cut: no later part of the past is played here.
        now = datetime.now(UTC)  # What the rewind itself registers comes after it, and may.
        await drop_what_no_restore_holds(url, case.anchor.before_ms)
        await trim_trial(url, case.anchor.before_ms, now, registration_cut=now,
                        mobility_from_history=True)
        return
    if case.from_checkpoint is None:
        await rewind_saved_state(url, case.anchor.before_ms)
    await prepare_called_replays(url, case, cut, handles)
    await hide_window_deliveries(url, case, cut)


async def run_recorded_reflection(
    case: Case, driver: JourneyDriver, stimulus: Stimulus, clock: SemanticClock, saved_url: str,
) -> Settled:
    """Run a past reflection again with what it took up, at the instant it did."""
    evidence = current()
    assert evidence is not None and stimulus.reflection is not None
    cut = datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC)
    claim = await recorded_reflection(saved_url, stimulus.reflection, cut)
    evidence.record("stimulus.started", stimulus_id=stimulus.id,
                    input={"reflection": claim.pass_id}, at_ms=driver.semantic_now_ms())
    unanswered = await play_reflection(driver, clock, claim)
    return Settled("settled", {
        "pass": claim.pass_id, "stimuli": len(claim.stimuli), "unanswered": unanswered})


async def run_window_stimulus(
    case: Case, driver: JourneyDriver, stimulus: Stimulus, index: int,
    graph: JourneyGraph, clock: SemanticClock, *,
    advance: Callable[[datetime, str], None], timeout_seconds: float,
) -> Settled:
    """Mark `(since, until]` via live writers, run wakes to completion, and return its receipt."""
    evidence = current()
    assert evidence is not None
    window = stimulus.window
    assert window is not None
    since, until = _window_bounds(case, stimulus, index, clock)
    declared: dict[str, Any] = {
        "since_ms": int(since.timestamp() * 1000),
        "until_ms": int(until.timestamp() * 1000),
    }
    if window.item is not None:
        declared["item"] = window.item
    evidence.record(
        "stimulus.started", stimulus_id=stimulus.id, input=declared,
        at_ms=driver.semantic_now_ms(),
    )
    with clock.held():
        marked = await mark_window(driver.engine, driver.subject, since=since, until=until)
    not_replayed = list(marked.not_replayed)
    evidence.record(
        "window.marked", stimulus_id=stimulus.id,
        since_ms=declared["since_ms"], until_ms=declared["until_ms"],
        counts=dict(marked.counts), not_replayed=not_replayed,
    )
    cursor = evidence.cursor()
    run = await run_window(
        driver, clock, since=since, until=until, advance=advance,
        timeout_seconds=timeout_seconds,
    )
    closed_passes = tuple(wake.pass_id for wake in run.wakes if wake.state == "closed")
    receipt: dict[str, Any] = {
        "since_ms": declared["since_ms"],
        "until_ms": declared["until_ms"],
        "marked": dict(marked.counts),
        "not_replayed": not_replayed,
        "turns": sum(event["kind"] == "call_finished" and not event.get("cancelled")
                     and not event.get("retry") for event in evidence.since(cursor)),
        "wakes": [
            {
                "pass_id": wake.pass_id,
                "at_ms": int(wake.claimed_at.timestamp() * 1000),
                "item_count": wake.item_count,
                "state": wake.state,
            }
            for wake in run.wakes
        ],
        "unclaimed_context": run.unclaimed_context,
        "window_passes": list(closed_passes),
    }
    if window.item is not None:
        async with driver.engine.connect() as conn:
            graph_id = await graph.message_id(
                conn, Cause(source_id=window.item, since=since, until=until),
            )
        if graph_id is None:
            raise EvidenceError("window item is outside window or unit scope")
        item_passes = await owning_wake_passes(
            driver.engine, driver.subject.unit, graph_id, closed_passes,
        )
        receipt["item_source_id"] = window.item
        receipt["item_passes"] = list(item_passes)
    return Settled("settled", receipt)
