"""Metric names, labels and help text. Names are append-only because renaming splits
time series and silently breaks dashboards and alerts. Metrics owns recording."""

from __future__ import annotations

from typing import NamedTuple

from nora.domain.assess import DQ_CHECKS
from nora.domain.config_reload import RELOAD_OUTCOMES
from nora.domain.cues import CUES
from nora.domain.doctrine_check import CHECK_OUTCOMES
from nora.domain.lessons import LESSONS_OUTCOMES
from nora.domain.media import MEDIA_FETCH_CALLERS
from nora.domain.media_join import JOIN_PATHS
from nora.domain.memory_admission import GRAPH_PROJECTION_OUTCOMES
from nora.domain.memory_index import (
    EMBED_OUTCOMES,
    EMBEDDED_KINDS,
    NODE_KINDS,
    PROJECTION_OUTCOMES,
    SEARCH_STATUSES,
)
from nora.domain.otp import CHECK_OUTCOMES as OTP_CHECK_OUTCOMES
from nora.domain.otp import REQUEST_OUTCOMES as OTP_REQUEST_OUTCOMES
from nora.domain.platform_state import PLATFORM_STATES
from nora.domain.reasoning_strip import (
    PATHS_HELP,
    STRIP_OUTCOMES,
    WRITE_OUTCOMES,
)
from nora.domain.social_stream import (
    BACKFILL_ENDS,
    BACKFILL_ITEM_OUTCOMES,
    BYTE_DELETION_REASONS,
    CUSTODY_OUTCOMES,
    PERCEPTION_OUTCOMES,
    PERCEPTION_SOURCES,
    POLL_OUTCOMES,
    POLL_STAGES,
    SKIP_REASONS,
)
from nora.domain.speech_markup import FORMAT_OUTCOMES
from nora.domain.stimuli import (
    STIMULUS_KINDS,
    WAKE_MODES,
    WAKE_REASONS,
)
from nora.domain.subagent import SUBAGENT_OUTCOMES
from nora.domain.summons import (
    FOLLOW_UP_OUTCOMES,
    INTAKE_OUTCOMES,
    SUMMONS_MODES,
    SUMMONS_OUTCOMES,
)
from nora.domain.video import CLIP_KEEP_OUTCOMES, VIDEO_OUTCOMES

_DEFAULT_BUCKETS: tuple[float, ...] = (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30)


class _CounterSpec(NamedTuple):
    name: str
    help_text: str
    labelnames: tuple[str, ...] = ()


class _GaugeSpec(NamedTuple):
    name: str
    help_text: str
    labelnames: tuple[str, ...] = ()


# Derive help from the same path vocabulary the counter accepts.
_JOIN_PATHS = " / ".join(JOIN_PATHS)

#: DERIVED for `_JOIN_PATHS`' reason. The set comes from
#: `nora.domain.audience.SPEAKING_AUDIENCES`, which is what the call sites pass.
_STRIP_PATHS = PATHS_HELP

_WRITE_OUTCOMES = " / ".join(WRITE_OUTCOMES)


class _HistogramSpec(NamedTuple):
    name: str
    help_text: str
    buckets: tuple[float, ...] = _DEFAULT_BUCKETS
    # The prometheus histogram carries only the labels declared here;
    # `Metrics.observe` records `**labels` in its test-readback dict regardless, so
    # this field is what makes a labelled histogram real.
    labelnames: tuple[str, ...] = ()


# Separate platforms so a healthy transport cannot mask a stalled one.
_COUNTERS: tuple[_CounterSpec, ...] = (
    _CounterSpec(
        "nora_memory_graph_projection_total",
        "Graph projection skips: " + "/".join(GRAPH_PROJECTION_OUTCOMES),
        ("outcome",),
    ),

    # Alert on timestamp gauges because a rare counter can disappear after restart.
    _CounterSpec(
        "nora_oauth_refresh_failures_total",
        "OAuth refresh attempts that failed, by lane (xai / openai_codex) and "
        "reason (auth: the issuer refused the refresh token, a new login is "
        "needed; state_unwritable; down; rate_limited; cloudflare). Counts the "
        "keeper's attempts and live calls' alike.",
        ("lane", "reason"),
    ),
    _CounterSpec(
        "nora_oauth_keepalive_restarts_total",
        "Times a lane's OAuth keepalive loop raised and was restarted by its "
        "supervisor. Any increment is a bug; the traceback is in the log.",
        ("lane",),
    ),
    # Music liveness. `verdict` is the decided answer, not a raw state: ok |
    # wedged | ended | paused | unknown. `unknown` is its own value and must never be
    # read as healthy: it means nora could not reach the controller at all.
    _CounterSpec(
        "nora_music_liveness_total",
        "Music liveness polls, by decided verdict "
        "(ok|wedged|ended|paused|unknown). A wedged verdict means nora "
        "believes a track is playing and the controller is provably "
        "producing no sound; unknown means she could not read it.",
        ("guild_id", "verdict"),
    ),
    _CounterSpec(
        "nora_music_stream_failed_total",
        "Streams that failed after nora believed they were playing, by "
        "reason. Carries the controller's own reason string, plus the "
        "liveness-* reasons the watch raises itself.",
        ("guild_id", "reason"),
    ),
    _CounterSpec(
        "nora_messages_total",
        "Ambient messages ingested (edits included), by platform. Reactions "
        "and deletes/unsends are NOT counted here: they are Record items, "
        "not messages, and are counted on nora_ingest_outcomes_total "
        "(reaction_* / delete_*).",
        ("platform",),
    ),
    _CounterSpec(
        "nora_tags_total", "Tags detected and accepted for handling.", ("platform",),
    ),
    _CounterSpec("nora_tags_debounced_total", "Tags dropped by the debounce window."),
    _CounterSpec(
        "nora_tags_queued_total",
        "Tags placed in a conversation's FIFO queue behind an in-flight turn (R-29).",
    ),
    _CounterSpec(
        "nora_tags_dropped_total",
        "Tags dropped for a reason other than debounce (today: reason=\"queue_full\", "
        "a per-conversation queue at its flood bound).",
        ("reason",),
    ),
    _CounterSpec(
        "nora_replies_total", "Delivery attempts, by outcome status.", ("status", "platform"),
    ),
    _CounterSpec(
        "nora_errors_total",
        "Internal errors, by processing stage. The stage vocabulary is open — "
        "every call site names its own — but the stages a fail-soft block read "
        "raises are declared here by name, because they are the only way an "
        "operator can see a block go missing: the block is lost, never the "
        "turn, so absence is the only symptom and this series is the only "
        "tell. An operator asking WHICH half of the context went blind must "
        "not have to guess. An unavailable room profile lookup is counted with "
        "stage=\"room_list_culture\".",
        ("stage", "platform"),
    ),
    _CounterSpec(
        "nora_silent_failures_total",
        "Failures kept silent from the group, by reason and by which path was speaking "
        "(audience=\"tag\" | \"heartbeat\" | \"participation\" | \"proactive\" — a kind=proactive "
        "row's act turn, docs/design/cognition/loop.md — | \"summons\" — a public "
        "Instagram summons, whose reply is held and published by its own flush, never a room "
        "adapter — | \"participation-shadow\" — an operator review post — | "
        "\"one-time-code\" — a fixed sign-in message).",
        # Split shared delivery failures by audience to keep each alert's numerator
        # aligned with its traffic.
        ("reason", "platform", "audience"),
    ),
    _CounterSpec("nora_guard_vetoes_total", "ReplyGuard vetoes, by rule.", ("rule",)),
    # A `computer_events` append that failed. The tool still answers (the audit must not cost the
    # turn), so this counter is the only place a missing audit row shows up. Should be zero.
    _CounterSpec(
        "nora_computer_audit_failures_total",
        "computer_events audit writes that failed, by computer tool and stage "
        "(blob: a full input or output could not be put in the blob store, the "
        "row says so; row: the audit row itself was not appended; session: the "
        "call's computer session could not be continued or opened; lease: a "
        "lease's started row was not appended; export: a computer_export that "
        "reached its destination could not be recorded in computer_exports, so "
        "that link cannot be revised; media: a kept image could not be indexed in the "
        "media store, so it has no code). The tool call itself still answered.",
        ("tool", "stage"),
    ),
    # A `<computer>` block rendered from the database alone because the machine read missed its
    # budget (timeout) or the computer answered unavailable. The reply was not held for it.
    _CounterSpec(
        "nora_computer_context_machine_unread_total",
        "<computer> blocks rendered without the live machine state, by reason "
        "(timeout: past [computer.context] read_timeout_seconds; unavailable: "
        "the computer answered unavailable).",
        ("reason",),
    ),
    # Count runtime outcomes by operation so a working health check cannot mask
    # unavailable commands. Seeded at zero per (op, status) because increase() over a
    # series whose first sample is already 1 reads 0.
    _CounterSpec(
        "nora_computer_calls_total",
        "Calls to computerd by operation (run, read, write, edit, files, fetch, "
        "put, state) and the status computerd answered (ok, nothing_found, "
        "denied, unavailable). `unavailable` includes a call that got no answer "
        "at all; nora_computer_up says which.",
        ("op", "status"),
    ),
    _CounterSpec(
        "nora_computer_session_expiries_total",
        "Computer sessions the sweeper expired, by reason (idle, "
        "jobs_ended, running_past_limit: a job still running past "
        "max_running_days, flagged and not killed).",
        ("reason",),
    ),
    _CounterSpec(
        "nora_tool_call_log_writes_total",
        "ToolCallLog write attempts (R-48), by tool and outcome (ok / failed).",
        ("tool", "outcome"),
    ),
    _CounterSpec(
        "nora_leak_blocks_total", "Replies blocked by the doctrine/canary leak guard.",
    ),
    _CounterSpec(
        "nora_egress_blocks_total",
        "Replies blocked for carrying somebody's identifiers, by kind.",
        ("kind",),
    ),
    _CounterSpec("nora_doctrine_reload_failures_total", "Doctrine hot-reload failures."),
    # Each doctrine, Dreamer, config and deploy load is recorded so "what was in
    # force at T" is answerable. A failed write loses that load's row and nothing
    # else (the process runs on); this is how the gap shows.
    _CounterSpec(
        "nora_revision_record_failures_total",
        "Revision writes that failed (kind: deploy, config, doctrine, dreamer, roster, "
        "history_size); each is retried on the next 30s tick, a roster on its next read.",
        ("kind",),
    ),
    # Track Dreamer instructions separately because they can fail independently of
    # doctrine.
    _CounterSpec(
        "nora_dreamer_instruction_reload_failures_total",
        "Dreamer instruction (doctrine + objectives) hot-reload failures.",
    ),
    # Preserve the zero series for dashboards even though PostgreSQL cannot produce
    # SQLite busy errors.
    _CounterSpec(
        "nora_store_busy_total",
        "SQLite-era store-contention counter (frozen; MVCC cannot produce it).",
    ),
    # Unmapped senders are valid input. Count them separately so identity gaps remain
    # visible.
    _CounterSpec(
        "nora_unmapped_senders_total",
        "Ambient messages whose sender resolved to no person.",
        ("platform",),
    ),
    # Room denial precedes audit, whereas sender denial can leave a record. Keep the
    # two distinguishable.
    _CounterSpec(
        "nora_denied_conversations_total",
        "Ambient messages from a conversation absent from policy.toml.",
        ("platform",),
    ),
    # Ingest has no model trace, so counters must expose its terminal outcomes.
    _CounterSpec(
        "nora_ingest_outcomes_total",
        "Ambient messages by how the ingest ended (see IngestOutcome).",
        ("platform", "conversation_type", "outcome"),
    ),
    _CounterSpec(
        "nora_denied_senders_total",
        "Tags from a sender not allowed in that conversation.",
        ("platform",),
    ),
    _CounterSpec(
        "nora_adapter_restarts_total",
        "Adapter listen() loop restarts after a failure, by platform.",
        ("platform",),
    ),
    # Count backfill progress to expose a stalled adoption pass.
    _CounterSpec(
        "nora_lazy_adoptions_total",
        "Unattributed audit rows marked with their person by the startup backfill.",
        ("platform",),
    ),
    # Progress reactions are optional decoration. An authored reaction failure affects
    # the requested action.
    _CounterSpec(
        "nora_reactions_total",
        "Progress and authored reactions attempted, by lifecycle phase and outcome.",
        ("platform", "phase", "status"),
    ),
    _CounterSpec(
        "nora_tool_scope_violations_total",
        "A model-supplied tool argument disagreed with the scope the tool was "
        "bound to (e.g. transcript_read asked for a conversation_id other than the "
        "tagged one) and was ignored rather than honoured, by tool.",
        ("tool",),
    ),
    # Incomplete aliases can prevent recognition of Nora's own messages.
    _CounterSpec(
        "nora_identity_enrichment_degraded_total",
        "Nora's own-identity derivation fell back to fewer id forms than asked "
        "for, by platform and reason.",
        ("platform", "reason"),
    ),
    # An unreadable roster cannot justify an empty membership answer.
    _CounterSpec(
        "nora_room_lookups_total",
        "Room-scoped tool calls, by tool and how the tool answered. FIVE values, "
        "and two pairs of them are easy to conflate: "
        "`ok`; "
        "`not_found` — a NAME resolved to nobody in this room (member_search, "
        "location_read, place_list), and it deliberately cannot be told apart from "
        "«that person was never written down», because a behaviour difference "
        "would disclose membership (docs/design/agent/doctrine.md §3); "
        "`nothing_found` — a SEARCH over what was said matched nothing "
        "(graph_search). A different question from `not_found`, hence a "
        "different label; it was recorded as `ok` until 2026-08-11, which made "
        "hit-rate unreadable on the one series that would show her searching "
        "constantly and finding nothing; "
        "`ambiguous`; "
        "`withheld` — it FOUND things the egress guard will not let her repeat, "
        "which is emphatically not the same as finding nothing; "
        "`unavailable` — it could not be checked at all. "
        "NEVER sum `not_found`/`nothing_found` with `unavailable`: the first two "
        "are answers and the third is a failure to answer, and averaging them "
        "hides an outage inside a normal-looking miss rate. Worth alerting on: a "
        "sustained `unavailable` is a store or signal-cli rather than the model, "
        "and a climbing `withheld` is the DEC-30 shape — she is being asked "
        "things she can see and cannot say.",
        ("tool", "status"),
    ),
    # Capture the SDK stop reason because a budget cutoff can return without an
    # exception.
    _CounterSpec(
        "nora_llm_stop_reason_total",
        "How the agent loop terminated, by Strands stop_reason "
        "(end_turn / tool_use / limit_turns / limit_total_tokens / ...) and by "
        "which path was speaking (audience=\"tag\" | \"heartbeat\").",
        ("reason", "audience"),
    ),
    # Cover tools without dedicated metrics so failures cannot disappear from aggregate
    # reporting. Never a superset of nora_room_lookups_total, or every tool-volume sum doubles.
    _CounterSpec(
        "nora_tool_calls_total",
        "Native tool calls that have no counter of their own, by tool and how "
        "the tool answered (ok / not_found / nothing_found / unavailable / "
        "refused). The three room-scoped tools are counted by "
        "nora_room_lookups_total instead, never here.",
        ("tool", "status"),
    ),
    # Count unresolved mentions because the safe placeholder hides resolution failures.
    _CounterSpec(
        "nora_unmapped_mentions_total",
        "@-mentions rendered as an anonymous handle because the mentioned "
        "account resolved to no person.",
        ("platform",),
    ),
    # Partial delivery can increment success counters even when the rest of the reply
    # was cut off.
    _CounterSpec(
        "nora_partial_replies_total",
        "Tags that delivered at least one message and then stopped early, by "
        "why the turn ended (limit_turns / limit_total_tokens / "
        "limit_output_tokens / invocation_failed / pipeline_error).",
        ("reason", "platform"),
    ),
    # Count attachments before custody attempts so no input can be distinguished from
    # failed storage.
    _CounterSpec(
        "nora_media_attachments_total",
        "Attachments seen on ingested messages, by platform and the label they "
        "rendered as (image / cover image / sticker / voice note / video / audio / "
        "document / file).",
        ("platform", "label"),
    ),
    # Only stored bytes produce a handle. The message can survive a failed copy.
    _CounterSpec(
        "nora_media_custody_total",
        "Attachment byte-copies into Nora's own custody, by platform and "
        "outcome (stored / not_configured / no_id / not_found / unreachable / "
        "bad_payload / too_large / store_failed).",
        ("platform", "status"),    ),
    # The separate presence process publishes these on its own endpoint.
    _CounterSpec(
        "nora_presence_fixes_total",
        "Distinct location fixes written to presence_fixes, by circle and the "
        "wire_state the fix carried (live / stale). A change-recorder count: a "
        "still member does not increment it (docs/design/presence/README.md).",
        ("circle", "wire_state"),
    ),
    # Keep unavailable reads and fresh-token refusals separate from successful circle
    # reads.
    _CounterSpec(
        "nora_presence_reads_total",
        "Life360 circle reads, by circle and outcome "
        "(ok / unavailable / challenge / banned).",
        ("circle", "status"),
    ),
    # The saved-places refresh: at most hourly per circle, riding the member
    # cycle. Counted separately from `nora_presence_reads_total` so a places-only
    # breakage (endpoint moved, shape changed) is visible on its own.
    _CounterSpec(
        "nora_presence_place_reads_total",
        "Life360 saved-place reads, by circle and outcome "
        "(ok / unavailable / challenge / banned).",
        ("circle", "status"),
    ),
    # A member with sharing disabled produces no fix. Count that explicit state
    # independently of missing data.
    _CounterSpec(
        "nora_presence_member_states_total",
        "Members classified per collection cycle, by wire_state "
        "(live / stale / sharing_off / disconnected / no_fix / unavailable).",
        ("wire_state",),
    ),
    # Separate fresh-token rejection, unexpected response format and token endpoint
    # refusal because recovery differs.
    _CounterSpec(
        "nora_presence_auth_alarms_total",
        "Life360 auth/ban alarms from the client, by reason "
        "(banned / challenge / auth_403).",
        ("reason",),
    ),
    # Non-JSON responses and unexpectedly empty circles can expose upstream format
    # changes.
    _CounterSpec(
        "nora_presence_canary_total",
        "Presence collector canary trips, by reason (non_json / empty_circle).",
        ("reason",),
    ),
    # Count disclosure refusals at the point of use because the collector cannot see
    # the conversation audience.
    _CounterSpec(
        "nora_presence_disclosure_refusals_total",
        "whereis disclosures refused (R-21 fail-closed seam, "
        "docs/design/location/README.md). `reason` names WHICH of the three conditions "
        "fired so a refusal is diagnosable: `degraded` (roster unverifiable — answers "
        "`unavailable` rather than `refused`, R-27, but still counted here), `unnamed` (an account "
        "in the room maps to no person_id), `not_subset` (a mapped member is outside the circle "
        "and the room is not location-trusted).",
        ("reason",),
    ),
    # A recovered completed reply can reveal a provider ignoring required tool choice.
    _CounterSpec(
        "nora_recovered_replies_total",
        "Replies the model wrote as prose instead of calling message_send, "
        "recovered and delivered (DEC-93). Non-zero means the route is not "
        "honouring tool_choice=required.",
        ("platform",),
    ),
    # Separate partial prose at the token ceiling from recovery of a complete unsent
    # reply.
    _CounterSpec(
        "nora_salvaged_replies_total",
        "Partial replies cut off at max_tokens, salvaged and delivered "
        "(2026-09-03). Non-zero means the model hit its output ceiling "
        "mid-answer.",
        ("platform",),
    ),
    # Count each admitted turn once even without trace retention so retention loss
    # cannot skew outcomes.
    _CounterSpec(
        "nora_engagement_outcomes_total",
        "Every admitted tag, by how the turn ended (see TagTrace.VALID_OUTCOMES "
        "plus \"unattributed\"), and by audience. recovered vs message_send is "
        "DEC-93's tell: a rising recovered share means the route is not "
        "honouring tool_choice=required. `audience` was added before the "
        "participation occasion shipped (docs/design/cognition/loop.md): the "
        "series named only tag turns when it was created, and a participation "
        "outcome landing here unlabelled would be indistinguishable from one.",
        ("outcome", "audience"),
    ),
    # Track explicit location trust overrides independently of disclosure denials. The boot
    # pre-flight warns once only, so for an account that joins later this is the only signal.
    _CounterSpec(
        "nora_presence_disclosure_waived_total",
        "whereis disclosures that PASSED only because the conversation is "
        "location-trusted (DEC-79). `reason` names which guard was overridden: "
        "`unnamed` (the room holds account(s) resolving to no person_id). A "
        "non-zero value is not an error — it is the operator's standing decision "
        "being exercised — but a RISING one means the room gained people Nora "
        "cannot name. The count of unmapped accounts is on the log line, not a "
        "label, so cardinality stays fixed.",
        ("reason",),
    ),
    # The analytics process publishes its own rollup series.
    _CounterSpec(
        "nora_analytics_stays_total",
        "Stays written to presence_stays, by subject.",
        ("subject",),
    ),
    _CounterSpec(
        "nora_analytics_places_total",
        "Derived places upserted, by subject and kind (home/work).",
        ("subject", "kind"),
    ),
    # A rise is the tell that Life360's behaviour or the cadence changed; nothing
    # here should trend upward under a stable population.
    _CounterSpec(
        "nora_analytics_unlabeled_total",
        "Times a cluster resolved to unlabeled instead of home/work, or an "
        "existing place expired to unlabeled on a freshness recheck.",
        ("subject",),
    ),
    _CounterSpec(
        "nora_analytics_occupancy_bins_total",
        "Hour-of-week occupancy bins updated (Tier 3), by subject.",
        ("subject",),
    ),
    # A rise here is EXPECTED as the corpus grows. Unlike
    # nora_analytics_unlabeled_total, this is not a health signal; it is the anomaly
    # detector doing its job.
    _CounterSpec(
        "nora_analytics_anomalies_total",
        "Newly closed stays that are unusual against the subject's own history "
        "(duration/arrival/departure robust |z| above anomaly_z_threshold at "
        "that place, a never-visited place, or somewhere other than where the "
        "hour-of-week forecast put them), by subject and kind.",
        ("subject", "kind"),
    ),
    _CounterSpec(
        "nora_analytics_trips_total",
        "Trips written to presence_trips (Tier 5), by subject.",
        ("subject",),
    ),
    # Separate creation from attachment because repeated matches can inflate activity
    # without creating corridors.
    _CounterSpec(
        "nora_analytics_corridors_total",
        "Corridors touched by clustering (Tier 5), by subject and outcome "
        "(created = a brand-new corridor row; reconfirmed = an existing one "
        "gained samples).",
        ("subject", "outcome"),
    ),
    # Distinguish cached readings so successful lookups cannot mask an idle model.
    _CounterSpec(
        "nora_media_fetch_total",
        "media_fetch calls, by outcome (ok / nothing_found / ambiguous / "
        "refused / not_an_image / unavailable), whether the description was served "
        "from the content-hash cache (cached=true/false), and who asked "
        f"(caller={' / '.join(MEDIA_FETCH_CALLERS)}).",
        ("status", "cached", "caller"),
    ),
    # A person's alias can occur in a legitimate query. Count the overlap without
    # blocking it.
    _CounterSpec(
        "nora_search_alias_total",
        "Search queries containing a known person's name or alias, counted (not "
        "blocked) so the docs/design/location/README.md count-vs-block call can be revisited "
        "against real queries.",
    ),
    # Include policy changes and delivery failures invisible to the recipient.
    _CounterSpec(
        "nora_reminders_fired_total",
        "Reminders resolved by the heartbeat, by outcome: the fire path's own "
        "status; failed_policy (trust withdrawn between setting and firing); "
        "failed_error (the fire turn raised, or a crash left the row FIRING); "
        "and the fire-time screens' outcomes. A kind=proactive row adds silent "
        "(DONE, the act turn declined) and cancelled_note_retired / "
        "cancelled_note_moved (docs/design/cognition/loop.md).",
        ("outcome",),
    ),
    # A busy conversation leaves reminders pending. Deferral is neither a delivery nor
    # a failure.
    _CounterSpec(
        "nora_heartbeat_deferrals_total",
        "Fire turns the heartbeat deferred to a later tick because the "
        "conversation slot was held by a tag. One per deferred turn per tick, "
        "so a sustained rate means a group is starving its own reminders.",
    ),
    # Keep compute delivery separate from job execution because a completed job can
    # still fail to reach the room.
    _CounterSpec(
        "nora_compute_jobs_delivered_total",
        "Compute jobs (Nora Compute spec §4) resolved by the poller, by "
        "outcome: the fire path's own sent / failed_policy / failed_timeout; "
        "failed_error (the turn raised, or boot recovery resolved a row left "
        "FIRING by a crash or left PENDING by any restart, whose backend "
        "handle is in-memory and did not survive); and deferred (the "
        "conversation slot was held — the ONLY non-terminal value here, the "
        "row stays PENDING and the next tick tries again).",
        ("outcome",),
    ),
    _CounterSpec(
        "nora_subagent_jobs_total",
        "Sub-agent worker jobs (docs/design/subagents/README.md) by how they ended: done, "
        "cancelled, or failed for a reason (" + " / ".join(SUBAGENT_OUTCOMES[2:]) + "). The limit "
        "reasons are the loop's own bounds and timeout the wall clock; a rising rate "
        "of them is work that cannot finish inside its bounds (DEC-247, amended).",
        ("outcome",),
    ),
    _CounterSpec(
        "nora_video_jobs_total",
        "Video clips (`video_create`, docs/design/media/generation.md) by outcome: at create "
        + " / ".join(VIDEO_OUTCOMES[:3]) + "; how a started clip ended "
        + " / ".join(VIDEO_OUTCOMES[3:]) + ". A terminal outcome may count again when "
        "delivery is deferred by a held room and the next tick polls the same clip.",
        ("outcome",),
    ),
    _CounterSpec(
        "nora_video_clip_keep_total",
        "Finished video clips fetched from the provider's expiring link and kept in Nora's "
        "own storage, by outcome: " + " / ".join(CLIP_KEEP_OUTCOMES) + ". retry leaves the "
        "row pending for the next tick; too_large, not_mp4 and gave_up deliver the link "
        "instead of the clip; unstored still attaches the clip but it is not in the library.",
        ("outcome",),
    ),
    _CounterSpec(
        "nora_subagent_checkpoint_unwritten_total",
        "Sub-agent checkpoint updates that found no pending job row to write to "
        "(docs/design/subagents/README.md): the row is written after launch, so an early one is "
        "expected; the terminal write of the delivery still stores the final checkpoint.",
        (),
    ),
    # Compare drafts with fallback deliveries by budget cap. Empty drafts can indicate
    # an overly tight timeout.
    _CounterSpec(
        "nora_budget_drafts_total",
        "Turns cut off by an R-8 cap before a reply, where Nora made one more "
        "tool-less completion over the context she had already gathered rather "
        "than sending the canned apology (#110, operator 2026-09-06). "
        "`outcome` is drafted (an answer went to the room) or empty (the "
        "drafting call produced nothing and the canned line was delivered "
        "instead — a sustained rate here means the draft timeout is too "
        "tight). `reason` is the cap that fired.",
        ("outcome", "reason"),
    ),
    # A generated draft can still fail delivery. Count what reached the room
    # separately.
    _CounterSpec(
        "nora_budget_drafts_delivered_total",
        "Budget-cut-off turns where a drafted answer (#110) actually reached "
        "the room, as opposed to being produced and then refused by the "
        "delivery guards. Read against nora_budget_drafts_total{drafted}: a "
        "gap between them is the guards screening drafts, not the drafting "
        "failing. `reason` is the cap that fired.",
        ("reason",),
    ),
    _CounterSpec(
        "nora_loop_exhausted_fallbacks_total",
        "Turns where the agent loop was cut off by an R-8 cap before the model "
        "sent a reply, and Nora delivered the never-silent fallback line instead "
        "of going silent (operator 2026-08-09). `reason` is the stop cap that "
        "fired (limit_total_tokens/limit_turns/limit_output_tokens) — a sustained "
        "rate on one reason is the model flailing into that cap, the tell to "
        "revisit budgets or the query shape. (A timeout/llm_error is NOT covered "
        "here — that stays a silent_failure; see the pipeline's `if not ok`.)",
        ("reason",),
    ),
    # The failures look identical in the group (an untagged message) but need different fixes.
    _CounterSpec(
        "nora_outbound_mentions_total",
        "@-mentions Nora wrote in a reply, by outcome: sent; unresolved (no "
        "usable id in identity.toml); not_in_room (not a member of this "
        "conversation); roster_unavailable (the membership list could not be "
        "read, so nothing was tagged); ambiguous (two people answer to the "
        "handle).",
        ("outcome",),
    ),
    # unavailable is the designed plain-message degradation; blocked is an egress-screen drop
    # and should stay near 0. A message with no link counts nothing.
    _CounterSpec(
        "nora_link_previews_total",
        "Outbound link-preview cards, by outcome: attached; unavailable (the "
        "fetch yielded no usable card, so the message went out plain); blocked "
        "(the fetched title/description carried an identifier, R-18).",
        ("outcome",),
    ),
    # Count restored links separately to show when the model omits references supplied
    # by tools.
    _CounterSpec(
        "nora_reply_links_carried_total",
        "Replies that left with a link the model had dropped, by outcome: "
        "appended (a place the reply named had a minted maps link the text did "
        "not carry), document_added (a document was published this turn and its "
        "link was added), stripped (the reply carried a link to one of our "
        "documents that no tool had handed her), media_attached (a message reached "
        "the room carrying media code attached for the turn: a finished video clip).",
        ("outcome",),
    ),
    # `sent` is the only outcome where the person told «I'm working on it» heard back.
    _CounterSpec(
        "nora_compute_lost_told_total",
        "Lost-compute-job notices by outcome: sent / busy / failed_* .",
        ("outcome",),
    ),
    # other_unit and not_allowed_there are attempts past a trust boundary; unknown_room is a guess.
    _CounterSpec(
        "nora_relay_total",
        "Cross-room relays by outcome: ok / empty / unmapped / unknown_room / "
        "ambiguous_room / unknown_source / same_room / other_unit / "
        "not_allowed_there / egress_blocked / no_adapter / failed.",
        ("outcome",),
    ),
    # Separate sticker cache hits from fresh interpretation to expose ineffective
    # deduplication.
    _CounterSpec(
        "nora_sticker_descriptions_total",
        "Sticker-branch CUSTODY outcomes in the media stage, by platform, "
        "status (ok = the bytes are held / the StickerOutcome reason), and "
        "which ladder level answered — level=identity/content/none. Since "
        "issue #116 the description itself is nora_media_comprehension_total's; "
        "this series is the identity ladder's hit rate.",
        ("platform", "status", "level"),
    ),
    # One comprehension pass produces all three fields. A successful empty read differs
    # from an unavailable interpreter.
    _CounterSpec(
        "nora_media_join_total",
        "Media join outcomes, by path and R-27 status (ok / nothing_found / "
        f"unavailable) with the reason that produced it (store / error). "
        f"Paths: {_JOIN_PATHS}.",
        ("path", "status", "reason"),
    ),
    _CounterSpec(
        "nora_media_comprehension_total",
        "Spawned media comprehension outcomes, by platform, media label, "
        "R-27 status (ok / nothing_found / unavailable) and the reason that "
        "produced it.",
        ("platform", "label", "status", "reason"),
    ),
    # Count voice transcription independently because stored bytes do not guarantee
    # usable text.
    _CounterSpec(
        "nora_speech_transcriptions_total",
        "Voice-note transcription outcomes in the media custody stage, by "
        "platform and status (ok / error / timeout / unsupported / empty).",
        ("platform", "status"),
    ),
    # The scoped grant failed to resolve a policy room. Count each build even
    # after the log has reported that session and room combination once.
    _CounterSpec(
        "nora_dream_home_room_missing_total",
        "Dreamer tool builds whose scoped grant could not resolve a policy room.",
        ("adaptor", "unit"),
    ),
    # Count screening refusals without exposing sensitive proposal text.
    _CounterSpec(
        "nora_dream_screened_total",
        "Items dropped by the persistence screen, by source and reason "
        "(identifier or coordinate).",
        ("adaptor", "reason"),
    ),
    # Strands raises nothing and logs nothing when a budget cap binds; the
    # `AgentResult.stop_reason` string is the only channel, so a runaway loop
    # spending its full ceiling every tick is invisible without this.
    _CounterSpec(
        "nora_dream_stop_reason_total",
        "How a Dreamer loop ended, by adaptor: end_turn, limit_turns, "
        "limit_total_tokens, limit_output_tokens, timeout.",
        ("adaptor", "reason"),
    ),
    _CounterSpec(
        "nora_dream_guard_vetoes_total",
        "Tool calls refused by DreamGuard, by adaptor and rule: R-7 is an "
        "ungranted tool, tool-budget is a per-tool call ceiling, and R-99 is "
        "an undeclared argument.",
        ("adaptor", "rule"),
    ),
    _CounterSpec(
        "nora_tagtrace_truncations_total",
        "TagTrace content dropped or cut before retention, by reason.",
        ("what",),
    ),
    # Compare retained writes to the tag latency observation count because each turn
    # contributes one sample.
    _CounterSpec(
        "nora_tagtrace_writes_total",
        "TagTrace rows handed to the retention store, by turn outcome. The "
        "denominator is nora_tag_latency_seconds_count (one per admitted "
        "tag); the expected ratio is 1.0.",
        ("outcome",),
    ),
    # Include debriefs that leave standing unchanged so write counts cannot hide
    # refusals.
    _CounterSpec(
        "nora_debrief_total",
        "Debrief folds by disposition: written, refused_overflow, screened, "
        "malformed, unavailable, timeout, cancelled, error.",
        ("outcome",),
    ),
    # Track reads of prior standing because a successful fold write alone cannot
    # establish continuity.
    _CounterSpec(
        "nora_debrief_prior_total",
        "Debrief folds by whether the current Standing was read first "
        "(prior=read|absent). A sustained absent rate is a defect.",
        ("prior",),
    ),
    _CounterSpec(
        "nora_debrief_clips_total",
        "Blocks the debrief render cut at its bound before the fold saw "
        "them, by which kind of block (reasoning = her own narration / "
        "thinking / tool_call / tool_result).",
        ("block",),
    ),
    # Omit retired Standing series because constant zeros suggest live counters.
    # Occasional consolidation is expected when capacity binds. Persistent pressure can
    # signal insufficient headroom.
    _CounterSpec(
        "nora_standing_overflow_refusals_total",
        "Standing writes refused for exceeding [standing] max_chars, by "
        "stage: first (the model was asked to consolidate) or final (nothing "
        "was written and the prior position stands). (stage=rollup, the "
        "event-path fold's, was retired 2026-10-03, DEC-277.)",
        ("stage",),
    ),
    # A dropped item never reaches `screen` and is never a candidate for the
    # overflow refusal below.
    _CounterSpec(
        "nora_standing_working_set_unsourced_dropped_total",
        "Working-set items the fold's write path dropped because their "
        "`source` did not name a step this turn's <steps> actually showed, "
        "EXACTLY (a carried-forward item, unchanged from its prior, is not "
        "re-checked). A rising series says the objective or the model is "
        "naming sources that are not exact tool names — a description or a "
        "paraphrase, not the tool itself.",
    ),
    _CounterSpec(
        "nora_standing_working_set_expired_dropped_total",
        "Working-set items the fold's write path dropped because they were "
        "a carry-forward past [standing]'s working-set TTL — the model "
        "re-stated an item whose found_at is too old to keep, and the write "
        "path refused it deterministically rather than writing it back and "
        "resetting nothing. Distinct from the read-time TTL filter on "
        "finding entries in the `standing` view: this is the same rule "
        "enforced where the row is WRITTEN, not just where it is read.",
    ),
    _CounterSpec(
        "nora_standing_working_set_overflow_refusals_total",
        "Working-set writes refused for exceeding [standing] "
        "working_set_max_items or working_set_max_chars. The whole new set "
        "is refused and the PRIOR working set is kept — never a silent "
        "truncation, no consolidate retry (unlike the body's own overflow).",
    ),
    # Count only reads that actually hit the limit. Source labels come from the domain
    # vocabulary.
    _CounterSpec(
        "nora_bound_truncated_total",
        "Bounded reads where the limit actually bit — one per truncated read, "
        "by site. A read that returned exactly `limit` rows and a read that "
        "stopped at `limit` with more behind it are otherwise identical, and "
        "the second is `unavailable` wearing `nothing_found`'s face. Sites are "
        "named for where the bound is APPLIED (`store.method`), never for the "
        "caller; the vocabulary is `nora.domain.bounds.BoundSite`.",
        ("site",),
    ),
    # A voluntary decline is a healthy participation outcome and must stay outside the
    # required-delivery failure budget.
    _CounterSpec(
        "nora_participation_silence_total",
        "Participation determinations that concluded 'say nothing' (the "
        "healthy default — docs/design/cognition/loop.md), by platform. "
        "Budget-cut turns are NOT here; those are silent failures.",
        ("platform",),
    ),
    _CounterSpec(
        "nora_participation_spoke_total",
        "Participation determinations that concluded 'speak' and delivered, "
        "by platform. Read against nora_participation_silence_total: the "
        "ratio is how often the occasion finds grounded value.",
        ("platform",),
    ),
    _CounterSpec(
        "nora_proactive_silence_total",
        "Proactive act turns that reread the room and declined their earlier intention, "
        "by platform. Budget-cut turns count as failures.",
        ("platform",),
    ),
    _CounterSpec(
        "nora_proactive_spoke_total",
        "Proactive act turns that spoke and delivered, by platform.", ("platform",),
    ),
    _CounterSpec(
        "nora_proactive_stimulus_parked_total",
        "Due intention occurrences parked after repeated unavailable delivery rechecks.",
        (),
    ),
    _CounterSpec("nora_wake_stimulus_parked_total",
                 "Reflection stimuli parked after repeated counted failures.", ()),
    # Count only tag turns that reached sending with a reaction picker available.
    _CounterSpec(
        "nora_reaction_total",
        "Reaction-picker outcomes on a tag turn's first reply: with, alone "
        "(a GIF judged, picked AND downloaded), none, truncated, bad_query, "
        "no_candidates, no_pick, no_bytes, no_instruction, timeout, error. "
        "Every outcome but with/alone sends her words unchanged.",
        ("outcome",),
    ),
    # Share the formatter's outcome vocabulary so help stays aligned with emitted
    # labels.
    _CounterSpec(
        "nora_speech_format_total",
        "Speech-formatter outcomes on a spoken reply: "
        + " / ".join(FORMAT_OUTCOMES)
        + ". Only `formatted` speaks the model's text; every other outcome "
        "speaks her reply normalised, and none drops it.",
        ("outcome",),
    ),
    # The Lessons session: one per unit, by what it did; `decayed` is code
    # retiring a lesson at its horizon.
    _CounterSpec(
        "nora_lessons_session_total",
        "Lesson writes by outcome ("
        + " / ".join(sorted(LESSONS_OUTCOMES)) + "). written / retired count "
        "lesson_write / lesson_retire calls that landed in a live Cognition "
        "session; decayed a lesson retired by code at its horizon.",
        ("outcome",),
    ),
    # The doctrine check and the tension rows it writes. An `error` refused the
    # lesson and wrote nothing.
    _CounterSpec(
        "nora_doctrine_check_total",
        "Doctrine checks of a lesson by outcome (" + " / ".join(sorted(CHECK_OUTCOMES))
        + "). conflict wrote a tension row; error refused the lesson and wrote "
        "nothing (an instrument error is never a pass).",
        ("outcome",),
    ),
    # OmniRoute Chat Completions can drop reasoningContent mid-loop without raising, so
    # successful completion cannot establish preservation.
    _CounterSpec(
        "nora_reasoning_strip_total",
        "CONTINUATION model calls (a call after the first of a turn — the only "
        "calls the Chat Completions transport can strip reasoning from), by "
        f"path ({_STRIP_PATHS}) and outcome ({' / '.join(STRIP_OUTCOMES)}). "
        "Both outcomes are recorded so that an absent series means NO "
        "OBSERVATION and never a zero. Resets on every restart — "
        "reasoning_strip_log in Postgres is the durable record (issue #325, "
        "ADR 0013).",
        ("path", "outcome"),
    ),
    _CounterSpec(
        "nora_reasoning_strip_writes_total",
        f"reasoning_strip_log row writes, by outcome ({_WRITE_OUTCOMES}). A "
        "failed write never costs the turn, so this is the only place the "
        "record going blind is visible; `impossible` is a row the loop could "
        "not have produced and is deliberately NOT `failed`, which a database "
        "blip also produces.",
        ("outcome",),
    ),
    # The public Instagram summons (`nora.app.summons`). Both label vocabularies
    # are DERIVED from `nora.domain.summons`, which is what the increments pass.
    _CounterSpec(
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
    _CounterSpec(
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
    _CounterSpec(
        "nora_summons_intake_total",
        "summons events from the instagram-bridge's SSE stream, by outcome ("
        + " / ".join(INTAKE_OUTCOMES)
        + "). queued reached the consumer; disabled arrived while "
        "[social.instagram.summons] is off and was dropped; malformed failed "
        "to parse (no row, no answer); overflow is an older queued card "
        "pushed out of the full inbox by a newer one.",
        ("outcome",),
    ),
    # Derive stimulus and wake labels from their domain vocabularies.
    _CounterSpec(
        "nora_stimulus_total",
        "Stimuli appended to a unit's stimulus table, by kind ("
        + " / ".join(STIMULUS_KINDS)
        + ") and cue ("
        + " / ".join((*CUES, "none"))
        + "). ONE INCREMENT PER (stimulus, cue): a stimulus carrying two cues "
        "counts twice, one carrying none counts once under cue=none, so the "
        "sum over cue is not the stimulus count. A person's item raises one "
        "(kind=message); a daily floor raises one (kind=time); Nora's own "
        "items raise none.",
        ("kind", "cue"),
    ),
    _CounterSpec(
        "nora_cognition_wake_total",
        "Wakes the evaluator recorded, by reason ("
        + " / ".join(WAKE_REASONS)
        + ") and mode ("
        + " / ".join(WAKE_MODES)
        + "). mode is live: a wake starts a Cognition session, recorded with "
        "its reason and stimulus range in cognition_wake.",
        ("reason", "mode"),
    ),
    # The session's own outcomes. None of the four carries a room, a person, a
    # unit or any text as a label: each label is a closed vocabulary the code
    # owns.
    _CounterSpec(
        "nora_cognition_refused_total",
        "Cognition verb calls the code refused (or could not check: an "
        "`unavailable_<reason>` rule), by verb and by the rule that refused it. "
        "The rule is the refusal reason the model was told, a code constant "
        "(`stale_base`, `duplicate_title`, `pending_ceiling`, `past`, `daily_cap` "
        "of a self-wake, a note-body rule, ...). A note head that moved reads to the "
        "model as `unavailable` and counts as `unavailable_stale_head`. "
        "Counted at the verb, so an early return cannot refuse unseen.",
        ("verb", "rule"),
    ),
    _CounterSpec(
        "nora_cognition_unit_tokens_total",
        "Tokens a Cognition session spent over its whole loop (the model's "
        "accumulated usage), by what the unit's agenda was made of: one item "
        "kind (message / time / rollup / self / social / play), or `mixed` when "
        "it held several. NOT by unit, room or person. A session whose runner "
        "could not read its usage adds nothing, so the series is absent for it "
        "rather than zero.",
        ("unit_kind",),
    ),
    # Count failures once per check and run so a large result set cannot dominate
    # alerts.
    _CounterSpec(
        "nora_dq_failures_total",
        "Nightly data-quality check runs (nora.app.assess_run) whose check "
        "came back status=fail, by check ("
        + " / ".join(DQ_CHECKS)
        + "). status=not_applicable (the tier the check reads has not "
        "shipped yet) never increments this, and neither does status=error "
        "(nora_dq_errors_total is that series) — a check that never reached "
        "a verdict is not the same fact as one that reached a verdict and "
        "found a violation.",
        ("check",),
    ),
    # An exception leaves the check unresolved. Track it separately from an observed
    # data defect.
    _CounterSpec(
        "nora_dq_errors_total",
        "Nightly data-quality check runs (nora.app.assess_run) whose check "
        "raised instead of returning a verdict, by check ("
        + " / ".join(DQ_CHECKS)
        + "). Distinct from nora_dq_failures_total on purpose: this is a "
        "check that never finished, not one that finished and found a "
        "violation.",
        ("check",),
    ),
    # One-time codes (`nora.app.otp`). The API answers every request the same
    # way, so these are where "sent", "nobody by that name" and "rate limited" can be
    # told apart.
    _CounterSpec(
        "nora_otp_requests_total",
        "Requests for a one-time code, by platform and outcome ("
        + " / ".join(OTP_REQUEST_OUTCOMES) + ").",
        ("platform", "outcome"),
    ),
    _CounterSpec(
        "nora_otp_checks_total",
        "Checks of a one-time code, by outcome (" + " / ".join(OTP_CHECK_OUTCOMES) + ").",
        ("outcome",),
    ),
    # A rejected shared refresh token can disable all Google integrations
    # simultaneously.
    _CounterSpec(
        "nora_google_invalid_grant_total",
        "Refreshes of Nora's one Google refresh token refused as invalid_grant "
        "(the sign-in is revoked or expired: run scripts/google_auth.py again).",
        (),
    ),
    # A queued projection is recoverable. Losing the queue write leaves no automatic
    # retry. ok is counted too, so a queued rate has a denominator.
    _CounterSpec(
        "nora_memory_projection_total",
        "Memory index projections made by store writes, by node kind ("
        + " / ".join(NODE_KINDS) + ") and outcome ("
        + " / ".join(PROJECTION_OUTCOMES) + "). queued = failed in the "
        "store's transaction and put on memory_projection_queue, the store "
        "write kept; lost = the queue write failed too.",
        ("kind", "outcome"),
    ),
    # The memory index's read (`nora.agent.graph_search`): one per search, by
    # the status the caller was given. `partial` is an answer from an index still
    # being rebuilt or with sources waiting on its queue; `unavailable` an error.
    _CounterSpec(
        "nora_graph_search_total",
        "Memory index searches, by status (" + " / ".join(SEARCH_STATUSES) + "). "
        "partial = the index is not complete, its projection queue is not "
        "empty, the seeds fell back to lexical (no embedder, or it failed), or "
        "nodes in scope have waited past a few worker ticks for a vector of the "
        "current model (a backlog); unavailable = the "
        "search failed (fail closed).",
        ("status",),
    ),
    # The memory index's embedding worker (`nora.infra.sql.memory_embed`): one
    # per node it tried. `ok` is counted, so a failure rate has a denominator.
    _CounterSpec(
        "nora_memory_embed_total",
        "Memory index nodes the embedding worker tried, by outcome ("
        + " / ".join(EMBED_OUTCOMES) + "). unavailable = the embedder or the "
        "blob store did not answer (the tick stops); rejected = the input was "
        "refused or would not decode; empty = nothing to embed; error = any "
        "other failure of that node. Every failure backs the node off; "
        "given_up is counted in addition when a failure of the input itself "
        "(rejected, empty, error) was the node's last allowed attempt; an "
        "unavailable attempt never gives a node up.",
        ("outcome",),
    ),
    # Only count short HNSW results when the scope contains enough vectors to supply
    # more.
    _CounterSpec(
        "nora_memory_dense_short_total",
        "Memory index searches whose dense seed returned fewer nodes than it "
        "asked for while the search's scope held more vectors than it returned: "
        "the HNSW scan stopped at hnsw.max_scan_tuples first.",
        (),
    ),
    # The embedding worker's texts cut to fit the embedder's micro-batch:
    # counted in addition to `ok`, by node kind, so a rise says which kind needs
    # chunking. Bounded: the embedded kinds only.
    _CounterSpec(
        "nora_memory_embed_truncated_total",
        "Memory index texts embedded from their head only, cut to fit the "
        "embedder's micro-batch, by node kind (" + " / ".join(EMBEDDED_KINDS) + "). "
        "Counted in addition to nora_memory_embed_total{outcome=ok}; the "
        "trigger for chunking long nodes.",
        ("kind",),
    ),
    # The social stream's poller (docs/design/cognition/loop.md).
    # Every vocabulary is DERIVED from `nora.domain.social_stream`. No person,
    # account or item is a label.
    _CounterSpec(
        "nora_social_polls_total",
        "Social stream probes and reads, one per social_poll row, by network, "
        "stage (" + " / ".join(POLL_STAGES) + ") and outcome ("
        + " / ".join(POLL_OUTCOMES) + ").",
        ("network", "stage", "outcome"),
    ),
    _CounterSpec(
        "nora_social_upstream_calls_total",
        "Upstream calls the social poller spent against the login's hourly budget, "
        "by network and stage: a probe counts its source's probe cost, a read one.",
        ("network", "stage"),
    ),
    _CounterSpec(
        "nora_social_poll_skipped_total",
        "Social poller ticks that stopped before every due member was probed, by "
        "network and reason (" + " / ".join(SKIP_REASONS) + ").",
        ("network", "reason"),
    ),
    # The back-fill of past posts and reels (22 §7). Its pages are
    # nora_social_polls_total{stage="backfill"}.
    _CounterSpec(
        "nora_social_backfill_items_total",
        "Items on back-fill pages, by network and outcome ("
        + " / ".join(BACKFILL_ITEM_OUTCOMES) + "): past_limit is older than "
        "backfill_max_days or past backfill_max_items, and is not recorded.",
        ("network", "outcome"),
    ),
    _CounterSpec(
        "nora_social_backfill_ended_total",
        "Members whose back-fill ended, by network and reason ("
        + " / ".join(BACKFILL_ENDS) + ").",
        ("network", "reason"),
    ),
    # A post's or reel's counts (22 §5): rows appended where they moved.
    _CounterSpec(
        "nora_social_counts_recorded_total",
        "social_item_count rows appended, by network: one per listed item whose "
        "likes, comments, reposts or hidden-likes switch differ from its latest "
        "row, on any list, back-fill, re-walk or recount page.",
        ("network",),
    ),
    _CounterSpec(
        "nora_social_custody_total",
        "Media items of newly recorded social items, by network and what became "
        "of their bytes (" + " / ".join(CUSTODY_OUTCOMES) + "). Only stored "
        "names bytes in custody.",
        ("network", "outcome"),
    ),
    # A story frame's bytes deleted at their bound (22 §5,
    # `nora.app.social_expiry`), one per content address tombstoned.
    _CounterSpec(
        "nora_social_story_bytes_deleted_total",
        "Story frame media deleted at their bound, one per content address "
        "tombstoned, by reason (" + " / ".join(BYTE_DELETION_REASONS) + "): embedded "
        "went story_media_keep_days after expiry once perceived and embedded, "
        "hard_limit at story_media_keep_max_days whatever existed.",
        ("reason",),
    ),
    _CounterSpec(
        "nora_social_story_unembedded_total",
        "Story frames whose bytes went at the hard limit with no embedding: they "
        "stay unembedded for good. Counted, not an error.",
        (),
    ),
    _CounterSpec(
        "nora_perception_total",
        "Items whose media a perception pass took up, by source ("
        + " / ".join(PERCEPTION_SOURCES) + ") and outcome ("
        + " / ".join(PERCEPTION_OUTCOMES) + "). capped is an item left "
        "unperceived because a unit's daily cap was spent; it is tried again "
        "on a later day, as is unavailable. failed is never read again (a "
        "permanent reason, or its third failed read).",
        ("source", "outcome"),
    ),
    # Retired message-reading counters stay declared at zero (append-only contract).
    _CounterSpec(
        "nora_message_reading_calls_total",
        "Retired message-reading counter; frozen at zero.",
    ),
    _CounterSpec(
        "nora_message_reading_input_tokens_total",
        "Retired message-reading counter; frozen at zero.",
    ),
    _CounterSpec(
        "nora_message_reading_output_tokens_total",
        "Retired message-reading counter; frozen at zero.",
    ),
    _CounterSpec(
        "nora_message_reading_failures_total",
        "Retired message-reading counter; frozen at zero.",
    ),
    _CounterSpec(
        "nora_message_reading_claims_written_total",
        "Retired message-reading counter; frozen at zero.",
    ),
    _CounterSpec(
        "nora_message_reading_usage_missing_total",
        "Retired message-reading counter; frozen at zero.",
    ),
    _CounterSpec(
        "nora_config_reloads_total",
        "Identity/policy reloads by outcome: " + ", ".join(RELOAD_OUTCOMES),
        ("file", "outcome"),
    ),
    # Keep bridge labels within the platform's closed vocabularies.
    _CounterSpec(
        "nora_bridge_queue_events_total",
        "Bridge queue lifecycle transitions, one per allowlisted JSON line. "
        "`event` is the telemetry.LifecycleEvent vocabulary.",
        ("platform", "event"),
    ),
    _CounterSpec(
        "nora_bridge_work_attempts_total",
        "Bridge work attempts by terminal/non-terminal result. `outcome` is "
        "the telemetry.WorkOutcome vocabulary (bridge_work.state minus the "
        "non-results pending/running).",
        ("platform", "kind", "outcome"),
    ),
    _CounterSpec(
        "nora_bridge_actions_total",
        "Bridge outbound actions counted at the DURABLE bridge_action result "
        "boundary, never at HTTP acceptance. `outcome` is the "
        "telemetry.ActionOutcome vocabulary.",
        ("platform", "op", "outcome"),
    ),
    _CounterSpec(
        "nora_bridge_inspections_total",
        "Bridge queue inspections that RAN, by R-27 result. `result` is the "
        "telemetry.InspectionResult vocabulary — `unavailable` here means "
        "the read failed, and every gauge above is then ABSENT rather than "
        "a fabricated zero.",
        ("platform", "result"),
    ),
)

_GAUGES: tuple[_GaugeSpec, ...] = (
    # Restore timestamps at registration so restarts preserve alert state. Omit lanes
    # without keepalive.
    _GaugeSpec(
        "nora_oauth_last_refresh_timestamp_seconds",
        "Unix time of the lane's last SUCCESSFUL token refresh (0: none under "
        "the current login). `time() - this` past twice the interval means the "
        "keepalive is not keeping the login alive.",
        ("lane",),
    ),
    _GaugeSpec(
        "nora_oauth_access_expiry_timestamp_seconds",
        "Unix time the lane's current access token expires (0: unknown).",
        ("lane",),
    ),
    _GaugeSpec(
        "nora_oauth_refresh_interval_seconds",
        "The lane's configured keepalive interval: the longest it goes without "
        "a refresh. The staleness alert compares against twice this.",
        ("lane",),
    ),
    _GaugeSpec(
        "nora_oauth_refresh_refused",
        "1 when the lane's last refresh failed for a reason no retry fixes (the "
        "issuer refused the refresh token, or the state file is unwritable); 0 "
        "after a success or at registration.",
        ("lane",),
    ),
    _GaugeSpec(
        "nora_music_expected_playing",
        "1 when nora believes a track is currently playing for the guild.",
        ("guild_id",),
    ),
    _GaugeSpec(
        "nora_music_controller_playing",
        "1 when the audio controller reports audio actually moving for the "
        "guild (status playing, position advancing, not autopaused). 0 when "
        "it reports otherwise. ABSENT, never 0, when nora could not read it "
        "— a gauge that cannot be measured must not assert a value.",
        ("guild_id",),
    ),
    _GaugeSpec("nora_last_event_age_seconds", "Seconds since the last ingest event."),
    # Publish per-platform values separately to preserve the unlabelled aggregate
    # series.
    _GaugeSpec(
        "nora_row_history_rows",
        "Versions held in row_history, per covered table (hourly).",
        ("table",),
    ),
    _GaugeSpec(
        "nora_row_history_bytes",
        "Bytes of row_history rows, per covered table (hourly).",
        ("table",),
    ),
    _GaugeSpec(
        "nora_adapter_last_event_age_seconds",
        "Seconds since the last ingest event, per platform.",
        ("platform",),
    ),
    # A zero failure counter cannot establish that enrichment ran.
    _GaugeSpec(
        "nora_identity_aliases",
        "Distinct id forms Nora recognises as her own, by platform. 1 means "
        "enrichment produced nothing beyond the configured primary.",
        ("platform",),
    ),
    # Set after each successful collection, so a collector that is up but not collecting
    # shows a climbing age. A collector that is gone is not detected here.
    _GaugeSpec(
        "nora_presence_last_collection_age_seconds",
        "Seconds since this circle's last SUCCESSFUL collection. Climbing means "
        "the daemon is up but not collecting.",
        ("circle",),
    ),
    # The climbing-age liveness shape of `nora_presence_last_collection_age_seconds`,
    # applied to the rollup: set after every successful run_once, so a stalled daemon
    # shows a climbing age rather than a frozen derivation count.
    _GaugeSpec(
        "nora_analytics_rollup_age_seconds",
        "Seconds since this subject's last successful analytics rollup run. "
        "Climbing means the daemon is up but not deriving.",
        ("subject",),
    ),
    # Signal membership must be a subset of the Life360 circle for disclosure by
    # construction.
    _GaugeSpec(
        "nora_presence_circle_subset_ok",
        "1 when the conversation's people are a subset of the circle (R-21 holds "
        "by construction), 0 the day someone outside the circle is in the group. "
        "Labelled by CONVERSATION as well as circle: the pre-flight checks every "
        "allowlisted room, so a circle-only series was last-writer-wins across "
        "them — a failing room could be overwritten by a passing one and the "
        "alarm silently lost.",
        ("circle", "platform", "conversation"),
    ),
    # Omit unpublished pending counts because the default zero would imply a known
    # empty backlog. Liveness is computed at scrape time, never written from inside the
    # loop it measures, so a stopped loop shows a climbing age.
    _GaugeSpec(
        "nora_heartbeat_last_tick_age_seconds",
        "Seconds since the heartbeat's last completed tick, computed at scrape "
        "time. Climbing past a few ticks means the loop has stopped.",
    ),
    _GaugeSpec(
        "nora_note_index_entries",
        "Standing notes rendered into <notes> for a unit on the last tag "
        "it handled. Absent when [notes] is off; 0 means the notebook is "
        "wired and empty.",
        ("unit",),
    ),
    # 1 once a summons write came back `writes_blocked`: Instagram answered a
    # comment with an action block and the bridge latched writes off until an
    # operator clears it. 0 after a write publishes. ABSENT before any write.
    _GaugeSpec(
        "nora_summons_writes_blocked",
        "1 when the last public summons write was refused writes_blocked "
        "(the bridge latched comment writes off after an action block; an "
        "operator must clear it), 0 after a write published.",
    ),
    _GaugeSpec(
        "nora_stimulus_pending_age_seconds",
        "Age of a unit's oldest pending stimulus that could wake it (a reply "
        "to Nora inside reply_quiet_seconds does not count), set by the wake "
        "evaluator each tick; 0 when nothing is pending "
        "(docs/design/cognition/loop.md). ABSENT until the "
        "evaluator's first tick for the unit.",
        ("unit",),
    ),
    # A labelled gauge emits no sample until set. Otherwise a disabled computer would
    # appear down.
    _GaugeSpec(
        "nora_computer_up",
        "1 when Nora's last contact with computerd got an answer, 0 when it "
        "did not (refused, timed out, or a non-200 such as a 401 after a token "
        "rotation). Set by the timed probe AND by every computer call. ABSENT "
        "while [computer] is off and until the first probe: not applicable, "
        "never 0.",
        ("target",),
    ),
    # Omit queue gauges when inspection fails because zero would falsely report an
    # empty queue.
    _GaugeSpec(
        "nora_bridge_queue_waiting_entries",
        "Stream entries the consumer group has NEVER delivered — counted "
        "strictly after the group's last-delivered-id by "
        "nora/platform/bridge/inspection.py. NOT XLEN: stream length keeps "
        "ACKed and retained entries.",
        ("platform",),
    ),
    _GaugeSpec(
        "nora_bridge_queue_waiting_oldest_seconds",
        "Age of the oldest never-delivered entry. ABSENT when none wait.",
        ("platform",),
    ),
    _GaugeSpec(
        "nora_bridge_queue_pending_entries",
        "Entries delivered but not ACKed — the consumer-group PEL, a "
        "disjoint set from _waiting_entries, never summed into one backlog "
        "number.",
        ("platform",),
    ),
    _GaugeSpec(
        "nora_bridge_queue_pending_oldest_seconds",
        "Idle time of the longest-idle PEL entry — milliseconds since its "
        "last DELIVERY, from XPENDING's own time_since_delivered evidence; "
        "never the entry's enqueue age (an entry enqueued yesterday and "
        "delivered now is a fresh pending). ABSENT when none are pending.",
        ("platform",),
    ),
    _GaugeSpec(
        "nora_bridge_deferred_work_entries",
        "bridge_work rows still owning unfinished obligations, per "
        "non-terminal state (pending/running/retryable_failure). Redis empty "
        "does not mean all work finished — an ACKed event's transferred "
        "obligations live here.",
        ("platform", "state"),
    ),
    _GaugeSpec(
        "nora_bridge_retained_work_entries",
        "Terminal-but-retained bridge_work rows (failed_retained/uncertain) "
        "— the visible, requeueable record of what did not complete.",
        ("platform", "state"),
    ),
    _GaugeSpec(
        "nora_bridge_retained_actions",
        "bridge_action rows in a retained state (uncertain) — effects that "
        "may have happened and need an operator.",
        ("platform", "state"),
    ),
    # One-hot liveness per platform, `disabled` included (platform-liveness.md).
    _GaugeSpec("nora_platform_state", "1 for the platform's current liveness state, "
               "0 for the others: " + ", ".join(PLATFORM_STATES), ("platform", "state")),
)

_HISTOGRAMS: tuple[_HistogramSpec, ...] = (
    _HistogramSpec("nora_memory_graph_walk_seconds", "Graph walk duration including failed reads."),
    _HistogramSpec("nora_memory_graph_walk_nodes", "Nodes returned by a graph walk.",
                   (0, 1, 5, 10, 20, 50, 100, 200)),
    _HistogramSpec("nora_memory_graph_walk_depth", "Depth reached by a graph walk.",
                   (0, 1, 2, 3, 4)),
    _HistogramSpec(
        "nora_tag_latency_seconds", "End-to-end tag latency, including the model call.",
    ),
    # Separate audiences because heartbeat and tag invocations have different timeout
    # bounds.
    _HistogramSpec(
        "nora_llm_latency_seconds",
        "Model invocation latency, by which path was speaking "
        "(audience=\"tag\" | \"heartbeat\"). The two carry different timeouts.",
        _DEFAULT_BUCKETS,
        ("audience",),
    ),
    _HistogramSpec("nora_overhead_seconds", "Tag latency excluding the model call."),
    # Counts need their own buckets because the default boundaries assume seconds.
    # Observed on every exit path, so a turn that delivered nothing records 0.
    _HistogramSpec(
        "nora_messages_per_tag",
        "Messages actually delivered to the group per admitted tag.",
        (0, 1, 2, 3, 4, 5, 10),
    ),
    # Include formatter attempts that deliver no speech because they still delay
    # playback.
    _HistogramSpec(
        "nora_speech_format_seconds",
        "Wall-clock duration of one speech-formatter model call, on every exit "
        "that made one, refusals and timeouts included.",
        (0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5),
    ),
    # Debrief occupies the conversation slot after delivery. Keep its duration separate
    # from reply latency.
    _HistogramSpec(
        "nora_debrief_seconds",
        "Wall-clock duration of one debrief fold, on every exit path. "
        "Excluded from nora_tag_latency_seconds on purpose. Gate: p95 <= 5s.",
        (0.5, 1, 2, 3, 5, 8, 13, 21),
    ),
    # Track join cost separately because an accurate result can still delay rendering.
    _HistogramSpec(
        "nora_media_join_seconds",
        "Wall-clock cost of one media join, by the PATH that paid it "
        f"({_JOIN_PATHS}). Excludes calls with no media in the window.",
        # Separate paths and extend buckets to 30 s because batch and tag windows have
        # different costs.
        (0.005, 0.025, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
        ("path",),
    ),
    _HistogramSpec(
        "nora_media_blobs_joined",
        "Distinct blobs looked up in one media join, by path — the count the "
        "latency above is a function of, and the reading that says whether "
        "`DEFAULT_MAX_BLOBS` is binding.",
        (1, 3, 8, 21, 50, 100, 200, 500),
        ("path",),
    ),
    # Time interpretation alone, including all chunks of one video, so queue delays
    # cannot inflate read latency. Buckets reach 300 s: a chunked video is ten model calls.
    _HistogramSpec(
        "nora_media_comprehension_seconds",
        "One media comprehension read's latency — the model call alone for an "
        "image, the whole chunk run for a video. Excludes cache hits.",
        (1, 2, 5, 10, 20, 40, 80, 160, 300),
    ),
    # Derive queue wait from persisted enqueue and attempt timestamps across processes.
    # Time each stage within its attempt.
    _HistogramSpec(
        "nora_bridge_queue_wait_seconds",
        "Source-independent enqueue→claim time per work item, measured from "
        "the envelope's queued_ms. Labels: platform.",
        labelnames=("platform",),
    ),
    _HistogramSpec(
        "nora_bridge_stage_seconds",
        "One bridge stage's duration (a work attempt per kind, or the "
        "deliver/claim/ack operations). `stage` is the telemetry.QueueStage "
        "vocabulary; `outcome` the WorkOutcome/ActionOutcome sets.",
        labelnames=("platform", "stage", "outcome"),
    ),
)

# Preserve names across all metric kinds so changing a registry cannot silently remove
# a series.
DECLARED_NAMES: frozenset[str] = (
    frozenset(spec.name for spec in _COUNTERS)
    | frozenset(spec.name for spec in _GAUGES)
    | frozenset(spec.name for spec in _HISTOGRAMS)
)
