"""Observation folding, source-order replay, and dual-store reaction union state machine."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from nora.domain.models import ReactionRow, RowReactions
from nora.domain.observation_types import (
    ArtifactPayload,
    MembershipPayload,
    MessageMetadataPayload,
    Observation,
    PinPayload,
    PollPayload,
    ReactionPayload,
    RoomPayload,
    _pairs_to_dict,
    _target_key,
    target_key,
)
from nora.domain.offers import OfferPayload, apply_offer, offer_state

_UNCOMPARABLE = 2

#: `coverage` keys the fold writes for its own bookkeeping rather than as a
#: coverage claim — lifted to named fields in `head_detail`, never rendered
#: inside the coverage label.
_FOLD_CLOCK_KEYS = ("observed_quality", "received_ms")

_RECORD_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_RECORD_US = timedelta(microseconds=1)


@dataclass(frozen=True)
class StoredObservation:
    """recorded_at marks insertion. It cannot prove commit or upstream order. Missing timestamps
    or ties across stores flag a gap.
    """

    id: int
    event_id: str
    source_digest: str
    observation: Observation
    target_message_id: int | None = None
    recorded_at: Any = None
    delivered_message_id: int | None = None


@dataclass(frozen=True)
class ObservationHead:
    """Current object state with explicit gaps because a missing definition or incomplete
    snapshot cannot establish completeness.
    """

    kind: str
    object_ref: str
    # Keep state JSON-compatible so stored heads round-trip without losing fields.
    state: dict[str, Any]
    applied: int = 0                      # observations folded into `state`
    head_id: int = 0                      # newest applied observation id
    position: int | None = None           # newest comparable source position
    scope: str = ""                       # revision_scope `position` lives in
    observed_ms: int | None = None        # latest applied event's source time
    ordering: str = "arrival"             # ordered | arrival | gap
    coverage: dict[str, Any] = field(default_factory=dict)
    #: Include account and thread in the handle because different accounts can reuse object ids.
    account_key: str = ""
    thread: str = ""

    @property
    def observed_quality(self) -> str:
        """Report the clock behind observed_ms from retained coverage. Missing source time stays
        unknown even when a bridge receipt time exists.
        """
        if self.observed_ms is None:
            return "unknown"
        return str(self.coverage.get("observed_quality") or "unknown")

    @property
    def received_ms(self) -> int:
        """The newest bridge-receipt clock folded into this head — the
        head's own availability time when the source's clock is unknown,
        stated as receipt, never as occurrence."""
        return int(self.coverage.get("received_ms") or 0)


def _compare_position(
    position: int | None, scope: str, obs: Observation,
) -> int:
    """Compare positions only within one scope because opaque revisions have no global order."""
    if obs.source_position is None or not obs.revision_scope:
        return _UNCOMPARABLE
    if position is None:
        return 1  # first positioned observation establishes the scope
    if obs.revision_scope != scope:
        return _UNCOMPARABLE
    return ((obs.source_position > position)
            - (obs.source_position < position))


def _compare(head: ObservationHead, obs: Observation) -> int:
    """Compare an observation's position against the current head."""
    return _compare_position(head.position, head.scope, obs)


def fold_observation(
    head: ObservationHead | None, row: StoredObservation,
) -> ObservationHead:
    """Apply an observation in source order. Replace only the covered portion of a complete
    snapshot because a stale snapshot must never erase newer changes.
    """
    obs = row.observation
    if head is None:
        head = ObservationHead(
            kind=obs.object_kind, object_ref=obs.object_ref,
            state=_initial_state(obs.object_kind),
            account_key=obs.scope.account_key, thread=obs.scope.thread)
    cmp = _compare(head, obs)
    coverage = dict(head.coverage)
    ordering = head.ordering
    state, applied = head.state, False

    if cmp < 0:
        if obs.operation == "snapshot":
            # Provably old snapshot: retained as history, never overlaying
            # a newer applied position.
            coverage["superseded_snapshots"] = (
                coverage.get("superseded_snapshots", 0) + 1)
        else:
            coverage["ordering_gap"] = True
            ordering = "gap"
    else:
        state = _apply(dict(head.state), obs, cmp)
        applied = True
        if head.applied and cmp == _UNCOMPARABLE and (
            head.position is not None or obs.source_position is not None
        ):
            coverage["unordered"] = True
        if head.ordering != "gap":
            ordering = (
                "ordered" if obs.source_position is not None
                and obs.revision_scope and not coverage.get("unordered")
                else "arrival")
        if obs.coverage.covered != "event":
            coverage["covered"] = obs.coverage.covered
        if obs.coverage.gaps or not obs.coverage.complete:
            coverage["gaps"] = sorted(
                set(coverage.get("gaps", ())) | set(obs.coverage.gaps))
            if not obs.coverage.complete:
                coverage["partial"] = True
        if obs.object_kind == "poll" and not state.get("options") and (
            state.get("question") is None
        ):
            # Mark early responses pending definition because an unseen poll definition differs
            # from an empty poll.
            coverage["awaiting_definition"] = True
        else:
            coverage.pop("awaiting_definition", None)

    observed = obs.occurred_ms if applied else head.observed_ms
    if applied:
        coverage["observed_quality"] = obs.time_quality
    # The newest receipt the fold has seen — the honest availability clock
    # for a head whose source clock is unknown; `received_ms` states it as
    # receipt, never as occurrence.
    coverage["received_ms"] = max(head.received_ms, obs.received_ms)
    position, scope = head.position, head.scope
    if applied:
        position, scope = obs.source_position, obs.revision_scope
    return ObservationHead(
        kind=head.kind, object_ref=head.object_ref, state=state,
        applied=head.applied + (1 if applied else 0),
        head_id=row.id if applied else head.head_id,
        position=position, scope=scope, observed_ms=observed,
        ordering=ordering, coverage=coverage,
        account_key=head.account_key, thread=head.thread)


def rebuild_head(
    rows: list[StoredObservation], *, kind: str, object_ref: str,
) -> ObservationHead | None:
    """Replay in source order only when every position belongs to one revision scope. Otherwise
    label arrival order explicitly because a partial ordering cannot reconstruct history.
    """
    scopes = {r.observation.revision_scope for r in rows
              if r.observation.revision_scope}
    if rows and len(scopes) == 1 and all(
        r.observation.source_position is not None for r in rows
    ):
        rows = sorted(rows, key=lambda r: (
            r.observation.source_position, r.id))
    head: ObservationHead | None = None
    for row in rows:
        head = fold_observation(head, row)
    return head


def _record_us(value: Any) -> int | None:
    """Normalize recording clocks to microseconds, leaving unreadable order unproven."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return int((value - _RECORD_EPOCH) // _RECORD_US)
    if isinstance(value, (int, float)):
        return int(value)
    return None


@dataclass(frozen=True)
class TargetReactions:
    """Retain recorded reaction state across both stores. Withhold uncertain totals during
    projection so the underlying evidence remains available.
    """

    standing: tuple[tuple[str, tuple[str, ...]], ...] = ()
    counts: tuple[tuple[str, int], ...] = ()
    reactors: tuple[str, ...] | None = None
    snapshot: bool = False
    applied: int = 0
    recorded: int = 0
    observed_at: int | None = None
    coverage: str = "recorded"
    ordering: str = "arrival"
    position: int | None = None
    scope: str = ""
    head_id: int = 0
    flags: dict[str, Any] = field(default_factory=dict)


def merged_reaction_counts(
    tr: TargetReactions,
) -> tuple[tuple[str, int], ...]:
    """Combine standing actors and unattributed counts only with recorded coverage because
    partial evidence cannot support exact totals.
    """
    if tr.coverage != "recorded":
        return ()
    merged: dict[str, int] = {e: len(a) for e, a in tr.standing}
    for emoji, n in tr.counts:
        merged[emoji] = merged.get(emoji, 0) + n
    return tuple(sorted(merged.items()))


def to_row_reactions(tr: TargetReactions) -> RowReactions:
    """Project merged reaction evidence into transcript annotations including clears, snapshots
    and coverage.
    """
    return RowReactions(counts=merged_reaction_counts(tr),
                        observed_at=tr.observed_at, recorded=tr.recorded,
                        coverage=tr.coverage)


def union_head(
    tr: TargetReactions, *, object_ref: str, account_key: str = "",
    thread: str = "",
) -> ObservationHead:
    """Apply the same count suppression as annotations so an uncertain state cannot appear exact
    in a tool result.
    """
    withhold = tr.coverage != "recorded"
    state = {
        "standing": ({} if withhold
                     else {e: list(a) for e, a in tr.standing}),
        "counts": {} if withhold else dict(tr.counts),
        "reactors": list(tr.reactors or ()),
        "snapshot": tr.snapshot,
    }
    return ObservationHead(
        kind="reaction", object_ref=object_ref, state=state,
        applied=tr.applied, head_id=tr.head_id, position=tr.position,
        scope=tr.scope, observed_ms=tr.observed_at, ordering=tr.ordering,
        coverage=dict(tr.flags), account_key=account_key, thread=thread)


@dataclass
class _ReactionFold:
    state: dict[str, Any]
    position: int | None = None
    scope: str = ""
    ordering: str = "arrival"
    cov: dict[str, Any] = field(default_factory=dict)
    applied: int = 0
    head_id: int = 0
    received_ms: int = 0
    observed: int = 0
    observed_quality: str = "unknown"
    ambiguous: bool = False


def _reaction_events(
    legacy: list[ReactionRow], stored: list[StoredObservation],
) -> tuple[list[tuple[int | None, int, int, Any]], bool]:
    """Merge newest-per-(sender, emoji) legacy rows with stored observations in record order."""
    latest: dict[tuple[str, str], ReactionRow] = {}
    for r in legacy:
        prev = latest.get((r.sender_id, r.emoji))
        if prev is None or r.id > prev.id:
            latest[(r.sender_id, r.emoji)] = r
    # Apply legacy deltas first on ties so a simultaneous clear wins; ids order within one family.
    events: list[tuple[int | None, int, int, Any]] = [
        (_record_us(r.created_at), 0, r.id, r) for r in latest.values()
    ] + [
        (_record_us(s.recorded_at), 1, s.id, s) for s in stored
    ]
    mixed = len({fam for _a, fam, _s, _r in events}) > 1
    unordered_clock = mixed and any(a is None for a, _f, _s, _r in events)
    seen_at: dict[int, int] = {}
    for at, fam, _seq, _row in events:
        if at is None:
            continue
        if at in seen_at and seen_at[at] != fam:
            unordered_clock = True
        else:
            seen_at[at] = fam
    events.sort(key=lambda e: (e[0] is None, e[0] or 0, e[1], e[2]))
    return events, unordered_clock


def _apply_legacy_reaction(acc: _ReactionFold, r: ReactionRow) -> None:
    """Apply one legacy reaction delta row onto the union fold accumulator."""
    standing = acc.state["standing"]
    actors = standing.setdefault(r.emoji, [])
    if r.removed:
        if r.sender_id not in actors and acc.state["counts"].get(r.emoji):
            acc.ambiguous = True
        if r.sender_id in actors:
            actors.remove(r.sender_id)
        if not actors:
            standing.pop(r.emoji, None)
    else:
        if r.sender_id not in actors:
            actors.append(r.sender_id)
        # A recorded delta lands after any snapshot: the state is a fold again, never verbatim.
        acc.state["snapshot"] = False
    acc.applied += 1
    if r.ts >= acc.observed:
        acc.observed = r.ts
        acc.observed_quality = "unknown"


def _reaction_is_ambiguous(state: dict[str, Any], obs: Observation) -> bool:
    """Detect removals or scoped clears that may overlap unattributed counts."""
    p = cast(ReactionPayload, obs.payload)
    if obs.operation == "remove" and obs.actor_id and (
        obs.actor_id not in state["standing"].get(p.emoji, ())
        and state["counts"].get(p.emoji)
    ):
        return True
    if obs.operation == "remove" and not obs.actor_id and (
        not state["counts"].get(p.emoji) and state["standing"].get(p.emoji)
    ):
        return True
    return bool(
        obs.operation == "clear" and p.covered_actors and any(
            state["counts"].get(e)
            for e in (p.covered_emojis or tuple(state["counts"]))
        )
    )


def _apply_stored_reaction(acc: _ReactionFold, srow: StoredObservation) -> None:
    """Apply one stored reaction observation onto the union fold accumulator."""
    obs = srow.observation
    cmp = _compare_position(acc.position, acc.scope, obs)
    acc.received_ms = max(acc.received_ms, obs.received_ms)
    ev_ms = obs.occurred_ms if obs.occurred_ms is not None else obs.received_ms
    if cmp < 0:
        # Stale row: retained and reflected in `observed`, never overlaying a newer position.
        if obs.operation == "snapshot":
            acc.cov["superseded_snapshots"] = acc.cov.get("superseded_snapshots", 0) + 1
        else:
            acc.cov["ordering_gap"] = True
            acc.ordering = "gap"
        if ev_ms >= acc.observed:
            acc.observed = ev_ms
            acc.observed_quality = obs.time_quality
        return
    if _reaction_is_ambiguous(acc.state, obs):
        acc.ambiguous = True
    prior = acc.applied
    acc.state = _apply_reaction(acc.state, obs, cmp)
    acc.applied += 1
    acc.head_id = srow.id
    if prior and cmp == _UNCOMPARABLE and (
        acc.position is not None or obs.source_position is not None
    ):
        acc.cov["unordered"] = True
    if acc.ordering != "gap":
        acc.ordering = (
            "ordered"
            if obs.source_position is not None and obs.revision_scope
            and not acc.cov.get("unordered")
            else "arrival"
        )
    if obs.coverage.covered != "event":
        acc.cov["covered"] = obs.coverage.covered
    if obs.coverage.gaps or not obs.coverage.complete:
        acc.cov["gaps"] = sorted(set(acc.cov.get("gaps", ())) | set(obs.coverage.gaps))
        if not obs.coverage.complete:
            acc.cov["partial"] = True
    acc.position, acc.scope = obs.source_position, obs.revision_scope
    if ev_ms >= acc.observed:
        acc.observed = ev_ms
        acc.observed_quality = obs.time_quality


def fold_target_reactions(
    legacy: Iterable[ReactionRow],
    stored: Iterable[StoredObservation],
    *,
    recorded: int | None = None,
    observed_at: int | None = None,
    partial: bool = False,
    gap: bool = False,
) -> TargetReactions | None:
    """Combine both tables because either alone can miss reaction changes. Order by database
    insertion time and flag missing stamps or cross-table ties. None means no recorded activity,
    distinct from an empty standing set.
    """
    legacy_rows = list(legacy)
    stored_rows = list(stored)
    if not legacy_rows and not stored_rows and not recorded:
        return None
    events, unordered_clock = _reaction_events(legacy_rows, stored_rows)
    acc = _ReactionFold(state=_initial_state("reaction"))
    for _at, fam, _seq, row in events:
        if fam == 0:
            _apply_legacy_reaction(acc, cast(ReactionRow, row))
        else:
            _apply_stored_reaction(acc, cast(StoredObservation, row))
    if acc.ambiguous:
        acc.cov["ambiguous"] = True
    if partial:
        acc.cov["partial"] = True
    if unordered_clock or gap:
        acc.cov["unordered"] = True
    gapped = gap or unordered_clock or acc.ordering == "gap" or bool(acc.cov.get("unordered"))
    coverage = (
        "gap" if gapped
        else "partial"
        if (partial or acc.ambiguous or acc.cov.get("partial") or acc.cov.get("gaps"))
        else "recorded"
    )
    ordering = "gap" if gapped else acc.ordering
    obs_ms = int(observed_at) if observed_at is not None else acc.observed
    # A caller-supplied newest time ahead of the folded one means the bound cut newer rows.
    acc.cov["observed_quality"] = "unknown" if obs_ms > acc.observed else acc.observed_quality
    acc.cov["received_ms"] = acc.received_ms
    rec = int(recorded) if recorded is not None else len(legacy_rows) + len(stored_rows)
    return TargetReactions(
        standing=tuple(sorted((e, tuple(a)) for e, a in acc.state["standing"].items())),
        counts=tuple(sorted(acc.state["counts"].items())),
        reactors=(tuple(sorted(acc.state["reactors"]))
                  if acc.state["reactors"] is not None else None),
        snapshot=bool(acc.state["snapshot"]),
        applied=acc.applied, recorded=rec, observed_at=obs_ms or None,
        coverage=coverage, ordering=ordering, position=acc.position,
        scope=acc.scope, head_id=acc.head_id, flags=acc.cov)


def _initial_state(kind: str) -> dict[str, Any]:
    if kind == "poll":
        return {"question": None, "options": {}, "state": "unknown",
                "multi_select": None, "anonymous": None, "close_ms": None,
                "parent_ref": "", "votes": {}, "option_counts": {},
                "voter_count": None, "counts_complete": False}
    if kind == "reaction":
        return {"standing": {}, "counts": {}, "reactors": [],
                "snapshot": False}
    if kind == "room":
        return {"fields": {}}
    if kind == "membership":
        return {"members": {}, "covered": ""}
    if kind == "pin":
        return {"pins": {}}
    if kind == "artifact":
        return {"artifacts": {}}
    if kind == "message_metadata":
        return {"fields": {}}
    if kind == "offer":
        return offer_state()
    return {}


def _apply(state: dict[str, Any], obs: Observation, cmp: int) -> dict[str, Any]:
    """Compare against the prior head before applying a snapshot so stale state cannot win."""
    kind = obs.object_kind
    if kind == "poll":
        return _apply_poll(state, obs, cmp)
    if kind == "reaction":
        return _apply_reaction(state, obs, cmp)
    if kind == "room":
        return _apply_room(state, obs)
    if kind == "membership":
        return _apply_membership(state, obs)
    if kind == "pin":
        return _apply_pin(state, obs)
    if kind == "artifact":
        return _apply_artifact(state, obs)
    if kind == "message_metadata":
        return _apply_metadata(state, obs)
    if kind == "offer":
        return apply_offer(state, cast(OfferPayload, obs.payload), obs.actor_id, obs.occurred_ms)
    return state


def _apply_poll(
    state: dict[str, Any], obs: Observation, cmp: int,
) -> dict[str, Any]:
    p = cast(PollPayload, obs.payload)
    op = obs.operation
    if op in ("create", "revise", "withdraw") and not p.voter_ref:
        if p.question is not None:
            state["question"] = p.question
        for ref, label in p.options:
            # Option refs are stable identity; a changed label revises the same option.
            entry = dict(state["options"].get(ref) or {})
            entry["label"] = label
            state["options"][ref] = entry
        if p.multi_select is not None:
            state["multi_select"] = p.multi_select
        if p.anonymous is not None:
            state["anonymous"] = p.anonymous
        if p.state:
            state["state"] = p.state
        if p.close_ms is not None:
            state["close_ms"] = p.close_ms
        if p.parent_ref:
            state["parent_ref"] = p.parent_ref
        if op == "withdraw":
            state["state"] = "withdrawn"
        return state
    votes: dict[str, list[str]] = {
        k: list(v) for k, v in state["votes"].items()}
    if op in ("add", "remove"):
        sel = list(votes.get(p.voter_ref) or [])
        if op == "add" and p.option_ref not in sel:
            sel.append(p.option_ref)
        if op == "remove" and p.option_ref in sel:
            sel.remove(p.option_ref)
        if sel:
            votes[p.voter_ref] = sel
        else:
            votes.pop(p.voter_ref, None)
    elif op == "revise" and p.voter_ref:
        # Complete voter-selection replacement: [] withdraws the vote rather than unknown.
        if p.selected:
            votes[p.voter_ref] = list(p.selected)
        else:
            votes.pop(p.voter_ref, None)
    elif op == "clear":
        votes = {}
        state["option_counts"] = {}
        state["voter_count"] = None
    elif op == "snapshot":
        if p.voters is not None:
            if obs.coverage.complete:
                votes = {v: list(o) for v, o in p.voters}
            else:
                for v, o in p.voters:
                    votes[v] = list(o)
        if obs.coverage.complete and "option_counts" in (
                obs.coverage.covered or ""):
            # Replace covered counts even when empty because merging would resurrect withdrawn
            # votes.
            state["option_counts"] = dict(p.option_counts)
            state["voter_count"] = p.voter_count
            state["counts_complete"] = True
        else:
            if p.option_counts:
                # Partial counts merge without erasing omitted options.
                counts = dict(state["option_counts"])
                for ref, n in p.option_counts:
                    counts[ref] = n
                state["option_counts"] = counts
                state["counts_complete"] = False
            if p.voter_count is not None:
                state["voter_count"] = p.voter_count
    state["votes"] = votes
    return state


def _apply_reaction(
    state: dict[str, Any], obs: Observation, cmp: int,
) -> dict[str, Any]:
    p = cast(ReactionPayload, obs.payload)
    op = obs.operation
    standing: dict[str, list[str]] = {
        e: list(a) for e, a in state["standing"].items()}
    if op == "add":
        if obs.actor_id:
            actors = standing.setdefault(p.emoji, [])
            if obs.actor_id not in actors:
                actors.append(obs.actor_id)
        else:
            # Actor unknown/not supplied: record an unattributed count, never an invented id.
            state["counts"][p.emoji] = state["counts"].get(p.emoji, 0) + 1
        state["snapshot"] = False
    elif op == "remove":
        if obs.actor_id:
            actors = standing.get(p.emoji) or []
            if obs.actor_id in actors:
                actors.remove(obs.actor_id)
            if not actors:
                standing.pop(p.emoji, None)
        else:
            n = state["counts"].get(p.emoji, 0)
            if n > 1:
                state["counts"][p.emoji] = n - 1
            else:
                state["counts"].pop(p.emoji, None)
    elif op == "clear":
        emojis = p.covered_emojis or tuple(sorted(
            set(standing) | set(state["counts"])))
        state["snapshot"] = False
        for emoji in emojis:
            if not p.covered_actors:
                standing.pop(emoji, None)
                state["counts"].pop(emoji, None)
            else:
                left = [a for a in standing.get(emoji, ())
                        if a not in p.covered_actors]
                if left:
                    standing[emoji] = left
                else:
                    standing.pop(emoji, None)
    elif op == "snapshot":
        state["counts"] = _pairs_to_dict(p.counts)
        if p.reactors is not None:
            # Identities the source supplied, verbatim — never synthesized from counts.
            state["reactors"] = sorted(p.reactors)
        if obs.coverage.complete:
            # Complete covered set replaces standing deltas; per-emoji actors stay unknown.
            standing = {}
        state["snapshot"] = True
    state["standing"] = standing
    return state


def _apply_room(state: dict[str, Any], obs: Observation) -> dict[str, Any]:
    p = cast(RoomPayload, obs.payload)
    fields = dict(state["fields"])
    if obs.operation == "snapshot":
        if not obs.coverage.complete:
            # Partial snapshot: merge reported fields, never clear the rest.
            fields.update(p.fields)
        else:
            covered = obs.coverage.covered
            if covered and covered != "fields":
                # Replaces only its covered prefix, keeping everything else.
                prefix = covered + "."
                fields = {k: v for k, v in fields.items()
                          if not (k == covered or k.startswith(prefix))}
                fields.update(p.fields)
            else:
                fields = dict(p.fields)
    elif obs.operation in ("create", "revise"):
        for k, v in p.fields.items():
            if v is None:
                fields.pop(k, None)
            else:
                fields[k] = v
    elif obs.operation == "withdraw":
        fields = {}
    state["fields"] = fields
    return state


def _apply_membership(
    state: dict[str, Any], obs: Observation,
) -> dict[str, Any]:
    p = cast(MembershipPayload, obs.payload)
    members = {s: dict(m) for s, m in state["members"].items()}
    op = obs.operation
    if op in ("add", "revise"):
        if obs.subject_ref:
            entry = dict(members.get(obs.subject_ref) or {})
            if p.role:
                entry["role"] = p.role
            entry["state"] = p.state or "member"
            members[obs.subject_ref] = entry
    elif op == "remove":
        if obs.subject_ref:
            entry = dict(members.get(obs.subject_ref) or {})
            entry["state"] = p.state or "left"
            if p.role:
                entry["role"] = p.role
            members[obs.subject_ref] = entry
    elif op == "snapshot":
        state["covered"] = p.covered
        if obs.coverage.complete:
            members = {m.subject: {"role": m.role, "state": m.state}
                       for m in p.members}
        else:
            for m in p.members:
                members[m.subject] = {"role": m.role, "state": m.state}
    state["members"] = members
    return state


def _apply_pin(
    state: dict[str, Any], obs: Observation,
) -> dict[str, Any]:
    p = cast(PinPayload, obs.payload)
    pins = dict(state["pins"])
    op = obs.operation
    # Timestamp-addressed targets need their author too so add and remove meet on one key.
    key = target_key(p.message, author_id=obs.target_author_id)
    if op == "add" and p.message is not None:
        pins[key] = {
            "actor": obs.actor_id or None,
            "pinned_ms": obs.occurred_ms,
            "time_quality": obs.time_quality}
    elif op == "remove" and p.message is not None:
        pins.pop(key, None)
    elif op == "snapshot":
        if obs.coverage.complete:
            pins = {}
        for t in p.pins:
            # Snapshot targets carry no author pair; keep the bare `ts:` key unattributed.
            pins.setdefault(_target_key(t), {"actor": None,
                                             "pinned_ms": None,
                                             "time_quality": "unknown"})
    state["pins"] = pins
    return state


def _apply_artifact(state: dict[str, Any], obs: Observation) -> dict[str, Any]:
    p = cast(ArtifactPayload, obs.payload)
    arts = dict(state["artifacts"])
    if obs.operation == "withdraw":
        arts.pop(obs.object_ref, None)
    else:
        entry = dict(arts.get(obs.object_ref) or {})
        entry.update({"artifact_kind": p.artifact_kind,
                      "custody": p.custody,
                      "perception_ref": p.perception_ref,
                      "preview": p.preview})
        md = dict(entry.get("metadata") or {})
        incoming = dict(p.metadata)
        # Key responses by subject because a later RSVP must not overwrite another person's answer.
        response = incoming.pop("response", None)
        extra_guests = incoming.pop("extra_guest_count", None)
        for k, v in incoming.items():
            # An explicit null is a source-declared clear; drop rather than keep stale data.
            if v is None:
                md.pop(k, None)
            else:
                md[k] = v
        if response is not None:
            key = obs.actor_id or f"unattributed:{obs.source_revision or obs.object_ref}"
            responses = dict(md.get("responses") or {})
            if response:
                responses[key] = str(response)
            else:
                responses.pop(key, None)
            md["responses"] = responses
            guests = dict(md.get("response_guests") or {})
            if isinstance(extra_guests, int) and not isinstance(extra_guests, bool):
                guests[key] = extra_guests
            else:
                guests.pop(key, None)
            md["response_guests"] = guests
        entry["metadata"] = md
        arts[obs.object_ref] = entry
    state["artifacts"] = arts
    return state


def _apply_metadata(
    state: dict[str, Any], obs: Observation,
) -> dict[str, Any]:
    p = cast(MessageMetadataPayload, obs.payload)
    fields = dict(state["fields"])
    if obs.operation == "withdraw":
        fields = {}
    else:
        for k, v in (("forward_origin", p.forward_origin),
                     ("expires_in_ms", p.expires_in_ms),
                     ("view_once", p.view_once)):
            if v is not None:
                fields[k] = v
        if p.shared_refs:
            fields["shared_refs"] = list(p.shared_refs)
    state["fields"] = fields
    return state
