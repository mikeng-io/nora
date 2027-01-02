"""Model-safe rendering, handles, summaries, and detail projections for observations."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from nora.domain.external_files import render_file_links
from nora.domain.models import (
    REACTION_PAIRS_MAX,
    display_reactions,
    emoji_display,
)
from nora.domain.observation_fold import ObservationHead
from nora.domain.observations import (
    ArtifactPayload,
    Coverage,
    MembershipPayload,
    MessageMetadataPayload,
    Observation,
    PinPayload,
    PollPayload,
    ReactionPayload,
    RoomPayload,
)
from nora.domain.offers import OfferPayload, offer_summary
from nora.domain.time_text import local_time

#: The most text of one affected message a surface carries: a bounded quote,
#: not a retransmission of the row.
_TARGET_TEXT_MAX = 240
_SUMMARY_MAX = 160
_NAMED_MAX = 24
_OPTIONS_MAX = 16

#: Metadata keys whose scalar value is user-authored content (clipped).
#: Unlisted fields may contain platform ids, coordinates or join credentials.
_ARTIFACT_TEXT_FIELDS = (
    "name", "display_name", "formatted_name", "title", "description",
    "organization", "url", "address", "caption", "location_name",
    "channel_name", "status", "entity_type",
)
#: Metadata keys holding a list of user-authored values (clipped and bounded).
_ARTIFACT_LIST_FIELDS = ("phones", "emails", "urls")
#: Metadata keys holding a plain integer fact.
_ARTIFACT_INT_FIELDS = ("contact_count", "extra_guest_count",
                        "interested_count", "unparsed")
#: Metadata keys holding epoch-seconds event times, rendered ISO.
_ARTIFACT_TIME_FIELDS = ("start_time_s", "end_time_s")
#: Metadata keys holding a boolean fact.
_ARTIFACT_BOOL_FIELDS = ("is_canceled", "extra_guests_allowed", "invalidated")
#: Structured keys the projection renders by shape, not verbatim.
_ARTIFACT_STRUCTURED_KEYS = (
    "contacts", "contacts_more", "responses", "response_guests")
_ARTIFACT_LIST_MAX = 6
_ARTIFACT_CONTACTS_MAX = 8
_ARTIFACT_ENTRIES_MAX = 8

#: Folded member states that mean "is a member now"; everything else is history.
_MEMBER_ACTIVE_STATES = frozenset({"member"})
#: Not-yet-member states: join requests awaiting approval or unaccepted invites.
_MEMBER_PENDING_STATES = frozenset({"requested", "invited", "pending"})
#: Terminal non-member states: departure, removal, or closed request.
_MEMBER_DEPARTED_STATES = frozenset(
    {"left", "removed", "kicked", "banned", "withdrawn", "rejected"})


@dataclass(frozen=True, slots=True)
class SourceEvent:
    """Render source actions as events because they are not spoken words. Pair event time with
    clock quality and label receipt separately so a bridge timestamp cannot impersonate source
    time.
    """

    ref: str                        # "platform_observation:<row id>"
    kind: str                       # object kind
    operation: str
    at_ms: int
    time_quality: str               # upstream | bridge_local | unknown
    actor: str | None
    actor_status: str
    handle: str                     # object_handle(kind, object_ref)
    summary: str                    # bounded pure summary of the change
    target_message_id: int | None = None
    delivered_message_id: int | None = None
    state: str = ""                 # head summary when a detail read asks
    ordering: str = ""              # head's ordered|arrival|gap, when shown
    #: Bridge receive clock (0 when unrecorded), shown beside `at_ms` when source time is
    #: unknown or bridge-local, never substituted for it.
    received_ms: int = 0
    #: Source revision label (`revision_scope:position`) when supplied; never parsed.
    revision: str = ""
    #: Labelled source coverage (`coverage_label`); never smoothed into complete fact.
    coverage: str = ""
    #: Missing target id means none was named. With an id, None signals a hidden or
    #: unavailable target and suppresses guessed quotes.
    target: TargetContext | None = None


@dataclass(frozen=True, slots=True)
class TargetContext:
    """Bound the resolved target and use its own author because the reacting actor may be
    someone else.
    """

    author: str
    at_ms: int
    text: str | None = None
    edited_ms: int | None = None
    was: str | None = None
    deleted: bool = False


def target_context(row: Any, *, deleted: bool, author: str) -> TargetContext:
    """One resolved target's `TargetContext` — the Record row's own facts,
    clipped, with a deleted row's words withheld rather than resurrected."""
    return TargetContext(
        author=author, at_ms=row.ts,
        text=None if deleted else _clip(render_file_links(row.body or ""), _TARGET_TEXT_MAX),
        edited_ms=row.edit.ts if row.edit is not None else None,
        was=(None if deleted or row.edit is None
             else _clip(render_file_links(row.edit.was or ""), _TARGET_TEXT_MAX)),
        deleted=deleted)


def _short_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def _grain_label(covered: Any) -> str:
    """Preserve coverage kind but digest private collection ids."""
    text = str(covered or "")[:80]
    name, sep, ident = text.partition(":")
    if sep and ident:
        return f"{name}:{_short_digest(ident)}"
    name, _, ident = text.partition(" ")
    if ident:
        return f"{name}:{_short_digest(ident)}"
    return text


def coverage_label(coverage: Coverage | dict[str, Any] | None) -> str:
    """Prefix nondefault scope because a guild observation cannot establish room membership.
    Empty text denotes default coverage.
    """
    if coverage is None:
        return ""
    get = coverage.get if isinstance(coverage, dict) else (
        lambda k, d=None: getattr(coverage, k, d))
    covered = get("covered") or ""
    gaps = get("gaps") or ()
    complete = bool(get("complete", True)) and not get("partial", False)
    reason = get("reason") or ""
    parts: list[str] = []
    if covered and covered != "event":
        parts.append(_grain_label(covered))
    if not complete:
        parts.append("partial")
    for flag in ("ordering_gap", "unordered", "awaiting_definition"):
        if get(flag, False):
            parts.append(flag)
    if gaps:
        parts.append("gaps:" + "+".join(
            _grain_label(g) for g in list(gaps)[:8]))
    if reason and (not complete or gaps):
        parts.append(f"reason:{_clip(str(reason), 60)}")
    return ";".join(parts)


def object_handle(
    kind: str, object_ref: str, *, account_key: str = "", thread: str = "",
) -> str:
    """Digest the scoped object reference so handles remain stable without exposing platform
    identifiers.
    """
    digest = hashlib.sha256(
        f"{account_key}|{thread}|{kind}:{object_ref}".encode()
    ).hexdigest()[:12]
    return f"{kind}:{digest}"


def handle_of(head: ObservationHead) -> str:
    """A folded head's model-safe handle, scoped as `object_handle` is."""
    return object_handle(head.kind, head.object_ref,
                         account_key=head.account_key, thread=head.thread)


def parse_handle(handle: str) -> tuple[str, str]:
    """`(kind, digest)` of a handle, or `("", "")` when it is not one.

    A handle is `<kind>:<digest>`; the kind prefix is what lets a bare
    `object` argument name its own kind rather than guessing one."""
    kind, sep, digest = str(handle or "").partition(":")
    if not sep or not kind or not digest:
        return "", ""
    return kind, digest


def _clip(text: str, limit: int = _SUMMARY_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def revision_label(position: int | None, scope: str) -> str:
    """Preserve ordering within a digested scope without revealing the raw revision token."""
    if position is None or not scope:
        return ""
    return f"{_short_digest(str(scope))}:{position}"


def _option_handle(
    ref: str, *, account_key: str = "", thread: str = "",
) -> str:
    """Digest the scoped option id because even a suffix exposes platform data."""
    return object_handle("option", ref,
                         account_key=account_key, thread=thread)


def _field_value(value: Any) -> str:
    """Report nested values only as changed because they can contain member ids."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return f"“{_clip(value, 60)}”"
    return "changed"


def _field_projection(name: str, value: Any, *, name_of: Any = None) -> Any:
    """Source reference fields keep their raw value only inside Record."""
    if value is None or not (name.endswith("_id") or name == "forward_origin"):
        return value
    if name == "owner_id" and name_of is not None:
        owner = name_of(str(value))
        if owner:
            return owner
    return _grain_label(f"{name}:{value}")


def _fields_summary(fields: dict[str, Any], *, name_of: Any = None) -> str:
    out = []
    for name in sorted(fields):
        value = _field_projection(name, fields[name], name_of=name_of)
        if value is None:
            out.append(f"{name} cleared")
        else:
            out.append(f"{name} {_field_value(value)}")
    return "; ".join(out)


def _who(ref: str, name_of: Any) -> str:
    """Prefer resolved names and fall back to anonymity to keep raw refs private."""
    if not ref:
        return ""
    name = name_of(ref) if name_of is not None else None
    return name or "a member"


def _local_s(value: Any, zone: ZoneInfo) -> str:
    """Format epoch seconds in `zone` or clip invalid input without guessing a time."""
    try:
        return local_time(datetime.fromtimestamp(int(value), tz=UTC), zone)
    except (TypeError, ValueError, OverflowError, OSError):
        return _clip(str(value), 32)


def _contact_label(c: Any) -> str:
    """Clip malformed contact entries so one bad name cannot break the projection."""
    if not isinstance(c, dict):
        return _clip(str(c), 40)
    return _clip(str(
        c.get("display_name") or c.get("formatted_name") or c.get("name")
        or c.get("organization") or "a contact"), 40)


def _contact_summary(c: Any) -> str:
    """Bound the contact label and leave further fields for detail."""
    if not isinstance(c, dict):
        return _contact_label(c)
    bits = [_contact_label(c)]
    org = c.get("organization")
    if isinstance(org, str) and org:
        bits.append(f"org “{_clip(org, 24)}”")
    for key in ("phones", "emails"):
        vals = c.get(key)
        if isinstance(vals, list):
            shown = [v for v in vals if isinstance(v, str) and v]
            if shown:
                tail = ", ".join(_clip(v, 24) for v in shown[:2])
                omitted = c.get(f"{key}_more", 0)
                rest = max(0, len(shown) - 2) + (
                    omitted if isinstance(omitted, int) else 0)
                bits.append(f"{key} {tail}" + (f" +{rest}" if rest > 0 else ""))
    return "; ".join(bits)


def _artifact_fields(
    md: dict[str, Any], *, zone: ZoneInfo, name_of: Any = None,
) -> dict[str, Any]:
    """Share bounded metadata across views and preserve each responder's attribution."""
    out: dict[str, Any] = {}
    for key in _ARTIFACT_TEXT_FIELDS:
        v = md.get(key)
        if isinstance(v, str) and v:
            out[key] = _clip(v, 120)
    for key in _ARTIFACT_TIME_FIELDS:
        if key in md and md[key] is not None:
            out[key[:-2]] = _local_s(md[key], zone)
    for key in _ARTIFACT_BOOL_FIELDS:
        if isinstance(md.get(key), bool):
            out[key] = md[key]
    for key in _ARTIFACT_LIST_FIELDS:
        vals = [v for v in (md.get(key) or []) if isinstance(v, str) and v]
        if vals:
            out[key] = [_clip(v, 80) for v in vals[:_ARTIFACT_LIST_MAX]]
            if len(vals) > _ARTIFACT_LIST_MAX:
                out[f"{key}_more"] = len(vals) - _ARTIFACT_LIST_MAX
    contacts = [
        c if isinstance(c, dict) else {"display_name": _clip(str(c), 40)}
        for c in (md.get("contacts") or []) if c]
    if contacts:
        out["contacts"] = [
            {k: ([_clip(x, 40) for x in v[:_ARTIFACT_LIST_MAX]
                  if isinstance(x, str) and x]
                 if isinstance(v, list)
                 else _clip(str(v), 60))
             for k, v in c.items()
             if k in _ARTIFACT_TEXT_FIELDS + _ARTIFACT_LIST_FIELDS
             and ((isinstance(v, str) and v) or (isinstance(v, list) and v))}
            for c in contacts[:_ARTIFACT_CONTACTS_MAX]
        ]
        for source, projected in zip(contacts, out["contacts"], strict=False):
            for key in _ARTIFACT_LIST_FIELDS:
                values = source.get(key)
                if isinstance(values, list) and len(values) > _ARTIFACT_LIST_MAX:
                    projected[f"{key}_more"] = len(values) - _ARTIFACT_LIST_MAX
        more = md.get("contacts_more")
        if not isinstance(more, int) or isinstance(more, bool):
            more = max(0, len(contacts) - _ARTIFACT_CONTACTS_MAX)
        if more > 0:
            out["contacts_more"] = more
    for key in _ARTIFACT_INT_FIELDS:
        if isinstance(md.get(key), int) and not isinstance(md[key], bool):
            out[key] = md[key]
    responses = md.get("responses") or {}
    if isinstance(responses, dict) and responses:
        tallies: dict[str, int] = {}
        named: dict[str, str] = {}
        for actor, r in responses.items():
            tallies[str(r)] = tallies.get(str(r), 0) + 1
            if str(actor).startswith("unattributed:"):
                continue
            n = name_of(actor) if name_of is not None else None
            if n:
                named[n] = _clip(str(r), 40)
        out["recorded_responses"] = dict(sorted(tallies.items())[:12])
        out["recorded_responders"] = len(responses)
        if named:
            out["responders"] = dict(list(named.items())[:_NAMED_MAX])
        out["responders_unnamed"] = len(responses) - len(named)
        out["recorded_subset"] = True
    guests = md.get("response_guests") or {}
    if isinstance(guests, dict) and guests:
        total = sum(int(v) for v in guests.values()
                    if isinstance(v, int) and not isinstance(v, bool))
        if total:
            out["recorded_extra_guests"] = total
    return out


def artifact_field_summary(
    artifact_kind: str, metadata: dict[str, Any], *, zone: ZoneInfo, name_of: Any = None,
) -> str:
    """Render declared artifact fields only, excluding internal ids, coordinates and credentials."""
    md = metadata if isinstance(metadata, dict) else {}
    f = _artifact_fields(md, zone=zone, name_of=name_of)
    parts: list[str] = []
    for key in _ARTIFACT_TEXT_FIELDS:
        if key in f:
            parts.append(f"{key} “{_clip(f[key], 60)}”")
    for key in _ARTIFACT_TIME_FIELDS:
        if key[:-2] in f:
            parts.append(f"{key[:-2]} {f[key[:-2]]}")
    for key in _ARTIFACT_BOOL_FIELDS:
        if key in f:
            parts.append(key.replace("_", " ") if f[key]
                         else f"not {key.replace('_', ' ')}")
    for key in _ARTIFACT_LIST_FIELDS:
        vals = f.get(key)
        if vals:
            shown = ", ".join(_clip(v, 40) for v in vals)
            more = (f" (+{f[f'{key}_more']})"
                    if f.get(f"{key}_more") else "")
            parts.append(f"{key} {shown}{more}")
    if f.get("contacts"):
        shown = ", ".join(_contact_summary(c) for c in f["contacts"])
        more = (f" (+{f['contacts_more']})"
                if f.get("contacts_more") else "")
        parts.append(f"contacts {shown}{more}")
    for key in _ARTIFACT_INT_FIELDS:
        if key in f:
            parts.append(f"{key.replace('_', ' ')} {f[key]}")
    if f.get("recorded_responses"):
        tail = ", ".join(f"{k} x{v}"
                         for k, v in list(f["recorded_responses"].items())[:6])
        resp = f.get("responders") or {}
        shown = ", ".join(f"{n} {r}" for n, r in list(resp.items())[:6])
        hidden = len(resp) - min(len(resp), 6)
        unnamed = f.get("responders_unnamed", 0) + hidden
        who = f"; {shown}" if shown else ""
        who += f" (+{unnamed} unnamed)" if unnamed else ""
        parts.append(
            f"recorded responses {tail} "
            f"({f['recorded_responders']} responder(s){who})")
    if f.get("recorded_extra_guests"):
        parts.append(f"recorded extra guests {f['recorded_extra_guests']}")
    return "; ".join(parts)


def _artifact_entry_label(
    artifact_kind: str, entry: dict[str, Any], *, zone: ZoneInfo, name_of: Any = None,
) -> str:
    """Derive short labels from the detail projection so the two views agree."""
    md = entry.get("metadata") or {}
    f = _artifact_fields(md, zone=zone, name_of=name_of)
    bits = [str(entry.get("artifact_kind") or artifact_kind or "object")]
    name = next((f[k] for k in ("name", "display_name", "formatted_name",
                                "title", "organization", "url") if f.get(k)),
                "")
    if entry.get("artifact_kind") == "contact" and not f.get("contacts"):
        bits.append(_contact_summary(f))
    elif name:
        bits.append(f"“{_clip(name, 40)}”")
    if f.get("start_time"):
        bits.append(f"at {f['start_time']}")
    status = str(f.get("status") or "")
    if f.get("is_canceled") or status == "canceled":
        bits.append("canceled")
    elif status and status != "scheduled":
        bits.append(f"status {status}")
    resp = f.get("responders") or {}
    if resp:
        shown = ", ".join(f"{n} {r}" for n, r in list(resp.items())[:4])
        rest = (f.get("recorded_responders") or 0) - min(len(resp), 4)
        bits.append(f"responded {shown}" + (f" (+{rest})" if rest > 0 else ""))
    elif f.get("recorded_responders"):
        bits.append(f"{f['recorded_responders']} recorded response(s)")
    if f.get("recorded_extra_guests"):
        bits.append(f"{f['recorded_extra_guests']} recorded extra guest(s)")
    if f.get("contacts"):
        shown = ", ".join(_contact_summary(c) for c in f["contacts"][:4])
        more = (f.get("contacts_more") or 0) + max(0, len(f["contacts"]) - 4)
        bits.append(f"contacts {shown}" + (f" (+{more})" if more else ""))
    custody = entry.get("custody")
    if custody and custody != "declared":
        bits.append(str(custody))
    return " ".join(bits)


def _artifact_meta_detail(
    entry: dict[str, Any], *, zone: ZoneInfo, name_of: Any = None,
) -> dict[str, Any]:
    """Count unprojected fields because raw metadata can expose private information."""
    md = entry.get("metadata") or {}
    out = _artifact_fields(md, zone=zone, name_of=name_of)
    stored = len(md)
    shown_keys = (sum(1 for k in _ARTIFACT_TEXT_FIELDS + _ARTIFACT_TIME_FIELDS
                      + _ARTIFACT_BOOL_FIELDS + _ARTIFACT_LIST_FIELDS
                      + _ARTIFACT_INT_FIELDS + _ARTIFACT_STRUCTURED_KEYS
                      if k in md))
    if stored > shown_keys:
        out["unprojected_fields"] = stored - shown_keys
    return out


def observation_summary(
    obs: Observation, *, zone: ZoneInfo, name_of: Any = None, option_label: Any = None,
) -> str:
    """Summarize one reported change using resolved display names and option labels without
    inferring motive.
    """
    p = obs.payload
    op = obs.operation

    def option_ref(ref: str) -> str:
        return ((option_label(ref) if option_label is not None else None)
                or _option_handle(ref, account_key=obs.scope.account_key,
                                  thread=obs.scope.thread))

    if isinstance(p, OfferPayload):
        return _clip(offer_summary(p, obs.actor_id))
    if isinstance(p, PollPayload):
        if p.question:
            tail = f"“{_clip(p.question, 80)}”"
            opts = f" with {len(p.options)} options" if p.options else ""
            return _clip(f"poll {op}: {tail}{opts}")
        if p.voter_ref or p.option_ref or p.selected is not None:
            if p.selected:
                choice = ", ".join(option_ref(o) for o in p.selected[:4]) or "an option"
            elif p.option_ref:
                choice = option_ref(p.option_ref)
            else:
                choice = "an option"
            who = ("an anonymous voter" if p.anonymous
                   else (_who(p.voter_ref, name_of) or "a voter"))
            return _clip(f"poll vote {op}: {who} on {choice}")
        if p.state:
            return _clip(f"poll {op}: state {p.state}"
                         + (f", {p.voter_count} votes"
                            if p.voter_count is not None else ""))
        if p.option_counts:
            return _clip(f"poll {op}: totals " + ", ".join(
                f"{option_ref(k)}={v}" for k, v in list(p.option_counts)[:8]))
        return f"poll {op}"
    if isinstance(p, RoomPayload):
        return _clip(f"room {op}: {_fields_summary(p.fields, name_of=name_of)}")
    if isinstance(p, MembershipPayload):
        if p.members:
            return _clip(f"membership {op}: {len(p.members)} members "
                         f"reported ({p.covered or 'set'})")
        role = f" as {p.role}" if p.role else ""
        state = f" ({p.state})" if p.state else ""
        return _clip(f"membership {op}: {_who(obs.subject_ref, name_of) or 'a member'}"
                     f"{role}{state}")
    if isinstance(p, PinPayload):
        if p.pins:
            return _clip(f"pin set {op}: {len(p.pins)} pins reported")
        return f"pin {op}: a message pinned" if op == "add" else \
            f"pin {op}: a message unpinned"
    if isinstance(p, ArtifactPayload):
        md = p.metadata if isinstance(p.metadata, dict) else {}
        if "response" in md:
            # Per-responder RSVP delta carries actor, answer (plus guests), withdrawal, or gap.
            who = _who(obs.actor_id or "", name_of) or "a member"
            response = md.get("response")
            gaps = obs.coverage.gaps if obs.coverage else ()
            if response:
                tail = f"responded “{_clip(str(response), 40)}”"
                guests = md.get("extra_guest_count")
                if (isinstance(guests, int) and not isinstance(guests, bool)
                        and guests > 0):
                    tail += f" with {guests} extra guest(s)"
            elif "response" in gaps:
                tail = "answer is unknown"
            else:
                tail = "withdrew their response"
            return _clip(
                f"artifact {op}: {p.artifact_kind or 'object'} — {who} {tail}")
        fields = artifact_field_summary(
            p.artifact_kind, p.metadata, zone=zone, name_of=name_of)
        return _clip(f"artifact {op}: {p.artifact_kind or 'object'}"
                     + (f" — {fields}" if fields else "")
                     + f" ({p.custody or 'custody unknown'})")
    if isinstance(p, MessageMetadataPayload):
        bits = []
        if p.forward_origin is not None:
            bits.append("forwarded")
        if p.view_once:
            bits.append("view-once")
        if p.expires_in_ms is not None:
            bits.append("expiring")
        if p.shared_refs:
            bits.append(f"{len(p.shared_refs)} shared refs")
        return _clip(f"message metadata {op}: {', '.join(bits) or 'fields'}")
    if isinstance(p, ReactionPayload):
        return _clip(f"reaction {op}: {emoji_display(p.emoji or '?')}")
    return f"{obs.object_kind} {op}"


def _member_standing(members: dict[str, Any]) -> dict[str, list[str]]:
    """Count only active members because pending and terminal states do not establish membership."""
    standing: dict[str, list[str]] = {
        "member": [], "pending": [], "departed": [], "unknown": []}
    for subject, entry in members.items():
        state = str((entry or {}).get("state") or "")
        if state in _MEMBER_ACTIVE_STATES:
            standing["member"].append(subject)
        elif state in _MEMBER_PENDING_STATES:
            standing["pending"].append(subject)
        elif state in _MEMBER_DEPARTED_STATES:
            standing["departed"].append(subject)
        else:
            standing["unknown"].append(subject)
    return standing


def _poll_ballots(state: dict[str, Any]) -> dict[str, list[str]]:
    """Exclude empty selections because withdrawals cast no vote."""
    return {v: list(sel) for v, sel in (state.get("votes") or {}).items()
            if sel}


def _poll_subset_tally(ballots: dict[str, list[str]]) -> dict[str, int]:
    """Count each recorded voter once per selected option. Never add source aggregates."""
    tally: dict[str, int] = {}
    for selected in ballots.values():
        for ref in selected:
            tally[ref] = tally.get(ref, 0) + 1
    return dict(sorted(tally.items()))


def _merged_counts(state: dict[str, Any]) -> dict[str, int]:
    """Match annotation totals and withhold counts under uncertain coverage."""
    merged = {e: len(a) for e, a in (state.get("standing") or {}).items()}
    for emoji, n in (state.get("counts") or {}).items():
        merged[emoji] = merged.get(emoji, 0) + int(n)
    return merged


def head_summary(head: ObservationHead, *, zone: ZoneInfo, name_of: Any = None) -> str:
    """Summarize the current head with coverage and ordering so gaps remain visible."""
    s = head.state

    def opt(ref: str) -> str:
        return ((s.get("options") or {}).get(ref, {}).get("label")
                or _option_handle(ref, account_key=head.account_key,
                                  thread=head.thread))

    if head.kind == "poll":
        state = s.get("state") or "unknown"
        ballots = _poll_ballots(s)
        counts = s.get("option_counts") or {}
        q = s.get("question")
        parts = [f"poll {state}"]
        if q:
            parts.append(f"“{_clip(q, 60)}”")
        if counts:
            parts.append("totals " + ", ".join(
                f"{opt(k)}={v}" for k, v in list(counts.items())[:8]))
        if ballots:
            tally = _poll_subset_tally(ballots)
            parts.append("recorded subset " + ", ".join(
                f"{opt(k)}={v}" for k, v in list(tally.items())[:8])
                + f" ({len(ballots)} voter(s))")
        return _clip("; ".join(parts))
    if head.kind == "room":
        return _clip("room: " + (_fields_summary(s.get("fields") or {})
                                 or "no fields recorded"))
    if head.kind == "membership":
        members = s.get("members") or {}
        standing = _member_standing(members)
        covered = f" ({_grain_label(s['covered'])})" if s.get("covered") else ""
        parts = [f"{len(standing['member'])} member(s)"]
        if standing["pending"]:
            parts.append(f"{len(standing['pending'])} pending")
        if standing["departed"]:
            parts.append(f"{len(standing['departed'])} departed")
        if standing["unknown"]:
            parts.append(f"{len(standing['unknown'])} unknown-state")
        return _clip("membership: " + "; ".join(parts) + covered)
    if head.kind == "pin":
        return _clip(f"pin set: {len(s.get('pins') or ())} pin(s)")
    if head.kind == "artifact":
        arts = s.get("artifacts") or {}
        labels = [_artifact_entry_label("", a, zone=zone, name_of=name_of)
                  for a in list(arts.values())[:_ARTIFACT_ENTRIES_MAX]]
        more = (f" (+{len(arts) - len(labels)})"
                if len(arts) > len(labels) else "")
        return _clip("artifacts: " + (
            ", ".join(labels) + more if labels else "none recorded"))
    if head.kind == "message_metadata":
        return _clip("metadata: "
                     + ", ".join(sorted(s.get("fields") or {})) or "none")
    if head.kind == "reaction":
        counts = display_reactions(_merged_counts(s).items())
        shown = list(counts.items())[:REACTION_PAIRS_MAX]
        return _clip("reactions: " + (
            ", ".join(f"{k}={v}" for k, v in shown)
            + (" …" if len(counts) > len(shown) else "")
            or "none recorded"))
    return _clip(f"{head.kind}: {head.applied} observation(s) applied")
