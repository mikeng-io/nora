"""Gateway wire-frame provenance and observation routing for the Discord bridge."""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from nora.domain.observation_payload import Operation
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.service import commit_transition, resolve_clockless_transition

from .observation_parser import (
    parse_discord_channel_update,
    parse_discord_member_add,
    parse_discord_member_remove,
    parse_discord_member_update,
    parse_discord_pins_update,
    parse_discord_poll_vote,
    parse_discord_reaction_clear,
    parse_discord_role_update,
    parse_discord_scheduled_event,
    parse_discord_scheduled_event_user,
    parse_discord_thread_create,
    parse_discord_thread_delete,
    parse_discord_thread_update,
)

#: Cap on the wire-provenance fingerprint table — beyond it the buffer is cleared wholesale
#: (provenance falls to the durable ledger) rather than grown without bound.
MAX_FRAME_FINGERPRINTS = 4096


def emoji_key(e: Any) -> str:
    """Normalize raw and parsed emoji to name:id for custom or name for Unicode."""
    if e is None:
        return ""
    if isinstance(e, Mapping):
        name, eid = str(e.get("name") or ""), e.get("id")
    else:
        name, eid = str(getattr(e, "name", "") or ""), getattr(e, "id", None)
    return f"{name}:{eid}" if eid else name


def iso_ms(value: Any) -> str:
    """Use epoch milliseconds so wire timestamps match parsed callback times."""
    try:
        if hasattr(value, "timestamp"):
            return str(int(value.timestamp() * 1000))
        s = str(value or "")
        if not s:
            return ""
        return str(int(datetime.fromisoformat(
            s.replace("Z", "+00:00")).timestamp() * 1000))
    except (ValueError, TypeError, OverflowError):
        return ""


def _message_frame_key(t: str, d: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Fingerprint message, reaction, poll-vote, pin, and thread dispatches."""
    channel_id = str(d.get("channel_id") or "")
    message_id = str(d.get("message_id") or "")
    user_id = str(d.get("user_id") or "")
    if t in ("MESSAGE_REACTION_ADD", "MESSAGE_REACTION_REMOVE"):
        emoji = emoji_key(d.get("emoji"))
        if not (channel_id and message_id and user_id and emoji):
            return None
        rtype = d.get("type")
        return (t, channel_id, message_id, user_id, emoji,
                str(rtype if rtype is not None else 0))
    if t in ("MESSAGE_POLL_VOTE_ADD", "MESSAGE_POLL_VOTE_REMOVE"):
        answer = d.get("answer_id")
        if not (channel_id and message_id and user_id and answer is not None):
            return None
        return (t, channel_id, message_id, user_id, str(answer))
    if t == "MESSAGE_REACTION_REMOVE_ALL":
        return (t, channel_id, message_id) if (channel_id and message_id) else None
    if t == "MESSAGE_REACTION_REMOVE_EMOJI":
        emoji = emoji_key(d.get("emoji"))
        return (t, channel_id, message_id, emoji) if (channel_id and message_id and emoji) else None
    if t == "CHANNEL_PINS_UPDATE":
        return (t, channel_id, iso_ms(d.get("last_pin_timestamp"))) if channel_id else None
    if t == "MESSAGE_UPDATE":
        mid = str(d.get("id") or "")
        return (t, mid) if mid else None
    if t == "THREAD_UPDATE":
        oid = str(d.get("id") or "")
        if not oid:
            return None
        meta = d.get("thread_metadata") or {}
        return (t, oid, str(d.get("name") or ""),
                str(meta.get("archived")), str(meta.get("locked")),
                str(meta.get("auto_archive_duration")))
    if t in ("THREAD_CREATE", "THREAD_DELETE"):
        oid = str(d.get("id") or "")
        return (t, oid) if oid else None
    return None


def _guild_frame_key(t: str, d: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Fingerprint channel, member, role, and scheduled-event dispatches."""
    # Member, channel and role updates fold AFTER fields into the key, so a frame the SDK cache
    # dropped is never claimed by a different-state update.
    if t == "CHANNEL_UPDATE":
        oid = str(d.get("id") or "")
        if not oid:
            return None
        return (t, oid, str(d.get("name") or ""), str(d.get("topic") or ""),
                str(d.get("position")), str(d.get("parent_id")))
    if t in ("GUILD_MEMBER_ADD", "GUILD_MEMBER_REMOVE"):
        uid = str((d.get("user") or {}).get("id") or "")
        return (t, str(d.get("guild_id") or ""), uid) if uid else None
    if t == "GUILD_MEMBER_UPDATE":
        uid = str((d.get("user") or {}).get("id") or "")
        if not uid:
            return None
        return (t, str(d.get("guild_id") or ""), uid,
                str(d.get("nick") or ""),
                ",".join(str(r) for r in d.get("roles") or ()))
    if t == "GUILD_ROLE_UPDATE":
        role = d.get("role") or {}
        rid = str(role.get("id") or "")
        if not rid:
            return None
        return (t, str(d.get("guild_id") or ""), rid,
                str(role.get("name") or ""),
                str(role.get("permissions") or ""))
    if t in ("GUILD_SCHEDULED_EVENT_CREATE", "GUILD_SCHEDULED_EVENT_DELETE"):
        oid = str(d.get("id") or "")
        return (t, oid) if oid else None
    if t == "GUILD_SCHEDULED_EVENT_UPDATE":
        oid = str(d.get("id") or "")
        if not oid:
            return None
        # State-bearing like the other updates: fold the AFTER fields so a dispatch the SDK cache
        # dropped is never claimed by a different update to the same event.
        return (t, oid,
                str(d.get("name") or ""),
                str(d.get("status") or ""),
                str(d.get("entity_type") or ""),
                iso_ms(d.get("scheduled_start_time")),
                iso_ms(d.get("scheduled_end_time")),
                str(d.get("description") or ""),
                str((d.get("entity_metadata") or {}).get("location") or ""),
                str(d.get("channel_id") or ""))
    if t in ("GUILD_SCHEDULED_EVENT_USER_ADD", "GUILD_SCHEDULED_EVENT_USER_REMOVE"):
        eid = str(d.get("guild_scheduled_event_id") or "")
        uid = str(d.get("user_id") or "")
        return (t, eid, uid) if (eid and uid) else None
    return None


def frame_key(t: str, d: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Join parsed dispatches to raw frames by distinguishing fields in FIFO order."""
    return _message_frame_key(t, d) or _guild_frame_key(t, d)


def record_wire_frame(
    frames: dict[tuple[str, ...], Any], *, client: Any, payload: Any,
) -> None:
    """Capture raw sequence numbers before the SDK strips them from parsed events."""
    if isinstance(payload, (str, bytes)):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            return
    if not isinstance(payload, Mapping):
        return
    t = payload.get("t")
    if not isinstance(t, str):
        return
    d = payload.get("d")
    s = payload.get("s")
    ws = getattr(client, "ws", None)
    session = str(getattr(ws, "session_id", "") or "") if ws is not None else ""
    if not isinstance(d, Mapping) or not isinstance(s, int) or not session:
        return
    fp = frame_key(t, d)
    if fp is None:
        return
    if len(frames) >= MAX_FRAME_FINGERPRINTS:
        # Losing provenance under a storm is honest — the events fall to
        # the durable ledger; growing this dict without bound is not.
        frames.clear()
    # ScheduledEvent.user_count defaults to zero in discord.py even
    # when the wire omitted it. Keep presence at the existing frame join.
    frame = ((session, s, d.get("user_count"))
             if t.startswith("GUILD_SCHEDULED_EVENT_") else (session, s))
    frames.setdefault(fp, []).append(frame)


def pop_frame(
    frames: dict[tuple[str, ...], Any], fp: tuple[str, ...] | None,
) -> tuple[str, int] | None:
    """Take the oldest matching frame or None if the socket missed it."""
    if fp is None:
        return None
    queue = frames.get(fp)
    if not queue:
        return None
    session, s, *_ = queue.pop(0)
    if not queue:
        frames.pop(fp, None)
    return session, s


def wire_identity(
    frames: dict[tuple[str, ...], Any], kind: str, payload: Any,
) -> str | None:
    """Return the dispatch session and sequence, or None when no frame was captured."""
    d = {
        "channel_id": getattr(payload, "channel_id", None),
        "message_id": getattr(payload, "message_id", None),
        "user_id": getattr(payload, "user_id", None),
        "emoji": getattr(payload, "emoji", None),
        "type": getattr(getattr(payload, "type", 0), "value",
                        getattr(payload, "type", 0)),
    }
    fp = frame_key(
        "MESSAGE_REACTION_REMOVE" if kind == "reaction_remove"
        else "MESSAGE_REACTION_ADD", d)
    frame = pop_frame(frames, fp)
    if frame is None:
        return None
    session, s = frame
    return f"g:{session}:{s}"


def _poll_vote_event(
    kind: str, payload: Any, *, own_id: str, account_key: str, parent: str | None,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair poll vote observations with their wire fingerprint and transition ledger key."""
    added = kind == "poll_vote_add"
    obs = parse_discord_poll_vote(
        payload, own_id=own_id, account_key=account_key, added=added,
        room_channel_id=parent)
    if obs is None:
        return ()
    fp = frame_key(
        "MESSAGE_POLL_VOTE_ADD" if added else "MESSAGE_POLL_VOTE_REMOVE",
        {"channel_id": getattr(payload, "channel_id", None),
         "message_id": getattr(payload, "message_id", None),
         "user_id": getattr(payload, "user_id", None),
         "answer_id": getattr(payload, "answer_id", None)})
    ledger = (
        f"pv:{obs.scope.conversation_id}"
        f":{getattr(payload, 'message_id', '')}"
        f":{getattr(payload, 'user_id', '')}"
        f":{getattr(payload, 'answer_id', '')}")
    return ((obs, {"fp": fp, "ledger_key": ledger,
                   "state": "add" if added else "remove"}),)


def _reaction_clear_event(
    kind: str, payload: Any, *, account_key: str, parent: str | None,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair reaction clear observations with their wire fingerprint and ledger key."""
    by_emoji = kind == "reaction_clear_emoji"
    emoji = str(getattr(payload, "emoji", "") or "") if by_emoji else ""
    obs = parse_discord_reaction_clear(
        payload, account_key=account_key, emoji=emoji, room_channel_id=parent)
    if obs is None:
        return ()
    fp = frame_key(
        "MESSAGE_REACTION_REMOVE_EMOJI" if by_emoji else "MESSAGE_REACTION_REMOVE_ALL",
        {"channel_id": getattr(payload, "channel_id", None),
         "message_id": getattr(payload, "message_id", None),
         "emoji": getattr(payload, "emoji", None)})
    ledger = (f"rc:{obs.scope.conversation_id}"
              f":{getattr(payload, 'message_id', '')}"
              f":{emoji or 'all'}")
    return ((obs, {"fp": fp, "ledger_key": ledger, "state": "clear"}),)


def _pins_update_event(
    payload: Any, *, account_key: str,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair channel pin-set snapshots with their wire fingerprint and fallback identity."""
    channel, last_pin = payload
    obs = parse_discord_pins_update(channel, last_pin, account_key=account_key)
    if obs is None:
        return ()
    fp = frame_key("CHANNEL_PINS_UPDATE", {
        "channel_id": getattr(channel, "id", None),
        "last_pin_timestamp": last_pin})
    cid = str(getattr(channel, "id", "") or "")
    return ((obs, {"fp": fp, "fallback": f"u:pins:{cid}:{iso_ms(last_pin)}"}),)


def _thread_event(
    kind: str, payload: Any, *, account_key: str,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair thread lifecycle events with their wire fingerprint and fallback identity."""
    if kind == "thread_create":
        obs = parse_discord_thread_create(payload, account_key=account_key)
        if obs is None:
            return ()
        tid = str(getattr(payload, "id", "") or "")
        return ((obs, {"fp": frame_key("THREAD_CREATE", {"id": tid}),
                       "fallback": f"u:tcreate:{tid}"}),)
    if kind == "thread_update":
        data = getattr(payload, "data", None)
        obs = parse_discord_thread_update(data, account_key=account_key)
        if obs is None:
            return ()
        fp = frame_key("THREAD_UPDATE", data or {})
        return ((obs, {"fp": fp, "fallback": ("u:" + "|".join(fp)) if fp else "u:tupdate:?"}),)
    obs = parse_discord_thread_delete(payload, account_key=account_key)
    if obs is None:
        return ()
    tid = str(getattr(payload, "thread_id", "") or "")
    return ((obs, {"fp": frame_key("THREAD_DELETE", {"id": tid}),
                   "fallback": f"u:tdelete:{tid}"}),)


def _member_event(
    kind: str, payload: Any, *, account_key: str,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair guild member join, removal, and update observations with provenance specs."""
    if kind == "member_join":
        obs = parse_discord_member_add(payload, account_key=account_key)
        if obs is None:
            return ()
        gid = str(getattr(getattr(payload, "guild", None), "id", "") or "")
        uid = str(getattr(payload, "id", "") or "")
        fp = frame_key("GUILD_MEMBER_ADD", {"guild_id": gid, "user": {"id": uid}})
        return ((obs, {"fp": fp, "ledger_key": f"member:{gid}:{uid}", "state": "join"}),)
    if kind == "member_remove":
        obs = parse_discord_member_remove(payload, account_key=account_key)
        if obs is None:
            return ()
        gid = str(getattr(payload, "guild_id", "") or "")
        uid = str(getattr(getattr(payload, "user", None), "id", "") or "")
        fp = frame_key("GUILD_MEMBER_REMOVE", {"guild_id": gid, "user": {"id": uid}})
        return ((obs, {"fp": fp, "ledger_key": f"member:{gid}:{uid}", "state": "leave"}),)
    _before, after = payload
    obs = parse_discord_member_update(after, account_key=account_key)
    if obs is None:
        return ()
    gid = str(getattr(getattr(after, "guild", None), "id", "") or "")
    uid = str(getattr(after, "id", "") or "")
    fp = frame_key("GUILD_MEMBER_UPDATE", {
        "guild_id": gid, "user": {"id": uid},
        "nick": getattr(after, "nick", None) or "",
        "roles": [str(getattr(r, "id", r)) for r in getattr(after, "roles", ()) or ()]})
    return ((obs, {"fp": fp, "fallback": ("u:" + "|".join(fp)) if fp else f"u:mupdate:{uid}"}),)


def _channel_or_role_event(
    kind: str, payload: Any, *, account_key: str,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair channel or role after-state snapshots with wire fingerprints."""
    _before, after = payload
    if kind == "channel_update":
        obs = parse_discord_channel_update(after, account_key=account_key)
        if obs is None:
            return ()
        fp = frame_key("CHANNEL_UPDATE", {
            "id": getattr(after, "id", None),
            "name": getattr(after, "name", None),
            "topic": getattr(after, "topic", None),
            "position": getattr(after, "position", None),
            "parent_id": getattr(after, "parent_id", None)})
        return ((obs, {"fp": fp, "fallback": ("u:" + "|".join(fp)) if fp else "u:cupdate:?"}),)
    obs = parse_discord_role_update(after, account_key=account_key)
    if obs is None:
        return ()
    gid = str(getattr(getattr(after, "guild", None), "id", "") or "")
    fp = frame_key("GUILD_ROLE_UPDATE", {
        "guild_id": gid,
        "role": {"id": getattr(after, "id", None),
                 "name": getattr(after, "name", None),
                 "permissions": str(getattr(getattr(after, "permissions", None),
                                            "value", "") or "")}})
    return ((obs, {"fp": fp, "fallback": ("u:" + "|".join(fp)) if fp else "u:rupdate:?"}),)


def _scheduled_event(
    kind: str, payload: Any, *, account_key: str, frames: Mapping[tuple[str, ...], Any],
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair scheduled event lifecycle observations with wire user_count and provenance."""
    after = payload[1] if kind == "scheduled_event_update" else payload
    op: Operation = {"scheduled_event_create": "create",
                     "scheduled_event_update": "revise",
                     "scheduled_event_delete": "withdraw"}[kind]
    eid = str(getattr(after, "id", "") or "")
    t = {"scheduled_event_create": "GUILD_SCHEDULED_EVENT_CREATE",
         "scheduled_event_update": "GUILD_SCHEDULED_EVENT_UPDATE",
         "scheduled_event_delete": "GUILD_SCHEDULED_EVENT_DELETE"}[kind]
    # Normalize SDK enum values and times like their wire counterparts so fingerprints match.
    fp = frame_key(t, {
        "id": getattr(after, "id", None),
        "name": getattr(after, "name", None),
        "status": getattr(getattr(after, "status", None), "value", None),
        "entity_type": getattr(getattr(after, "entity_type", None), "value", None),
        "scheduled_start_time": getattr(after, "start_time", None),
        "scheduled_end_time": getattr(after, "end_time", None),
        "description": getattr(after, "description", None),
        "entity_metadata": {"location": getattr(after, "location", None)},
        "channel_id": getattr(after, "channel_id", None)})
    matched = frames.get(fp) if fp is not None else None
    count = matched[0][2] if matched and len(matched[0]) > 2 else None
    obs = parse_discord_scheduled_event(
        after, operation=op, account_key=account_key, source_user_count=count)
    if obs is None:
        return ()
    if op == "revise":
        fallback = ("u:" + "|".join(fp)) if fp else f"u:se:revise:{eid}"
    else:
        fallback = f"u:se:{op}:{eid}"
    return ((obs, {"fp": fp, "fallback": fallback}),)


def _scheduled_event_user_event(
    kind: str, payload: Any, *, account_key: str,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair scheduled event RSVP add/remove observations with wire and ledger specs."""
    ev, user = payload
    added = kind == "scheduled_event_user_add"
    obs = parse_discord_scheduled_event_user(
        ev, user, added=added, account_key=account_key)
    if obs is None:
        return ()
    uid = str(getattr(user, "id", "") or "")
    eid = str(getattr(ev, "id", "") or "")
    t = "GUILD_SCHEDULED_EVENT_USER_ADD" if added else "GUILD_SCHEDULED_EVENT_USER_REMOVE"
    fp = frame_key(t, {"guild_scheduled_event_id": getattr(ev, "id", None),
                       "user_id": getattr(user, "id", None)})
    return ((obs, {"fp": fp,
                   "ledger_key": f"se:{eid}:{uid}",
                   "state": "add" if added else "remove"}),)


def observation_events(
    kind: str,
    payload: Any,
    *,
    own_id: str,
    account_key: str,
    frames: Mapping[tuple[str, ...], Any],
    parent: str | None = None,
) -> tuple[tuple[Any, dict[str, Any]], ...]:
    """Pair observations with frame fingerprints and durable transition keys."""
    if kind in ("poll_vote_add", "poll_vote_remove"):
        return _poll_vote_event(
            kind, payload, own_id=own_id, account_key=account_key, parent=parent)
    if kind in ("reaction_clear_all", "reaction_clear_emoji"):
        return _reaction_clear_event(kind, payload, account_key=account_key, parent=parent)
    if kind == "pins_update":
        return _pins_update_event(payload, account_key=account_key)
    if kind in ("thread_create", "thread_update", "thread_delete"):
        return _thread_event(kind, payload, account_key=account_key)
    if kind in ("member_join", "member_remove", "member_update"):
        return _member_event(kind, payload, account_key=account_key)
    if kind in ("channel_update", "role_update"):
        return _channel_or_role_event(kind, payload, account_key=account_key)
    if kind in ("scheduled_event_create", "scheduled_event_update", "scheduled_event_delete"):
        return _scheduled_event(kind, payload, account_key=account_key, frames=frames)
    if kind in ("scheduled_event_user_add", "scheduled_event_user_remove"):
        return _scheduled_event_user_event(kind, payload, account_key=account_key)
    return ()


def observation_identity(
    obs: Any,
    spec: dict[str, Any],
    *,
    frames: dict[tuple[str, ...], Any],
    journal: Journal | None,
    platform: str,
) -> tuple[str | None, dict[str, Any] | None, Any]:
    """A missing key retains ambiguous evidence rather than guessing a duplicate."""
    frame = pop_frame(frames, spec.get("fp"))
    ledger_key = spec.get("ledger_key")
    if frame is not None:
        session, s = frame
        upstream = f"g:{session}:{s}"
        obs = dataclasses.replace(
            obs, source_position=s,
            revision_scope=f"discord.gateway_s.{session}",
            source_revision=upstream)
        if ledger_key and journal is not None:
            return upstream, commit_transition(
                journal, ledger_key, spec["state"], upstream), obs
        return upstream, None, obs
    if ledger_key and journal is not None:
        identity, transition = resolve_clockless_transition(
            journal, ledger_key, spec["state"])
        if identity is not None:
            return identity, transition, obs
        reason = ("no upstream sequence; cannot distinguish a new"
                  " transition from reconnect replay")
    elif ledger_key:
        reason = "no upstream sequence and no durable transition ledger"
    else:
        return spec["fallback"], None, obs
    return None, {
        "kind": obs.object_kind, "platform": platform,
        "conversation_id": obs.scope.conversation_id,
        "target": str(getattr(obs.target, "message_id", "") or ""),
        "state": spec.get("state", obs.operation),
        "received_ms": int(time.time() * 1000),
        "reason": reason}, obs
