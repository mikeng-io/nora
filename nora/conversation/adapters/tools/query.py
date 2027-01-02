from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from nora.agent.toolkit.results import _memory_result, _record
from nora.agent.toolkit.rooms import _name_rows, _speaker
from nora.agent.toolkit.transcript import (
    _DISCOVERY_LIMIT,
    _HISTORY_LIMIT,
    _OBSERVATION_AS_OF_TARGET,
    _TARGET_MAX,
    _target_item,
)
from nora.domain.observation_detail import head_detail
from nora.domain.observation_render import (
    SourceEvent,
    TargetContext,
    coverage_label,
    handle_of,
    head_summary,
    object_handle,
    observation_summary,
    revision_label,
    target_context,
)
from nora.domain.observations import UNSUPPORTED_KINDS, SourceScope
from nora.domain.time_text import local_ms

log = logging.getLogger("nora.tools")


def _make__source_name_of(deps):
    persons = deps.persons
    access = getattr(deps.room, "access", None)

    def _source_name_of(platform: str, ref: str) -> str | None:
        """Return a person ID or None without exposing the raw reference."""
        if access is not None:
            return access.account_person(platform, ref)
        found = persons.resolve(platform, ref) if persons is not None else None
        return found.person_id if found is not None else None

    return _source_name_of


def _make__resolve_targets(deps):
    display_name = deps.display_name
    persons = deps.persons
    store = deps.store

    async def _resolve_targets(
        platform: str,
        conversation_id: str,
        msg_ids: Iterable[int],
        *,
        as_of_ms: int | None = None,
    ) -> dict[int, TargetContext]:
        """Resolve affected messages by target message ID."""
        wanted = tuple(dict.fromkeys(i for i in msg_ids if i))
        if not wanted:
            return {}
        try:
            closed = await deps.closed_lines()
            found, gone = await store.by_ids(
                platform=platform,
                conversation_id=conversation_id,
                ids=[i for i in wanted if i not in closed][:_TARGET_MAX],
                as_of_ms=as_of_ms,
            )
            named = await _name_rows(persons, deps.room, list(found.values()),
                                     platform=platform, conversation_id=conversation_id)
        except Exception:
            log.exception("record target read failed")
            return {}
        return {
            mid: target_context(row, deleted=mid in gone, author=_speaker(row, display_name))
            for mid, row in zip(found, named, strict=True)
        }

    return _resolve_targets


def _make__head_target(deps):
    observations = deps.observations
    _resolve_targets = _make__resolve_targets(deps)
    now_fn, zone = deps.now_fn, deps.zone

    async def _head_target(scope: SourceScope, head: Any) -> dict | None:
        """Resolve the affected message behind a folded head."""
        for row in await observations.by_ids(scope=scope, ids=(head.head_id,)):
            if row.target_message_id is None:
                return None
            targets = await _resolve_targets(
                scope.platform, scope.conversation_id, (row.target_message_id,)
            )
            t = targets.get(row.target_message_id)
            return (
                _target_item(t, now=now_fn().astimezone(zone))
                if t is not None
                else {"unresolved": True}
            )
        return None

    return _head_target


def _make__room_source_events(deps):
    observations = deps.observations
    _resolve_targets = _make__resolve_targets(deps)
    _source_name_of = _make__source_name_of(deps)

    async def _room_source_events(
        scope: SourceScope,
        *,
        since_ms: int,
        limit: int = 24,
        as_of_ms: int | None = None,
    ) -> tuple[tuple[SourceEvent, ...], int] | None:
        """Project typed room events from since_ms inclusive."""
        try:
            rows = await observations.recent(
                scope=scope, since_ms=since_ms, limit=limit + 1, before_ms=as_of_ms
            )
            poll_heads = {
                (h.object_ref, h.account_key, h.thread): h
                for h in await observations.heads(scope=scope, kind="poll", limit=32)
                if as_of_ms is None or h.received_ms <= as_of_ms
            }
        except Exception:  # noqa: BLE001 — any read failure is `unavailable`
            return None

        def option_label(r: Any, ref: str) -> str | None:
            h = poll_heads.get(
                (
                    r.observation.object_ref,
                    r.observation.scope.account_key,
                    r.observation.scope.thread,
                )
            )
            entry = (h.state.get("options") or {}).get(ref) if h else None
            return (entry or {}).get("label")

        def event_of(r: Any) -> SourceEvent:
            o = r.observation
            actor = None
            if o.actor_id and o.actor_status == "known":
                actor = _source_name_of(o.scope.platform, o.actor_id)
            return SourceEvent(
                ref=f"platform_observation:{r.id}",
                kind=o.object_kind,
                operation=o.operation,
                at_ms=(o.occurred_ms if o.occurred_ms is not None else o.received_ms),
                time_quality=o.time_quality,
                actor=actor,
                actor_status=o.actor_status,
                handle=object_handle(
                    o.object_kind,
                    o.object_ref,
                    account_key=o.scope.account_key,
                    thread=o.scope.thread,
                ),
                summary=observation_summary(
                    o, zone=deps.zone,
                    name_of=lambda ref, o=o: _source_name_of(o.scope.platform, ref),
                    option_label=lambda ref, r=r: option_label(r, ref),
                ),
                target_message_id=r.target_message_id,
                received_ms=o.received_ms,
                revision=revision_label(o.source_position, o.revision_scope),
                coverage=coverage_label(o.coverage),
            )

        shown = tuple(event_of(r) for r in rows[:limit])
        # The affected messages the shown events name — one batched Record read of the
        # room they were read in, fail-soft like the source read itself: an
        # unresolvable target says `target_unresolved`, never a guess.
        targets = await _resolve_targets(
            scope.platform,
            scope.conversation_id,
            (e.target_message_id for e in shown if e.target_message_id is not None),
            as_of_ms=as_of_ms,
        )
        return (
            tuple(
                replace(
                    e,
                    target=targets.get(e.target_message_id)
                    if e.target_message_id is not None
                    else None,
                )
                for e in shown
            ),
            max(0, len(rows) - limit),
        )

    return _room_source_events


def _make__observation_query(deps):
    async def _observation_query(
        kind: str,
        object: str | None,
        history: bool,
        at_id: int | None,
    ) -> dict:
        """Read one bounded, room-scoped source object or its history."""
        c = SimpleNamespace(
            kind=kind,
            object=object,
            history=history,
            at_id=at_id,
            metrics=deps.metrics,
            observations=deps.observations,
            unavailable_note=deps._obs_off,
            room=deps.room,
            _head_target=_make__head_target(deps),
            _resolve_targets=_make__resolve_targets(deps),
            _source_name_of=_make__source_name_of(deps),
            bound_conversation_id=deps.bound_conversation_id,
            now_fn=deps.now_fn,
            zone=deps.zone,
        )
        if c.observations is None:
            _record(c.metrics, "observation_query", "unavailable", kind=c.kind, reason="unwired")
            return {"status": "unavailable", "note": c.unavailable_note}
        k_, _, v_ = await _observation_query__check_kind(c)
        if k_:
            return v_
        try:
            k_, _, v_ = await _observation_query__discover_heads(c)
            if k_:
                return v_
            k_, _, v_ = await _observation_query__read_history(c)
            if k_:
                return v_
        except Exception:  # noqa: BLE001
            k_, _, v_ = await _observation_query__fail(c)
            if k_:
                return v_
        return None  # type: ignore[return-value]

    return _observation_query


async def _observation_query__check_kind(c):
    if c.kind in UNSUPPORTED_KINDS.get(c.room.platform, frozenset()):
        _record(c.metrics, "observation_query", "unavailable", kind=c.kind, reason="unsupported")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    f"This source cannot report "
                    f"{c.kind}s here — the platform does not carry them to the bridge."
                ),
            },
        )
    c.scope = SourceScope(
        platform=c.room.platform, account_key="", conversation_id=c.bound_conversation_id
    )
    return (False, None, None)


async def _observation_query__discover_heads(c):
    if c.object is None and (not c.history) and (c.at_id is None):
        c.heads = await c.observations.heads(scope=c.scope, kind=c.kind, limit=_DISCOVERY_LIMIT + 1)
        c.heads = sorted(
            (h for h in c.heads if h.applied > 0),
            key=lambda h: max(h.observed_ms or 0, h.received_ms),
            reverse=True,
        )
        c.more = len(c.heads) > _DISCOVERY_LIMIT
        c.out = [
            {
                "object": handle_of(h),
                "state": head_summary(
                    h, zone=c.zone, name_of=lambda ref: c._source_name_of(c.scope.platform, ref)
                ),
                ("ordering"): h.ordering,
                **({"time": h.observed_quality} if h.observed_quality != "upstream" else {}),
                **({"coverage": coverage_label(h.coverage)} if coverage_label(h.coverage) else {}),
            }
            for h in c.heads[:_DISCOVERY_LIMIT]
        ]
        if not c.out:
            _record(c.metrics, "observation_query", "nothing_found", kind=c.kind)
            return (
                True,
                None,
                {
                    "status": "nothing_found",
                    "note": (f"No {c.kind} objects are recorded for this room."),
                },
            )
        _record(c.metrics, "observation_query", "ok", kind=c.kind, objects=len(c.out), more=c.more)
        return (
            True,
            None,
            _memory_result(
                {
                    "status": "ok",
                    "kind": c.kind,
                    "objects": c.out,
                    **({("more"): True} if c.more else {}),
                    "note": "Objects are named by opaque handles; pass "
                    "one back as `object` for its detail.",
                }
            ),
        )
    c.head = await c.observations.head_for_handle(scope=c.scope, handle=c.object)
    if c.head is None or c.head.kind != c.kind:
        _record(c.metrics, "observation_query", "nothing_found", kind=c.kind, handle=bool(c.object))
        return (
            True,
            None,
            {"status": "nothing_found", "note": ("No recorded object has that handle here.")},
        )
    if c.at_id is not None:
        c.folded, c.more = await c.observations.as_of(
            scope=c.scope, kind=c.kind, object_ref=c.head.object_ref, through_id=c.at_id
        )
        c.note = (
            (
                "The read cut off part-way through the object's history — this is an earlier, "
                "partial state."
            )
            if c.more
            else None
        )
        if c.folded is not None:
            for _w1 in await c.observations.by_ids(scope=c.scope, ids=(c.folded.head_id,)):
                c.row = _w1
                if c.row.target_message_id is not None:
                    c.note = " ".join(n for n in (c.note, _OBSERVATION_AS_OF_TARGET) if n)
        _record(c.metrics, "observation_query", "ok", kind=c.kind, as_of=True)
        return (
            True,
            None,
            _memory_result(
                {
                    "status": "ok",
                    "kind": c.kind,
                    "object": c.object,
                    ("state"): head_summary(
                        c.folded, zone=c.zone,
                        name_of=lambda ref: c._source_name_of(c.scope.platform, ref)
                    )
                    if c.folded
                    else "no state",
                    "detail": head_detail(
                        c.folded, zone=c.zone,
                        name_of=lambda ref: c._source_name_of(c.scope.platform, ref)
                    )
                    if c.folded
                    else None,
                    "ordering": c.folded.ordering if c.folded else "",
                    **({"note": c.note} if c.note else {}),
                }
            ),
        )
    return (False, None, None)


async def _observation_query__read_history(c):
    if c.history:
        c.rows = await c.observations.history(
            scope=c.scope, kind=c.kind, object_ref=c.head.object_ref, limit=_HISTORY_LIMIT + 1
        )
        c.targets = await c._resolve_targets(
            c.scope.platform,
            c.scope.conversation_id,
            (r.target_message_id for r in c.rows[:_HISTORY_LIMIT]),
        )
        c.now = c.now_fn().astimezone(c.zone)
        c.out = [
            {
                "event": f"platform_observation:{r.id}",
                "op": r.observation.operation,
                **(
                    {"at": local_ms(r.observation.occurred_ms, c.zone)}
                    if r.observation.occurred_ms is not None
                    and r.observation.time_quality != "unknown"
                    else {}
                ),
                "time": r.observation.time_quality,
                **(
                    {"received_at": local_ms(r.observation.received_ms, c.zone)}
                    if r.observation.received_ms and r.observation.time_quality != "upstream"
                    else {}
                ),
                "coverage": coverage_label(r.observation.coverage),
                "summary": observation_summary(
                    r.observation, zone=c.zone,
                    name_of=lambda ref, o=r.observation: c._source_name_of(o.scope.platform, ref),
                ),
                **(
                    {"target": _target_item(c.targets[r.target_message_id], now=c.now)}
                    if r.target_message_id in c.targets
                    else {"target_unresolved": True}
                    if r.target_message_id is not None
                    else {}
                ),
            }
            for r in c.rows[:_HISTORY_LIMIT]
        ]
        _record(c.metrics, "observation_query", "ok", kind=c.kind, events=len(c.out))
        return (
            True,
            None,
            _memory_result(
                {
                    "status": "ok",
                    "kind": c.kind,
                    "object": c.object,
                    ("events"): c.out,
                    **({"more": True} if len(c.rows) > _HISTORY_LIMIT else {}),
                }
            ),
        )
    c.detail = head_detail(
        c.head, zone=c.zone, name_of=lambda ref: c._source_name_of(c.room.platform, ref))
    c.target = await c._head_target(c.scope, c.head)
    if c.target is not None:
        c.detail["target"] = c.target
    _record(c.metrics, "observation_query", "ok", kind=c.kind, detail=True)
    return (
        True,
        None,
        _memory_result({"status": "ok", "kind": c.kind, "object": c.object, "detail": c.detail}),
    )


async def _observation_query__fail(c):
    log.exception("observation_query object read failed")
    _record(c.metrics, "observation_query", "unavailable", kind=c.kind)
    return (True, None, {"status": "unavailable", "note": c.unavailable_note})
