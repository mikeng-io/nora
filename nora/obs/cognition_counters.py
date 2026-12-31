"""Cognition, reflection, summons, and reasoning-strip counter specifications."""

from __future__ import annotations

from nora.domain.cues import CUES
from nora.domain.doctrine_check import CHECK_OUTCOMES
from nora.domain.graph_stimuli import SOURCE_BRAKES
from nora.domain.graph_stimuli import STIMULUS_KINDS as GRAPH_STIMULUS_KINDS
from nora.domain.reasoning_strip import PATHS_HELP, STRIP_OUTCOMES, WRITE_OUTCOMES
from nora.domain.speech_markup import FORMAT_OUTCOMES
from nora.domain.stimuli import WAKE_MODES
from nora.domain.summons import (
    FOLLOW_UP_OUTCOMES,
    INTAKE_OUTCOMES,
    SUMMONS_MODES,
    SUMMONS_OUTCOMES,
)

_WRITE_OUTCOMES = " / ".join(WRITE_OUTCOMES)

COGNITION_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "nora_dream_home_room_missing_total",
        "Dreamer tool builds whose scoped grant could not resolve a policy room.",
        ("adaptor", "unit"),
    ),
    (
        "nora_dream_stop_reason_total",
        "How a Dreamer loop ended, by adaptor: end_turn, limit_turns, "
        "limit_total_tokens, limit_output_tokens, timeout.",
        ("adaptor", "reason"),
    ),
    (
        "nora_dream_guard_vetoes_total",
        "Tool calls refused by DreamGuard, by adaptor and rule: R-7 is an "
        "ungranted tool, tool-budget is a per-tool call ceiling, and R-99 is "
        "an undeclared argument.",
        ("adaptor", "rule"),
    ),
    (
        "nora_tagtrace_truncations_total",
        "TagTrace content dropped or cut before retention, by reason.",
        ("what",),
    ),
    (
        "nora_tagtrace_writes_total",
        "TagTrace rows handed to the retention store, by turn outcome. The "
        "denominator is nora_tag_latency_seconds_count (one per admitted "
        "tag); the expected ratio is 1.0.",
        ("outcome",),
    ),
    (
        "nora_bound_truncated_total",
        "Bounded reads where the limit actually bit — one per truncated read, "
        "by site. A read that returned exactly `limit` rows and a read that "
        "stopped at `limit` with more behind it are otherwise identical, and "
        "the second is `unavailable` wearing `nothing_found`'s face. Sites are "
        "named for where the bound is APPLIED (`store.method`), never for the "
        "caller; the vocabulary is `nora.domain.bounds.BoundSite`.",
        ("site",),
    ),
    (
        "nora_proactive_silence_total",
        "Proactive act turns that reread the room and declined their earlier intention, "
        "by platform. Budget-cut turns count as failures.",
        ("platform",),
    ),
    (
        "nora_proactive_spoke_total",
        "Proactive act turns that spoke and delivered, by platform.",
        ("platform",),
    ),
    (
        "nora_proactive_stimulus_parked_total",
        "Due intention occurrences parked after repeated failed passes.",
        (),
    ),
    (
        "nora_claim_attribute_unknown_total",
        "Facts whose attribute the vocabulary lacks, by writer.",
        ("writer",),
    ),
    (
        "nora_claim_reviser_claims_total",
        "Claims the reviser looked at, by outcome (filled / left).",
        ("outcome",),
    ),
    (
        "nora_claim_reviser_calls_total",
        "Model calls of the reviser, by outcome (ok / failed).",
        ("outcome",),
    ),
    (
        "nora_claim_reviser_tokens_total",
        "Estimated tokens of its calls, by direction (in / out).",
        ("direction",),
    ),
    (
        "nora_wake_stimulus_parked_total",
        "Reflection stimuli parked after repeated counted failures.",
        (),
    ),
    (
        "nora_wake_stimulus_unreadable_total",
        "Reflection stimuli closed because the wake's scope may never read them.",
        (),
    ),
    (
        "nora_deed_unanswered_parked_total",
        "Deeds parked alone after three wakes left them unanswered.",
        (),
    ),
    (
        "nora_reaction_total",
        "Reaction-picker outcomes on a tag turn's first reply: with, alone "
        "(a GIF judged, picked AND downloaded), none, truncated, bad_query, "
        "no_candidates, no_pick, no_bytes, no_instruction, timeout, error. "
        "Every outcome but with/alone sends her words unchanged.",
        ("outcome",),
    ),
    (
        "nora_speech_format_total",
        "Speech-formatter outcomes on a spoken reply: "
        + " / ".join(FORMAT_OUTCOMES)
        + ". Only `formatted` speaks the model's text; every other outcome "
        "speaks her reply normalised, and none drops it.",
        ("outcome",),
    ),
    (
        "nora_doctrine_check_total",
        "Doctrine checks of a lesson by outcome (" + " / ".join(sorted(CHECK_OUTCOMES))
        + "). conflict wrote a tension row; error refused the lesson and wrote "
        "nothing (an instrument error is never a pass).",
        ("outcome",),
    ),
    (
        "nora_reasoning_strip_total",
        "CONTINUATION model calls (a call after the first of a turn — the only "
        "calls the Chat Completions transport can strip reasoning from), by "
        f"path ({PATHS_HELP}) and outcome ({' / '.join(STRIP_OUTCOMES)}). "
        "Both outcomes are recorded so that an absent series means NO "
        "OBSERVATION and never a zero. Resets on every restart — "
        "reasoning_strip_log in Postgres is the durable record (issue #325, "
        "ADR 0013).",
        ("path", "outcome"),
    ),
    (
        "nora_reasoning_strip_writes_total",
        f"reasoning_strip_log row writes, by outcome ({_WRITE_OUTCOMES}). A "
        "failed write never costs the turn, so this is the only place the "
        "record going blind is visible; `impossible` is a row the loop could "
        "not have produced and is deliberately NOT `failed`, which a database "
        "blip also produces.",
        ("outcome",),
    ),
    (
        "nora_summons_total",
        "Public Instagram summons handled, by outcome ("
        + " / ".join(SUMMONS_OUTCOMES)
        + ") and mode (" + " / ".join(SUMMONS_MODES) + "). staged in "
        "dry_run is the whole turn with nothing posted; staged in live is a "
        "reply waiting out the bridge's too_soon, retried by its flush alone. "
        "unresolved is a card whose post the bridge could not name. "
        "ambiguous is a write whose result is unknown and is never retried.",
        ("outcome", "mode"),
    ),
    (
        "nora_summons_follow_ups_total",
        "Public summons turns that ended on their own with prose and no "
        "message_send and were asked once, in the same conversation, whether to "
        "send it; by what that follow-up ended in ("
        + " / ".join(FOLLOW_UP_OUTCOMES)
        + ") and mode (" + " / ".join(SUMMONS_MODES) + "). replied is a reply "
        "held for the flush; silent is nothing held (the summons is silent); "
        "timed_out and failed are nothing held because the invocation timed "
        "out or raised during the follow-up.",
        ("outcome", "mode"),
    ),
    (
        "nora_summons_intake_total",
        "summons events from the instagram-bridge's SSE stream, by outcome ("
        + " / ".join(INTAKE_OUTCOMES)
        + "). queued reached the consumer; disabled arrived while "
        "[social.instagram.summons] is off and was dropped; malformed failed "
        "to parse (no row, no answer); overflow is an older queued card "
        "pushed out of the full inbox by a newer one.",
        ("outcome",),
    ),
    (
        "nora_stimulus_total",
        "Cognitive Graph stimuli claimed for reflection (one increment per stimulus), by kind ("
        + " / ".join(GRAPH_STIMULUS_KINDS) + ") and primary cue ("
        + " / ".join((*CUES, "none")) + ").",
        ("kind", "cue"),
    ),
    (
        "nora_cognition_wake_total",
        "Reflection wakes started, by reason (settled / strong_cue / batch / max_age / clock) "
        "mode (" + " / ".join(WAKE_MODES) + ") and trigger_rule, the source rule of "
        "`[cognition.wake.sources]` that started it, or `default`.",
        ("reason", "mode", "trigger_rule"),
    ),
    (
        "nora_cognition_wake_outcomes_total",
        "Completed reflection wakes by outcome (closed / error / cancelled / timeout / "
        "bound / room_busy / access_unread).",
        ("outcome",),
    ),
    (
        "nora_cognition_wake_brakes_total",
        "Reflection wakes deferred by an active brake "
        "(single_flight / concurrency / cooldown / backoff).",
        ("brake",),
    ),
    (
        "nora_cognition_wake_source_brakes_total",
        "Source groups ready to wake that their own rule held back, one per evaluation, by "
        "trigger_rule and brake (" + " / ".join(SOURCE_BRAKES) + ").",
        ("trigger_rule", "brake"),
    ),
    (
        "nora_cognition_pass_tokens_total",
        "Total tokens spent by reflection passes, by kind (wake / review / cognition). "
        "Absent when usage could not be read, never fabricated zero.",
        ("kind",),
    ),
    (
        "nora_cognition_review_total",
        "Reflection review passes by outcome (closed / failed / unavailable).",
        ("outcome",),
    ),
    (
        "nora_cognition_admission_total",
        "Cognitive Graph admission proposals by proposal kind and outcome "
        "(admitted / refused / unneeded / unavailable).",
        ("kind", "outcome"),
    ),
    (
        "nora_cognition_refused_total",
        "Cognitive Graph admission proposals refused, by proposal kind (verb) "
        "and refusal reason (rule).",
        ("verb", "rule"),
    ),
    (
        "nora_cognition_assembly_total",
        "Cognitive Graph pass context assemblies by pass_name and status "
        "(ok / partial, where something was not read / unavailable).",
        ("pass_name", "status"),
    ),
    (
        "nora_cognition_query_total",
        "Cognitive Graph scoped retrievals by status (ok, also where there is more than fits / "
        "nothing_found / partial, where something was not read / unavailable).",
        ("status",),
    ),
    (
        "nora_graph_observe_ticks_total",
        "Graph Observe stage executions by stage "
        "(graph_clock / condition_matcher / intention_verify / watch_poller) "
        "and outcome (ok / error).",
        ("stage", "outcome"),
    ),
)
