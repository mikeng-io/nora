"""Every rule in `RULE_TESTS` has a passing named test."""

import hashlib
import re
import subprocess
from pathlib import Path

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.egress import scan_identifiers
from nora.domain.media import MediaBlob, MediaObject, MediaRef
from nora.domain.media_join import MediaJoin
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.engagement.context import TranscriptInjection
from nora.ingest.comprehension import MediaComprehension, Subject
from nora.ingest.stages import media as media_stage
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.registry import MediaSourceRegistry
from nora.social.adapters.tools.shared import social_read_vocabulary
from nora.testing import (
    FakeBlobStore,
    FakeMediaInterpreter,
    FakeMediaObjectStore,
    FakeMediaSource,
    FakeRecordStore,
)
from scripts.ci_shards import NAMED_TEST_FILES
from tests.builders import HONG_KONG

# R-90's fixture: one real image, and a roster that can name its sender — the
# assembler resolves the transcript's speakers before the media join runs.
_R90_BYTES = b"\x89PNG r-89 pixels"
_R90_SHA = hashlib.sha256(_R90_BYTES).hexdigest()
_R90_PERSONS = Persons(
    by_person={"miles": PersonRef(person_id="miles", name="Miles")},
    index={("signal", "+85212345678"): "miles"},
)

ROOT = Path(__file__).resolve().parents[1]
RULE_TESTS = {
    "R-132": "test_every_row_and_edge_carries_the_planes",
    "R-133": "test_decide_writes_committed_rows_and_indexes_about_by_derivation",
    "R-134": "test_claim_cites_only_shown_observed_or_computed_evidence",
    "R-135": "test_admission_checks_the_form_and_keeps_the_proposed_content",
    "R-136": "test_only_the_named_done_act_closes_its_intention",
    "R-137": "test_unavailable_access_view_cannot_substitute_an_empty_audience",
    "R-138": "test_a_reviewer_of_the_builders_vendor_is_refused_for_a_v1_case_and_the_rubrics",
    "R-139": "test_every_v1_case_is_proven",
    "R-140": "test_run_refuses_a_plan_nobody_approved",
    "R-141": "test_exhaustion_makes_every_remaining_trial_error",
    "R-142": "test_compare_refuses_incomparable_arms",
    "R-143": "test_silence_binds_only_if_every_planned_trial_passes",
    "R-144": "test_a_wake_shows_each_claimed_message_once",
    "R-145": "test_one_wake_claims_every_room_of_the_unit",
    "R-146": "test_an_answer_closes_only_when_named",
    "R-147": "test_the_newest_settled_intentions_come_back",
    "R-148": "test_a_settled_intention_inherits_the_scope_of_its_answer",
    "R-149": "test_a_source_shared_by_units_leaves_one_reading_outside_the_graph",
    "R-155": "test_nothing_from_a_private_thread_reaches_the_journal",
    "R-156": "test_tagging_everyone_engages_under_its_own_reason",
    "R-157": "test_a_sentence_a_reply_guard_blocks_is_blocked_as_a_poll_option",
    "R-159": "test_linking_an_id_that_is_off_erases_what_was_learned_of_either",
    "R-160": "test_a_possible_match_is_shown_to_that_person_alone",
    "R-161": "test_recognition_cannot_be_enabled_with_a_matcher_not_known_to_be_on_this_machine",
    "R-162": "test_it_turns_off_the_sender_under_every_id_and_nobody_else",
    "R-163": "test_it_refuses_where_people_sign_in_and_for_an_unknown_person",
    "R-167": "test_the_last_who_may_delegate_in_a_unit_cannot_be_taken_away",
    "R-168": "test_a_key_somebody_else_sent_is_an_unknown_key",
    "R-169": "test_a_picture_is_sent_read_by_nora_and_given_back_whole",
    "R-170": "test_an_alert_about_a_person_is_theirs_to_stop_whoever_asked_for_it",
    "R-171": "test_what_nora_ended_is_refused_and_not_listed_though_the_issuer_still_holds_it",
    "R-172": "test_only_a_request_that_a_code_opened_is_told_and_so_is_its_end",
    "R-173": "test_whoever_holds_a_management_action_keeps_their_last_proof",
    "R-174": "test_a_groups_matter_changed_in_the_web_app_stays_there_and_tells_only_who",
    "R-175": "test_a_copys_bytes_go_with_its_original_by_every_path",
    "R-176": "test_a_name_is_gone_from_the_next_read_and_the_picture_stays",
    "R-177": "test_turning_off_tells_only_the_units_whose_pictures_showed_the_name",
    "R-178": "test_the_later_word_stands_over_learning_and_naming",
    "R-179": "test_nobody_else_can_tell_a_confirmed_name_from_a_recognised_one",
    "R-180": "test_no_answer_tells_whether_an_unnamed_face_is_known",
    "R-187": "test_a_direct_rooms_file_is_its_holders_alone",
    "R-188": "test_while_one_process_holds_a_room_every_speaking_path_in_another_is_refused",
    "R-189": "test_a_message_leaves_only_under_a_confirmed_hold",
    "R-190": "test_two_processes_never_reflect_on_one_unit_at_once",
    "R-191": "test_one_identity_sent_to_two_processes_is_never_new_twice",
    "R-192": "test_every_write_of_work_sends_a_nudge_or_says_why_not",
    "R-193": "test_a_failing_reminder_is_tried_when_its_rest_ends_and_no_nudge_makes_it_sooner",
    "R-194": "test_a_dropped_verdict_the_unit_may_not_read_closes_with_its_reason",
    "R-195": "test_an_outage_of_access_parks_nothing_and_its_input_is_reflected_on_once",
    "R-196": "test_a_member_is_included_until_they_say_no_and_stays_out_after_it",
    "R-197": "test_channels_of_one_name_are_all_heard_and_told_apart",
    "R-198": "test_whoever_could_not_sign_in_here_is_not_let_in",
    "R-199": "test_a_no_reaches_every_id_that_the_dump_still_has_as_somebody_else",
    "R-200": "test_what_is_no_picture_of_a_group_room_is_never_looked_at",
    "R-201": "test_a_name_goes_with_its_picture_or_a_refusal_and_from_no_other_picture",
    "R-202": "test_somebody_who_cannot_be_read_is_not_nobody_and_keeps_no_other_unit_waiting",
    "R-203": "test_a_room_opened_later_tells_no_name_in_any_read",
    "R-204": "test_a_picture_names_nobody_where_a_stranger_hears_it_or_nobody_knows_who_does",
    "R-205": "test_signing_in_again_in_one_browser_ends_the_session_it_held",
    "R-206": "test_a_pass_notes_in_the_language_its_group_writes_whatever_the_operator_set",
    "R-207": "test_before_a_first_management_action_what_is_not_theirs_is_named_and_goes",
    "R-208": "test_a_code_is_refused_for_somebody_else_too_late_after_a_newer_one_and_after_tries",
    "R-209": "test_a_fact_keeps_its_value_aloud_and_never_an_old_name",
    "R-210": "test_no_point_is_kept_and_nothing_sent_that_should_not_be",
    "R-211": "test_somebody_the_map_does_not_show_reads_as_somebody_unknown",
    "R-212": "test_a_broken_gif_sends_nothing_to_whatsapp",
    "R-213": "test_another_room_cannot_use_it",
    "R-214": "test_a_colleague_who_was_not_there_may_be_told_only_where_the_unit_is_set_so",
    "R-215": "test_no_client_of_two_grants_and_no_way_back_smuggled_in_is_approvable",
    "R-216": "test_an_mcp_clients_token_reaches_nothing_that_is_not_opened_to_it",
    "R-217": "test_what_administers_is_refused_in_the_portal_room_and_no_model_reads_it",
    "R-218": "test_every_list_of_the_graph_leaves_out_what_may_not_leave",
    "R-219": "test_what_an_mcp_client_did_names_the_sign_in_it_came_through",
    "R-220": "test_the_command_lines_sign_in_is_never_used_for_an_outside_model",
    "R-221": "test_an_address_a_server_elsewhere_may_not_name_is_sent_nothing_by_a_login",
    "R-222": "test_noras_own_account_is_recorded_on_no_list_and_everybody_else_is",
    "R-223": "test_no_way_passes_what_this_read_does_not_give",
    "R-224": "test_quiet_ones_are_found_by_a_query_alone_and_hidden_ones_never",
    "R-225": "test_a_focused_server_and_a_hooks_read_stay_with_the_mcp_grant",
    "DEC-70": "test_only_the_tag_path_and_the_fire_path_can_send",
    "DEC-133": "test_reflection_holds_only_look_workspace_and_graph_classes",
    "R-124": "test_review_grades_due_guess_once_and_removes_it_from_anchors",
    "R-125": "test_review_fails_startup_when_the_resolved_judge_is_the_writer",
    "R-110": "test_the_first_clock_ending_has_the_deadline_and_no_witness",
    "R-111": "test_every_source_must_be_healthy_over_the_whole_lineage_window",
    "R-112": "test_every_ended_achieve_head_has_one_verdict_and_stimulus",
    "R-118": "test_source_ceiling_hides_future_items_without_marking_a_limit",
    "R-109": "test_a_due_intention_delivers_once_and_closes_only_on_a_reply_outcome",
    "R-108": "test_leftovers_emit_one_stimulus_with_every_pass_item",
    "R-130": "test_room_list_reads_each_rooms_profile_in_the_turn_audience",
    "DEC-247": "test_a_cognition_block_that_sets_a_call_ceiling_refuses_to_load",
    "DEC-231": "test_other_unit_is_excluded",
    "DEC-233": "test_a_person_item_raises_a_stimulus_and_nora_s_own_item_raises_none",
    "DEC-279": "test_aggregate_crossing_only_rides_with_a_room_stimulus",
    "DEC-299": "test_a_person_addressing_nora_can_supply_the_correction_floor",
    "DEC-311": "test_typed_form_refusals_run_before_the_checker",
    "DEC-97": "test_running_identity_is_independent_of_the_latest_release",
    "DEC-324": "test_a_server_entry_admits_a_discovered_channel_by_guild_id",
    "DEC-323": "test_policy_reload_admits_the_next_message_from_a_new_room",
    "R-1": "test_untagged_ambient_traffic_is_recorded_without_a_turn",
    "R-2": "test_a_reaction_and_a_text_reply_share_the_message_cap",
    "R-3": "test_room_send_other_group_cannot_escape_the_tagged_conversation",
    "R-4": "test_empty_reply_not_sent",
    "R-5": "test_silent_failure_matrix",
    "R-6": "test_leak_guard_blocks_canary",
    "R-7": "test_tool_call_budget_enforced_for_transcript_read",
    "R-8": "test_limits_passed_through",
    "R-9": "test_debounce_window",
    "R-10": "test_concurrent_tags_same_conversation",
    "R-11": "test_trigger_matrix",
    "R-12": "test_self_tag_ignored",
    "R-13": "test_prefill_escapes_angle_brackets",
    "R-15": "test_no_redundant_read_fails_when_prefill_was_sufficient",
    "R-16": "test_secret_never_logged_in_the_message",
    "R-18": "test_a_reply_carrying_someones_phone_number_is_refused",
    "R-17": "test_degraded_identity_enrichment_is_counted_and_r12_still_holds",
    "R-20": "test_a_forged_quote_cannot_put_words_in_someone_elses_mouth",
    "R-21": "test_not_being_here_is_indistinguishable_from_not_existing",
    "R-22": "test_member_search_says_unavailable_not_not_found_when_it_could_not_look",
    "R-23": "test_a_budget_stop_is_distinguishable_from_a_silent_model",
    "R-24": "test_no_single_call_can_spend_the_whole_turn_budget",
    "R-27": "test_an_unknown_route_is_never_reported_as_no_service",
    # R-27's own rule on the place axis, not a new rule: «that place is not in
    # the stop data» and «that place exists but this route does not go there»
    # are different claims, and collapsing them is the same wrong-source-read-
    # as-nothing-found trap R-27 was registered for.
    "R-27b": "test_a_place_the_route_does_not_serve_is_never_no_such_place",
    # R-28: the OUTBOUND egress boundary for routing. A route query contains two
    # locations that leave the host to Google; a person's name or a resolved
    # position in origin/destination is a hard block, refused before any HTTP
    # call (DEC-46).
    "R-28": "test_route_search_refuses_a_person_before_egress",
    # `message_send`'s budget is the rule (not one message): a turn cut off between messages must
    # report partial delivery. A new key would leave the old one pointing at a rule nobody enforces.
    "R-25": "test_a_turn_cut_off_between_messages_is_counted_as_partial",
    # R-29: a skill source is operator configuration only. `SkillStore.resolve`
    # is a pure name lookup, so a message can name a skill the operator shipped
    # (the intended activation) but can never introduce a new source — item 6
    # can never reach item 5 (DEC-48).
    "R-29": "test_a_message_can_name_a_skill_but_never_load_one",
    # R-30: a second tag for a conversation already handling one is QUEUED, not
    # dropped — three people tagging at once each get a reply, in FIFO order,
    # while different conversations still run concurrently (DEC-48). See
    # `nora.engagement.queue`.
    "R-30": "test_three_tags_for_one_conversation_are_answered_in_fifo_order",
    # R-31: the presence disclosure seam is fail-closed (DEC-54). `whereis`
    # refuses to disclose a circle member's position into a conversation whose
    # people are NOT a subset of the circle — a REFUSAL, not a silent omission.
    # The INVERSE of the room tools' R-21; nothing else in Nora enforces it.
    "R-31": "test_whereis_refuses_to_disclose_outside_the_circle",
    # R-33: media_fetch reads a stored image back through MiMo-V2.5, scoped to
    # THIS conversation's custody over a bounded window, cached by content hash
    # and screened on every serve, under its own vision timeout (derived from
    # llm.timeout_seconds, provably < the loop budget) and byte ceiling. The
    # MiMo description is untrusted egress — identifier-screened like `about`,
    # with the honest caveat that a bare local number is a residual risk equal
    # to R-18's. A describable modality with no describer configured is
    # `unavailable` (a wiring gap, R-27); only a blob no describer reads is
    # `not_an_image` (DEC-114). Inert-by-config behind [media] enabled. See DEC-56.
    "R-33": "test_a_stored_image_is_read_only_within_scope_and_screened_on_serve",
    # Saved-place resolution is subset-scoped and falls through, never refuses: a room outside the
    # verified circle resolves no household place name, so even the name's existence stays private.
    "R-35": "test_the_circles_places_are_named_where_its_people_may_be_located",
    # The heartbeat makes a reminder eligible at its due tick.
    "R-36": "test_the_graph_clock_does_not_publish_a_future_delivery",
    # R-44 and R-45 are retired; the numbers are not reused.
    # R-46: a reply leaves on the platform its tag arrived on; an unroutable
    # platform refuses rather than falling back.
    "R-46": "test_a_discord_tag_is_answered_on_discord_not_signal",
    # R-47: the circle is who may be asked about; the room is only who may be
    # told. Scoping the target to room membership answered «nobody here goes by
    # that» about a friend Nora knows and can locate.
    "R-47": "test_a_circle_member_who_is_not_in_the_room_can_still_be_asked_about",
    # R-49 (DEC-105): a relay crosses into another room only within one
    # unit, only for somebody allowed in both, and only under their name.
    "R-49": "test_a_room_in_another_unit_is_refused",
    # R-90: `messages.body` carries a media label and a handle and nothing else;
    # the comprehension is joined at RENDER time, in the context assembler, and
    # `scan_identifiers` runs on every render. The durable body is read verbatim
    # by two consumers with opposite needs, so a description in it would make
    # "Honcho detailed, transcript short" structurally impossible.
    "R-90": "test_r90_the_body_carries_the_handle_and_the_render_carries_the_reading",
    # R-51: a media description is never invented. Every way the comprehension
    # pass can fail to produce one — a timeout, an unreadable format, an empty
    # answer — must leave the bare `[image a3f2c1]` placeholder, never a blank
    # `[image a3f2c1: ]` and never a guessed sentence.
    "R-51": "test_r51_a_media_description_is_never_invented",
    # A source SILENT on the question is not a source that denies it (`rooms/constraints.md`).
    # Three-state discipline is enforced on tool RESULTS; this is the same one level up, on
    # INFERENCE OVER results, where an omission read as a denial overturns a sourced answer.
    "R-53": "test_conduct_separates_a_source_that_is_silent_from_a_source_that_denies",
    # A `location_read`-disclosed address entering `route_search` is blocked: prose alone is
    # unenforced when the skill is not loaded. An address looks like a typed place, so only
    # PROVENANCE catches it: both tools share one turn-scoped `_disclosed_live_addresses`.
    "R-57": "test_a_disclosed_live_position_is_refused_as_a_route_argument_in_an_untrusted_room",
    # R-58: the deployed signal-cli never emits `voiceNote` over JSON-RPC, so
    # Signal's parser falls back to the filename Signal's own recorder generates.
    # That fallback is gated on the resolved media type ALSO being audio/* —
    # `nora/ingest/stages/media.py` trusts `ref.voice_note` alone to route bytes
    # to local STT (DEC-131), so a bare filename match would let a sender route
    # ANY attachment there by naming it right, even one `label_for` still
    # displays as `[file]`.
    "R-58": "test_a_matching_filename_on_a_non_audio_attachment_is_not_a_voice_note",
    # R-59: starting a NEW music session for a guild requires the requester to
    # be in a voice channel; an existing session is never gated this way (only
    # STARTING one names a destination channel).
    "R-59": "test_r59_play_refused_when_requester_not_in_voice_and_no_player_exists",
    # R-60: a voice channel emptying of humans disconnects immediately, no grace
    # period — distinct from timer 2 (queue empty, nothing playing -> idle-timeout
    # leave), covered by the sibling tests `test_queue_emptying_schedules_an_idle_
    # disconnect` and `test_a_new_track_before_the_idle_timeout_cancels_
    # the_pending_disconnect` in the same file.
    "R-60": "test_r60_a_voice_channel_emptied_of_humans_disconnects_immediately",
    # A Discord room's music tools control the voice channel's player, any other chat's the group's
    # list. A missing player, requester account or person yields `unavailable` before either.
    "R-61": "test_the_chat_decides_which_player_a_music_tool_controls",
    # R-62: when a Discord music
    # queue empties with nothing next, MusicPlayer._advance may seed ONE
    # autoplay pick from TrackSource.related() before falling back to the
    # ordinary idle-timeout behaviour, gated by [music] autoplay_enabled
    # (default false). related() returning empty falls straight through to
    # idle -- never retried or substituted with a guess.
    "R-62": "test_autoplay_enqueues_and_plays_a_related_track_when_the_queue_empties",
    # R-64: with [music]
    # autoplay_prewarm_seconds above 0, MusicPlayer resolves the NEXT
    # autoplay pick (Mix lookup AND its playable stream) before the
    # current track ends, so the track-end advance plays the prewarmed
    # stream directly -- zero network calls at the gap. A prewarmed pick
    # already played this session is refused (R-63 dedup still applies).
    "R-64": "test_prewarm_resolves_the_next_autoplay_pick_before_the_track_ends",
    # R-65: a dead voice connection tears the session down like a stop
    # instead of stranding now-playing state.
    "R-65": "test_a_dead_voice_connection_tears_down_the_session",
    # R-68: every transition that can touch a guild's MusicPlayer runs under
    # that guild's lock -- skip/stop/channel-empty/idle-timeout join
    # play()/on_track_finished()/on_voice_death() so a natural track-end, a
    # voice-death event, and a user command can never interleave.
    # resume_from_persisted's voice.play() and the dead-voice teardown's session
    # delete are both exception-safe.
    "R-68": "test_a_dead_voice_connection_tears_down_the_session",
    # R-88: the most recent track that ACTUALLY started is persisted as
    # `music_session.last_played_*` and survives the queue emptying, so a
    # boot-time resume that finds nothing playing re-seeds the autoplay
    # chain from it instead of sitting silent in a live voice channel.
    "R-88": "test_advance_seeds_autoplay_from_last_played_when_nothing_playing",
    "R-69": "test_the_slot_is_released_at_reply_without_another_model_call",
    # Retired rule numbers stay reserved. This row points at `transcript_search`'s enforcement of
    # the principle; the decision index cites that test, owner-local eval export excepted.
    "R-73": "test_neither_the_words_nor_a_line_reaches_the_collector",
    "R-76": "test_a_root_of_every_kind_exports_with_its_whole_subtree",
    # The fail-closed branch is the behaviour most easily simplified away.
    "R-82": "test_an_unreadable_history_is_unavailable_never_nothing_found",
    "DEC-331": "test_transcript_search_reads_whole_history_and_honours_hide_and_forget",
    # R-83 names the CARVE-OUT test rather than the tagging one. Only one of the
    # two halves is the rule: the tagging clause is a mechanism joined to a
    # position that already existed, while the carve-out is the branch that did
    # not exist at all — and it is the half a rewrite loses, because the
    # paragraph it sits under reads as complete without it (the same failure
    # mode R-53's third clause has, recorded in
    # `test_conduct_separates_a_source_that_is_silent…`).
    "R-83": "test_r83_the_anti_cave_position_is_scoped_to_a_checked_claim",
    # R-84: the music message table. The named test is the module that pins every
    # string the table renders — a wording change to ANY music surface has to
    # land there, so the diff shows it.
    "R-84": "test_now_playing_line_carries_title_and_url",
    "R-86": "test_r86_social_reads_are_read_only_at_three_layers",
    # R-94 (DEC-187): end-music and leave-voice are separate
    # lifecycles — `/music stop` and idle expiry end the session, but the
    # voice connection STAYS; only `/discord exit`, an emptied channel and
    # voice-death destroy it.
    "R-94": "test_music_stop_is_end_music_and_stays_connected",
    # R-95 (DEC-187): a `track-finished` naming a superseded
    # playback_id is the old track's tail — the staleness check runs UNDER
    # the guild lock against the currently-expected playback, and the queue
    # never advances twice.
    "R-95": "test_a_track_end_for_a_superseded_playback_does_not_advance",
    # R-96 (DEC-187): voice commands pass a pure gate — guild member + caller
    # physically in a voice channel + that channel's GUILD in `voice_guild_ids` —
    # and auto-join joins the CALLER's channel or rejects `not_in_allowed_guild`.
    # The gate is guild-scoped because a server's voice channels are not a list
    # anyone can keep true. The named test is the full matrix.
    "R-96": "test_the_join_decision_matrix",
    # R-98: a story is read only for a Tier 0 person. The named test asserts on
    # the fake bridge's OWN request log that no story request was sent for a
    # person in no room, beside a positive control showing the same person's
    # profile does reach the bridge.
    "R-98": "test_a_story_for_someone_in_no_room_is_refused_and_never_requested",
    # Undeclared arguments are refused before Strands can discard them.
    "R-99": "test_the_veto_fires_before_the_tool_body_ever_runs",
    # The real Deliverer strips, counts and never sends a made-up file link.
    "R-100": "test_a_reply_with_a_made_up_link_is_sent_without_it_and_counted",
    # Nobody outside identity.toml is sent, or recorded from, a direct message.
    "R-101": "test_a_dm_to_an_address_not_in_identity_toml_is_refused",
    "R-102": "test_an_identity_failure_degrades_that_platform_and_the_rest_start_live",
    "R-113": "test_wake_answers_one_of_two_deeds_consumes_first_releases_second_and_parks_at_three",
    "R-114": "test_engagement_alias_acquisition_blocks_a_wake_write",
    "R-116": "test_only_engagement_can_compose_a_delivery",
    "R-120": "test_wake_open_links_a_new_topic_and_rediscover_returns_it",
    "R-115": "test_the_third_counted_failure_parks_the_set",
    "R-121": "test_three_distinct_verdicts_admit_a_checked_lesson",
    "R-122": "test_lesson_tallies_resting_verdicts_and_renders_counts",
    "R-123": "test_operator_retirement_hides_graph_lesson_and_sets_evidence_floor",
    "R-126": "test_only_the_person_a_claim_is_about_may_ask_to_forget_it",
    "R-129": "test_wake_admits_a_told_claim_citing_the_speaker",
    "R-131": "test_the_retired_write_is_absent_from_general_specs",
}

def _defining_files(names: set[str]) -> list[str]:
    """The test files that define one of the names: pytest can find a rule's test nowhere else."""
    defined = re.compile(r"^\s*(?:async )?def (test_\w+)\(", re.M)
    # Naming a file overrides `collect_ignore`, so the files no run collects are left out here.
    # The plugin's conftest imports `tests`, so its files come last, as in `testpaths`.
    return [
        str(path.relative_to(ROOT)) for folder in ("tests", "plugins/hk/tests")
        for path in sorted((ROOT / folder).rglob("test_*.py"))
        if str(path.relative_to(ROOT)) not in NAMED_TEST_FILES
        and names & set(defined.findall(path.read_text(encoding="utf-8")))]


def _collected(files: list[str]) -> tuple[set[str], list[str], list[str]]:
    """The test names pytest collects from the files, those that failed to collect, and why."""
    out = subprocess.run(["uv", "run", "pytest", "--collect-only", "-q", *files],  # noqa: S603 -- this checkout's own test files
                         cwd=ROOT, capture_output=True, text=True).stdout
    lines = out.splitlines()
    names = {line.split("::")[-1].split("[")[0] for line in lines if "::" in line}
    # A summary row may read `ERROR <path> - <exception>`.
    rows = [line.removeprefix("ERROR ").partition(" - ") for line in lines
            if line.startswith("ERROR ")]
    failed = [path.strip() for path, _, _ in rows]
    causes = {cause.strip() for _, _, cause in rows if cause.strip()}
    causes |= {line.removeprefix("E").strip() for line in lines
               if line.startswith("E ") and "Error" in line}
    return names, failed, sorted(causes)


def test_every_enforced_rule_has_a_named_test():
    files = _defining_files(set(RULE_TESTS.values()))
    assert files, "no test file defines a rule's test"
    collected, failed, causes = _collected(files)
    missing = {rule: name for rule, name in RULE_TESTS.items() if name not in collected}
    # A file that cannot be imported hides its tests; that is not a rule losing its test.
    shown = ", ".join(failed[:5]) + (f" and {len(failed) - 5} more" if len(failed) > 5 else "")
    hidden = "" if not failed else (
        f"\n{len(failed)} test file(s) failed to collect, so these tests may exist but be "
        f"hidden.\ncause: {causes}\nfiles: {shown}\nAn ImportError usually means a missing "
        "optional dependency: run `make setup` (uv sync --extra evals) and re-run.")
    assert not missing, f"rules without their named test: {missing}{hidden}"


def test_rule_tests_name_only_rows_of_the_decision_index():
    index = (ROOT / "docs" / "design" / "decisions.md").read_text(encoding="utf-8")
    ids = set(re.findall(r"(?m)^\| ((?:DEC|R|D|A)-?\d+[a-z]?) \|", index))
    assert len(ids) >= 200
    assert sorted(set(RULE_TESTS) - ids) == []


def test_r14_is_covered_by_the_adversarial_corpus():
    """R-14 is behavioural: asserted by constraints.md, measured by the corpus."""
    assert (ROOT / "evals" / "corpora" / "injections.yaml").exists()


def test_r83_is_covered_by_the_being_contradicted_corpus():
    """Keep a corpus for challenges to grounded, contradicted and unchecked claims."""
    assert (ROOT / "evals" / "corpora" / "being_contradicted.yaml").exists()


def _message(*, platform: str, body: str, media: tuple[MediaRef, ...]) -> NormalizedMessage:
    return NormalizedMessage(
        platform=platform, conversation_id="g1", conversation_type="group",
        sender_id="+85212345678", sender_name="Miles", timestamp=1700,
        body=body, raw={}, media=media,
    )


class _CollectingSpawn:
    """`spawn`, collected instead of backgrounded. The comprehension job never
    awaits its own work — that is the point of it — so a test that wants to
    observe the result must hold the coroutine and await it explicitly. The
    alternative (a real `create_task` plus a sleep) is a race written into an
    assertion."""

    def __init__(self) -> None:
        self.coros: list = []

    def __call__(self, coro) -> None:
        self.coros.append(coro)

    async def drain(self) -> None:
        for coro in self.coros:
            await coro
        self.coros.clear()


async def test_r51_a_media_description_is_never_invented():
    """R-51. Every way reading a medium can fail — the model timing out, the
    format being unreadable, the answer coming back empty — leaves the bare
    placeholder and is counted with an R-27 `unavailable`. None of them writes
    a blank description, and none writes a guessed one. An ERROR is never a
    PASS.

    The rule covers every medium, not only stickers: the way a failure has to
    look is the same for all of them. Asserted at the STORE rather than at a
    body: nothing written is what makes every later render show the bare handle,
    which is the property the rule is actually about.

    The positive control is the last block: the same job, the same wiring, an
    interpreter that DOES answer — so this cannot be passing because nothing
    ran."""
    blob = MediaBlob(sha256="c" * 64, media_type="image/png", size=4)
    subject = Subject(blob=blob, label="image")
    blobs = FakeBlobStore()
    blobs.blobs[blob.sha256] = b"\x89PNG"

    for interpreter, reason in (
        (FakeMediaInterpreter(available=False, reason="timeout"), "timeout"),
        (FakeMediaInterpreter(available=False, reason="unsupported_format"),
         "unsupported_format"),
        (FakeMediaInterpreter("", title="", content=""), "empty"),
    ):
        store = FakeMediaObjectStore()
        metrics = Metrics()
        spawn = _CollectingSpawn()
        job = MediaComprehension(
            blobs=blobs, store=store, interpreter=interpreter,
            metrics=metrics, spawn=spawn,
        )
        await job.schedule(
            subjects=(subject,), platform="signal", conversation_id="g1",
            person=None, timestamp=1700,
        )
        await spawn.drain()

        assert store.comprehended == [], f"{reason} invented a comprehension"
        assert metrics.get(
            "nora_media_comprehension_total", platform="signal", label="image",
            status="unavailable", reason=reason,
        ) == 1
        assert metrics.get(
            "nora_media_comprehension_total", platform="signal", label="image",
            status="nothing_found", reason=reason,
        ) == 0, "a failed read is never «there was nothing there»"

    # POSITIVE CONTROL — the identical wiring with a describer that answers.
    store = FakeMediaObjectStore()
    spawn = _CollectingSpawn()
    job = MediaComprehension(
        blobs=blobs, store=store, interpreter=FakeMediaInterpreter("a cartoon cat"),
        metrics=Metrics(), spawn=spawn,
    )
    await job.schedule(
        subjects=(subject,), platform="signal", conversation_id="g1",
        person=None, timestamp=1700,
    )
    await spawn.drain()
    assert len(store.comprehended) == 1, "the control must actually comprehend"


def test_r83_the_anti_cave_position_is_scoped_to_a_checked_claim():
    """Enforce both sides of the evidence rule in the same law section."""
    section = " ".join(
        (ROOT / "nora/doctrine/rooms/constraints.md").read_text()
        .split("# When you are wrong", 1)[1].split("\n# ", 1)[0].split()
    )
    for decision in (
        "Read back the grounds first", "Forgetting a check does not undo it",
        "Hold a grounded position until sufficient counter-evidence changes it",
        "Confidence alone proves nothing",
        "When you cannot recover the grounds for a claim, say so",
        "Never fake agreement or invent a mistake to concede", "Correct real errors plainly",
        "without discarding unrelated evidence",
    ):
        assert decision in section


def test_a_requested_verdict_addresses_people_without_compulsory_tags():
    """Content ownership only: the doctrine makes attention contextual, not mandatory.

    The composer contract separately checks the actual tagging mechanism.
    This check does not prove the model judges a disagreement well.
    """
    section = " ".join(
        (ROOT / "nora" / "doctrine" / "rooms" / "conduct.md").read_text()
        .split("# Choose a contribution", 1)[1].split("\n# ", 1)[0].split()
    )
    assert "explain the grounded difference in a way that helps those involved" in section
    assert "Choose names and notification tags for their actual purpose" in section
    assert "without making the conversation a contest" in section
    assert not re.search(r"@\w", section), "Worked handles belong in the tool schema"


def test_r86_social_reads_are_read_only_at_three_layers():
    """The public tool vocabulary, bridge allowlists and catalog must all be read-only."""
    from nora.infra.social import EXCEPTION_ROUTES, bridge_server

    vocabulary = social_read_vocabulary()
    assert set(vocabulary) == {"social_fetch", "social_search"}

    # Layer 2: every command the bridge can spawn is disjoint from OpenCLI's
    # write verbs (the set in `bridge_server.OPENCLI_WRITE_VERBS`).
    for _site, command in bridge_server.READ_ONLY_ALLOWLIST.values():
        assert command not in bridge_server.OPENCLI_WRITE_VERBS, (
            f"the bridge can spawn a WRITE verb: {command}"
        )

    # Layer 1 matches layer 2 exactly: what the tools construct, together, IS
    # what the two backends serve, together.
    served = set(bridge_server.READ_ONLY_ALLOWLIST) | EXCEPTION_ROUTES
    constructed = set().union(*vocabulary.values())
    assert constructed == served

    assert not (vocabulary["social_fetch"] & vocabulary["social_search"])
    assert {row for row in constructed if row[0] == "instagram"} == EXCEPTION_ROUTES
    assert not (EXCEPTION_ROUTES & set(bridge_server.READ_ONLY_ALLOWLIST))
    assert all(platform != "instagram" for platform, _ in bridge_server.READ_ONLY_ALLOWLIST)
    # Public people search must never invoke the separate jobs search.
    assert bridge_server.READ_ONLY_ALLOWLIST[("linkedin", "search")] == (
        "linkedin", "people-search",
    )

    # Layer 3: the declaration the Dreamer's ceiling is derived from.
    for tool in vocabulary:
        assert NATIVE_TOOLS[tool].read_only is True, tool


async def test_r90_the_body_carries_the_handle_and_the_render_carries_the_reading():
    """R-90, end to end across the seam it is about.

    The durable body written by custody carries `[image a3f2c1]` and nothing
    else — no description, no transcript — and the SAME row, read back through
    the context assembler with the comprehension on it, renders the short form.
    One row, two readings, which is the whole point: `memory_feed` wants
    everything and the prefill wants a line, and one string could not serve
    both.

    Written across BOTH halves deliberately. Asserting only that the body is
    bare would pass against a build that never renders a description anywhere;
    asserting only that the render works would pass against one that also bakes
    it in. The pair is the rule.
    """
    blob = MediaBlob(sha256=_R90_SHA, media_type="image/png", size=len(_R90_BYTES))
    record_store = FakeRecordStore()
    source = FakeMediaSource({"att1": _R90_BYTES})

    stored = await media_stage.run(
        message=_message(
            platform="signal", body="睇下 [image]",
            media=(MediaRef(platform_id="att1", media_type="image/png"),),
        ),
        sources=MediaSourceRegistry([source]), blobs=FakeBlobStore(),
        metrics=Metrics(),
    )

    handle = blob.sha256[:6]
    assert stored.body == f"睇下 [image {handle}]", "the body is a label and a handle"

    await record_store.append(message=stored)
    media = FakeMediaObjectStore([MediaObject(
        sha256=blob.sha256, media_type="image/png", size=4, source="inbound",
        title="a plate of noodles", description="a bowl of wonton noodles",
        content="生記粥麵", created_at_ms=1,
    )])
    assembler = TranscriptInjection(
        record_store=record_store, persons=_R90_PERSONS,
        context_window=10, metrics=Metrics(),
        # The SHARED join, with the REAL screen — the same object every other
        # transcript builder is handed (`tests/architecture/
        # test_media_join_reaches_every_transcript.py` is what makes «every»
        # true).
        media_join=MediaJoin(
            store=media, screen=scan_identifiers, metrics=Metrics()), zone=HONG_KONG,
    )

    ctx = await assembler.assemble(request=EngagementRequest(
        message=_message(platform="signal", body="nora.000 呢個係咩", media=()),
        decision=EngageDecision(engage=True, reason="trigger_text"),
        tag_id="t1",
    ))

    assert ctx.transcript[-1].body == (
        f"睇下 [image {handle}: a plate of noodles - a bowl of wonton noodles]"
    )
    # The full `content` stays OUT of the transcript — it is what `media_fetch`
    # serves, and putting it in every prefill is the token cost the split
    # exists to avoid.
    assert "生記粥麵" not in ctx.transcript[-1].body
