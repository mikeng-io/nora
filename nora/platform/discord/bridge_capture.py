"""Inbound capture, attachment custody, and envelope emission helpers for the Discord bridge."""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.admission import UnknownAccessDrops, admission_rev
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.rehydrate import message_to_dict, observation_to_dict
from nora.platform.bridge.service import (
    admits_command,
    commit_transition,
    resolve_clockless_transition,
)

from .bridge_observations import wire_identity
from .media import DEFAULT_ATTACHMENT_HOSTS

# Inbound attachment custody: anything bigger than the capture pipeline would
# accept anyway is not journaled bytes here.
MAX_ATTACHMENT_BYTES = 32 * 1024 * 1024


def reaction_ledger_key(msg: Any, raw: Any) -> str | None:
    """Return None for incomplete keys to avoid merging unrelated reactions."""
    target = str(getattr(msg.touch.target, "message_id", "") or "")
    emoji = str(getattr(msg.touch, "emoji", "") or "")
    if not (target and emoji and msg.sender_id and msg.conversation_id):
        return None
    rtype = getattr(raw, "type", 0)
    rtype = getattr(rtype, "value", rtype)
    return (f"r:{msg.conversation_id}:{target}:{msg.sender_id}"
            f":{emoji}:{rtype}")


def upstream_identity(
    kind: str,
    msg: Any,
    raw: Any,
    *,
    frames: dict[tuple[str, ...], Any],
    journal: Journal | None,
    platform: str,
) -> tuple[str | None, dict[str, Any] | None]:
    """Use proven revisions or durable state. Retain ambiguous events without guessing IDs."""
    if msg.touch is not None:
        if msg.touch.kind == "delete":
            # A delete names the message it removes — the target IS the
            # transition identity (it cannot fire twice legitimately).
            return f"d:{msg.touch.target.message_id}", None
        # Use Gateway sequence first because reactions carry no clock or revision themselves.
        state = "remove" if msg.touch.removed else "add"
        wire = wire_identity(
            frames, "reaction_remove" if msg.touch.removed else "reaction_add", raw)
        ledger_key = reaction_ledger_key(msg, raw)
        if wire is not None:
            if ledger_key is not None and journal is not None:
                # The wire revision IS the upstream identity; the ledger
                # records it so a later frame-less same-state callback
                # resolves to the identity this event committed under.
                return wire, commit_transition(journal, ledger_key, state, wire)
            return wire, None
        # Without a revision only same-state replay is identifiable. Changes may be delayed
        # older transitions.
        if ledger_key is not None and journal is not None:
            identity, transition = resolve_clockless_transition(journal, ledger_key, state)
            if identity is not None:
                return identity, transition
            reason = ("no upstream sequence; cannot distinguish a new"
                      " transition from reconnect replay")
        else:
            reason = "no upstream sequence and no durable transition ledger"
        return None, {
            "kind": kind, "platform": platform,
            "conversation_id": msg.conversation_id,
            "target": str(getattr(msg.touch.target, "message_id", "") or ""),
            "state": state, "received_ms": int(time.time() * 1000),
            "reason": reason,
        }
    if msg.edit_of is not None:
        # `parse_discord_edit` proves `edited_at` exists (it drops updates that carry none) —
        # target + upstream edit timestamp is a real revision identity.
        return f"e:{msg.edit_of.message_id}:{msg.timestamp}", None
    return msg.message_id or f"{msg.sender_id}:{msg.timestamp}", None


async def capture_attachments(
    custody_dir: Path | None, raw: Any, *, logger: logging.Logger,
) -> None:
    """Keep bounded, host-checked attachments by ID. Custody failure must not drop the event."""
    if custody_dir is None:
        return
    for att in getattr(raw, "attachments", ()):
        url = getattr(att, "url", "") or ""
        if urlsplit(url).hostname not in DEFAULT_ATTACHMENT_HOSTS:
            continue
        size = getattr(att, "size", 0)
        if isinstance(size, int) and size > MAX_ATTACHMENT_BYTES:
            continue
        key = str(getattr(att, "id", "") or "")
        if not key:
            continue
        try:
            async with (
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session,
                session.get(url) as resp,
            ):
                if resp.status != 200:
                    continue
                data = await resp.read()
        except (TimeoutError, aiohttp.ClientError):
            continue
        if len(data) > MAX_ATTACHMENT_BYTES:
            continue
        try:
            (custody_dir / key).write_bytes(data)
        except OSError:
            logger.warning("attachment custody write failed for key %s", key)


async def emit_observation(
    obs: Any,
    *,
    upstream: str,
    platform: str,
    account_key: str,
    correlation_key: bytes,
    key_version: int,
    projection: Callable[[], Mapping[str, Any]],
    unknown_access: UnknownAccessDrops,
    capture_sink: Any,
    logger: logging.Logger,
    transition: dict[str, Any] | None = None,
    trace: Mapping[str, Any] | None = None,
    proj: Mapping[str, Any] | None = None,
) -> bool:
    """Use message admission and journaling for observations, preserving guild scope."""
    if proj is None:
        proj = projection()
        unknown_access.judge(proj)
    if not proj.get("enabled") or capture_sink is None:
        return False
    conv = str(obs.scope.conversation_id)
    rooms = {str(r) for r in (proj.get("rooms") or ())}
    if "/" not in conv:
        # The app admits configured conversations, not a new bare-guild
        # room. Bind the native guild fact to each permitted room while
        # preserving its guild object identity and declared source grain.
        accepted = False
        for room in sorted(r for r in rooms if r.startswith(f"{conv}/")):
            scoped = dataclasses.replace(
                obs,
                scope=dataclasses.replace(obs.scope, conversation_id=room),
                coverage=dataclasses.replace(
                    obs.coverage, covered=f"guild:{obs.coverage.covered}"))
            sent = await emit_observation(
                scoped, upstream=upstream, platform=platform, account_key=account_key,
                correlation_key=correlation_key, key_version=key_version,
                projection=projection, unknown_access=unknown_access,
                capture_sink=capture_sink, logger=logger,
                transition=transition, trace=trace, proj=proj)
            accepted = accepted or sent
        return accepted
    if conv not in rooms:
        return False
    now = int(time.time() * 1000)
    o = dataclasses.replace(obs, received_ms=now)
    sk = canonical_source_key(
        platform, account_key, conv, obs.object_kind, upstream)
    env = Envelope(
        platform=platform, account_key=account_key,
        kind=obs.object_kind, source_key=sk,
        event_id=event_id(sk, key=correlation_key, key_version=key_version),
        conversation_id=conv, conversation_type="group",
        sender_id=obs.actor_id or "", sender_name=None,
        sent_ms=obs.occurred_ms,
        received_ms=now, queued_ms=now,
        time_quality="upstream" if obs.occurred_ms else "bridge_local",
        message=None,
        observation=observation_to_dict(o), attachments=(),
        trace=dict(trace or {}),
        admission_rev=admission_rev(proj),
    )
    ok = (await capture_sink.capture(env, transition=transition)
          if transition is not None
          else await capture_sink.capture(env))
    if not ok:
        logger.warning(
            "capture sink refused an admitted event (kind=%s)", obs.object_kind)
    return ok


async def journal_and_enqueue(
    msg: Any,
    raw: Any,
    *,
    carried: Iterable[Any],
    platform: str,
    account_key: str,
    correlation_key: bytes,
    key_version: int,
    projection: Callable[[], Mapping[str, Any]],
    first_account: Callable[[], Mapping[str, Any]],
    unknown_access: UnknownAccessDrops,
    capture_sink: Any,
    custody_dir: Path | None,
    frames: dict[tuple[str, ...], Any],
    journal: Journal | None,
    logger: logging.Logger,
) -> None:
    """Check room admission before custody so denied events leave no bytes."""
    proj = projection()
    unknown_access.judge(proj)
    if not proj.get("enabled"):
        return
    if msg.conversation_id not in set(proj.get("rooms") or ()) and not admits_command(
            proj, first_account, msg):
        return
    # No sink: drop the admitted event rather than write outside the durable collaborator.
    if capture_sink is None:
        return
    kind = (
        "message" if msg.edit_of is None and msg.touch is None
        else ("edit" if msg.edit_of is not None else msg.touch.kind)
    )
    carried_list = list(carried)
    # The ONE short producer root for this capture — created at the
    # boundary, its context frozen onto the envelope BEFORE the
    # journal append inside `capture` (docs/design/platform/README.md).
    with bt.producer_span(platform, kind=kind) as carrier:
        if custody_dir is not None:
            with bt.operation_span("custody", platform=platform):
                await capture_attachments(custody_dir, raw, logger=logger)
        upstream, transition = upstream_identity(
            kind, msg, raw, frames=frames, journal=journal, platform=platform)
        if upstream is None:
            note = getattr(capture_sink, "note_ambiguous", None)
            if note is not None:
                note(transition or {})
            else:
                logger.warning(
                    "capture sink cannot retain an ambiguous event (kind=%s)", kind)
            return
        now = int(time.time() * 1000)
        sk = canonical_source_key(
            platform, account_key, msg.conversation_id, kind, upstream)
        env = Envelope(
            platform=platform, account_key=account_key, kind=kind,
            source_key=sk,
            event_id=event_id(sk, key=correlation_key, key_version=key_version),
            conversation_id=msg.conversation_id,
            conversation_type=msg.conversation_type,
            sender_id=msg.sender_id,
            sender_name=msg.sender_name,
            sent_ms=msg.timestamp or None,
            received_ms=now, queued_ms=now,
            time_quality="upstream" if msg.timestamp else "bridge_local",
            message=message_to_dict(msg), attachments=(),
            observation=(observation_to_dict(
                dataclasses.replace(carried_list[0], received_ms=now))
                if carried_list else None),
            trace=dict(carrier),
            admission_rev=admission_rev(proj))
        # The transition ledger step commits ON this event's record.
        ok = (await capture_sink.capture(env, transition=transition)
              if transition is not None
              else await capture_sink.capture(env))
        # The envelope's message slot is taken — further observations this ONE source event
        # produced travel obs-only under deterministic sub-keys of the event's proven identity.
        for i, obs in enumerate(carried_list[1:], start=1):
            await emit_observation(
                obs, upstream=f"{upstream}:obs:{i}", platform=platform,
                account_key=account_key, correlation_key=correlation_key,
                key_version=key_version, projection=projection,
                unknown_access=unknown_access, capture_sink=capture_sink,
                logger=logger, trace=dict(carrier), proj=proj)
    if not ok:
        logger.warning("capture sink refused an admitted event (kind=%s)", kind)
