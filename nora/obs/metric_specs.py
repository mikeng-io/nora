"""Metric names, labels and help text. Names are append-only because renaming splits
time series and silently breaks dashboards and alerts. Metrics owns recording."""

from __future__ import annotations

from typing import NamedTuple

from nora.domain import otp
from nora.domain.assess import DQ_CHECKS
from nora.domain.media import MEDIA_FETCH_CALLERS
from nora.domain.media_join import JOIN_PATHS
from nora.domain.memory_index import EMBED_OUTCOMES
from nora.domain.social_stream import PERCEPTION_SOURCES
from nora.domain.subagent import SUBAGENT_OUTCOMES
from nora.domain.video import CLIP_KEEP_OUTCOMES, VIDEO_OUTCOMES
from nora.obs.cognition_counters import COGNITION_COUNTERS
from nora.obs.live_call_counters import LIVE_CALL_COUNTERS
from nora.obs.metric_series import GAUGE_SPECS, HISTOGRAM_SPECS
from nora.obs.perception_counters import PERCEPTION_COUNTERS
from nora.obs.presence_counters import PRESENCE_COUNTERS
from nora.obs.social_and_bridge_counters import SOCIAL_AND_BRIDGE_COUNTERS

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
    # wedged | ended | cut | gone | paused | unknown. `unknown` is its own value and must never be
    # read as healthy: it means nora could not reach the controller at all.
    _CounterSpec(
        "nora_music_liveness_total",
        "Music liveness polls, by decided verdict "
        "(ok|wedged|ended|cut|gone|paused|unknown). A wedged verdict means nora "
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
        "Tags dropped other than by debounce: queue_full (a conversation's queue at its bound) "
        "or room_held (a room another process held past the turn's bound).",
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
        "(audience=\"tag\" | \"heartbeat\" | \"proactive\" — a kind=proactive "
        "row's act turn, docs/design/cognition/loop.md — | \"summons\" — a public "
        "Instagram summons, whose reply is held and published by its own flush, never a room "
        "adapter — | "
        "\"one-time-code\" — a fixed sign-in message).",
        # Split shared delivery failures by audience to keep each alert's numerator
        # aligned with its traffic.
        ("reason", "platform", "audience"),
    ),
    _CounterSpec("nora_guard_vetoes_total", "ReplyGuard vetoes, by rule.", ("rule",)),
    # A `computer_events` append that failed. The tool still answers (the audit must not cost the
    # turn), so this counter is the only place a missing message row shows up. Should be zero.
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
        "circles, history_size); each is retried on the next 30s tick, a roster or the "
        "circles on their next read.",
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
        "Room-scoped tool calls, by tool and how the tool answered. FIVE values, and two pairs of "
        "them are easy to conflate: `ok`; `not_found` — a NAME resolved to nobody in this room "
        "(member_search, location_read, place_list), and it deliberately cannot be told apart "
        "from «that person was never written down», because a behaviour difference would disclose "
        "membership (docs/design/agent/doctrine.md §3); `nothing_found` — a SEARCH over what was "
        "said matched nothing (graph_search). A different question from `not_found`, hence a "
        "different label; it was recorded as `ok` until 2026-08-11, which made hit-rate "
        "unreadable on the one series that would show her searching constantly and finding "
        "nothing; `ambiguous`; `withheld` — it FOUND things the egress guard will not let her "
        "repeat, which is emphatically not the same as finding nothing; `unavailable` — it could "
        "not be checked at all. NEVER sum `not_found`/`nothing_found` with `unavailable`: the "
        "first two are answers and the third is a failure to answer, and averaging them hides an "
        "outage inside a normal-looking miss rate. Worth alerting on: a sustained `unavailable` "
        "is a store or signal-cli rather than the model, and a climbing `withheld` is the DEC-30 "
        "shape — she is being asked things she can see and cannot say.",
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
    _CounterSpec(
        "nora_direct_lines_unowned_total",
        "Direct lines stored with no owner, so no person reads them: the address resolved "
        "to no person (unknown), its holder could not be read (unavailable), or the "
        "sender is not known to be its holder (other_sender).",
        ("platform", "reason"),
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
    _CounterSpec(
        "nora_recovered_replies_total",
        "Finished replies delivered outside message_send (DEC-93), where that call did not send.",
        ("platform",),
    ),
    _CounterSpec(
        "nora_finished_answers_total",
        "Answers the model wrote without calling message_send, so code made the call: the route "
        "ignores tool_choice=required. `outcome`: sent, not_sent, or in_doubt (never repeated).",
        ("platform", "outcome"),
    ),
    # Partial prose at the token ceiling, apart from a complete unsent reply.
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
        "plus \"unattributed\"), and by audience.",
        ("outcome", "audience"),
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
    _CounterSpec(
        "nora_web_fetch_fallback_total",
        "web_fetch reads answered by a later backend because an earlier one could not, by why "
        "(unreachable / timeout / error).",
        ("reason",),
    ),
    # A person's alias can occur in a legitimate query. Count the overlap without
    # blocking it.
    _CounterSpec(
        "nora_search_alias_total",
        "Search queries containing a known person's name or alias, counted (not "
        "blocked) so the docs/design/location/README.md count-vs-block call can be revisited "
        "against real queries.",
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
        "Cross-room relays by outcome: ok / empty / from_portal / unmapped / unknown_room / "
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
    # One-time codes (`nora.app.otp`): the API answers every request alike, so only these tell
    # them apart; a recorded request with no send beside it was never sent.
    _CounterSpec(
        "nora_otp_requests_total",
        "Requests for a one-time code, by outcome (" + " / ".join(otp.REQUEST_OUTCOMES) + ").",
        ("platform", "outcome"),
    ),
    _CounterSpec(
        "nora_otp_sends_total",
        "Code requests a sender claimed, by outcome (" + " / ".join(otp.SEND_OUTCOMES) + ").",
        ("platform", "outcome"),
    ),
    _CounterSpec(
        "nora_otp_checks_total",
        "Checks of a one-time code, by outcome (" + " / ".join(otp.CHECK_OUTCOMES) + ").",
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
    # The memory index's embedding worker (`nora.infra.sql.memory_embed`): one
    # per node it tried. `ok` is counted, so a failure rate has a denominator.
    _CounterSpec(
        "nora_memory_embed_total",
        "Memory index nodes the embedding worker tried, by outcome ("
        + " / ".join(EMBED_OUTCOMES) + "). unavailable = the embedder did not "
        "answer or a node's bytes are missing (the tick stops); rejected = the input was "
        "refused or would not decode; empty = nothing to embed; error = any "
        "other failure of that node, or a picture store that is away (the tick "
        "goes on with the text). Every failure backs the node off; "
        "given_up is counted in addition when a failure of the input itself "
        "(rejected, empty, error) was the node's last allowed attempt; an "
        "unavailable embedder or store never gives a node up.",
        ("outcome",),
    ),
    # The embedding worker's texts cut to fit the embedder's micro-batch:
    # counted in addition to `ok`, by kind, so a rise says which kind needs chunking.
    _CounterSpec(
        "nora_memory_embed_truncated_total",
        "Memory index texts embedded from their head only, cut to fit the "
        "embedder's micro-batch, by the kind of row. "
        "Counted in addition to nora_memory_embed_total{outcome=ok}; the "
        "trigger for chunking long nodes.",
        ("kind",),
    ),
    *(_CounterSpec(*counter) for counter in (
        *PRESENCE_COUNTERS,
        *COGNITION_COUNTERS,
        *SOCIAL_AND_BRIDGE_COUNTERS,
        *PERCEPTION_COUNTERS,
        *LIVE_CALL_COUNTERS,
    )),
)

_GAUGES: tuple[_GaugeSpec, ...] = tuple(_GaugeSpec(*gauge) for gauge in GAUGE_SPECS)

_HISTOGRAMS: tuple[_HistogramSpec, ...] = tuple(
    _HistogramSpec(*hist) for hist in HISTOGRAM_SPECS
)

# Bounded `unavailable` series seeded at 0 on startup, so Prometheus `increase()` detects the very
# first 0 -> 1 failure instead of missing an `absent -> 1` transition.
_PASS_NAMES: tuple[str, ...] = ("called", "proactive", "live", "wake", "review")
_ADMISSION_KINDS: tuple[str, ...] = (
    "create_claim", "create_intention", "revise", "retire",
    "add_edge", "merge_entities", "close_intention", "answer_deed",
)
_SEEDED_UNAVAILABLE_SERIES: tuple[tuple[str, dict[str, str]], ...] = (
    ("nora_cognition_review_total", {"outcome": "unavailable"}),
    ("nora_cognition_query_total", {"status": "unavailable"}),
    ("nora_memory_embed_total", {"outcome": "unavailable"}),
    ("nora_otp_checks_total", {"outcome": "unavailable"}),
    ("nora_video_jobs_total", {"outcome": "unavailable"}),
    ("nora_link_previews_total", {"outcome": "unavailable"}),
    *(("nora_cognition_assembly_total", {"pass_name": p, "status": "unavailable"})
      for p in _PASS_NAMES),
    *(("nora_cognition_admission_total", {"kind": k, "outcome": "unavailable"})
      for k in _ADMISSION_KINDS),
    *(("nora_perception_total", {"source": s, "outcome": "unavailable"})
      for s in PERCEPTION_SOURCES),
)

# Preserve names across all metric kinds so changing a registry cannot silently remove
# a series.
DECLARED_NAMES: frozenset[str] = (
    frozenset(spec.name for spec in _COUNTERS)
    | frozenset(spec.name for spec in _GAUGES)
    | frozenset(spec.name for spec in _HISTOGRAMS)
)
