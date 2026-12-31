"""Pass authority and ordinals for executors entered during that pass."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from nora.domain.audit_log import Happening, Part, Place, begin, within
from nora.domain.graph_stimuli import WakeKind
from nora.domain.identity import room_handle
from nora.domain.lineage import ROW, Lineage, split_room
from nora.memory.app.acts import ActEnvelope
from nora.memory.app.pass_sources import gather_a_call, gathering
from nora.memory.domain.act_executors import EXECUTORS
from nora.memory.domain.acts import (
    Act,
    ActAuthority,
    ActIdentity,
    Guarantee,
    require_full_room,
)
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import AdmissionResult, Stored, Unavailable
from nora.memory.domain.admission_proposals import PassContext, Proposal
from nora.memory.domain.audit_kinds import PASS_KINDS, TOOL_USE, pass_end, tool_end
from nora.memory.domain.authored_output import authored_text
from nora.memory.domain.threads import thread_address


class _WakeAdmission(Protocol):
    async def admit(
        self, proposals: Iterable[Proposal], context: PassContext, shown: Iterable[str],
    ) -> AdmissionResult: ...

    async def confirmed(self, context: PassContext, proposal: Proposal) -> bool: ...


@dataclass(slots=True)
class WakeWrites:
    pending: set[str] = field(default_factory=set)
    uncertain: dict[str, Unavailable] = field(default_factory=dict)
    receipts: list[tuple[_WakeAdmission, PassContext, Proposal]] = field(default_factory=list)

    async def submit(
        self, admission: _WakeAdmission, context: PassContext, shown: set[str],
        keys: list[str], proposals: list[Proposal],
    ) -> tuple[Stored | Refusal | Unavailable, ...]:
        # A lost acknowledgement must be read back, never retried with a new ID.
        held = dict(self.uncertain)
        fresh = [op for key, op in zip(keys, proposals, strict=True) if key not in held]
        try:
            admitted = await admission.admit(fresh, context, shown) if fresh else None
        except Exception:
            self.pending.update(keys)
            raise
        results = iter(admitted.outcomes if admitted is not None else ())
        outcomes = tuple(held[key] if key in held else next(results) for key in keys)
        for key, outcome in zip(keys, outcomes, strict=True):
            if isinstance(outcome, Stored) or (isinstance(outcome, Unavailable)
                                               and outcome.commit_uncertain):
                self.pending.discard(key)
        for key, proposal, outcome in zip(keys, proposals, outcomes, strict=True):
            if not isinstance(outcome, Unavailable) or key in held:
                continue
            if outcome.commit_uncertain:
                self.uncertain[key] = outcome
                self.receipts.append((admission, context, proposal))
            else:
                self.pending.add(key)
        return outcomes

    async def confirmed(self) -> bool:
        for admission, context, proposal in self.receipts:
            if not await admission.confirmed(context, proposal):
                return False
        return not self.pending


#: What a barred row is to Nora: what she holds open, a text of hers that never went out, what else
#: an earlier pass kept, or anything that is not hers.
BarredAs = Literal["plan", "draft", "record", "other"]


@dataclass(frozen=True, slots=True)
class Barred:
    """The row that held words no room may hear."""

    row: str
    what: BarredAs = "other"


@dataclass(slots=True)
class ActPass:
    authority: ActAuthority
    trigger_id: str
    envelope: ActEnvelope | None = None
    ordinals: Counter[str] = field(default_factory=Counter)
    requests: dict[tuple[str, str], int] = field(default_factory=dict)
    shown: set[str] = field(default_factory=set)
    handles: dict[str, str] = field(default_factory=dict)
    created_intentions: set[str] = field(default_factory=set)
    wake_writes: WakeWrites | None = None
    #: Words no room may hear, each with the row that held them.
    internal: dict[str, Barred] = field(default_factory=dict)
    #: What may be said in this pass's room and not in every other: true where only a room
    #: without location is closed to it.
    kept_here: dict[str, bool] = field(default_factory=dict)
    #: A person's own restricted notes: theirs to hear, and no outside service's.
    own_notes: set[str] = field(default_factory=set)
    #: Texts of Nora's that did not go out and may still be said here: in no other room, to no
    #: outside service.
    own_drafts: set[str] = field(default_factory=set)
    #: A fingerprint of who hears this pass's room. None: nobody asked yet. Empty: not everybody
    #: there is known, or it changed under way.
    heard_by: str | None = None
    #: Whether a tool told something of a person that they may withdraw, which no row shows.
    asked_of_people: bool = False
    #: Every word a portal pass was shown: another room hears none of it as written.
    portal_words: set[str] = field(default_factory=set)
    #: The line of Nora's that the message calling a portal pass answers.
    answered: str | None = None
    commit_refused: bool = False
    vetoed: bool = False
    #: By its id: each call that runs, whether the tool is her own, since when, and what it brings.
    running_tools: dict[str, tuple[dict[str, Any], bool, float, set[Lineage]]] = field(
        default_factory=dict)
    started_by: str | None = None
    started_stored: bool = False
    saw_do_not_share: bool = False
    lost_tool_records: int = 0
    deed_revisions: dict[str, int] = field(default_factory=dict)
    #: The deeds a reflection took up, by what for: it can answer no other. None: not said.
    took_up: frozenset[tuple[str, str]] | None = None
    #: Whether a social act was done or tried, which may be all a pass nobody called is for.
    social_act: bool = False
    #: The word this pass ended with, where it did not simply end.
    ended_as: str | None = None
    tools_logged: dict[str, Happening | None] = field(default_factory=dict)
    #: What new things it took up, how many of each kind. None: nothing told.
    woken_by: Mapping[WakeKind, int] | None = None


_active_pass: ContextVar[ActPass | None] = ContextVar("act_pass", default=None)


#: What a reflection may do: work on her own computer and browser, seen by nobody.
_PRIVATE_EFFECTS = frozenset({
    "computer.dispatch", "computer.run", "computer.workspace", "computer.lifecycle",
    "browser.connect", "browser.mutation", "browser.stop",
})


class ActRefused(RuntimeError):  # noqa: N818
    """A declaration that cannot enter the act envelope."""


def pass_started_by() -> str | None:
    """The graph ID of the message that called this pass."""
    active = _active_pass.get()
    return active.started_by if active is not None else None


def remember_internal(text: str, row: str, what: BarredAs = "other") -> None:
    """Note words no room may hear, which `row` held."""
    active = _active_pass.get()
    if active is not None and text:
        active.internal.setdefault(text, Barred(row, what))
        active.saw_do_not_share = True


def remember_heard_by(room: str, people: str) -> None:
    """Note who hears `room` now, a fingerprint or empty, where it is this pass's own."""
    active = _active_pass.get()
    context = active.authority.pass_context if active is not None else None
    if active is not None and context is not None and context.room == room:
        active.heard_by = people if active.heard_by in (None, people) else ""


def pass_heard_by() -> str | None:
    """The fingerprint of who hears this pass's room, or None where that is not surely known."""
    active = _active_pass.get()
    return (active.heard_by or None) if active is not None else None


def mark_asked_of_people() -> None:
    active = _active_pass.get()
    if active is not None:
        active.asked_of_people = True


def _may_be_said_to(draft: object, clean: Callable[[object], bool]) -> str | None:
    """The people of this pass's room, if they may still hear its unsent `draft`. None: nobody."""
    active = _active_pass.get()
    if active is None or not active.heard_by or active.asked_of_people:
        return None
    try:
        return active.heard_by if clean(draft) else None
    except Exception as exc:  # noqa: BLE001 - its traceback would carry the draft
        logging.getLogger(__name__).error("A draft could not be checked (%s)", type(exc).__name__)
        return None


def remember_kept_here(text: str, *, location: bool) -> None:
    """Note words this room may hear. `location`: so may any room with location enabled."""
    active = _active_pass.get()
    if active is not None and text:
        active.kept_here[text] = location and active.kept_here.get(text, True)


def remember_own_note(text: str) -> None:
    """Note words that only the person they are about may hear, in their own web chat."""
    active = _active_pass.get()
    if active is not None and text:
        active.own_notes.add(text)
        active.kept_here[text] = False
        active.saw_do_not_share = True  # A handoff note of this pass may repeat them.


def remember_own_draft(text: str) -> None:
    """Note a text of Nora's that did not go out and may still be said in this room."""
    active = _active_pass.get()
    if active is not None and text:
        active.own_drafts.add(text)
        active.saw_do_not_share = True


def remember_in_portal(text: str) -> None:
    """Note words a portal pass was shown."""
    active = _active_pass.get()
    if active is not None and text:
        active.portal_words.add(text)


def remember_tool_words(*texts: str | None) -> None:
    """Note what a tool shows of lines, files and rows, where the pass is a portal's."""
    active = _active_pass.get()
    context = active.authority.pass_context if active is not None else None
    if active is not None and context is not None and context.portal_room is not None:
        active.portal_words.update(filter(None, texts))


def mark_social_act() -> None:
    active = _active_pass.get()
    if active is not None:
        active.social_act = True


def pass_social_act() -> bool:
    """Whether this pass did or tried a social act."""
    active = _active_pass.get()
    return active is not None and active.social_act


def mark_pass_do_not_share() -> None:
    active = _active_pass.get()
    if active is not None:
        active.saw_do_not_share = True


async def record_pass_started_by(graph_id: str | None) -> None:
    """Store the message that called this pass, so forgetting it also reaches the deed."""
    active = _active_pass.get()
    if active is None:
        return
    active.started_by = graph_id
    try:
        await _store_started_by(active)
    except Exception:
        logging.getLogger(__name__).exception("Pass start write unavailable; settlement retries it")


async def _store_started_by(active: ActPass) -> None:
    """A called pass stores its trigger even when it has none, so recovery can tell a lost one."""
    if active.envelope is None or active.started_stored:
        return
    context = active.authority.pass_context
    if active.started_by is None and (
            context is None or context.occasion not in ("called", "live")):
        return
    await active.envelope.record_started(active.authority, active.started_by)
    active.started_stored = True


def remember_deed_revision(deed_id: str, revision: int) -> None:
    active = _active_pass.get()
    if active is not None:
        active.deed_revisions[deed_id] = revision


def pass_deed_revision(deed_id: str) -> int | None:
    active = _active_pass.get()
    return active.deed_revisions.get(deed_id) if active is not None else None


def pass_may_answer(deed_id: str, *, left_over: bool) -> bool:
    """Whether the active pass owes the deed an answer, as `owed_deed_revisions` reads it."""
    took_up = active.took_up if (active := _active_pass.get()) is not None else None
    return took_up is None or ("job_outcome", deed_id) in took_up or (
        left_over and ("leftovers", deed_id) in took_up)


async def record_pass_handoff_note(text: str) -> bool:
    active = _active_pass.get()
    if active is None or active.envelope is None:
        return False
    started_by = active.started_by or active.authority.intention
    try:
        await active.envelope.record_handoff_note(
            active.authority, text,
            do_not_share=active.saw_do_not_share, started_by=started_by,
            ordinal=active.ordinals["handoff_note"],
        )
        active.ordinals["handoff_note"] += 1
    except Exception as exc:  # noqa: BLE001 - its traceback would carry the note
        # The act it rides on has already settled; failing here would invite a second send.
        # A database error quotes its parameters, and the note is never logged.
        logging.getLogger(__name__).error(
            "Pass handoff note write unavailable (%s)", type(exc).__name__,
        )
        active.lost_tool_records += 1
        return False
    return True


def internal_corpus() -> frozenset[str]:
    active = _active_pass.get()
    return frozenset(active.internal) if active is not None else frozenset()


def internal_rows() -> Mapping[str, Barred]:
    """The words of `internal_corpus`, each with the row that held them."""
    active = _active_pass.get()
    return dict(active.internal) if active is not None else {}


def corpus_kept_from_outside() -> frozenset[str]:
    """What this pass may hand to no outside service."""
    active = _active_pass.get()
    return (frozenset(active.own_notes.union(active.own_drafts, active.internal))
            if active is not None else frozenset())


def corpus_to_keep() -> frozenset[str]:
    """What this pass was shown for nobody, or for its room alone. Nora's own draft that may be
    said is no such thing: it was found to hold nothing of it."""
    active = _active_pass.get()
    return (frozenset(active.kept_here.keys() | active.internal.keys())
            if active is not None else frozenset())


def corpus_kept_from(*, location: bool) -> frozenset[str]:
    """What this pass's room may hear and another group room, with location enabled or not, may
    not. What no room may hear is the `internal_corpus`."""
    active = _active_pass.get()
    if active is None:
        return frozenset()
    return frozenset(
        text for text, by_location in active.kept_here.items() if not (by_location and location)
    ) | active.own_drafts


def remember_answered(text: str | None) -> None:
    """Note the line of Nora's that the message calling this portal pass answers."""
    active = _active_pass.get()
    if active is not None:
        active.answered = text


def pass_answered() -> str | None:
    """The line of Nora's that the message calling this portal pass answers."""
    active = _active_pass.get()
    return active.answered if active is not None else None


def portal_corpus() -> frozenset[str]:
    """Every word this portal pass was shown."""
    active = _active_pass.get()
    if active is None:
        return frozenset()
    return frozenset(active.portal_words.union(active.internal))


@contextmanager
def act_event(
    trigger_id: str, authority: ActAuthority, envelope: ActEnvelope | None = None,
    *, shown: frozenset[str] = frozenset(), handles: Mapping[str, str] | None = None,
) -> Iterator[ActPass]:
    active = ActPass(authority, trigger_id, envelope, shown=set(shown), handles=dict(handles or {}))
    if authority.pass_context and authority.pass_context.occasion == "wake":
        active.wake_writes = WakeWrites()
    token = _active_pass.set(active)
    context = authority.pass_context
    try:
        with gathering(authority.room if context is None else context.room):
            yield active
    finally:
        _active_pass.reset(token)


@contextmanager
def act_pass(
    authority: ActAuthority, envelope: ActEnvelope | None = None,
    *, shown: frozenset[str] = frozenset(), handles: Mapping[str, str] | None = None,
) -> Iterator[ActPass]:
    """A pass, from its entry in the audit log to the end of it."""
    context = authority.pass_context
    if context is None:
        raise ValueError("pass authority requires its provenance")
    entry = _begin_entry(context, authority.intention)
    with within(entry), act_event(
        context.pass_id, authority, envelope, shown=shown, handles=handles,
    ) as active:
        broke: BaseException | None = None
        try:
            yield active
        except BaseException as exc:
            broke = exc
            note_pass_end("cancelled" if isinstance(exc, asyncio.CancelledError) else
                          "timeout" if isinstance(exc, TimeoutError) else "error")
            raise
        finally:
            for tool in active.tools_logged.values():
                if tool is not None:
                    tool.end(*tool_end("cancelled"))
            if entry is not None:
                entry.end(*pass_end(active.ended_as), error=broke, shown=frozenset(active.shown))


def _begin_entry(context: PassContext, intention: str | None) -> Happening | None:
    kind = PASS_KINDS.get(context.occasion)
    if kind is None:
        return None
    # What woke a reflection is counted from the stimuli it took on.
    woke: dict[tuple[Part, str], int] = (
        {("woke", "message"): 1} if context.occasion == "called" else
        {("woke", "intention"): 1} if intention is not None else {})
    return begin(kind, _place(context), cause=context.occasion, pass_id=context.pass_id,
                 counts=woke)


def _place(context: PassContext) -> Place:
    platform, room = split_room(context.room) if context.room is not None else (None, "")
    return Place(context.unit, None if platform is None else (platform, room), context.room_is_dm)


def note_pass_end(word: str) -> None:
    """Say how the pass ends, for its entry in the audit log. The first to say it knows best."""
    active = _active_pass.get()
    if active is not None and active.ended_as is None:
        active.ended_as = word


def pass_wake_writes() -> WakeWrites | None:
    active = _active_pass.get()
    return active.wake_writes if active is not None else None


def pass_shown() -> set[str] | None:
    """Return the graph IDs the active pass has seen."""
    active = _active_pass.get()
    return active.shown if active is not None else None


def graph_handles(ids: set[str], *, reserve: bool = True) -> dict[str, str]:
    """Allocate the shortest available prefixes and retain earlier handles."""
    active = _active_pass.get()
    handles = (active.handles if reserve else dict(active.handles)) if active is not None else {}
    known = ids | (active.shown if active is not None else set())
    used = set(handles.values())
    for key in sorted(ids - handles.keys()):
        handle = key
        token = _handle_token(key)
        if token != key or len(token) == 64 or token.isdigit():
            handle = next((
                prefix for size in range(1, len(token))
                if (prefix := token[:size]) not in used and not prefix.isdigit()
                and not any(
                    other != key and _handle_token(other).startswith(prefix) for other in known
                )
            ), f"{token[:12]}-{len(handles)}")
        handles[key] = handle
        used.add(handle)
    return {key: handles[key] for key in ids}


def _handle_token(key: str) -> str:
    suffix = key.rsplit(":", 1)[-1]
    hashed = len(suffix) in (32, 64) and all(c in "0123456789abcdef" for c in suffix)
    segments = key.split(":", 2)
    if len(segments) == 3 and segments[1] == "room":
        return room_handle(segments[2]).removeprefix("room:")
    pointer = len(segments) == 3 and segments[1] in ("identity", "unit", "nora", "source")
    return segments[2] if pointer else suffix if hashed else key


def resolve_graph_handle(value: str, *, allow_prefix: bool = True) -> str:
    active = _active_pass.get()
    key = value.removeprefix("graph:")
    if key.startswith("[") and key.endswith("]"):
        key = key[1:-1]
    if active is not None:
        for graph_id, handle in active.handles.items():
            if handle == key:
                return graph_id
        # A presentation can be assembled just before the act pass is entered.
        if allow_prefix:
            matches = [key_id for key_id in active.shown if _handle_token(key_id).startswith(key)]
            if key and len(matches) == 1:
                return matches[0]
    return key


def shown_record(kind: Literal["thread", "person"], handle: str) -> str | None:
    """The id Nora's API gives the thread or person that a handle shown in this pass names; None
    when none was shown under it. Who may see the record is asked where it is read."""
    active = _active_pass.get()
    if active is None or active.authority.unit is None:
        return None
    graph_id = resolve_graph_handle(handle)
    if graph_id not in active.shown:
        return None
    if kind == "person":
        mine = f"{active.authority.unit}:identity:"
        return graph_id.removeprefix(mine) if graph_id.startswith(mine) else None
    if not graph_id.startswith(("intention:", "claim:")):
        return None
    return thread_address(active.authority.unit, graph_id)


def pass_created_intentions() -> set[str] | None:
    """Return the intention IDs confirmed as written by the active pass."""
    active = _active_pass.get()
    return active.created_intentions if active is not None else None


def seed_pass_shown(ids: Iterable[str]) -> None:
    active = _active_pass.get()
    if active is not None:
        active.shown.update(ids)


def seed_pass_rooms(rooms: Mapping[str, str]) -> None:
    """Name each room's entity as this pass's blocks name the room, `rooms` giving its key."""
    active = _active_pass.get()
    if active is not None:
        active.handles.update({graph_id: room_handle(key) for graph_id, key in rooms.items()})
        active.shown.update(rooms)


def record_commit_status(status: str) -> None:
    active = _active_pass.get()
    if active is not None:
        active.commit_refused = status == "refused"


def begin_pass_tool(tool_use: dict[str, Any], *, native: bool = False) -> None:
    active = _active_pass.get()
    context = active.authority.pass_context if active is not None else None
    if active is None:
        return
    if context is not None:
        active.tools_logged[tool_use["toolUseId"]] = begin(
            TOOL_USE, _place(context), target=tool_use["name"],
            counts={("size", "asked"): _size(tool_use.get("input"))})
    if active.envelope is not None:
        active.running_tools[tool_use["toolUseId"]] = (
            tool_use, native, time.monotonic(), gather_a_call())


def _size(value: object) -> int:
    """How many characters there are in what a tool was asked or answered, pictures left out."""
    if isinstance(value, Mapping):
        return sum(map(_size, value.values()))
    if isinstance(value, (list, tuple)):
        return sum(map(_size, value))
    return 0 if value is None or isinstance(value, bytes) else len(str(value))


def _without_handoff_note(tool_use: dict[str, Any]) -> dict[str, Any]:
    raw_input = tool_use.get("input")
    if isinstance(raw_input, dict) and "handoff_note" in raw_input:
        cleaned = {k: v for k, v in raw_input.items() if k != "handoff_note"}
        return {**tool_use, "input": cleaned}
    return tool_use


def _never(_: object) -> bool:
    return False


async def record_pass_tool(
    tool_use: dict[str, Any], status: str, result: object, *,
    clean: Callable[[object], bool] = _never,
) -> None:
    """`clean`: whether a message for this room that did not go out holds nothing barred."""
    active = _active_pass.get()
    if active is None:
        return
    logged = active.tools_logged.pop(tool_use.get("toolUseId", ""), None)
    if logged is not None:
        logged.end(*tool_end(status), counts={("size", "answered"): _size(result)})
    if active.envelope is None:
        return
    active.vetoed = status == "cancelled"
    _, native, started, brought = active.running_tools.pop(
        tool_use.get("toolUseId", ""), (None, False, None, None))
    ordinal = active.ordinals["tool_call"]
    active.ordinals["tool_call"] += 1
    kept = _without_handoff_note(tool_use)
    said = kept.get("input")
    unsent = (kept.get("name") == "message_send" and status not in ("ok", "success")
              and isinstance(said, dict) and not said.get("room"))
    try:
        await active.envelope.record_tool(
            active.authority, ordinal, kept, status, result,
            native=native, seconds=None if started is None else time.monotonic() - started,
            heard_by=_may_be_said_to(said, clean) if unsent else None,
            sources=None if brought is None else _all_of(brought),
        )
    except Exception:
        active.lost_tool_records += 1
        raise


def _all_of(brought: set[Lineage]) -> Lineage:
    """One answer holds all that its call brought in."""
    return Lineage.of({ROW: (entry for lineage in brought for _, entries in lineage.sections
                             for entry in entries)})


async def record_interrupted_pass_tools() -> None:
    active = _active_pass.get()
    if active is not None:
        for tool_use, *_ in tuple(active.running_tools.values()):
            await record_pass_tool(tool_use, "cancelled", None)


async def record_pass_expression(
    raw: object, *, clean: Callable[[object], bool] = _never,
) -> None:
    """`clean`: whether what Nora wrote holds nothing barred."""
    active = _active_pass.get()
    if active is not None and active.envelope is not None:
        await active.envelope.record_expression(
            active.authority, raw, heard_by=_may_be_said_to(authored_text(raw), clean))


async def record_pass_failure(
    *, timed_out: bool = False, veto: bool = False, reason: str | None = None,
    or_else: str | None = None,
) -> None:
    """`or_else`: how the pass ended where nothing here says it, for its entry alone."""
    active = _active_pass.get()
    if active is None:
        return
    if reason is not None:
        chosen = reason
    elif timed_out:
        chosen = "timeout"
    elif active.commit_refused:
        chosen = "refused_commit"
    elif active.vetoed or veto:
        chosen = "veto"
    else:
        if or_else is not None:
            note_pass_end(or_else)
        return
    note_pass_end(chosen)
    if active.envelope is None:
        return
    await active.envelope.record_failure(active.authority, chosen)


async def record_pass_lost_tools() -> int:
    """Store how many tool records were lost; return how many are still unstored."""
    active = _active_pass.get()
    if active is None or active.envelope is None or not active.lost_tool_records:
        return 0
    # The count stays until stored: without the marker the deed would look whole.
    for _ in range(2):
        try:
            await active.envelope.record_lost_tool(active.authority, active.lost_tool_records)
        except asyncio.CancelledError:
            logging.getLogger(__name__).exception("Pass lost-tool marker write cancelled")
            break
        except Exception:
            logging.getLogger(__name__).exception("Pass lost-tool marker write unavailable")
            continue
        active.lost_tool_records = 0
        break
    return active.lost_tool_records


async def settle_pass(ended_as: str | None = None) -> None:
    if ended_as is not None:
        note_pass_end(ended_as)
    active = _active_pass.get()
    if active is None or active.envelope is None:
        return
    try:
        # A deed that lost its trigger would outlive a request to forget that message, so it is
        # not published here, and recovery skips a called pass with no stored trigger.
        await _store_started_by(active)
    except (Exception, asyncio.CancelledError):
        logging.getLogger(__name__).exception("Pass left unsettled; its start was not stored")
        return
    unmarked = await record_pass_lost_tools()
    try:
        await active.envelope.settle_pass(active.authority, unmarked)
    except (Exception, asyncio.CancelledError):
        logging.getLogger(__name__).exception("Pass stimulus settlement unavailable")


async def record_pass_silence(*, reason: str | None = None) -> None:
    note_pass_end("silent")
    active = _active_pass.get()
    if active is not None and active.envelope is not None:
        await active.envelope.record_silence(active.authority, reason=reason)


def pass_woken_by() -> Mapping[WakeKind, int] | None:
    """What new things the active pass took up, where that is told."""
    active = _active_pass.get()
    return active.woken_by if active is not None else None


def active_act_authority() -> ActAuthority | None:
    active = _active_pass.get()
    return active.authority if active is not None else None


def _ordinal_of(key: str) -> int:
    # ponytail: 31 bits is all the integer column holds. Two keys of one pass that collide
    # refuse the second act as a duplicate; give the act table a key column if that happens.
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:4]) >> 1


def declare_act(
    executor: str, destination: str, *,
    event: str, authority: ActAuthority, ordinal: int = 0, key: str | None = None,
    from_pass: bool = True, request_id: str | None = None, fulfils: bool = False,
    guarantee: Guarantee | None = None, identity_key: str | None = None,
) -> Act:
    """`identity_key` names the act by what it does, so a pass that runs again and calls its
    acts in another order still declares the same ones."""
    spec = EXECUTORS[executor]
    active = _active_pass.get() if from_pass else None
    if active is not None:
        authority = active.authority
        context = authority.pass_context
        if context is not None and context.occasion in {
            "wake", "review",
        } and not (context.occasion == "wake" and executor in _PRIVATE_EFFECTS):
            raise ActRefused("non_engagement_pass")
        if context is not None and context.occasion == "live":
            raise ActRefused("live_pass")  # it speaks and looks; an act is a call request's
        event = active.trigger_id
        request = (executor, request_id) if request_id else None
        if request is not None and request in active.requests:
            ordinal = active.requests[request]
        elif identity_key is None:
            ordinal = active.ordinals[executor]
            active.ordinals[executor] += 1
            if request is not None:
                active.requests[request] = ordinal
    if identity_key is not None:
        ordinal = _ordinal_of(identity_key)
    effective_guarantee = spec.guarantee if guarantee is None else guarantee
    require_full_room(authority)
    return Act(ActIdentity(executor, event, ordinal), spec.kind, destination, authority,
               effective_guarantee, key, fulfils)
