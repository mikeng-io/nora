"""Structured detail projections for folded observation heads."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from nora.domain.models import REACTION_PAIRS_MAX, display_reactions
from nora.domain.observation_fold import _FOLD_CLOCK_KEYS, ObservationHead
from nora.domain.observation_render import (
    _ARTIFACT_ENTRIES_MAX,
    _NAMED_MAX,
    _OPTIONS_MAX,
    _artifact_meta_detail,
    _clip,
    _field_projection,
    _grain_label,
    _member_standing,
    _merged_counts,
    _option_handle,
    _poll_ballots,
    _poll_subset_tally,
    coverage_label,
    handle_of,
    head_summary,
    object_handle,
    revision_label,
)
from nora.domain.time_text import local_ms


def _poll_detail(head: ObservationHead, *, name_of: Any) -> dict[str, Any]:
    """Project bounded poll definition, source tally, and recorded voter subset."""
    s = head.state
    out: dict[str, Any] = {"state": s.get("state") or "unknown"}
    if s.get("question"):
        out["question"] = _clip(s["question"], 240)
    options = s.get("options") or {}
    if options:
        out["options"] = [
            {"option": _option_handle(
                ref, account_key=head.account_key, thread=head.thread),
             "label": _clip((e or {}).get("label") or "", 80)}
            for ref, e in list(options.items())[:_OPTIONS_MAX]
        ]
        if len(options) > _OPTIONS_MAX:
            out["options_more"] = len(options) - _OPTIONS_MAX
    counts = s.get("option_counts") or {}
    if counts:
        out["tally"] = [
            {"option": _option_handle(
                ref, account_key=head.account_key, thread=head.thread),
             "label": options.get(ref, {}).get("label") or "",
             "count": n}
            for ref, n in list(counts.items())[:_OPTIONS_MAX]
        ]
        if len(counts) > _OPTIONS_MAX:
            out["tally_more"] = len(counts) - _OPTIONS_MAX
    if s.get("voter_count") is not None:
        out["voter_count"] = s["voter_count"]
    ballots = _poll_ballots(s)
    if ballots:
        subset = _poll_subset_tally(ballots)
        # Recorded named-voter subset, never summed with a source aggregate.
        out["recorded_tally"] = [
            {"option": _option_handle(
                ref, account_key=head.account_key, thread=head.thread),
             "label": options.get(ref, {}).get("label") or "",
             "count": n}
            for ref, n in list(subset.items())[:_OPTIONS_MAX]]
        if len(subset) > _OPTIONS_MAX:
            out["recorded_tally_more"] = len(subset) - _OPTIONS_MAX
        out["recorded_voters"] = len(ballots)
        out["recorded_selections"] = sum(len(v) for v in ballots.values())
        named = [n for v in ballots
                 if (n := name_of(v) if name_of is not None else None)]
        if named:
            out["voters_named"] = named[:_NAMED_MAX]
            if len(named) > _NAMED_MAX:
                out["voters_named_more"] = len(named) - _NAMED_MAX
        out["voters_unnamed"] = len(ballots) - len(named)
    if s.get("anonymous") is not None:
        out["anonymous"] = s["anonymous"]
    if s.get("counts_complete") is not None:
        out["counts_complete"] = bool(s["counts_complete"])
    return out


def _room_detail(head: ObservationHead, *, name_of: Any) -> dict[str, Any]:
    """Project scalar room fields and list structured keys by name only."""
    fields = head.state.get("fields") or {}
    out: dict[str, Any] = {
        "fields": {
            k: _field_projection(k, v, name_of=name_of)
            for k, v in list(fields.items())[:32]
            if isinstance(v, (str, int, float, bool)) or v is None
        }
    }
    # Structured field values can carry member ids; report names only.
    complex_fields = [k for k, v in fields.items()
                      if not isinstance(v, (str, int, float, bool, type(None)))]
    if complex_fields:
        out["fields_structured"] = sorted(complex_fields)[:32]
    return out


def _membership_detail(head: ObservationHead, *, name_of: Any) -> dict[str, Any]:
    """Project active, pending, departed, and unknown membership counts and names."""
    s = head.state
    standing = _member_standing(s.get("members") or {})
    active = standing["member"]
    out: dict[str, Any] = {"member_count": len(active)}
    named = [n for m in active if (n := name_of(m) if name_of is not None else None)]
    if named:
        out["members_named"] = named[:_NAMED_MAX]
        if len(named) > _NAMED_MAX:
            out["members_named_more"] = len(named) - _NAMED_MAX
    out["members_unnamed"] = len(active) - len(named)
    for bucket in ("pending", "departed"):
        subjects = standing[bucket]
        if not subjects:
            continue
        out[f"{bucket}_count"] = len(subjects)
        names = [n for m in subjects if (n := name_of(m) if name_of is not None else None)]
        if names:
            out[f"{bucket}_named"] = names[:_NAMED_MAX]
    if standing["unknown"]:
        out["unknown_state_count"] = len(standing["unknown"])
    if s.get("covered"):
        out["covered"] = _grain_label(s["covered"])
    return out


def _artifact_detail(head: ObservationHead, *, zone: ZoneInfo, name_of: Any) -> dict[str, Any]:
    """Project bounded artifact entries and kinds without exposing raw metadata."""
    arts = head.state.get("artifacts") or {}
    out: dict[str, Any] = {"artifact_count": len(arts)}
    kinds = sorted({(a or {}).get("artifact_kind") or "" for a in arts.values()} - {""})
    if kinds:
        out["artifact_kinds"] = kinds[:16]
    entries = [
        {"object": object_handle(
            "artifact", ref, account_key=head.account_key, thread=head.thread),
         **({"kind": (e or {}).get("artifact_kind")}
            if (e or {}).get("artifact_kind") else {}),
         **({"custody": (e or {}).get("custody")}
            if (e or {}).get("custody") else {}),
         **({"preview": True} if (e or {}).get("preview") else {}),
         **({"perception": (e or {}).get("perception_ref")}
            if (e or {}).get("perception_ref") else {}),
         **_artifact_meta_detail(e or {}, zone=zone, name_of=name_of)}
        for ref, e in list(arts.items())[:_ARTIFACT_ENTRIES_MAX]
    ]
    if entries:
        out["artifacts"] = entries
        if len(arts) > _ARTIFACT_ENTRIES_MAX:
            out["artifacts_more"] = len(arts) - _ARTIFACT_ENTRIES_MAX
    return out


def _reaction_detail(head: ObservationHead, *, name_of: Any) -> dict[str, Any]:
    """Project reaction counts, snapshot marker, and named/unnamed reactors."""
    s = head.state
    out: dict[str, Any] = {}
    counts = display_reactions(_merged_counts(s).items())
    shown = dict(list(counts.items())[:REACTION_PAIRS_MAX])
    if shown:
        out["counts"] = shown
        if len(counts) > len(shown):
            out["counts_more"] = len(counts) - len(shown)
    if s.get("snapshot"):
        out["snapshot"] = True
    reactors = [r for r in (s.get("reactors") or []) if r]
    named = [n for r in reactors if (n := name_of(r) if name_of is not None else None)]
    if named:
        out["reactors_named"] = named[:_NAMED_MAX]
        if len(named) > _NAMED_MAX:
            out["reactors_named_more"] = len(named) - _NAMED_MAX
    unnamed = len(reactors) - len(named)
    if unnamed:
        out["reactors_unnamed"] = unnamed
    return out


def _metadata_detail(head: ObservationHead, *, name_of: Any) -> dict[str, Any]:
    """Project scalar message metadata fields and count shared-object refs."""
    fields = head.state.get("fields") or {}
    out: dict[str, Any] = {
        "fields": {
            k: _field_projection(k, v, name_of=name_of)
            for k, v in list(fields.items())[:16]
            if k != "shared_refs" and isinstance(v, (str, int, float, bool, type(None)))
        }
    }
    if fields.get("shared_refs"):
        # Shared-object refs are platform identities — counted, never listed raw.
        out["shared_refs"] = len(fields["shared_refs"])
    return out


def head_detail(head: ObservationHead, *, zone: ZoneInfo, name_of: Any = None) -> dict[str, Any]:
    """Expose structured details beyond the summary, including poll options, lifecycle and
    recorded tallies.
    """
    out: dict[str, Any] = {
        "kind": head.kind,
        "handle": handle_of(head),
        "ordering": head.ordering,
        "applied": head.applied,
        "summary": head_summary(head, zone=zone, name_of=name_of),
        #: Which clock `observed_at` reads; non-upstream clocks are stated explicitly.
        "time_quality": head.observed_quality,
    }
    if head.observed_ms is not None:
        out["observed_at"] = local_ms(head.observed_ms, zone)
    received = head.received_ms
    if received and head.observed_quality != "upstream":
        out["received_at"] = local_ms(received, zone)
    rev = revision_label(head.position, head.scope)
    if rev:
        out["revision"] = rev
    coverage = {k: v for k, v in head.coverage.items() if k not in _FOLD_CLOCK_KEYS}
    if coverage.get("covered"):
        coverage["covered"] = _grain_label(coverage["covered"])
    if coverage:
        out["coverage"] = coverage
        label = coverage_label(coverage)
        if label:
            out["coverage_label"] = label
    if head.kind == "poll":
        out.update(_poll_detail(head, name_of=name_of))
    elif head.kind == "room":
        out.update(_room_detail(head, name_of=name_of))
    elif head.kind == "membership":
        out.update(_membership_detail(head, name_of=name_of))
    elif head.kind == "pin":
        out["pin_count"] = len(head.state.get("pins") or {})
    elif head.kind == "artifact":
        out.update(_artifact_detail(head, zone=zone, name_of=name_of))
    elif head.kind == "reaction":
        out.update(_reaction_detail(head, name_of=name_of))
    elif head.kind == "message_metadata":
        out.update(_metadata_detail(head, name_of=name_of))
    return out
