"""SQL owners for graph data reads and transaction inputs."""

ENGINE_SQL_OWNERS = (
    # Only the admitted outcome or deed keys on the same snapshot and shared room.
    {
        ("nora.memory.adapters.query_engine_load", "_document_entries"),
        ("nora.memory.adapters.query_engine_load", "_deed_details"),
        ("nora.memory.adapters.query_engine_load", "_speakers"),
    }
    # The naming job's work list, outside every pass: a claim's own note, which the reflection's
    # model wrote, goes back to that model only beside notes the same people may read.
    | {("nora.memory.adapters.reviser", "SqlClaimsToRevise.to_revise"),
       ("nora.memory.adapters.reviser", "SqlClaimsToRevise.fill"),
       ("nora.memory.adapters.plan_places", "SqlPlansToPlace.to_place"),
       ("nora.memory.adapters.plan_places", "SqlPlansToPlace.keep")}
    # The operator's own commands over situations without an end or a day, outside every pass. An
    # open intention only ever keeps one back, so none is hidden from that check.
    | {("nora.memory.adapters.situation_ends", "_hung_on"),
       ("nora.memory.adapters.situation_ends", "SqlOpenSituations.without_end"),
       ("nora.memory.adapters.situation_ends", "SqlOpenSituations.dated"),
       ("nora.memory.adapters.situation_ends", "SqlOpenSituations.plans_without_day"),
       ("nora.memory.adapters.situation_ends", "SqlOpenSituations.on_day"),
       ("nora.memory.adapters.situation_ends", "SqlOpenSituations._said_again"),
       ("nora.memory.adapters.situation_ends", "SqlOpenSituations.stored")}
    # What was learned in a unit and what taught it, for the operator at the host alone, outside
    # every pass: only what reads may see. A correction locks the row it is about to end.
    | {("nora.memory.adapters.lessons", "lessons_on"),
       ("nora.memory.adapters.lesson_corrections", "SqlLessonRetiring._retire_in")}
    # The unit's open matters: what a reflection pass is told of by name, and which of them a new
    # one may be. Both read only what reads may see; a link or a part only ever keeps one back.
    | {("nora.memory.adapters.matters", "open_matters"),
       ("nora.memory.adapters.matters", "matters_like"),
       ("nora.memory.adapters.matters", "_hangs"),
       ("nora.memory.adapters.matters", "_goes_on"),
       ("nora.memory.adapters.matters", "_parts"),
       ("nora.memory.adapters.matters", "SqlMattersToJoin.still_hung"),
       ("nora.memory.adapters.matters", "SqlMattersToJoin.standing_alone")}
    # Which first-hand rows a note repeats, of those its pass was shown: their ids alone leave the
    # read, no word, and only to narrow who may read the note.
    | {("nora.memory.adapters.first_hand", "repeated")}
    # Which of a person's shown claims hang under another shown one, by links they may see.
    | {("nora.memory.adapters.subject_claims", "_under"),
       ("nora.memory.adapters.subject_claims", "_links")}
    # The operator's own command over notes with a copied header, outside every pass and model.
    | {("nora.memory.adapters.note_cleaning", "SqlHeadedNotes.headed"),
       ("nora.memory.adapters.note_cleaning", "SqlHeadedNotes.put")}
    # When somebody last wrote on each platform, for whoever looks after the installation: the time
    # alone, and only of messages that reads may see.
    | {("nora.infra.sql.setup_reads", "SqlSetupReads.last_messages")}
    # Whether she ever said anything, and whether anybody ever looked after her: yes or no alone.
    | {("nora.infra.sql.set_up_steps", "SqlSetUpSteps.she_spoke"),
       ("nora.infra.sql.set_up_links", "_looked_after")}
    # What a pass did, for whoever may manage settings: its occasion, the names of its tools, how
    # its deliveries and its claims ended. No word, person or room leaves the read, and of a
    # private room no pass is asked about.
    | {("nora.infra.sql.usage", "SqlUsage.unit_passes"),
       ("nora.infra.sql.usage", "SqlUsage.unit_pass"),
       ("nora.infra.sql.usage", "_facts.left"),
       ("nora.infra.sql.usage", "SqlUsage.pass_counts"),
       ("nora.infra.sql.usage", "_facts"),
       ("nora.infra.sql.usage", "_whole"),
       ("nora.infra.sql.one_pass", "verdict_of"),
       ("nora.infra.sql.one_pass", "tool_of"),
       ("nora.infra.sql.one_pass", "pass_steps"),
       # What its entry in the audit log counts of it, by the kind of thing alone.
       ("nora.infra.sql.one_pass", "woke_by"),
       ("nora.infra.sql.one_pass", "looked_at"),
       ("nora.infra.sql.one_pass", "came_of"),
       # How many claims and intentions it left: the number alone.
       ("nora.infra.sql.one_pass", "kept")}
    # Which language a unit or a direct room writes in: its name alone leaves the read, never a
    # message, and only messages that reads may see are counted.
    | {("nora.infra.sql.written_language", "SqlWrittenLanguage.__call__")}
    # Which acquaintance is whom and the ids of what tells of them: Clearance is made of these, so
    # they are read before there is one. No word leaves the read, and nobody is shown an id.
    | {("nora.memory.adapters.acquaintance_links", "_ends"),
       ("nora.memory.adapters.acquaintance_links", "_records")}
    # Whom the selected items show, opened again through the same audience.
    | {("nora.memory.adapters.query_engine_sightings", "sighted_people"),
       ("nora.memory.adapters.sighting_limits", "sighting_revoked"),
       ("nora.memory.adapters.sighting_limits", "not_about_sighting")}
    | {
        ("nora.memory.adapters.query_engine_rows", name)
        for name in (
            "_as_of",
            "read_routes",
            "read_versions",
            "_row_revoked",
            "handoff_note_revoked",
            "_stay_place",
            "_stay_label",
            "_stay_kind",
            "_live_rows",
            "_entity_has_successor",
            "_history_rows",
            "_structure_at_route",
            "read_live_structure",
            "live_route_statement",
            "read_known_live_rows",
            "read_media_inputs",
            "media_reading",
            "_held_media",
            "_social_content",
            # The clock projection: a row's later touches at a replay clock.
            "_changed_after",
        )
    }
    # The limits of a member's rows, what many share once; each class is then asked about once.
    | {("nora.memory.adapters.query_engine_classes", name)
       for name in ("_path", "read_classed_rows")}
    # The content of rows already admitted, by the same projections of their tables.
    | {("nora.memory.adapters.query_engine_reuse", name)
       for name in ("_live_contents", "read_contents")}
    | {
        # The clock projection: a row's versions held at a replay clock.
        ("nora.memory.adapters.query_engine_held", name)
        for name in ("apply_time_bounds", "read_apply_time", "_held_version", "held_join")
    }
    | {
        # The clock projection's search side: one set per statement, never per candidate.
        ("nora.memory.adapters.query_engine_clock", name)
        for name in ("_source_rows", "_changed_exchanges")
    }
    | {
        ("nora.memory.adapters.query_engine_session", name)
        for name in (
            "SqlGraphRead.entity_keys",
            "SqlGraphRead.activity_rows",
            "SqlGraphRead.message_keys",
            "SqlGraphRead.anchor_keys",
            "SqlGraphRead._anchor_rows",
        )
    }
    | {
        # Item-match keys only: the matcher opens each through the delivery room's audience.
        ("nora.memory.adapters.query_engine_items", name)
        for name in ("_presence", "_social", "_watch", "item_keys")
    }
    | {("nora.memory.adapters.query_engine_edges", name)
       for name in ("_newest_links", "adjacent_ids", "adjacent_structure", "read_edges",
                    "successor_keys")}
    | {
        ("nora.memory.adapters.query_engine_search", name)
        for name in (
            "lexical_ranks",
            "newest_scope",
            "_newest",
            "_talks",
            "lexical_ids",
            "_lexical_key_count",
            "_lexical_range",
            "_newest_lexical_scope",
            "_merge_room_keys",
            "_window_candidates",
            "stored_vector",
            "vector_ids",
            "_exact_vector_scope",
            "_ordered_vector_keys",
            "_approximate_vector_ids",
            "rerank_vector_ids",
            "_note_lexical_only",
        )
    }
    # The rows of a scope the search above selected, by the words they hold.
    | {("nora.memory.adapters.query_engine_words", name)
       for name in ("word_ranks", "_weighed", "_with_word", "_held", "_named")}
    # The ids alone of what no read may show, to leave out the talks that hold one.
    | {("nora.infra.sql.graph_revocations", name)
       for name in ("withdrawn_messages", "exchange_revoked")}
    | {
        ("nora.memory.adapters.query_engine_ranges", name)
        for name in (
            "_about_items",
            "about_items",
            "_unsent",
            "unsent_rows",
            "_kinds",
            "enrichment_keys",
            "occurrence_counts",
            "delivery_keys",
            "standing_candidates",
            "settled_candidates",
            "deed_candidates",
            "open_anchor_ids",
            # What hangs under an open matter, by every version of it, and whether one goes on:
            # a wide filter, judged again over the rows the reader may see.
            "ties",
            "matter_at",
            "listed",
            "deed_ids_serving",
            "stop_ids",
            "change_askers",
            "newest_room_items",
            "preceding_verdict_ids",
            "preceding_gathering_ids",
            # Whether a chat that may change hands holds a private word: yes or no alone.
            "private_line_said",
            # What was sent for a settled plan and what followed: ids, times and rooms alone.
            "own_words",
            "said_next",
        )
    }
    | {
        ("nora.memory.adapters.query_engine_matches", name)
        for name in (
            "_indexed", "_messages", "_exchange_citations", "_kind_statement",
            "exact_matches", "ranked_matches", "_claims_about", "exchange_rows",
            "time_matches", "_of_time",
        )
    }
    # Each id is then admitted like any other: by the search, or as a version of a shown entity.
    | {("nora.memory.adapters.query_engine_entities", name)
       for name in ("nearest_entities", "versions_of", "notes_about")}
    # The member's holdings range, each row admitted by their clearance on the same snapshot; of
    # admitted rows only whose each message is, that it stands, which pictures it carried and what
    # they show, and of which all they came from still stands, so that the others are told less.
    | {("nora.memory.adapters.query_engine_holdings", name)
       for name in ("holding_candidates", "_candidates", "_paths", "open_holding_ids",
                    "_leaving", "outbound_edge_ids", "_facts", "message_facts", "message_media",
                    "newest_media", "media_shown")}
    # A member's query: what the index and a row's links can tell of the limits of a page, and the
    # rows told as another. They answer ids alone, each then admitted like any other.
    | {("nora.memory.adapters.query_engine_walk", name)
       for name in ("may_be_read", "_ends_given", "_links", "_told_as",
                    "_Around.read")}
    # Of what its search may find, the words alone, to be told as a page shows them: none leaves the
    # read, and a row is only ever found by less. `message_words` is of talks already in the scope.
    | {("nora.memory.adapters.query_engine_shown", name)
       for name in ("_steps", "_searchable", "_texts", "_told_text")}
    | {("nora.memory.adapters.query_engine_told", "message_words")}
    # Ids of a unit's open situations in the rooms of the member's clearance, the newest first, and
    # of their links to a thing; each is then admitted under that clearance like any other row.
    | {("nora.memory.adapters.query_engine_situations", name)
       for name in ("_batch", "_linked")}
    | {("nora.memory.adapters.query_engine_standing", name)
       for name in ("_under", "_known", "_standing", "standing_ids")}
    # Of rows already admitted: whether each says anything, the one row it only holds and the
    # lines of its newest claims. They answer ids alone, each then admitted like any other.
    | {("nora.memory.adapters.query_engine_told", name)
       for name in ("_stands", "_newest", "_worded", "_picture", "says_something",
                    "_alone", "_held_alone", "_saying_nothing", "_silent", "note_edge_ids")}
    # Past days on the portal's map: only the people, circles and units its targets name, which
    # the map read mints from who may see whom. `_trip` alone names a trip by its id, to learn
    # whose it is and when, and shows nothing by itself. No row goes to a model.
    | {("nora.memory.adapters.query_engine_days", name)
       for name in ("_computed", "_place", "_episodes", "_trip", "_recorded",
                    "SqlPastDays.episodes", "SqlPastDays.readings", "SqlPastDays.trip")}
    | {("nora.memory.adapters.query_engine_places", name)
       for name in ("member_place_ids", "home_work_place_ids")}
    | {
        ("nora.memory.adapters.query_engine_review", name)
        for name in (
            "due_guesses",
            "_due_lessons",
            "lesson_evidence_ids",
            "audience_guess_ids",
        )
    }
    # Learned skills: live heads and their cited rows, on the audience snapshot that scopes them,
    # and whether a unit holds any before that audience read is opened.
    | {("nora.memory.adapters.query_engine_skills", name)
       for name in ("live_skills", "any_live_skill")}
    | {
        ("nora.memory.adapters.query_engine_replay", name)
        for name in (
            "ready_page",
            "ready_page_statement",
            "unavailable_inputs",
        )
    }
)


# The history of one operational table, named in the query itself: no graph row can be in the
# answer. `test_operational_history_reads_name_their_table` proves it for each of them.
OPERATIONAL_HISTORY_OWNERS = {
    # What was given and taken back, for whoever may read the statements that stand there.
    ("nora.infra.sql.statement_changes", "_held"): "access_statement",
    ("nora.infra.sql.statement_changes", "changes_of"): "access_statement",
}

# These readers supply transaction inputs for observation, registry repair, or admission.
# Their payloads do not go to a model. Graph reads enter the engine above.
WRITE_SQL_OWNERS = {
    # Locks the inferred links of a row and copies them to the revision that replaces it.
    ("nora.memory.adapters.write_engine", "_carry_inferred"),
    # The operator's counts of group rooms: only which rooms and which accounts of Nora, no row.
    ("nora.app.recognition_check", "_chats"),
    # The operator's exposure repair: the ids, links and scopes it decides from, and the links it
    # rewrites. Only counts are printed; nothing reaches a model.
    *(("nora.memory.adapters.exposure_repair", name)
      for name in ("_links", "_withdrawn", "_parents", "_edges")),
    ("nora.infra.sql.activity", "_promote"),
    ("nora.infra.sql.activity", "SqlActivityStore._coplay"),
    # Transaction input for closing one named witness. No row goes to a model.
    ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch.named_answer"),
    ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch.named_message"),
    ("nora.memory.adapters.condition_matcher", "_opened"),
    # Transaction inputs for an item match: whether retention removed its items, and the health
    # of their sources. Its items themselves are opened through the engine; no row goes to a model.
    ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch._expired_since"),
    ("nora.memory.adapters.condition_sources", "ConditionSources.items"),
    ("nora.infra.sql.record_store", "_latest_edit"),
    ("nora.infra.sql.registry_routes", "_stage_page"),
    ("nora.infra.sql.item_retention", "_lock_message_rooms"),
    ("nora.subject.sandbox_trial", "_prune_exchange_edges"),
    # Copies a source row's versions to its unit copies inside registration; returns nothing.
    ("nora.infra.sql.history", "copy_versions"),
    # Reads the parent ids a copied stay's or trip's source versions name, for registration.
    ("nora.memory.adapters.stored_row_registration", "_unit_parents"),
    # Returns only the keys of images a restore batch did not insert, to skip their versions.
    ("nora.infra.sql.snapshot_at", "_unrestored"),
    # An exchange's or deed's edge write asks whether a row it rests on is about the room's
    # hub; one boolean leaves SQL.
    ("nora.infra.sql.cognitive_graph_store", "followed_room_hub"),
    # Derives media items from their registered messages; returns only a row count.
    ("nora.infra.sql.media_items", "derivation"),
    ("nora.infra.sql.media_items", "derive_media_items"),
    # Copies a message's stimulus keys and instant to its new media items.
    ("nora.infra.sql.media_items", "_raise_stimuli"),
    # Resolves the visible post placements for recording its first reading stimulus.
    ("nora.infra.sql.social_item_writes", "SocialItemWrites._raise_reading"),
    ("nora.infra.sql.held_media", "social_item_hidden"),
    # Whether a cited post was ever place-tagged; one boolean limits the citing row.
    ("nora.infra.sql.social_item_writes", "held_place"),
    # Replay readiness: whether a touch's sender is Nora's; one boolean leaves SQL.
    ("nora.infra.sql.graph_replay_prepare", "_own_sender"),
    ("nora.memory.adapters.admission_rows", "SqlAdmissionRows._batch"),
    # Which acquaintances a held row is about, for the row that revises it: their ids alone.
    ("nora.memory.adapters.admission_rows", "_about_lineages"),
    # Children of an ended parent wait for reconsideration: the proactive gate and the
    # verify sweep read which are held; ids and one request stimulus leave SQL.
    ("nora.memory.adapters.ended_parents", "held_children"),
    ("nora.memory.adapters.ended_parents", "held_intentions"),
    ("nora.memory.adapters.ended_parents", "request_reconsideration"),
    # The statements those are built from, and whether a person's stop reaches one intention:
    # one boolean, read by the runner, the store and the watch sweep.
    *(("nora.memory.adapters.ended_parents", name)
      for name in ("_reconsidered", "_served", "stop_of", "stopped_steps", "on_hold",
                   "stopped_by_person")),
    # Admission checks whether the cited outcome is a document write or a finished delegated
    # job, or a claim is nora-only.
    ("nora.memory.adapters.admission_rows", "_document_write"),
    ("nora.memory.adapters.admission_rows", "_finished_job"),
    ("nora.memory.adapters.admission_rows", "_about_nora_only"),
    # A stop's own transaction: the locked row it ends, and whether a delivery of it was first.
    # A refusal reason or one boolean leaves SQL; no row reaches a model.
    ("nora.memory.adapters.thread_stops", "SqlThreadStops._stop_in"),
    ("nora.memory.adapters.thread_stops", "_went_out"),
    # Whether a delivery about to be reserved was withdrawn; one boolean.
    ("nora.memory.adapters.thread_stops", "withdrawn"),
    ("nora.memory.adapters.memory_intake", "SqlMemoryIntake._lock_exchange_sources"),
    # A deleting forget reads the ids of the touches it removes, for the support recount.
    ("nora.memory.adapters.memory_intake", "_touches_of"),
    # What is planned for a day: the poller's rhythm takes one boolean of it, and the operator's
    # nightly check only the ids of pairs. No row goes to a model or a member.
    ("nora.memory.adapters.open_events", "open_events"),
    # Counts today's reserved acts and folds deeds from stored pass items; no model read.
    ("nora.memory.adapters.act_store", "SqlActStore.count_since"),
    ("nora.memory.adapters.act_store", "_settled_deed_id"),
    ("nora.memory.adapters.act_store", "read_deed_items"),
    ("nora.memory.adapters.act_store", "_write_deed_edges"),
    # A refold keeps a forgotten deed withheld; one boolean leaves SQL.
    ("nora.memory.adapters.act_store", "_deed_forgotten"),
    # Wake settlement checks whether claimed deeds have a standing answer, and an answer
    # covers only the obligations its own wake claimed.
    ("nora.memory.adapters.wake_claims", "_unanswered_deed_claims"),
    ("nora.memory.adapters.wake_claims", "owed_deed_revisions"),
    ("nora.memory.adapters.wake_claims", "_job_outcome_revision"),
    # A wake never claims a forgotten deed's stimulus.
    ("nora.memory.adapters.wake_claims", "_deed_forgotten"),
    # A learned skill's admission checks: its unit's skill names and retirement times (re-read
    # under the unit lock) and its cited deeds' passes, verdicts and tool calls. Only a refusal
    # reason and the cited id the proposal already named leave admission.
    ("nora.memory.adapters.skill_reads", "skill_inventory"),
    ("nora.memory.adapters.skill_reads", "skill_deeds"),
    # Whether deeds' answers stood a day with no reply: their requests and requesters, the turns'
    # sent answers and any reply quoting them, in one batch. Only each standing and requester id
    # leave; no row reaches a model.
    ("nora.memory.adapters.skill_reads", "answer_standings"),
    # A retire's confirming trait id under the claim write; a miss refuses as stale_base.
    ("nora.memory.adapters.write_engine",
     "SqlGraphWriteEngine.persist_admitted_proposal.before_write"),
} | {
    # Support recount under the claim-unit lock: cited times and scope feed one tally row.
    ("nora.memory.adapters.claim_support", name)
    for name in (
        "SqlClaimSupport.rebuild", "_cited_evidence",
    )
} | {
    # Skill tally recount in the admission or verdict write: which resting intentions found a
    # skill tool unavailable; only support and contradiction counts are written.
    ("nora.memory.adapters.lesson_tally", "_source_down"),
    # Passes that loaded a skill since it was written, and the live skills with a recent pass that
    # the verifier tick re-tallies: only support and contradiction counts are written.
    ("nora.memory.adapters.skill_reads", "loaded_answers"),
    ("nora.memory.adapters.lesson_tally", "rebuild_skill_tallies"),
    ("nora.memory.adapters.lesson_tally", "skills_to_recount"),
    # The same counts for a member's read, on its snapshot: every verdict and deed passes that
    # member's row rule before it counts, and only the two counts leave.
    ("nora.memory.adapters.lesson_tally", "skill_tally_within"),
} | {
    # Finds claims citing revoked evidence under the claim-unit lock; returns claim keys only.
    ("nora.memory.adapters.support_revocation", name)
    for name in ("claims_citing_revoked", "derived_revoked")
} | {
    # The presence fold's own commit: appends each event once, proves source health from
    # presence polls, and cites events from the visible episodes it wrote; never a read surface.
    ("nora.infra.sql.presence_events", name)
    for name in (
        "_proof", "record_presence_events", "cite_episode_events", "cite_colocation_events",
    )
} | {
    ("nora.infra.sql.graph_exchanges", name)
    for name in (
        "SqlExchanges.lock_message", "SqlExchanges.refresh_message",
        "SqlExchanges.rebuild_exchanges",
        "SqlExchanges._refresh_room", "SqlExchanges._refold", "SqlExchanges._retire",
        "SqlExchanges._messages", "_write_edges",
    )
} | {
    # Window stimulus marking reads stored source keys to raise GraphStimulus rows; no model read.
    ("nora.subject.window_mark", name)
    for name in (
        "_reject_unknown_sources", "_mark_messages", "_mark_media_items", "_mark_edits",
        "_mark_touches", "_mark_plain_source", "_mark_social_items", "_mark_disputes",
        "_mark_watch_results", "_mark_failed_acts", "mark_gap", "_still_there",
    )
} | {
    ("nora.subject.window_presence", name)
    for name in (
        "_current_build", "_episode_floors", "_observation_time", "_circle_collection_started",
        "_load_unit_episodes", "_record_or_restimulate", "mark_presence_events",
    )
} | {
    # Window poller scheduling reads wake/proactive operational states; no model read.
    ("nora.memory.adapters.review_anchors", "SqlReviewTargets.upcoming_guesses"),
    ("nora.memory.adapters.wake_claims", "SqlWakeClaims.next_window_step"),
    ("nora.subject.window_run", "_opening_state"),
    ("nora.subject.window_run", "_proactive_due"),
    ("nora.subject.window_run", "_proactive_state"),
    ("nora.subject.window_run", "_recorded_wakes"),
    ("nora.subject.window_run", "owning_wake_passes"),
    # Which of the unit's claims never closed: claimant, state, ids and time, for an error alone.
    ("nora.subject.window_run", "left_undone"),
} | {
    # An invented story's own trial, which began in an empty database: what stands there is held
    # against the story, what Nora sent decides which replies of the story's people are due, and
    # what she did goes into the run's evidence. No row goes to a model.
    ("nora.subject.story_readback", name)
    for name in (
        "require_as_played", "require_nothing_later", "what_she_did", "_rows", "called_forth",
    )
} | {
    # Recognition's inputs: which social items a unit still holds bytes for, whether a person may
    # be named in one, and which sightings to hide or end. No row goes to a model.
    ("nora.media.adapters.held_items", f"SqlHeldItems.{name}")
    for name in (
        "_posters", "_media", "_media_by", "_items", "item", "posters", "pictures",
        "waiting", "count_waiting", "unlooked", "_newest", "new_since", "units", "withdrawn",
    )
} | {
    # The gallery: a unit's readable posts for one person's own screen, and the small copies of
    # their bytes. Memory's member read decides whom it opens for. No row goes to a model.
    ("nora.infra.sql.held_media", "readable"),
    ("nora.infra.sql.held_media", "held_media"),
    ("nora.infra.sql.held_media", "shown_media"),
    ("nora.infra.sql.gallery_notices", "tell_media"),
    ("nora.infra.sql.item_retention", "_tell_of_its_pictures"),
    ("nora.media.adapters.gallery_store", "SqlGallery._off"),
    ("nora.media.adapters.gallery_store", "SqlGallery.page"),
    ("nora.media.adapters.gallery_store", "SqlGallery.medium"),
    ("nora.media.adapters.gallery_store", "SqlGallery.showing"),
    ("nora.media.adapters.small_copy_store", "SqlSmallCopies._posters"),
    # Which recorded items the poller may still give their file: the item keys alone.
    ("nora.infra.sql.social_item_writes", "SocialItemWrites.without_file"),
    # Whose choice to ask before a read: the posters' ids alone.
    ("nora.infra.sql.social_choice_store", "SqlSocialChoiceStore._posters"),
    ("nora.media.adapters.small_copy_store", "SqlSmallCopies.without_copy"),
    ("nora.media.adapters.small_copy_store", "SqlSmallCopies.let_go"),
    ("nora.memory.adapters.sighting_limits", "named_by"),
    ("nora.media.adapters.gallery_store", "_texts"),
} | {
    # The files people sent, for one person's own screen: within the rooms of their clearance,
    # which is asked again about each row. No row goes to a model.
    ("nora.infra.sql.attachment_notices", name)
    for name in ("files_as_sent", "carries_files", "_tell")
} | {
    ("nora.media.adapters.attachment_store", name)
    for name in ("_files", "admitted", "after_place", "the_file", "SqlAttachments.page",
                 "SqlAttachments.file")
} | {
    # The pictures among them, for the gallery and for their small copies, by the same rule.
    ("nora.infra.sql.sent_media", name)
    for name in ("is_a_picture", "readable_messages", "newest_edit", "sent_pictures")
} | {
    ("nora.media.adapters.sent_media_store", "SqlSentMedia.page"),
    ("nora.media.adapters.sent_media_store", "SqlSentMedia.medium"),
    ("nora.media.adapters.sent_media_store", "SqlSentMedia.of_messages"),
    ("nora.infra.sql.attachment_notices", "tell_small_copies"),
    ("nora.media.adapters.small_copy_store", "SqlSmallCopies._shown"),
} | {
    # Those of group rooms: which wait for a look, and whom she recognised in one that its
    # reader is already shown. A name is told beside its message, never as a row of its own.
    ("nora.infra.sql.room_pictures", "named_in_rooms"),
    ("nora.media.adapters.room_pictures", "SqlRoomPictures.waiting"),
    ("nora.memory.adapters.room_picture_names", "SqlRoomPictureNames._read"),
    # Which of a read's own sightings and pictures it may tell of: it only keeps rows back.
    ("nora.memory.adapters.room_sightings", "RoomSightings.untold"),
    ("nora.memory.adapters.room_sightings", "RoomSightings.looks"),
} | {
    ("nora.media.adapters.face_references", "SqlFaceReferences.nameable"),
    ("nora.media.adapters.face_operations", "SqlFaceOperations.name_own_face"),
    ("nora.media.adapters.face_operations", "SqlFaceOperations.name_own_face._effect"),
    ("nora.memory.adapters.told_sightings", "_standing_in"),
    ("nora.memory.adapters.told_sightings", "SqlToldSightings.others"),
    ("nora.memory.adapters.told_sightings", "SqlToldSightings.tell"),
    ("nora.memory.adapters.sightings", "_shows"),
    ("nora.memory.adapters.sightings", "_with_pictures"),
    ("nora.memory.adapters.sightings", "_pictures"),
    ("nora.memory.adapters.sightings", "tell_names_lost"),
    ("nora.memory.adapters.sightings", "SightingErasure.erase_resting"),
    ("nora.memory.adapters.sightings", "SightingErasure.rested_on"),
    ("nora.memory.adapters.sightings", "SightingErasure.taken_back"),
    ("nora.memory.adapters.sightings", "_of_item"),
    ("nora.memory.adapters.sightings", "hold_nameable"),
    ("nora.memory.adapters.sightings", "SightingErasure.erase_reference"),
    ("nora.memory.adapters.sightings", "SightingErasure._hide"),
    ("nora.memory.adapters.sightings", "SqlSightings.of"),
    ("nora.memory.adapters.sightings", "SqlSightings.people"),
    ("nora.memory.adapters.sightings", "SqlSightings.ended"),
} | OPERATIONAL_HISTORY_OWNERS.keys()

# Unit scope and capture binding changed sibling code; these reads are unchanged.
UNCHANGED_SIBLING_SITES = frozenset({
    # Clocking the visible place leaves the revoked-copy fallback guard intact.
    ("nora.infra.sql.presence", "PresenceStore.places_for", "3a78c3742b543a3abe3d"),
    ("evals.journey_graph", "JourneyGraph._capture_ids", "78cb9ac63674376e4874"),
    ("evals.journey_graph", "JourneyGraph._read_owner", "0bb9a6a3709f5f167e74"),
    ("evals.journey_graph", "JourneyGraph._read_owner", "a58a3ea4334196e360d5"),
    ("nora.subject.effects", "effect_boundary", "b607eb1b4cd6eddfbf02"),
    # Dropping the citation's excluded-persons filter leaves the delete-marker reads intact.
    ("nora.memory.adapters.subject_claims", "_citations", "67e15503e945928b027f"),
    ("nora.memory.adapters.subject_claims", "_citations", "d3f2217b8272e422445f"),
    # The history scope no longer compares an image's excluded persons; its entity read is intact.
    ("nora.subject.effects", "_history_scope", "8728000815f056217d70"),
    ("nora.subject.effects", "_history_scope", "f32e1d8754900139bebc"),
    # Reading the tag-everyone flag beside the text leaves the edit timestamp reads intact.
    ("nora.infra.sql.record_store", "SqlRecordStore.find_edited", "0aa71d1bac86493d63bc"),
    ("nora.infra.sql.record_store", "SqlRecordStore.find_edited", "6c5fcc5ed556ad64cd79"),
    # The memory before the graph is no longer copied; the emptiness probe is intact.
    ("nora.infra.sql.snapshot_at", "_refuse_a_target_that_holds_rows", "798207f21d08cd0ccbdf"),
})
