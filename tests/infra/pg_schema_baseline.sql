"end" timestamp with time zone,
"end" timestamp with time zone,
"from" timestamp with time zone NOT NULL,
"position" integer NOT NULL,
"position" smallint NOT NULL,
"to" timestamp with time zone NOT NULL,
"when" timestamp with time zone,
"when" timestamp with time zone,
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$$;
$_$;
$_$;
$_$;
$_$;
$_$;
$_$;
$_$;
$_$;
$_$;
$q$, CASE TG_OP WHEN 'INSERT' THEN 'new_rows' ELSE 'old_rows' END) INTO keys;
$q$, new_key, TG_TABLE_NAME, new_part) INTO content;
$q$, old_key, TG_TABLE_NAME, old_part) INTO access;
$q$, old_key, new_key, TG_TABLE_NAME, old_part, new_part) INTO content, access;
$q$, rows_query) INTO content;
'%s.identities, %s.lineage)';
'(SELECT * FROM new_rows LIMIT 10000)' END;
'AND NOT EXISTS (SELECT FROM %I episode '
'AND episode.graph_id = search.graph_id AND episode.build_id = %s)',
'AND unit IS NOT NULL AND graph_id IS NOT NULL ORDER BY unit, graph_id',
'DELETE FROM graph_search search WHERE search.table_name = %L '
'ORDER BY to_jsonb(t)->>''recorded_at'' DESC NULLS LAST LIMIT 1',
'SELECT to_jsonb(s) FROM %I s WHERE s.unit = $1 AND s.%I = $2',
'SELECT unit, graph_id FROM %I WHERE build_id = %s '
'WHERE episode.unit = search.unit '
'^document:([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})$')::uuid
'caveat', coalesce(caveat, '')
'conversation_id', parent->>'conversation_id',
'description', concat_ws(E'\n', summary, caveat),
'document', concat_ws(E'\n',
'forget'::text AS owner_kind,
'hide'::text AS owner_kind,
'instance'::text AS parent_kind,
'origin_room', d.platform || ':' || d.conversation_id,
'place_label', coalesce((
'presence_stays', 'presence_trips', 'rollup_colocation', 'rollup_outing'
'strict $.root.** ? (@.type() == "object" && @.type == "Markdown")') #>> '{props,text}', 400)
'summary', coalesce(summary, ''),
'text', CASE
'title', coalesce(p_object->>'title', ''),
'ts', item->>'ts');
'unit', p_unit, 'graph_id', p_id, 'table_name', p_source,
'unit'::text AS parent_kind,
((o.unit = p_unit OR o.unit = '' OR p_unit IS NULL) AND o.key_kind = p_source
(OLD.id, OLD.kind, OLD.cause, OLD.actor, OLD.service_instance_id, OLD.unit_id,
(OLD.status, OLD.status_code, OLD.error_type, OLD.ended_at, OLD.duration_ms)
(SELECT jsonb_agg(DISTINCT jsonb_build_array(unit, was)) FROM pairs
(SELECT jsonb_agg(DISTINCT k) FROM (
(SELECT string_agg(node #>> '{props,title}', ' / ' ORDER BY ord)
(SELECT to_jsonb(mo) FROM media_objects mo WHERE mo.sha256 = p_sha256)
(excluded.text, excluded.table_name, excluded.state, excluded.exposure, excluded.origin_room, excluded.identities, excluded.lineage, excluded.occurred_at, excluded.asserted_at, excluded.valid_from, excluded.valid_to);
(f.id)::text AS owner_id
(m.id)::text AS owner_id
(o.unit = p_unit AND o.key_kind = 'graph' AND o.key_value = p_id) OR
(p.platform, p.room, p.ts)
(unit, family, native_key, build_id, revoked_at, restored)
(unit, family, native_key, build_id, revoked_at, restored)
(unit, family, native_key, build_id, revoked_at, restored)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
)
) AS item WHERE item->>'sha256' ~ '^[0-9a-f]{64}$'
) AS reading
) INTO image USING p_unit, p_id;
) LOOP
) OR EXISTS (
) OR EXISTS (
) OR EXISTS (
) OR EXISTS (
) OR EXISTS (
) SELECT array_agg(id) INTO retired FROM changed;
) SELECT least(min(from_ms), low), greatest(max(until_ms), high), count(*)
) THEN
) WITH ORDINALITY AS l(leaf, ord)
) c(k)),
) compared WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
) compared WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
) p
) parted GROUP BY source, scope, outcome, part ORDER BY source, scope, part;
) parted GROUP BY source, scope, outcome, part ORDER BY source, scope, part;
) s ON true
))
))
), 'unlabelled place')
), family(id) AS (
), touches(room, ts) AS (
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
);
12, '0'), 32, '0')::uuid
ADD CONSTRAINT access_statement_pkey PRIMARY KEY (id);
ADD CONSTRAINT account_relink_pkey PRIMARY KEY (id);
ADD CONSTRAINT activity_admission_pkey PRIMARY KEY (event_key);
ADD CONSTRAINT activity_event_pkey PRIMARY KEY (id);
ADD CONSTRAINT activity_head_pkey PRIMARY KEY (person_id, source, account_key);
ADD CONSTRAINT activity_session_pkey PRIMARY KEY (id);
ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);
ADD CONSTRAINT analytics_watermark_pkey PRIMARY KEY (deriver_name, subject_id);
ADD CONSTRAINT artifacts_pkey PRIMARY KEY (id);
ADD CONSTRAINT artifacts_slug_key UNIQUE (slug);
ADD CONSTRAINT assess_report_pkey PRIMARY KEY (id);
ADD CONSTRAINT audit_log_count_entry_fkey FOREIGN KEY (entry_id) REFERENCES public.audit_log(id) ON DELETE CASCADE;
ADD CONSTRAINT audit_log_count_pkey PRIMARY KEY (entry_id, part, sort);
ADD CONSTRAINT audit_log_parent_fkey FOREIGN KEY (parent_id) REFERENCES public.audit_log(id) ON DELETE SET NULL;
ADD CONSTRAINT audit_log_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(id) ON DELETE SET NULL;
ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);
ADD CONSTRAINT audit_log_room_fkey FOREIGN KEY (room_id) REFERENCES public.room(id) ON DELETE SET NULL;
ADD CONSTRAINT audit_log_service_instance_fkey FOREIGN KEY (service_instance_id) REFERENCES public.service_instance(id);
ADD CONSTRAINT audit_log_taken_up_by_fkey FOREIGN KEY (taken_up_by_id) REFERENCES public.audit_log(id) ON DELETE SET NULL;
ADD CONSTRAINT audit_log_target_entry_fkey FOREIGN KEY (entry_id) REFERENCES public.audit_log(id) ON DELETE CASCADE;
ADD CONSTRAINT audit_log_target_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(id) ON DELETE SET NULL;
ADD CONSTRAINT audit_log_target_pkey PRIMARY KEY (entry_id, "position");
ADD CONSTRAINT audit_log_target_resource_fkey FOREIGN KEY (resource_id) REFERENCES public.resource(id);
ADD CONSTRAINT audit_log_unit_fkey FOREIGN KEY (unit_id) REFERENCES public.unit(id);
ADD CONSTRAINT audit_log_usage_entry_fkey FOREIGN KEY (entry_id) REFERENCES public.audit_log(id) ON DELETE CASCADE;
ADD CONSTRAINT audit_log_usage_pkey PRIMARY KEY (entry_id);
ADD CONSTRAINT blob_tombstone_pkey PRIMARY KEY (id);
ADD CONSTRAINT bridge_action_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id);
ADD CONSTRAINT bridge_action_pkey PRIMARY KEY (action_id);
ADD CONSTRAINT bridge_event_alias_event_ref_fkey FOREIGN KEY (event_ref) REFERENCES public.bridge_event(id);
ADD CONSTRAINT bridge_event_alias_pkey PRIMARY KEY (event_id);
ADD CONSTRAINT bridge_event_pkey PRIMARY KEY (id);
ADD CONSTRAINT bridge_work_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.bridge_event(id);
ADD CONSTRAINT bridge_work_pkey PRIMARY KEY (id);
ADD CONSTRAINT browser_tasks_pkey PRIMARY KEY (id);
ADD CONSTRAINT ck_computer_events_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_fetched_pages_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_media_item_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_message_delete_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_message_edit_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_message_reaction_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_messages_delivery_status CHECK ((delivery_status = ANY (ARRAY['pending'::text, 'sent'::text, 'failed'::text, 'uncertain'::text, 'withheld'::text]))) NOT VALID;
ADD CONSTRAINT ck_messages_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_platform_object_state_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_platform_observation_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_corridors_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_derived_places_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_event_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_occupancy_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_place_rhythm_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_places_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_stays_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_presence_trips_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_rollup_colocation_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_rollup_daybook_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_rollup_outing_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_rollup_response_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_rollup_tie_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_social_item_count_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_social_item_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_social_item_state_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_social_poll_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT ck_tool_call_log_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))) NOT VALID;
ADD CONSTRAINT claim_support_pkey PRIMARY KEY (claim_id, unit);
ADD CONSTRAINT cognition_carry_pkey PRIMARY KEY (id);
ADD CONSTRAINT cognition_self_wake_pkey PRIMARY KEY (id);
ADD CONSTRAINT cognition_self_wake_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.cognition_session(id);
ADD CONSTRAINT cognition_session_close_pkey PRIMARY KEY (id);
ADD CONSTRAINT cognition_session_pkey PRIMARY KEY (id);
ADD CONSTRAINT cognition_wake_outcome_pkey PRIMARY KEY (id);
ADD CONSTRAINT cognition_wake_pkey PRIMARY KEY (id);
ADD CONSTRAINT comprehend_result_pkey PRIMARY KEY (id);
ADD CONSTRAINT comprehend_web_page_pkey PRIMARY KEY (id);
ADD CONSTRAINT compute_job_lease_pkey PRIMARY KEY (job_id);
ADD CONSTRAINT compute_jobs_pkey PRIMARY KEY (id);
ADD CONSTRAINT computer_events_pkey PRIMARY KEY (id);
ADD CONSTRAINT computer_exports_pkey PRIMARY KEY (id);
ADD CONSTRAINT computer_sessions_pkey PRIMARY KEY (id);
ADD CONSTRAINT computer_tasks_pkey PRIMARY KEY (id);
ADD CONSTRAINT config_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT connection_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(operation_id);
ADD CONSTRAINT connection_pkey PRIMARY KEY (service);
ADD CONSTRAINT consolidation_watermark_pkey PRIMARY KEY (consolidator_name, scope_id);
ADD CONSTRAINT credential_connection_fkey FOREIGN KEY (service) REFERENCES public.connection(service);
ADD CONSTRAINT credential_event_pkey PRIMARY KEY (id);
ADD CONSTRAINT credential_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(operation_id);
ADD CONSTRAINT credential_pkey PRIMARY KEY (service, name, state);
ADD CONSTRAINT credential_version_key UNIQUE (service, name, operation_id);
ADD CONSTRAINT culture_head_revision_id_fkey FOREIGN KEY (head_revision_id) REFERENCES public.culture_revision(id);
ADD CONSTRAINT culture_pkey PRIMARY KEY (key);
ADD CONSTRAINT culture_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT decision_log_pkey PRIMARY KEY (id);
ADD CONSTRAINT deploy_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT dispute_pkey PRIMARY KEY (id);
ADD CONSTRAINT doctrine_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT document_state_pkey PRIMARY KEY (id);
ADD CONSTRAINT documents_pkey PRIMARY KEY (id);
ADD CONSTRAINT drafts_pkey PRIMARY KEY (id);
ADD CONSTRAINT dream_schedule_state_pkey PRIMARY KEY (adaptor_name, scope_id);
ADD CONSTRAINT entity_merged_into_fkey FOREIGN KEY (merged_into) REFERENCES public.legacy_entity(id);
ADD CONSTRAINT entity_pkey PRIMARY KEY (id);
ADD CONSTRAINT event_revision_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.events(id);
ADD CONSTRAINT event_revision_parent_revision_id_fkey FOREIGN KEY (parent_revision_id) REFERENCES public.event_revision(id);
ADD CONSTRAINT event_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT event_rsvps_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.events(id);
ADD CONSTRAINT event_rsvps_pkey PRIMARY KEY (id);
ADD CONSTRAINT events_pkey PRIMARY KEY (id);
ADD CONSTRAINT exchange_observation_pkey PRIMARY KEY (id);
ADD CONSTRAINT exchange_observation_scope_id_act_message_ids_key UNIQUE (scope_id, act, message_ids);
ADD CONSTRAINT expired_coverage_pkey PRIMARY KEY (id);
ADD CONSTRAINT extraction_attempt_extraction_id_fkey FOREIGN KEY (extraction_id) REFERENCES public.extraction(id);
ADD CONSTRAINT extraction_attempt_pkey PRIMARY KEY (id);
ADD CONSTRAINT extraction_claim_extraction_id_fkey FOREIGN KEY (extraction_id) REFERENCES public.extraction(id);
ADD CONSTRAINT extraction_claim_pkey PRIMARY KEY (id);
ADD CONSTRAINT extraction_pkey PRIMARY KEY (id);
ADD CONSTRAINT extraction_queue_extraction_id_fkey FOREIGN KEY (extraction_id) REFERENCES public.extraction(id);
ADD CONSTRAINT extraction_queue_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE SET NULL;
ADD CONSTRAINT extraction_queue_pkey PRIMARY KEY (id);
ADD CONSTRAINT face_reference_pkey PRIMARY KEY (id);
ADD CONSTRAINT fact_asserter_fact_id_fkey FOREIGN KEY (fact_id) REFERENCES public.fact(id) ON DELETE CASCADE;
ADD CONSTRAINT fact_asserter_pkey PRIMARY KEY (fact_id, person_id, message_id);
ADD CONSTRAINT fact_candidate_pkey PRIMARY KEY (id);
ADD CONSTRAINT fact_candidate_triple_key UNIQUE (unit, subject_id, predicate, object);
ADD CONSTRAINT fact_entity_pkey PRIMARY KEY (id);
ADD CONSTRAINT fact_entity_unit_name_key UNIQUE (unit, canonical_name);
ADD CONSTRAINT fact_object_entity_id_fkey FOREIGN KEY (object_entity_id) REFERENCES public.fact_entity(id);
ADD CONSTRAINT fact_pkey PRIMARY KEY (id);
ADD CONSTRAINT fact_premise_fact_id_fkey FOREIGN KEY (fact_id) REFERENCES public.fact(id) ON DELETE CASCADE;
ADD CONSTRAINT fact_premise_pkey PRIMARY KEY (fact_id, premise_fact_id);
ADD CONSTRAINT fact_premise_premise_fact_id_fkey FOREIGN KEY (premise_fact_id) REFERENCES public.fact(id) ON DELETE CASCADE;
ADD CONSTRAINT fact_superseded_by_fkey FOREIGN KEY (superseded_by) REFERENCES public.fact(id);
ADD CONSTRAINT feature_change_person_id_id_key UNIQUE (person_id, id);
ADD CONSTRAINT feature_change_pkey PRIMARY KEY (number);
ADD CONSTRAINT fetched_pages_pkey PRIMARY KEY (conversation_id, url);
ADD CONSTRAINT fk_activity_event_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_activity_event_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_activity_session_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_activity_session_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_claim_registry FOREIGN KEY (id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_claim_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_claim_support_claim FOREIGN KEY (claim_id, unit) REFERENCES public.claim(id, unit);
ADD CONSTRAINT fk_claim_support_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_claim_support_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_cognition_session_close_session_id FOREIGN KEY (session_id) REFERENCES public.cognition_session(id);
ADD CONSTRAINT fk_computer_events_act FOREIGN KEY (act_id, unit) REFERENCES public.nora_act(id, unit);
ADD CONSTRAINT fk_computer_events_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_computer_events_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_dispute_claim FOREIGN KEY (claim_id, unit) REFERENCES public.claim(id, unit);
ADD CONSTRAINT fk_dispute_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_dispute_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_edge_dst FOREIGN KEY (dst_id, unit) REFERENCES public.registry(id, unit);
ADD CONSTRAINT fk_edge_registry FOREIGN KEY (id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_edge_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_edge_src FOREIGN KEY (src_id, unit) REFERENCES public.registry(id, unit);
ADD CONSTRAINT fk_entity_registry FOREIGN KEY (id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_entity_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_fetched_pages_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_fetched_pages_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_forget_request_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_forget_request_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_graph_deed_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_graph_deed_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_graph_exchange_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_graph_exchange_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_graph_replay_receipt_input_parent FOREIGN KEY (unit, pass_id) REFERENCES public.graph_replay_receipt(unit, pass_id) ON DELETE CASCADE;
ADD CONSTRAINT fk_graph_search_registry FOREIGN KEY (graph_id, unit) REFERENCES public.registry(id, unit);
ADD CONSTRAINT fk_graph_stimulus_claim_stimulus FOREIGN KEY (unit, kind, graph_id, occurrence) REFERENCES public.graph_stimulus(unit, kind, graph_id, occurrence);
ADD CONSTRAINT fk_graph_stimulus_revision FOREIGN KEY (revision_id, unit) REFERENCES public.registry(id, unit);
ADD CONSTRAINT fk_graph_stimulus_row FOREIGN KEY (graph_id, unit) REFERENCES public.registry(id, unit);
ADD CONSTRAINT fk_intention_registry FOREIGN KEY (id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_intention_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_intention_stop_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_intention_stop_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_intention_stop_intention FOREIGN KEY (intention_id, unit) REFERENCES public.intention(id, unit);
ADD CONSTRAINT fk_intention_verdict_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_intention_verdict_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_intention_verdict_intention FOREIGN KEY (intention_id, unit) REFERENCES public.intention(id, unit);
ADD CONSTRAINT fk_intention_verdict_witness FOREIGN KEY (witness_id, unit) REFERENCES public.registry(id, unit);
ADD CONSTRAINT fk_lesson_tally_claim FOREIGN KEY (claim_id, unit) REFERENCES public.claim(id, unit);
ADD CONSTRAINT fk_lesson_tally_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_lesson_tally_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_media_item_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_media_item_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_message_delete_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_message_delete_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_message_edit_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_message_edit_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_message_reaction_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_message_reaction_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_messages_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_messages_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_nora_act_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_nora_act_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_nora_act_outcome_act FOREIGN KEY (act_id, unit) REFERENCES public.nora_act(id, unit);
ADD CONSTRAINT fk_nora_act_outcome_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_nora_act_outcome_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_nora_act_outcome_id FOREIGN KEY (act_id) REFERENCES public.nora_act(id);
ADD CONSTRAINT fk_nora_pass_output_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_nora_pass_output_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_platform_object_state_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_platform_object_state_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_platform_observation_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_platform_observation_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_corridors_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_corridors_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_derived_places_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_derived_places_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_event_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_event_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_occupancy_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_occupancy_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_place_rhythm_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_place_rhythm_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_places_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_places_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_stays_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_stays_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_trips_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_presence_trips_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_colocation_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_colocation_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_coplay_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_coplay_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_daybook_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_daybook_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_outing_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_outing_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_response_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_response_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_tie_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_rollup_tie_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_item_count_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_item_count_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_item_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_item_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_item_state_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_item_state_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_poll_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_social_poll_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_tool_call_log_act FOREIGN KEY (act_id, unit) REFERENCES public.nora_act(id, unit);
ADD CONSTRAINT fk_tool_call_log_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_tool_call_log_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_watch_result_edge FOREIGN KEY (watch_edge, unit) REFERENCES public.edge(id, unit);
ADD CONSTRAINT fk_watch_result_graph_registry FOREIGN KEY (graph_id, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT fk_watch_result_graph_replaces FOREIGN KEY (replaces, unit, kind) REFERENCES public.registry(id, unit, kind);
ADD CONSTRAINT forget_request_pkey PRIMARY KEY (id);
ADD CONSTRAINT geocode_cache_pkey PRIMARY KEY (lat_rounded, lng_rounded);
ADD CONSTRAINT graph_aggregate_revocation_pkey PRIMARY KEY (unit, family, native_key);
ADD CONSTRAINT graph_arrival_pkey PRIMARY KEY (unit, message_id, revision);
ADD CONSTRAINT graph_claim_revocation_pkey PRIMARY KEY (unit, graph_id);
ADD CONSTRAINT graph_exchange_pkey PRIMARY KEY (unit, graph_id);
ADD CONSTRAINT graph_media_revocation_pkey PRIMARY KEY (unit, sha256, owner_kind, owner_id);
ADD CONSTRAINT graph_refusal_pkey PRIMARY KEY (id);
ADD CONSTRAINT graph_replay_ready_state_pkey PRIMARY KEY (unit);
ADD CONSTRAINT graph_restore_revocation_pkey PRIMARY KEY (unit, key_kind, key_value);
ADD CONSTRAINT host_connection_pkey PRIMARY KEY (service);
ADD CONSTRAINT instagram_summons_comment_id_key UNIQUE (comment_id);
ADD CONSTRAINT instagram_summons_message_id_key UNIQUE (message_id);
ADD CONSTRAINT instagram_summons_pkey PRIMARY KEY (id);
ADD CONSTRAINT intention_stop_pkey PRIMARY KEY (id);
ADD CONSTRAINT language_observation_message_id_canonical_form_sense_key UNIQUE (message_id, canonical_form, sense);
ADD CONSTRAINT language_observation_pkey PRIMARY KEY (id);
ADD CONSTRAINT lesson_pkey PRIMARY KEY (id);
ADD CONSTRAINT lesson_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT managed_account_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_account_pkey PRIMARY KEY (account_id);
ADD CONSTRAINT managed_alias_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_alias_pkey PRIMARY KEY (former_person_id);
ADD CONSTRAINT managed_identifier_account_fkey FOREIGN KEY (account_id) REFERENCES public.managed_account(account_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_identity_hold_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE CASCADE;
ADD CONSTRAINT managed_identity_hold_pkey PRIMARY KEY (person_id, operation_id);
ADD CONSTRAINT managed_link_decision_pkey PRIMARY KEY (operation_id);
ADD CONSTRAINT managed_link_decision_request_fkey FOREIGN KEY (request_id) REFERENCES public.managed_link_request(request_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_link_delivery_request_fkey FOREIGN KEY (request_id) REFERENCES public.managed_link_request(request_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_link_request_pkey PRIMARY KEY (request_id);
ADD CONSTRAINT managed_membership_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_membership_support_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_membership_support_pkey PRIMARY KEY (person_id, scope_kind, scope_id, source);
ADD CONSTRAINT managed_observation_pkey PRIMARY KEY (service, collection, scope_kind, scope_id);
ADD CONSTRAINT managed_operation_id_key UNIQUE (id);
ADD CONSTRAINT managed_operation_pkey PRIMARY KEY (operation_id);
ADD CONSTRAINT managed_person_id_key UNIQUE (id);
ADD CONSTRAINT managed_person_kratos_identity_id_key UNIQUE (kratos_identity_id);
ADD CONSTRAINT managed_person_pkey PRIMARY KEY (person_id);
ADD CONSTRAINT managed_scoped_name_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(operation_id) ON DELETE RESTRICT;
ADD CONSTRAINT managed_scoped_name_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE CASCADE;
ADD CONSTRAINT media_item_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;
ADD CONSTRAINT media_objects_pkey PRIMARY KEY (sha256);
ADD CONSTRAINT memo_pkey PRIMARY KEY (id);
ADD CONSTRAINT memo_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT memory_edge_pkey PRIMARY KEY (src_kind, src_id, rel, dst_kind, dst_id);
ADD CONSTRAINT memory_index_state_pkey PRIMARY KEY (id);
ADD CONSTRAINT memory_node_pkey PRIMARY KEY (id);
ADD CONSTRAINT memory_projection_queue_pkey PRIMARY KEY (kind, source_id);
ADD CONSTRAINT memory_work_item_input_key UNIQUE (source_kind, source_id, unit, input_hash);
ADD CONSTRAINT memory_work_item_pkey PRIMARY KEY (id);
ADD CONSTRAINT message_delete_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;
ADD CONSTRAINT message_delete_pkey PRIMARY KEY (id);
ADD CONSTRAINT message_edit_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;
ADD CONSTRAINT message_edit_pkey PRIMARY KEY (id);
ADD CONSTRAINT message_reaction_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;
ADD CONSTRAINT message_reaction_pkey PRIMARY KEY (id);
ADD CONSTRAINT messages_pkey PRIMARY KEY (id);
ADD CONSTRAINT model_call_pkey PRIMARY KEY (id);
ADD CONSTRAINT model_price_pkey PRIMARY KEY (model, source, valid_from);
ADD CONSTRAINT music_lists_pkey PRIMARY KEY (unit);
ADD CONSTRAINT music_queue_pkey PRIMARY KEY (id);
ADD CONSTRAINT music_session_pkey PRIMARY KEY (guild_id);
ADD CONSTRAINT music_songs_pkey PRIMARY KEY (id);
ADD CONSTRAINT music_sounds_pkey PRIMARY KEY (song);
ADD CONSTRAINT music_sounds_song_fkey FOREIGN KEY (song) REFERENCES public.music_songs(id) ON DELETE CASCADE;
ADD CONSTRAINT nora_act_outcome_pkey PRIMARY KEY (id);
ADD CONSTRAINT nora_act_pkey PRIMARY KEY (id);
ADD CONSTRAINT nora_pass_output_pkey PRIMARY KEY (id);
ADD CONSTRAINT note_candidate_pkey PRIMARY KEY (id);
ADD CONSTRAINT note_candidate_probe_key UNIQUE (unit, probe);
ADD CONSTRAINT note_entity_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.fact_entity(id);
ADD CONSTRAINT note_entity_note_id_fkey FOREIGN KEY (note_id) REFERENCES public.note(id);
ADD CONSTRAINT note_entity_pkey PRIMARY KEY (note_id, entity_id);
ADD CONSTRAINT note_merge_decision_duplicate_fkey FOREIGN KEY (duplicate_id) REFERENCES public.note(id);
ADD CONSTRAINT note_merge_decision_pkey PRIMARY KEY (id);
ADD CONSTRAINT note_merge_decision_survivor_fkey FOREIGN KEY (survivor_id) REFERENCES public.note(id);
ADD CONSTRAINT note_pkey PRIMARY KEY (id);
ADD CONSTRAINT note_replaced_by_fkey FOREIGN KEY (replaced_by) REFERENCES public.note(id);
ADD CONSTRAINT note_revision_note_id_fkey FOREIGN KEY (note_id) REFERENCES public.note(id);
ADD CONSTRAINT note_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT notebook_entry_pkey PRIMARY KEY (id);
ADD CONSTRAINT notebook_entry_revision_base_revision_id_fkey FOREIGN KEY (base_revision_id) REFERENCES public.notebook_entry_revision(id);
ADD CONSTRAINT notebook_entry_revision_entry_id_fkey FOREIGN KEY (entry_id) REFERENCES public.notebook_entry(id);
ADD CONSTRAINT notebook_entry_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT notified_device_pkey PRIMARY KEY (id);
ADD CONSTRAINT otp_attempt_pkey PRIMARY KEY (id);
ADD CONSTRAINT otp_challenge_pkey PRIMARY KEY (challenge_id);
ADD CONSTRAINT otp_claim_pkey PRIMARY KEY (challenge_id);
ADD CONSTRAINT pending_pass_stimulus_pkey PRIMARY KEY (unit, pass_id);
ADD CONSTRAINT person_look_pkey PRIMARY KEY (person_id);
ADD CONSTRAINT pk_claim PRIMARY KEY (id, unit);
ADD CONSTRAINT pk_document_operation PRIMARY KEY (actor, id);
ADD CONSTRAINT pk_document_revision PRIMARY KEY (document_id, revision);
ADD CONSTRAINT pk_edge PRIMARY KEY (id, unit);
ADD CONSTRAINT pk_entity PRIMARY KEY (id, unit);
ADD CONSTRAINT pk_face_operation PRIMARY KEY (actor, id);
ADD CONSTRAINT pk_face_refusal PRIMARY KEY (person_id, picture_sha256);
ADD CONSTRAINT pk_face_weighed PRIMARY KEY (unit, graph_id);
ADD CONSTRAINT pk_file_uploads PRIMARY KEY (person_id, key);
ADD CONSTRAINT pk_graph_deed PRIMARY KEY (unit, graph_id);
ADD CONSTRAINT pk_graph_replay_ready_input PRIMARY KEY (unit, graph_id);
ADD CONSTRAINT pk_graph_replay_receipt PRIMARY KEY (unit, pass_id);
ADD CONSTRAINT pk_graph_replay_receipt_input PRIMARY KEY (unit, graph_id, pass_id);
ADD CONSTRAINT pk_graph_replay_unknown_input PRIMARY KEY (unit, graph_id);
ADD CONSTRAINT pk_graph_search PRIMARY KEY (graph_id, unit);
ADD CONSTRAINT pk_graph_stimulus PRIMARY KEY (unit, kind, graph_id, occurrence);
ADD CONSTRAINT pk_graph_stimulus_claim PRIMARY KEY (unit, kind, graph_id, occurrence, claimant);
ADD CONSTRAINT pk_intention PRIMARY KEY (id, unit);
ADD CONSTRAINT pk_intention_verdict PRIMARY KEY (intention_id, unit);
ADD CONSTRAINT pk_lesson_tally PRIMARY KEY (claim_id, unit);
ADD CONSTRAINT pk_managed_identifier PRIMARY KEY (platform, kind, value);
ADD CONSTRAINT pk_managed_link_delivery PRIMARY KEY (request_id, side);
ADD CONSTRAINT pk_managed_membership PRIMARY KEY (person_id, scope_kind, scope_id);
ADD CONSTRAINT pk_managed_scoped_name PRIMARY KEY (person_id, scope_kind, scope_id);
ADD CONSTRAINT pk_media_item PRIMARY KEY (message_id, sha256);
ADD CONSTRAINT pk_memory_operation PRIMARY KEY (actor, id);
ADD CONSTRAINT pk_music_operations PRIMARY KEY (actor, id);
ADD CONSTRAINT pk_music_work PRIMARY KEY (kind, subject);
ADD CONSTRAINT pk_notified_device_operation PRIMARY KEY (actor, id);
ADD CONSTRAINT pk_person_consent PRIMARY KEY (person_id, consent);
ADD CONSTRAINT pk_place_operation PRIMARY KEY (actor, id);
ADD CONSTRAINT pk_registry PRIMARY KEY (id, unit);
ADD CONSTRAINT platform_address_native_id_key UNIQUE (platform, of_space, native_id);
ADD CONSTRAINT platform_address_pkey PRIMARY KEY (id);
ADD CONSTRAINT platform_address_room_fkey FOREIGN KEY (room_id, platform) REFERENCES public.room(id, platform);
ADD CONSTRAINT platform_address_space_fkey FOREIGN KEY (space_id, platform) REFERENCES public.space(id, platform);
ADD CONSTRAINT platform_object_state_pkey PRIMARY KEY (id);
ADD CONSTRAINT platform_observation_delivered_fkey FOREIGN KEY (delivered_message_id) REFERENCES public.messages(id) ON DELETE SET NULL;
ADD CONSTRAINT platform_observation_pkey PRIMARY KEY (id);
ADD CONSTRAINT platform_observation_target_fkey FOREIGN KEY (target_message_id) REFERENCES public.messages(id) ON DELETE SET NULL;
ADD CONSTRAINT portal_open_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_corridor_speed_pkey PRIMARY KEY (subject_id, corridor_id, hour_of_week);
ADD CONSTRAINT presence_corridors_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_derived_places_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_event_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_fixes_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_member_state_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_occupancy_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_place_rhythm_pkey PRIMARY KEY (subject_id, place_id);
ADD CONSTRAINT presence_stays_pkey PRIMARY KEY (id);
ADD CONSTRAINT presence_trips_pkey PRIMARY KEY (id);
ADD CONSTRAINT profile_dispute_pkey PRIMARY KEY (id);
ADD CONSTRAINT profile_line_pkey PRIMARY KEY (id);
ADD CONSTRAINT profile_pkey PRIMARY KEY (key);
ADD CONSTRAINT reasoning_strip_log_pkey PRIMARY KEY (id);
ADD CONSTRAINT relation_evidence_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.legacy_entity(id);
ADD CONSTRAINT relation_evidence_pkey PRIMARY KEY (id);
ADD CONSTRAINT relation_evidence_relation_id_fkey FOREIGN KEY (relation_id) REFERENCES public.legacy_relation(id);
ADD CONSTRAINT relation_pkey PRIMARY KEY (id);
ADD CONSTRAINT relation_superseded_by_fkey FOREIGN KEY (superseded_by) REFERENCES public.legacy_relation(id);
ADD CONSTRAINT reminders_pkey PRIMARY KEY (id);
ADD CONSTRAINT rendered_claim_pkey PRIMARY KEY (conversation_id, kind, row_key);
ADD CONSTRAINT resource_channel_listing_pkey PRIMARY KEY (guild_id);
ADD CONSTRAINT resource_channel_observation_pkey PRIMARY KEY (guild_id, channel_id);
ADD CONSTRAINT resource_id_kind_key UNIQUE (id, kind);
ADD CONSTRAINT resource_kind_slug_key UNIQUE (kind, slug);
ADD CONSTRAINT resource_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(id);
ADD CONSTRAINT resource_pkey PRIMARY KEY (id);
ADD CONSTRAINT resource_waiting_for_fkey FOREIGN KEY (waiting_for_id) REFERENCES public.managed_person(id);
ADD CONSTRAINT revision_blob_pkey PRIMARY KEY (sha256);
ADD CONSTRAINT rollup_build_pkey PRIMARY KEY (id);
ADD CONSTRAINT rollup_colocation_pkey PRIMARY KEY (id);
ADD CONSTRAINT rollup_coplay_pkey PRIMARY KEY (id);
ADD CONSTRAINT rollup_daybook_pkey PRIMARY KEY (id);
ADD CONSTRAINT rollup_fold_state_pkey PRIMARY KEY (build_id, subject_id);
ADD CONSTRAINT rollup_outing_pkey PRIMARY KEY (id);
ADD CONSTRAINT rollup_response_pkey PRIMARY KEY (id);
ADD CONSTRAINT rollup_tie_pkey PRIMARY KEY (id);
ADD CONSTRAINT room_exchange_pkey PRIMARY KEY (scope_id, act, participants);
ADD CONSTRAINT room_hold_pkey PRIMARY KEY (room);
ADD CONSTRAINT room_id_platform_key UNIQUE (id, platform);
ADD CONSTRAINT room_lexeme_pkey PRIMARY KEY (scope_id, canonical_form, sense);
ADD CONSTRAINT room_name_pkey PRIMARY KEY (platform, chat_id);
ADD CONSTRAINT room_pkey PRIMARY KEY (id);
ADD CONSTRAINT room_portrait_pkey PRIMARY KEY (scope_id);
ADD CONSTRAINT room_resource_fkey FOREIGN KEY (id, kind) REFERENCES public.resource(id, kind);
ADD CONSTRAINT room_roster_pkey PRIMARY KEY (id);
ADD CONSTRAINT room_space_fkey FOREIGN KEY (space_id, unit_id, platform) REFERENCES public.space(id, unit_id, platform) ON UPDATE CASCADE;
ADD CONSTRAINT room_unit_fkey FOREIGN KEY (unit_id) REFERENCES public.unit(id);
ADD CONSTRAINT room_unit_label_key UNIQUE (unit_id, label);
ADD CONSTRAINT row_history_pkey PRIMARY KEY (id);
ADD CONSTRAINT self_tension_pkey PRIMARY KEY (id);
ADD CONSTRAINT service_instance_pkey PRIMARY KEY (id);
ADD CONSTRAINT setting_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(operation_id) ON DELETE RESTRICT;
ADD CONSTRAINT setting_pkey PRIMARY KEY (name);
ADD CONSTRAINT setting_request_pkey PRIMARY KEY (person_id, id);
ADD CONSTRAINT small_copy_pkey PRIMARY KEY (original_sha256);
ADD CONSTRAINT social_item_count_pkey PRIMARY KEY (id);
ADD CONSTRAINT social_item_pkey PRIMARY KEY (id);
ADD CONSTRAINT social_item_state_pkey PRIMARY KEY (id);
ADD CONSTRAINT social_perception_pkey PRIMARY KEY (id);
ADD CONSTRAINT social_poll_pkey PRIMARY KEY (id);
ADD CONSTRAINT source_health_pkey PRIMARY KEY (id);
ADD CONSTRAINT source_health_stretch_pkey PRIMARY KEY (id);
ADD CONSTRAINT space_id_platform_key UNIQUE (id, platform);
ADD CONSTRAINT space_id_unit_platform_key UNIQUE (id, unit_id, platform);
ADD CONSTRAINT space_pkey PRIMARY KEY (id);
ADD CONSTRAINT space_resource_fkey FOREIGN KEY (id, kind) REFERENCES public.resource(id, kind);
ADD CONSTRAINT space_unit_fkey FOREIGN KEY (unit_id) REFERENCES public.unit(id);
ADD CONSTRAINT standing_commitment_pkey PRIMARY KEY (id);
ADD CONSTRAINT standing_commitment_revision_pkey PRIMARY KEY (id, revision);
ADD CONSTRAINT standing_decision_pkey PRIMARY KEY (id);
ADD CONSTRAINT standing_decision_revision_pkey PRIMARY KEY (id, revision);
ADD CONSTRAINT standing_pkey PRIMARY KEY (platform, conversation_id);
ADD CONSTRAINT standing_revision_pkey PRIMARY KEY (id);
ADD CONSTRAINT standing_thread_pkey PRIMARY KEY (id);
ADD CONSTRAINT standing_thread_revision_pkey PRIMARY KEY (id, revision);
ADD CONSTRAINT sticker_index_pkey PRIMARY KEY (platform, fetch_token);
ADD CONSTRAINT stimulus_claim_pkey PRIMARY KEY (id);
ADD CONSTRAINT stimulus_pending_pkey PRIMARY KEY (id);
ADD CONSTRAINT stimulus_pkey PRIMARY KEY (id);
ADD CONSTRAINT stimulus_retraction_pkey PRIMARY KEY (id);
ADD CONSTRAINT tag_debounce_state_pkey PRIMARY KEY (platform, conversation_id);
ADD CONSTRAINT tag_trace_pkey PRIMARY KEY (id);
ADD CONSTRAINT tool_call_log_pkey PRIMARY KEY (id);
ADD CONSTRAINT tool_permit_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(id);
ADD CONSTRAINT tool_permit_pkey PRIMARY KEY (resource_id, audience, tool_server);
ADD CONSTRAINT tool_permit_resource_fkey FOREIGN KEY (resource_id, resource_kind) REFERENCES public.resource(id, kind);
ADD CONSTRAINT turn_verdict_pkey PRIMARY KEY (tag_id);
ADD CONSTRAINT unit_erasure_pkey PRIMARY KEY (id);
ADD CONSTRAINT unit_erasure_slug_key UNIQUE (slug);
ADD CONSTRAINT unit_pkey PRIMARY KEY (id);
ADD CONSTRAINT unit_place_pkey PRIMARY KEY (id);
ADD CONSTRAINT unit_resource_fkey FOREIGN KEY (id, kind) REFERENCES public.resource(id, kind);
ADD CONSTRAINT uq_access_statement UNIQUE NULLS NOT DISTINCT (subject_id, action, resource_kind, resource_key, effect, source);
ADD CONSTRAINT uq_activity_event_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_activity_session_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_bridge_event_source UNIQUE (platform, account_key, source_digest);
ADD CONSTRAINT uq_bridge_work_obligation UNIQUE (event_id, kind, ordinal);
ADD CONSTRAINT uq_browser_tasks_target UNIQUE (scope, instance, target_id);
ADD CONSTRAINT uq_claim_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_claim_support_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_computer_events_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_computer_events_operation_phase UNIQUE (operation_id, phase);
ADD CONSTRAINT uq_dispute_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_edge_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_entity_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_extraction_arrival UNIQUE (platform, origin_room, source_key);
ADD CONSTRAINT uq_extraction_attempt UNIQUE (extraction_id, attempt);
ADD CONSTRAINT uq_extraction_claim UNIQUE (extraction_id, ordinal);
ADD CONSTRAINT uq_extraction_queue_message UNIQUE (message_id);
ADD CONSTRAINT uq_fetched_pages_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_forget_request_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_graph_deed_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_graph_exchange_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_intention_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_intention_stop_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_intention_stop_intention UNIQUE (intention_id, unit);
ADD CONSTRAINT uq_intention_verdict_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_lesson_tally_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_managed_authority_block_subject UNIQUE NULLS NOT DISTINCT (subject_id);
ADD CONSTRAINT uq_media_item_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_memory_node_kind_source UNIQUE (kind, source_id);
ADD CONSTRAINT uq_message_delete_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_message_edit_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_message_reaction_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_messages_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_music_queue_guild_position UNIQUE (guild_id, "position");
ADD CONSTRAINT uq_music_songs_unit_locator UNIQUE (unit, locator);
ADD CONSTRAINT uq_nora_act_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_nora_act_id_unit UNIQUE (id, unit);
ADD CONSTRAINT uq_nora_act_outcome_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_nora_pass_output_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_notified_device_address UNIQUE (address);
ADD CONSTRAINT uq_notified_device_session UNIQUE (session_id);
ADD CONSTRAINT uq_occupancy_bin UNIQUE (subject_id, place_id, hour_of_week);
ADD CONSTRAINT uq_platform_object_state_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_platform_object_state_object UNIQUE NULLS NOT DISTINCT (platform, account_key, conversation_id, thread, source_kind, object_ref, unit);
ADD CONSTRAINT uq_platform_observation_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_platform_observation_source UNIQUE (platform, account_key, source_digest);
ADD CONSTRAINT uq_presence_corridors_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_derived_places_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_event_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_occupancy_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_place_rhythm_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_places_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_places_unit UNIQUE NULLS NOT DISTINCT (circle_id, place_id, unit);
ADD CONSTRAINT uq_presence_stays_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_presence_trips_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_registry_id_unit_kind UNIQUE (id, unit, kind);
ADD CONSTRAINT uq_rollup_colocation_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_rollup_coplay_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_rollup_daybook_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_rollup_outing_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_rollup_response_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_rollup_tie_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_social_item_count_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_social_item_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_social_item_state_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_social_poll_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_tag_trace_turn_id UNIQUE (turn_id);
ADD CONSTRAINT uq_tool_call_log_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT uq_unit_place_name UNIQUE (unit, name_key);
ADD CONSTRAINT uq_watch_result_graph_replaces UNIQUE (replaces);
ADD CONSTRAINT version_announcements_pkey PRIMARY KEY (version, platform, conversation_id);
ADD CONSTRAINT video_readings_pkey PRIMARY KEY (sha256, provider, model, chunk_seconds, chunk_max, reading_digest);
ADD CONSTRAINT watch_result_pkey PRIMARY KEY (id);
ADD CONSTRAINT work_hold_pkey PRIMARY KEY (work);
ALTER SEQUENCE public.relation_evidence_id_seq OWNED BY public.legacy_relation_evidence.id;
ALTER TABLE ONLY public.access_statement
ALTER TABLE ONLY public.access_statement
ALTER TABLE ONLY public.account_relink
ALTER TABLE ONLY public.activity_admission
ALTER TABLE ONLY public.activity_event
ALTER TABLE ONLY public.activity_event
ALTER TABLE ONLY public.activity_event
ALTER TABLE ONLY public.activity_event
ALTER TABLE ONLY public.activity_head
ALTER TABLE ONLY public.activity_session
ALTER TABLE ONLY public.activity_session
ALTER TABLE ONLY public.activity_session
ALTER TABLE ONLY public.activity_session
ALTER TABLE ONLY public.alembic_version
ALTER TABLE ONLY public.analytics_watermark
ALTER TABLE ONLY public.artifacts
ALTER TABLE ONLY public.artifacts
ALTER TABLE ONLY public.assess_report
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log
ALTER TABLE ONLY public.audit_log_count
ALTER TABLE ONLY public.audit_log_count
ALTER TABLE ONLY public.audit_log_target
ALTER TABLE ONLY public.audit_log_target
ALTER TABLE ONLY public.audit_log_target
ALTER TABLE ONLY public.audit_log_target
ALTER TABLE ONLY public.audit_log_usage
ALTER TABLE ONLY public.audit_log_usage
ALTER TABLE ONLY public.blob_tombstone
ALTER TABLE ONLY public.bridge_action
ALTER TABLE ONLY public.bridge_action
ALTER TABLE ONLY public.bridge_event
ALTER TABLE ONLY public.bridge_event
ALTER TABLE ONLY public.bridge_event_alias
ALTER TABLE ONLY public.bridge_event_alias
ALTER TABLE ONLY public.bridge_work
ALTER TABLE ONLY public.bridge_work
ALTER TABLE ONLY public.bridge_work
ALTER TABLE ONLY public.browser_tasks
ALTER TABLE ONLY public.browser_tasks
ALTER TABLE ONLY public.claim
ALTER TABLE ONLY public.claim
ALTER TABLE ONLY public.claim
ALTER TABLE ONLY public.claim
ALTER TABLE ONLY public.claim_support
ALTER TABLE ONLY public.claim_support
ALTER TABLE ONLY public.claim_support
ALTER TABLE ONLY public.claim_support
ALTER TABLE ONLY public.claim_support
ALTER TABLE ONLY public.cognition_carry
ALTER TABLE ONLY public.cognition_self_wake
ALTER TABLE ONLY public.cognition_self_wake
ALTER TABLE ONLY public.cognition_session
ALTER TABLE ONLY public.cognition_session_close
ALTER TABLE ONLY public.cognition_session_close
ALTER TABLE ONLY public.cognition_wake
ALTER TABLE ONLY public.cognition_wake_outcome
ALTER TABLE ONLY public.comprehend_result
ALTER TABLE ONLY public.comprehend_web_page
ALTER TABLE ONLY public.compute_job_lease
ALTER TABLE ONLY public.compute_jobs
ALTER TABLE ONLY public.computer_events
ALTER TABLE ONLY public.computer_events
ALTER TABLE ONLY public.computer_events
ALTER TABLE ONLY public.computer_events
ALTER TABLE ONLY public.computer_events
ALTER TABLE ONLY public.computer_events
ALTER TABLE ONLY public.computer_exports
ALTER TABLE ONLY public.computer_sessions
ALTER TABLE ONLY public.computer_tasks
ALTER TABLE ONLY public.config_revision
ALTER TABLE ONLY public.connection
ALTER TABLE ONLY public.connection
ALTER TABLE ONLY public.consolidation_watermark
ALTER TABLE ONLY public.credential
ALTER TABLE ONLY public.credential
ALTER TABLE ONLY public.credential
ALTER TABLE ONLY public.credential
ALTER TABLE ONLY public.credential_event
ALTER TABLE ONLY public.culture
ALTER TABLE ONLY public.culture
ALTER TABLE ONLY public.culture_revision
ALTER TABLE ONLY public.decision_log
ALTER TABLE ONLY public.deploy_revision
ALTER TABLE ONLY public.dispute
ALTER TABLE ONLY public.dispute
ALTER TABLE ONLY public.dispute
ALTER TABLE ONLY public.dispute
ALTER TABLE ONLY public.dispute
ALTER TABLE ONLY public.doctrine_revision
ALTER TABLE ONLY public.document_operation
ALTER TABLE ONLY public.document_revision
ALTER TABLE ONLY public.document_state
ALTER TABLE ONLY public.documents
ALTER TABLE ONLY public.drafts
ALTER TABLE ONLY public.dream_schedule_state
ALTER TABLE ONLY public.edge
ALTER TABLE ONLY public.edge
ALTER TABLE ONLY public.edge
ALTER TABLE ONLY public.edge
ALTER TABLE ONLY public.edge
ALTER TABLE ONLY public.edge
ALTER TABLE ONLY public.entity
ALTER TABLE ONLY public.entity
ALTER TABLE ONLY public.entity
ALTER TABLE ONLY public.entity
ALTER TABLE ONLY public.event_revision
ALTER TABLE ONLY public.event_revision
ALTER TABLE ONLY public.event_revision
ALTER TABLE ONLY public.event_rsvps
ALTER TABLE ONLY public.event_rsvps
ALTER TABLE ONLY public.events
ALTER TABLE ONLY public.exchange_observation
ALTER TABLE ONLY public.exchange_observation
ALTER TABLE ONLY public.expired_coverage
ALTER TABLE ONLY public.extraction
ALTER TABLE ONLY public.extraction_attempt
ALTER TABLE ONLY public.extraction_attempt
ALTER TABLE ONLY public.extraction_attempt
ALTER TABLE ONLY public.extraction_claim
ALTER TABLE ONLY public.extraction_claim
ALTER TABLE ONLY public.extraction_claim
ALTER TABLE ONLY public.extraction_queue
ALTER TABLE ONLY public.extraction_queue
ALTER TABLE ONLY public.extraction_queue
ALTER TABLE ONLY public.extraction_queue
ALTER TABLE ONLY public.extraction_queue
ALTER TABLE ONLY public.face_operation
ALTER TABLE ONLY public.face_reference
ALTER TABLE ONLY public.face_refusal
ALTER TABLE ONLY public.face_weighed
ALTER TABLE ONLY public.fact
ALTER TABLE ONLY public.fact
ALTER TABLE ONLY public.fact
ALTER TABLE ONLY public.fact_asserter
ALTER TABLE ONLY public.fact_asserter
ALTER TABLE ONLY public.fact_candidate
ALTER TABLE ONLY public.fact_candidate
ALTER TABLE ONLY public.fact_entity
ALTER TABLE ONLY public.fact_entity
ALTER TABLE ONLY public.fact_premise
ALTER TABLE ONLY public.fact_premise
ALTER TABLE ONLY public.fact_premise
ALTER TABLE ONLY public.feature_change
ALTER TABLE ONLY public.feature_change
ALTER TABLE ONLY public.fetched_pages
ALTER TABLE ONLY public.fetched_pages
ALTER TABLE ONLY public.fetched_pages
ALTER TABLE ONLY public.fetched_pages
ALTER TABLE ONLY public.file_uploads
ALTER TABLE ONLY public.forget_request
ALTER TABLE ONLY public.forget_request
ALTER TABLE ONLY public.forget_request
ALTER TABLE ONLY public.forget_request
ALTER TABLE ONLY public.geocode_cache
ALTER TABLE ONLY public.graph_aggregate_revocation
ALTER TABLE ONLY public.graph_claim_revocation
ALTER TABLE ONLY public.graph_deed
ALTER TABLE ONLY public.graph_deed
ALTER TABLE ONLY public.graph_deed
ALTER TABLE ONLY public.graph_deed
ALTER TABLE ONLY public.graph_exchange
ALTER TABLE ONLY public.graph_exchange
ALTER TABLE ONLY public.graph_exchange
ALTER TABLE ONLY public.graph_exchange
ALTER TABLE ONLY public.graph_media_revocation
ALTER TABLE ONLY public.graph_replay_ready_input
ALTER TABLE ONLY public.graph_replay_ready_state
ALTER TABLE ONLY public.graph_replay_receipt
ALTER TABLE ONLY public.graph_replay_receipt_input
ALTER TABLE ONLY public.graph_replay_receipt_input
ALTER TABLE ONLY public.graph_replay_unknown_input
ALTER TABLE ONLY public.graph_restore_revocation
ALTER TABLE ONLY public.graph_search
ALTER TABLE ONLY public.graph_search
ALTER TABLE ONLY public.graph_search ALTER COLUMN embedding_prefix SET STORAGE PLAIN;
ALTER TABLE ONLY public.graph_stimulus
ALTER TABLE ONLY public.graph_stimulus
ALTER TABLE ONLY public.graph_stimulus
ALTER TABLE ONLY public.graph_stimulus_claim
ALTER TABLE ONLY public.graph_stimulus_claim
ALTER TABLE ONLY public.host_connection
ALTER TABLE ONLY public.instagram_summons
ALTER TABLE ONLY public.instagram_summons
ALTER TABLE ONLY public.instagram_summons
ALTER TABLE ONLY public.intention
ALTER TABLE ONLY public.intention
ALTER TABLE ONLY public.intention
ALTER TABLE ONLY public.intention
ALTER TABLE ONLY public.intention_stop
ALTER TABLE ONLY public.intention_stop
ALTER TABLE ONLY public.intention_stop
ALTER TABLE ONLY public.intention_stop
ALTER TABLE ONLY public.intention_stop
ALTER TABLE ONLY public.intention_stop
ALTER TABLE ONLY public.intention_verdict
ALTER TABLE ONLY public.intention_verdict
ALTER TABLE ONLY public.intention_verdict
ALTER TABLE ONLY public.intention_verdict
ALTER TABLE ONLY public.intention_verdict
ALTER TABLE ONLY public.intention_verdict
ALTER TABLE ONLY public.language_observation
ALTER TABLE ONLY public.language_observation
ALTER TABLE ONLY public.legacy_entity
ALTER TABLE ONLY public.legacy_entity
ALTER TABLE ONLY public.legacy_graph_arrival
ALTER TABLE ONLY public.legacy_graph_refusal
ALTER TABLE ONLY public.legacy_memory_work_item
ALTER TABLE ONLY public.legacy_memory_work_item
ALTER TABLE ONLY public.legacy_relation
ALTER TABLE ONLY public.legacy_relation
ALTER TABLE ONLY public.legacy_relation_evidence
ALTER TABLE ONLY public.legacy_relation_evidence
ALTER TABLE ONLY public.legacy_relation_evidence
ALTER TABLE ONLY public.legacy_relation_evidence ALTER COLUMN id SET DEFAULT nextval('public.relation_evidence_id_seq'::regclass);
ALTER TABLE ONLY public.lesson
ALTER TABLE ONLY public.lesson_revision
ALTER TABLE ONLY public.lesson_tally
ALTER TABLE ONLY public.lesson_tally
ALTER TABLE ONLY public.lesson_tally
ALTER TABLE ONLY public.lesson_tally
ALTER TABLE ONLY public.lesson_tally
ALTER TABLE ONLY public.managed_account
ALTER TABLE ONLY public.managed_account
ALTER TABLE ONLY public.managed_alias
ALTER TABLE ONLY public.managed_alias
ALTER TABLE ONLY public.managed_authority_block
ALTER TABLE ONLY public.managed_identifier
ALTER TABLE ONLY public.managed_identifier
ALTER TABLE ONLY public.managed_identity_hold
ALTER TABLE ONLY public.managed_identity_hold
ALTER TABLE ONLY public.managed_link_decision
ALTER TABLE ONLY public.managed_link_decision
ALTER TABLE ONLY public.managed_link_delivery
ALTER TABLE ONLY public.managed_link_delivery
ALTER TABLE ONLY public.managed_link_request
ALTER TABLE ONLY public.managed_membership
ALTER TABLE ONLY public.managed_membership
ALTER TABLE ONLY public.managed_membership_support
ALTER TABLE ONLY public.managed_membership_support
ALTER TABLE ONLY public.managed_observation
ALTER TABLE ONLY public.managed_operation
ALTER TABLE ONLY public.managed_operation
ALTER TABLE ONLY public.managed_person
ALTER TABLE ONLY public.managed_person
ALTER TABLE ONLY public.managed_person
ALTER TABLE ONLY public.managed_scoped_name
ALTER TABLE ONLY public.managed_scoped_name
ALTER TABLE ONLY public.managed_scoped_name
ALTER TABLE ONLY public.media_item
ALTER TABLE ONLY public.media_item
ALTER TABLE ONLY public.media_item
ALTER TABLE ONLY public.media_item
ALTER TABLE ONLY public.media_item
ALTER TABLE ONLY public.media_objects
ALTER TABLE ONLY public.memo
ALTER TABLE ONLY public.memo_revision
ALTER TABLE ONLY public.memory_edge
ALTER TABLE ONLY public.memory_index_state
ALTER TABLE ONLY public.memory_node
ALTER TABLE ONLY public.memory_node
ALTER TABLE ONLY public.memory_operation
ALTER TABLE ONLY public.memory_projection_queue
ALTER TABLE ONLY public.message_delete
ALTER TABLE ONLY public.message_delete
ALTER TABLE ONLY public.message_delete
ALTER TABLE ONLY public.message_delete
ALTER TABLE ONLY public.message_delete
ALTER TABLE ONLY public.message_edit
ALTER TABLE ONLY public.message_edit
ALTER TABLE ONLY public.message_edit
ALTER TABLE ONLY public.message_edit
ALTER TABLE ONLY public.message_edit
ALTER TABLE ONLY public.message_reaction
ALTER TABLE ONLY public.message_reaction
ALTER TABLE ONLY public.message_reaction
ALTER TABLE ONLY public.message_reaction
ALTER TABLE ONLY public.message_reaction
ALTER TABLE ONLY public.messages
ALTER TABLE ONLY public.messages
ALTER TABLE ONLY public.messages
ALTER TABLE ONLY public.messages
ALTER TABLE ONLY public.model_call
ALTER TABLE ONLY public.model_price
ALTER TABLE ONLY public.music_lists
ALTER TABLE ONLY public.music_operations
ALTER TABLE ONLY public.music_queue
ALTER TABLE ONLY public.music_queue
ALTER TABLE ONLY public.music_session
ALTER TABLE ONLY public.music_songs
ALTER TABLE ONLY public.music_songs
ALTER TABLE ONLY public.music_sounds
ALTER TABLE ONLY public.music_sounds
ALTER TABLE ONLY public.music_work
ALTER TABLE ONLY public.nora_act
ALTER TABLE ONLY public.nora_act
ALTER TABLE ONLY public.nora_act
ALTER TABLE ONLY public.nora_act
ALTER TABLE ONLY public.nora_act
ALTER TABLE ONLY public.nora_act_outcome
ALTER TABLE ONLY public.nora_act_outcome
ALTER TABLE ONLY public.nora_act_outcome
ALTER TABLE ONLY public.nora_act_outcome
ALTER TABLE ONLY public.nora_act_outcome
ALTER TABLE ONLY public.nora_act_outcome
ALTER TABLE ONLY public.nora_pass_output
ALTER TABLE ONLY public.nora_pass_output
ALTER TABLE ONLY public.nora_pass_output
ALTER TABLE ONLY public.nora_pass_output
ALTER TABLE ONLY public.note
ALTER TABLE ONLY public.note
ALTER TABLE ONLY public.note_candidate
ALTER TABLE ONLY public.note_candidate
ALTER TABLE ONLY public.note_entity
ALTER TABLE ONLY public.note_entity
ALTER TABLE ONLY public.note_entity
ALTER TABLE ONLY public.note_merge_decision
ALTER TABLE ONLY public.note_merge_decision
ALTER TABLE ONLY public.note_merge_decision
ALTER TABLE ONLY public.note_revision
ALTER TABLE ONLY public.note_revision
ALTER TABLE ONLY public.notebook_entry
ALTER TABLE ONLY public.notebook_entry_revision
ALTER TABLE ONLY public.notebook_entry_revision
ALTER TABLE ONLY public.notebook_entry_revision
ALTER TABLE ONLY public.notified_device
ALTER TABLE ONLY public.notified_device
ALTER TABLE ONLY public.notified_device
ALTER TABLE ONLY public.notified_device_operation
ALTER TABLE ONLY public.otp_attempt
ALTER TABLE ONLY public.otp_challenge
ALTER TABLE ONLY public.otp_claim
ALTER TABLE ONLY public.pending_pass_stimulus
ALTER TABLE ONLY public.person_consent
ALTER TABLE ONLY public.person_look
ALTER TABLE ONLY public.place_operation
ALTER TABLE ONLY public.platform_address
ALTER TABLE ONLY public.platform_address
ALTER TABLE ONLY public.platform_address
ALTER TABLE ONLY public.platform_address
ALTER TABLE ONLY public.platform_object_state
ALTER TABLE ONLY public.platform_object_state
ALTER TABLE ONLY public.platform_object_state
ALTER TABLE ONLY public.platform_object_state
ALTER TABLE ONLY public.platform_object_state
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.platform_observation
ALTER TABLE ONLY public.portal_open
ALTER TABLE ONLY public.presence_corridor_speed
ALTER TABLE ONLY public.presence_corridors
ALTER TABLE ONLY public.presence_corridors
ALTER TABLE ONLY public.presence_corridors
ALTER TABLE ONLY public.presence_corridors
ALTER TABLE ONLY public.presence_derived_places
ALTER TABLE ONLY public.presence_derived_places
ALTER TABLE ONLY public.presence_derived_places
ALTER TABLE ONLY public.presence_derived_places
ALTER TABLE ONLY public.presence_event
ALTER TABLE ONLY public.presence_event
ALTER TABLE ONLY public.presence_event
ALTER TABLE ONLY public.presence_event
ALTER TABLE ONLY public.presence_fixes
ALTER TABLE ONLY public.presence_member_state
ALTER TABLE ONLY public.presence_occupancy
ALTER TABLE ONLY public.presence_occupancy
ALTER TABLE ONLY public.presence_occupancy
ALTER TABLE ONLY public.presence_occupancy
ALTER TABLE ONLY public.presence_occupancy
ALTER TABLE ONLY public.presence_place_rhythm
ALTER TABLE ONLY public.presence_place_rhythm
ALTER TABLE ONLY public.presence_place_rhythm
ALTER TABLE ONLY public.presence_place_rhythm
ALTER TABLE ONLY public.presence_places
ALTER TABLE ONLY public.presence_places
ALTER TABLE ONLY public.presence_places
ALTER TABLE ONLY public.presence_places
ALTER TABLE ONLY public.presence_stays
ALTER TABLE ONLY public.presence_stays
ALTER TABLE ONLY public.presence_stays
ALTER TABLE ONLY public.presence_stays
ALTER TABLE ONLY public.presence_trips
ALTER TABLE ONLY public.presence_trips
ALTER TABLE ONLY public.presence_trips
ALTER TABLE ONLY public.presence_trips
ALTER TABLE ONLY public.profile
ALTER TABLE ONLY public.profile_dispute
ALTER TABLE ONLY public.profile_line
ALTER TABLE ONLY public.reasoning_strip_log
ALTER TABLE ONLY public.registry
ALTER TABLE ONLY public.registry
ALTER TABLE ONLY public.reminders
ALTER TABLE ONLY public.rendered_claim
ALTER TABLE ONLY public.resource
ALTER TABLE ONLY public.resource
ALTER TABLE ONLY public.resource
ALTER TABLE ONLY public.resource
ALTER TABLE ONLY public.resource
ALTER TABLE ONLY public.resource_channel_listing
ALTER TABLE ONLY public.resource_channel_observation
ALTER TABLE ONLY public.revision_blob
ALTER TABLE ONLY public.rollup_build
ALTER TABLE ONLY public.rollup_colocation
ALTER TABLE ONLY public.rollup_colocation
ALTER TABLE ONLY public.rollup_colocation
ALTER TABLE ONLY public.rollup_colocation
ALTER TABLE ONLY public.rollup_coplay
ALTER TABLE ONLY public.rollup_coplay
ALTER TABLE ONLY public.rollup_coplay
ALTER TABLE ONLY public.rollup_coplay
ALTER TABLE ONLY public.rollup_daybook
ALTER TABLE ONLY public.rollup_daybook
ALTER TABLE ONLY public.rollup_daybook
ALTER TABLE ONLY public.rollup_daybook
ALTER TABLE ONLY public.rollup_fold_state
ALTER TABLE ONLY public.rollup_outing
ALTER TABLE ONLY public.rollup_outing
ALTER TABLE ONLY public.rollup_outing
ALTER TABLE ONLY public.rollup_outing
ALTER TABLE ONLY public.rollup_response
ALTER TABLE ONLY public.rollup_response
ALTER TABLE ONLY public.rollup_response
ALTER TABLE ONLY public.rollup_response
ALTER TABLE ONLY public.rollup_tie
ALTER TABLE ONLY public.rollup_tie
ALTER TABLE ONLY public.rollup_tie
ALTER TABLE ONLY public.rollup_tie
ALTER TABLE ONLY public.room
ALTER TABLE ONLY public.room
ALTER TABLE ONLY public.room
ALTER TABLE ONLY public.room
ALTER TABLE ONLY public.room
ALTER TABLE ONLY public.room
ALTER TABLE ONLY public.room_exchange
ALTER TABLE ONLY public.room_hold
ALTER TABLE ONLY public.room_lexeme
ALTER TABLE ONLY public.room_name
ALTER TABLE ONLY public.room_portrait
ALTER TABLE ONLY public.room_roster
ALTER TABLE ONLY public.row_history
ALTER TABLE ONLY public.self_tension
ALTER TABLE ONLY public.service_instance
ALTER TABLE ONLY public.setting
ALTER TABLE ONLY public.setting
ALTER TABLE ONLY public.setting_request
ALTER TABLE ONLY public.small_copy
ALTER TABLE ONLY public.social_item
ALTER TABLE ONLY public.social_item
ALTER TABLE ONLY public.social_item
ALTER TABLE ONLY public.social_item
ALTER TABLE ONLY public.social_item_count
ALTER TABLE ONLY public.social_item_count
ALTER TABLE ONLY public.social_item_count
ALTER TABLE ONLY public.social_item_count
ALTER TABLE ONLY public.social_item_state
ALTER TABLE ONLY public.social_item_state
ALTER TABLE ONLY public.social_item_state
ALTER TABLE ONLY public.social_item_state
ALTER TABLE ONLY public.social_perception
ALTER TABLE ONLY public.social_poll
ALTER TABLE ONLY public.social_poll
ALTER TABLE ONLY public.social_poll
ALTER TABLE ONLY public.social_poll
ALTER TABLE ONLY public.source_health
ALTER TABLE ONLY public.source_health_stretch
ALTER TABLE ONLY public.space
ALTER TABLE ONLY public.space
ALTER TABLE ONLY public.space
ALTER TABLE ONLY public.space
ALTER TABLE ONLY public.space
ALTER TABLE ONLY public.standing
ALTER TABLE ONLY public.standing_commitment
ALTER TABLE ONLY public.standing_commitment_revision
ALTER TABLE ONLY public.standing_decision
ALTER TABLE ONLY public.standing_decision_revision
ALTER TABLE ONLY public.standing_revision
ALTER TABLE ONLY public.standing_thread
ALTER TABLE ONLY public.standing_thread_revision
ALTER TABLE ONLY public.sticker_index
ALTER TABLE ONLY public.stimulus
ALTER TABLE ONLY public.stimulus_claim
ALTER TABLE ONLY public.stimulus_pending
ALTER TABLE ONLY public.stimulus_retraction
ALTER TABLE ONLY public.tag_debounce_state
ALTER TABLE ONLY public.tag_trace
ALTER TABLE ONLY public.tag_trace
ALTER TABLE ONLY public.tool_call_log
ALTER TABLE ONLY public.tool_call_log
ALTER TABLE ONLY public.tool_call_log
ALTER TABLE ONLY public.tool_call_log
ALTER TABLE ONLY public.tool_call_log
ALTER TABLE ONLY public.tool_permit
ALTER TABLE ONLY public.tool_permit
ALTER TABLE ONLY public.tool_permit
ALTER TABLE ONLY public.turn_verdict
ALTER TABLE ONLY public.unit
ALTER TABLE ONLY public.unit
ALTER TABLE ONLY public.unit_erasure
ALTER TABLE ONLY public.unit_erasure
ALTER TABLE ONLY public.unit_place
ALTER TABLE ONLY public.unit_place
ALTER TABLE ONLY public.version_announcements
ALTER TABLE ONLY public.video_readings
ALTER TABLE ONLY public.watch_result
ALTER TABLE ONLY public.watch_result
ALTER TABLE ONLY public.watch_result
ALTER TABLE ONLY public.watch_result
ALTER TABLE ONLY public.watch_result
ALTER TABLE ONLY public.work_hold
ALTER TABLE public.activity_event ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.activity_session ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.assess_report ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.bridge_event ALTER COLUMN seq ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.bridge_work ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.cognition_carry ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.cognition_self_wake ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.cognition_session ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.cognition_session_close ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.cognition_wake ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.cognition_wake_outcome ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.comprehend_result ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.computer_events
ALTER TABLE public.config_revision ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.credential_event ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
ALTER TABLE public.deploy_revision ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.dispute ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.doctrine_revision ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.document_state ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.exchange_observation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.expired_coverage ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.extraction ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.extraction_attempt ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.extraction_claim ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.extraction_queue ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.feature_change ALTER COLUMN number ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.fetched_pages
ALTER TABLE public.forget_request ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.intention_stop ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.language_observation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.legacy_graph_refusal ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.media_item
ALTER TABLE public.memory_node ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.message_delete
ALTER TABLE public.message_delete ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.message_edit
ALTER TABLE public.message_edit ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.message_reaction
ALTER TABLE public.message_reaction ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.messages
ALTER TABLE public.messages
ALTER TABLE public.messages ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.model_call ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
ALTER TABLE public.nora_act_outcome ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.otp_attempt ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.platform_object_state
ALTER TABLE public.platform_object_state ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.platform_observation
ALTER TABLE public.platform_observation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_corridors
ALTER TABLE public.presence_corridors ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_derived_places
ALTER TABLE public.presence_derived_places ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_event
ALTER TABLE public.presence_event ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_fixes ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_member_state ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_occupancy
ALTER TABLE public.presence_occupancy ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_place_rhythm
ALTER TABLE public.presence_places
ALTER TABLE public.presence_stays
ALTER TABLE public.presence_stays ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.presence_trips
ALTER TABLE public.presence_trips ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_build ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_colocation
ALTER TABLE public.rollup_colocation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_coplay ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_daybook
ALTER TABLE public.rollup_daybook ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_outing
ALTER TABLE public.rollup_outing ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_response
ALTER TABLE public.rollup_response ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.rollup_tie
ALTER TABLE public.rollup_tie ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.room_roster ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.row_history ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.social_item
ALTER TABLE public.social_item_count
ALTER TABLE public.social_item_state
ALTER TABLE public.social_poll
ALTER TABLE public.source_health ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.source_health_stretch ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.stimulus ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.stimulus_claim ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.stimulus_pending ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.stimulus_retraction ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.tag_trace ALTER COLUMN turn_id ADD GENERATED BY DEFAULT AS IDENTITY (
ALTER TABLE public.tool_call_log
ALTER TABLE public.watch_result ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
AND (NOT (OLD.status = 'unknown'
AND (actor <> 'nora' OR unit_id IS NOT NULL OR unplaced));
AND (i.ended_at IS NOT NULL OR i.last_sign_at < now() - no_sign_for)
AND (p_unit IS NULL OR r.unit = p_unit OR r.unit = ''))
AND (r.id IN (p_started, p_intention) OR r.id IN (
AND (source = ANY(source_ids) OR source = ANY(context_ids))
AND CASE WHEN of_unit IS NULL THEN places && e.names ELSE of_unit = e.slug END)
AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
AND NOT (by_owner AND NEW.taken_up_by_id IS NULL)
AND NOT (now IS NULL
AND NOT nora_graph_revoked(p_unit, p_id, 'messages', image->>'message_id')
AND NOT nora_graph_revoked(p_unit, p_id, p_source, p_image->>'id')
AND NOT nora_graph_revoked(s.unit, place.graph_id)
AND NOT nora_media_revoked(p_unit, image->>'sha256');
AND NOT pg_catalog.pg_has_role(current_user, 'nora_credential_opener', 'MEMBER')
AND NOT pg_catalog.pg_has_role(current_user, (
AND OLD.status IS NOT NULL
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_family IS NULL OR p_family = 'rollup_daybook') AND EXISTS (SELECT FROM touches touch WHERE (touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) AND (touch.room IS NULL OR a.rooms ? touch.room)))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_family IS NULL OR p_family = 'rollup_response') AND EXISTS (SELECT FROM touches touch WHERE (touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) AND (touch.room IS NULL OR concat(a.platform, ':', a.conversation_id) = touch.room)))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_family IS NULL OR p_family = 'rollup_tie') AND EXISTS (SELECT FROM touches touch WHERE (touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) AND (touch.room IS NULL OR a.build_lineage @> jsonb_build_array(jsonb_build_array('message', NULL, touch.room)))))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.person_id = p_subject OR p_subject = ANY(a.with_persons))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (a.first_seen_ts IS NULL OR p_end IS NULL OR a.first_seen_ts <= p_end) AND (a.last_seen_ts IS NULL OR p_start IS NULL OR a.last_seen_ts >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (a.started_ts IS NULL OR p_end IS NULL OR a.started_ts <= p_end) AND (a.ended_ts IS NULL OR p_start IS NULL OR a.ended_ts >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (a.started_ts IS NULL OR p_end IS NULL OR a.started_ts <= p_end) AND (a.ended_ts IS NULL OR p_start IS NULL OR a.ended_ts >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (p_subject = ANY(a.persons))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (p_subject = ANY(a.persons))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND b.created_at <= p_at AND b.status <> 'abandoned' AND ((p_subject IS NULL OR (p_subject IN (a.person_a, a.person_b))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
AND c.state = 'hidden'
AND cardinality(nora_graph_notice_sent('content_changed')) >= 16
AND coalesce((SELECT state FROM document_state WHERE document_id = d.id
AND coalesce(h.image->>'graph_id', h.image->>'id') = p_graph
AND coalesce(now_state IN ('superseded', 'retired'), false)))
AND e.type IN ('rests_on', 'cites')
AND e.type IN ('rests_on', 'cites') AND e.state = 'live')))
AND entry->0 = '"message"'::jsonb
AND entry.actor = 'nora' AND entry.unit_id IS NULL AND NOT entry.unplaced THEN
AND h.image->>'graph_id' = ANY(p_targets)
AND image ->> 'exposure' <> 'operator'
AND image ->> 'state' NOT IN ('tombstoned', 'hidden')
AND jsonb_typeof(entry->1) IN ('null', 'string')
AND jsonb_typeof(entry->2) = 'string'
AND mi.unit = NEW.unit AND mi.sha256 = NEW.sha256;
AND nora_graph_notice_shown('claim', c.state, c.exposure, c.part)
AND nora_graph_notice_shown('intention', i.state, i.exposure, NULL)
AND nora_graph_revoked(p_unit, e.dst_id))
AND now_state IN ('superseded', 'retired')
AND o.key_value = m.id::text
AND o.key_value = p_key)
AND o.verdict = 'done' AND (nora_document_anchor(a.destination)).graph_id = p_id
AND o.verdict = 'done' AND o.graph_id IS NOT NULL
AND pg_catalog.pg_get_userbyid(c.relowner) = current_user
AND pg_catalog.pg_get_userbyid(c.relowner) = current_user
AND pg_has_role(session_user, (SELECT relowner FROM pg_class
AND place.lineage = s.lineage
AND public.nora_erasing(a.unit, a.origin_room)) THEN
AND public.nora_erasing(current_setting('nora.erasing_unit', true), ''))
AND r.family = p_family AND r.native_key = p_native)
AND r.state = 'live')
AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
AND s.from_ms <= high AND s.until_ms >= low
AND state = 'live')
AND state = 'live')
AND superseded_at IS NULL;
AND superseded_at IS NULL;
AND table_name IS NULL) THEN
AND text IS DISTINCT FROM candidate.text;
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $$
AS $_$
AS $_$
AS $_$
AS $_$
AS $_$
AS $_$
AS $_$
AS $_$
AS $_$
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
BEGIN
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1
CACHE 1;
CASE
CASE
CASE
CASE
CASE
CASE TG_OP WHEN 'INSERT' THEN 'access_changed' ELSE 'content_changed' END, keys);
CASE WHEN jsonb_typeof(data) = 'array' THEN data ELSE '[]'::jsonb END
CASE WHEN length(p_object->>'content') > 1000
CASE WHEN nora_graph_notice_shown(%3$L, n.state, n.exposure, %5$s)
CASE WHEN nora_graph_notice_shown(%3$L, o.state, o.exposure, %4$s)
COALESCE(room.space_id, room.unit_id) AS parent_id
COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement and index searching based on trigrams';
COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';
CONSTRAINT account_relink_platform_check CHECK ((platform = 'whatsapp'::text)),
CONSTRAINT account_relink_sealed_check CHECK (((sealed IS NULL) OR (state = 'showing'::text))),
CONSTRAINT account_relink_state_check CHECK ((state = ANY (ARRAY['asked'::text, 'showing'::text, 'joining'::text, 'linked'::text, 'other_number'::text, 'no_number'::text, 'working'::text, 'failed'::text, 'closed'::text])))
CONSTRAINT chat_platform_check CHECK ((VALUE = ANY (ARRAY['signal'::text, 'discord'::text, 'whatsapp'::text, 'instagram'::text, 'telegram'::text])));
CONSTRAINT ck_access_statement_action CHECK ((action = ANY (ARRAY['speak'::text, 'view'::text, 'direct'::text, 'manage_members'::text, 'manage_grants'::text, 'manage_rooms'::text, 'manage_settings'::text, 'manage_credentials'::text, 'delegate'::text]))),
CONSTRAINT ck_access_statement_anyone CHECK (((subject_id IS NOT NULL) OR ((effect = 'allow'::text) AND (action = ANY (ARRAY['speak'::text, 'view'::text]))))),
CONSTRAINT ck_access_statement_direct_resource CHECK (((action <> 'direct'::text) OR ((effect = 'allow'::text) AND (resource_kind = 'unit'::text)) OR ((effect = 'deny'::text) AND (resource_kind = ANY (ARRAY['unit'::text, 'instance'::text]))))),
CONSTRAINT ck_access_statement_effect CHECK ((effect = ANY (ARRAY['allow'::text, 'deny'::text]))),
CONSTRAINT ck_access_statement_instance_action CHECK (((action <> ALL (ARRAY['manage_settings'::text, 'manage_credentials'::text])) OR (resource_kind = 'instance'::text))),
CONSTRAINT ck_access_statement_operation_id CHECK ((length(btrim(operation_id)) > 0)),
CONSTRAINT ck_access_statement_resource_key CHECK (((length(btrim(resource_key)) > 0) AND (resource_key = btrim(resource_key)))),
CONSTRAINT ck_access_statement_resource_kind CHECK ((resource_kind = ANY (ARRAY['instance'::text, 'unit'::text, 'space'::text, 'group_room'::text]))),
CONSTRAINT ck_access_statement_source CHECK ((length(btrim(source)) > 0)),
CONSTRAINT ck_access_statement_subject_id CHECK (((subject_id IS NULL) OR ((length(btrim(subject_id)) > 0) AND (subject_id = btrim(subject_id)))))
CONSTRAINT ck_activity_event CHECK ((event = ANY (ARRAY['session_began'::text, 'session_ended'::text, 'milestone'::text]))),
CONSTRAINT ck_activity_event_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_activity_event_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_activity_event_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_activity_event_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_activity_event_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_activity_event_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_activity_event_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_activity_event_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_activity_session_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_activity_session_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_activity_session_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_activity_session_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_activity_session_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_activity_session_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_activity_session_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_activity_session_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_assess_report_kind CHECK ((kind = 'nightly_dq'::text)),
CONSTRAINT ck_assess_report_results_shape CHECK ((jsonb_typeof(results) = 'array'::text))
CONSTRAINT ck_audit_log_actor CHECK ((actor = ANY (ARRAY['nora'::text, 'person'::text, 'service'::text, 'host'::text, 'unknown'::text]))),
CONSTRAINT ck_audit_log_cause CHECK ((cause ~ '^[a-z_]+$'::text)),
CONSTRAINT ck_audit_log_count_n CHECK ((n >= 0)),
CONSTRAINT ck_audit_log_count_part CHECK ((part = ANY (ARRAY['woke'::text, 'saw'::text, 'came'::text, 'size'::text]))),
CONSTRAINT ck_audit_log_count_sort CHECK ((sort ~ '^[a-z_]+$'::text))
CONSTRAINT ck_audit_log_duration CHECK ((duration_ms >= 0)),
CONSTRAINT ck_audit_log_ended CHECK (((ended_at IS NULL) = (status IS NULL))),
CONSTRAINT ck_audit_log_error CHECK (((error_type IS NULL) OR ((status IS NOT NULL) AND (status <> 'success'::text)))),
CONSTRAINT ck_audit_log_error_type CHECK ((error_type ~ '^[A-Za-z0-9_.]{1,120}$'::text)),
CONSTRAINT ck_audit_log_goes_on CHECK (((status IS NOT NULL) OR (num_nonnulls(duration_ms, status_code) = 0))),
CONSTRAINT ck_audit_log_id CHECK ((uuid_extract_version(id) = 7)),
CONSTRAINT ck_audit_log_kind CHECK ((kind ~ '^[a-z_]+(\.[a-z_]+)+$'::text)),
CONSTRAINT ck_audit_log_order CHECK ((ended_at >= uuid_extract_timestamp(id))),
CONSTRAINT ck_audit_log_person CHECK (((person_id IS NULL) OR (actor = 'person'::text))),
CONSTRAINT ck_audit_log_private CHECK (((actor <> 'nora'::text) OR (unit_id IS NOT NULL) OR unplaced OR ((kind = 'model.call'::text) AND (num_nonnulls(parent_id, taken_up_by_id, pass_id, trace_id, cause) = 0)))),
CONSTRAINT ck_audit_log_room CHECK (((room_id IS NULL) OR (unit_id IS NOT NULL))),
CONSTRAINT ck_audit_log_span CHECK (((span_id ~ '^[0-9a-f]{16}$'::text) AND (span_id !~ '^0+$'::text))),
CONSTRAINT ck_audit_log_status CHECK ((status = ANY (ARRAY['success'::text, 'failure'::text, 'unknown'::text]))),
CONSTRAINT ck_audit_log_status_code CHECK ((status_code ~ '^[a-z_]+$'::text)),
CONSTRAINT ck_audit_log_target_name CHECK ((name ~ '^[A-Za-z][A-Za-z0-9_.-]{0,99}$'::text)),
CONSTRAINT ck_audit_log_target_one CHECK ((num_nonnulls(resource_id, person_id, object_id, name) <= 1)),
CONSTRAINT ck_audit_log_target_person CHECK (((person_id IS NULL) OR (type = 'person'::text))),
CONSTRAINT ck_audit_log_target_position CHECK (("position" > 0)),
CONSTRAINT ck_audit_log_target_resource CHECK (((resource_id IS NULL) OR (type = ANY (ARRAY['instance'::text, 'unit'::text, 'space'::text, 'room'::text])))),
CONSTRAINT ck_audit_log_target_role CHECK ((role = ANY (ARRAY['target'::text, 'affected'::text, 'related'::text]))),
CONSTRAINT ck_audit_log_target_type CHECK ((type ~ '^[a-z_]+$'::text))
CONSTRAINT ck_audit_log_trace CHECK (((trace_id ~ '^[0-9a-f]{32}$'::text) AND (trace_id !~ '^0+$'::text))),
CONSTRAINT ck_audit_log_trace_span CHECK (((trace_id IS NULL) = (span_id IS NULL))),
CONSTRAINT ck_audit_log_unplaced CHECK (((NOT unplaced) OR (unit_id IS NULL)))
CONSTRAINT ck_audit_log_usage_cache_write CHECK ((cache_write_tokens >= 0)),
CONSTRAINT ck_audit_log_usage_cached CHECK ((cached_tokens >= 0)),
CONSTRAINT ck_audit_log_usage_input CHECK ((input_tokens >= 0)),
CONSTRAINT ck_audit_log_usage_of_input CHECK (((COALESCE(cached_tokens, (0)::bigint) + COALESCE(cache_write_tokens, (0)::bigint)) <= input_tokens)),
CONSTRAINT ck_audit_log_usage_output CHECK ((output_tokens >= 0))
CONSTRAINT ck_blob_tombstone_kind CHECK ((kind = 'story_frame'::text)),
CONSTRAINT ck_blob_tombstone_reason CHECK ((reason = ANY (ARRAY['embedded'::text, 'hard_limit'::text]))),
CONSTRAINT ck_blob_tombstone_sha256 CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))
CONSTRAINT ck_bridge_action_owner CHECK ((owner_kind = ANY (ARRAY['work'::text, 'event_receipt'::text, 'otp_challenge'::text, 'live_invocation'::text]))),
CONSTRAINT ck_bridge_action_state CHECK ((state = ANY (ARRAY['prepared'::text, 'started'::text, 'confirmed'::text, 'rejected'::text, 'uncertain'::text])))
CONSTRAINT ck_bridge_event_state CHECK ((state = ANY (ARRAY['open'::text, 'done'::text, 'intentional_skip'::text, 'failed_retained'::text, 'uncertain'::text])))
CONSTRAINT ck_bridge_work_state CHECK ((state = ANY (ARRAY['pending'::text, 'running'::text, 'done'::text, 'intentional_skip'::text, 'retryable_failure'::text, 'failed_retained'::text, 'uncertain'::text, 'cancelled'::text])))
CONSTRAINT ck_browser_tasks_status CHECK ((status = ANY (ARRAY['closed'::text, 'expired'::text, 'open'::text])))
CONSTRAINT ck_claim_attribute CHECK ((((attribute IS NULL) = (value IS NULL)) AND ((attribute IS NULL) OR (part = 'fact'::text)))),
CONSTRAINT ck_claim_basis CHECK ((basis = 'inferred'::text)),
CONSTRAINT ck_claim_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_claim_content CHECK (((state = 'tombstoned'::text) OR (content IS NOT NULL))),
CONSTRAINT ck_claim_due CHECK (((due IS NULL) OR (part = 'situation'::text))),
CONSTRAINT ck_claim_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_claim_grade CHECK (
CONSTRAINT ck_claim_guess CHECK (((state = 'tombstoned'::text) OR (part <> 'guess'::text) OR ((prediction IS NOT NULL) AND (window_end IS NOT NULL)))),
CONSTRAINT ck_claim_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_claim_kind CHECK ((kind = 'claim'::text)),
CONSTRAINT ck_claim_non_guess CHECK (((part = 'guess'::text) OR ((prediction IS NULL) AND (window_end IS NULL)))),
CONSTRAINT ck_claim_owed_by CHECK (((owed_by IS NULL) OR (part = 'situation'::text))),
CONSTRAINT ck_claim_owed_to CHECK (((owed_to IS NULL) OR (part = 'situation'::text))),
CONSTRAINT ck_claim_part CHECK ((part = ANY (ARRAY['fact'::text, 'trait'::text, 'guess'::text, 'lesson'::text, 'situation'::text, 'grade'::text, 'skill'::text, 'sighting'::text]))),
CONSTRAINT ck_claim_part_of_day CHECK (((part_of_day IS NULL) OR ((part = 'situation'::text) AND (valid_from IS NOT NULL) AND (part_of_day = ANY (ARRAY['morning'::text, 'afternoon'::text, 'evening'::text, 'night'::text]))))),
CONSTRAINT ck_claim_places CHECK (((places IS NULL) OR (part = 'situation'::text))),
CONSTRAINT ck_claim_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_claim_repeats CHECK (((repeats IS NULL) OR (part = 'fact'::text))),
CONSTRAINT ck_claim_sort CHECK (((sort IS NULL) OR ((part = 'situation'::text) AND (sort = ANY (ARRAY['plan'::text, 'question'::text, 'ongoing'::text, 'noticed'::text]))))),
CONSTRAINT ck_claim_state CHECK ((state = ANY (ARRAY['live'::text, 'superseded'::text, 'hidden'::text, 'awaiting_weighing'::text, 'retired'::text, 'tombstoned'::text])))
CONSTRAINT ck_claim_support_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_claim_support_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_claim_support_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_claim_support_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_claim_support_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_claim_support_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_claim_support_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_claim_support_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_claim_support_tally CHECK (((support_count >= 0) AND ((support_count = 0) = (last_evidenced_at IS NULL))))
CONSTRAINT ck_cognition_carry_state CHECK ((state = ANY (ARRAY['carried'::text, 'released'::text, 'struck'::text])))
CONSTRAINT ck_cognition_self_wake_outcome CHECK ((outcome = ANY (ARRAY['recorded'::text, 'refused'::text]))),
CONSTRAINT ck_cognition_self_wake_outcome_shape CHECK (((outcome = 'recorded'::text) OR (refusal_reason IS NOT NULL))),
CONSTRAINT ck_cognition_self_wake_transition CHECK ((transition = ANY (ARRAY['created'::text, 'moved'::text, 'cancelled'::text, 'fired'::text]))),
CONSTRAINT ck_cognition_self_wake_verb CHECK ((verb = ANY (ARRAY['wake_at'::text, 'wake_move'::text, 'wake_cancel'::text, 'wake_fire'::text])))
CONSTRAINT ck_cognition_session_close_reason CHECK ((reason = ANY (ARRAY['written'::text, 'no_change'::text, 'waiting'::text, 'covered'::text, 'struck'::text])))
CONSTRAINT ck_cognition_session_mode CHECK ((mode = 'live'::text))
CONSTRAINT ck_cognition_wake_mode CHECK ((mode = 'live'::text)),
CONSTRAINT ck_cognition_wake_outcome_cause CHECK ((cause = ANY (ARRAY['infra'::text, 'agenda'::text, 'none'::text]))),
CONSTRAINT ck_cognition_wake_outcome_outcome CHECK ((outcome = ANY (ARRAY['closed'::text, 'failed'::text, 'timeout'::text, 'cancelled'::text])))
CONSTRAINT ck_cognition_wake_reason CHECK ((reason = ANY (ARRAY['settled'::text, 'strong_cue'::text, 'rollup'::text, 'batch'::text, 'max_age'::text, 'time'::text, 'self'::text])))
CONSTRAINT ck_compute_jobs_state CHECK ((state = ANY (ARRAY['pending'::text, 'firing'::text, 'done'::text, 'failed'::text, 'cancelled'::text])))
CONSTRAINT ck_computer_events_actor CHECK (((actor = ANY (ARRAY['cognition'::text, 'fire'::text, 'operator'::text, 'subagent'::text, 'sweeper'::text, 'tag'::text])) OR (starts_with(actor, 'dreamer:'::text) AND (length(actor) > 8)))),
CONSTRAINT ck_computer_events_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_computer_events_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_computer_events_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_computer_events_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_computer_events_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_computer_events_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_computer_events_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_computer_events_path CHECK ((path = ANY (ARRAY['direct'::text, 'subagent'::text]))),
CONSTRAINT ck_computer_events_phase CHECK ((phase = ANY (ARRAY['finished'::text, 'started'::text]))),
CONSTRAINT ck_computer_events_phase_times CHECK ((((phase = 'started'::text) AND (finished_at IS NULL)) OR ((phase = 'finished'::text) AND (finished_at IS NOT NULL) AND (finished_at >= started_at))))
CONSTRAINT ck_computer_exports_destination CHECK ((destination = ANY (ARRAY['chat'::text, 'keep'::text, 'link'::text]))),
CONSTRAINT ck_computer_exports_target CHECK ((((destination = 'link'::text) AND (artifact_id IS NOT NULL) AND (url IS NOT NULL)) OR ((destination <> 'link'::text) AND (artifact_id IS NULL) AND (NOT revised) AND (blob_key IS NOT NULL))))
CONSTRAINT ck_computer_sessions_actor CHECK (((actor = ANY (ARRAY['cognition'::text, 'fire'::text, 'operator'::text, 'subagent'::text, 'sweeper'::text, 'tag'::text])) OR (starts_with(actor, 'dreamer:'::text) AND (length(actor) > 8)))),
CONSTRAINT ck_computer_sessions_expired_reason CHECK (((expired_reason IS NULL) OR (expired_reason = ANY (ARRAY['idle'::text, 'jobs_ended'::text, 'running_past_limit'::text])))),
CONSTRAINT ck_computer_sessions_expiry CHECK ((((status = 'open'::text) AND (expired_at IS NULL) AND (expired_reason IS NULL)) OR ((status = 'expired'::text) AND (expired_at IS NOT NULL) AND (expired_reason IS NOT NULL)))),
CONSTRAINT ck_computer_sessions_status CHECK ((status = ANY (ARRAY['expired'::text, 'open'::text])))
CONSTRAINT ck_computer_tasks_kind CHECK ((kind = ANY (ARRAY['browse'::text, 'capture'::text, 'maintenance'::text, 'native'::text, 'worker'::text]))),
CONSTRAINT ck_computer_tasks_status CHECK ((status = ANY (ARRAY['cancelled'::text, 'done'::text, 'failed'::text, 'interrupted'::text, 'queued'::text, 'running'::text, 'unavailable'::text])))
CONSTRAINT ck_corridor_speed_how CHECK (((hour_of_week >= 0) AND (hour_of_week < 168)))
CONSTRAINT ck_derived_places_kind CHECK ((source_kind = ANY (ARRAY['home'::text, 'work'::text, 'unlabeled'::text]))),
CONSTRAINT ck_dispute_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_dispute_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_dispute_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_dispute_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_dispute_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_dispute_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_dispute_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_dispute_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_document_operation_actor CHECK ((length(actor) > 0)),
CONSTRAINT ck_document_operation_digest CHECK ((digest ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_document_operation_kind CHECK ((kind = ANY (ARRAY['publish'::text, 'revise'::text, 'restore'::text, 'archive'::text, 'delete'::text]))),
CONSTRAINT ck_document_operation_outcome CHECK ((outcome = ANY (ARRAY['complete'::text, 'rejected'::text]))),
CONSTRAINT ck_document_operation_outcome_reason CHECK ((((outcome = 'complete'::text) AND (reason IS NULL)) OR ((outcome = 'rejected'::text) AND (reason IS NOT NULL)))),
CONSTRAINT ck_document_operation_reason CHECK (((reason IS NULL) OR (reason = ANY (ARRAY['no_such_document'::text, 'stale_revision'::text, 'not_active'::text, 'already_current'::text, 'no_such_revision'::text, 'invalid_document'::text])))),
CONSTRAINT ck_document_operation_revision CHECK (((revision IS NULL) OR (revision >= 1))),
CONSTRAINT ck_document_operation_state CHECK (((state IS NULL) OR (state = ANY (ARRAY['active'::text, 'archived'::text, 'deleted'::text]))))
CONSTRAINT ck_document_revision_media CHECK ((array_to_string(media, ','::text) ~ '^([0-9a-f]{64}(,[0-9a-f]{64})*)?$'::text)),
CONSTRAINT ck_document_revision_positive CHECK ((revision >= 1)),
CONSTRAINT ck_document_revision_sha256 CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_document_revision_spec_size CHECK ((octet_length((spec)::text) <= 1048576))
CONSTRAINT ck_document_state_set_by CHECK ((length(set_by) > 0)),
CONSTRAINT ck_document_state_state CHECK ((state = ANY (ARRAY['active'::text, 'archived'::text, 'deleted'::text])))
CONSTRAINT ck_drafts_approval CHECK ((((approval_id IS NULL) = (approved_at IS NULL)) AND ((approval_id IS NULL) OR (state <> ALL (ARRAY['waiting'::text, 'lapsed'::text]))) AND ((approval_id IS NOT NULL) OR (state = ANY (ARRAY['waiting'::text, 'lapsed'::text, 'uncertain'::text]))) AND ((claimed_at IS NOT NULL) OR (state <> ALL (ARRAY['sending'::text, 'sent'::text, 'uncertain'::text]))))),
CONSTRAINT ck_drafts_open CHECK ((open_until > made_at)),
CONSTRAINT ck_drafts_said CHECK (((length(asker) > 0) AND (length(said_as) > 0) AND (length(body) > 0))),
CONSTRAINT ck_drafts_state CHECK ((((state = ANY (ARRAY['waiting'::text, 'approved'::text, 'sending'::text, 'sent'::text, 'uncertain'::text])) AND (reason IS NULL)) OR ((state = 'lapsed'::text) AND (reason = ANY (ARRAY['expired'::text, 'replaced'::text, 'said'::text]))) OR ((state = 'refused'::text) AND (reason = ANY (ARRAY['not_allowed'::text, 'guard'::text, 'unreachable'::text])))))
CONSTRAINT ck_edge_basis CHECK ((basis = ANY (ARRAY['observed'::text, 'computed'::text, 'inferred'::text, 'committed'::text]))),
CONSTRAINT ck_edge_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_edge_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_edge_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_edge_kind CHECK ((kind = 'edge'::text)),
CONSTRAINT ck_edge_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_edge_state CHECK ((state = ANY (ARRAY['live'::text, 'superseded'::text, 'retired'::text, 'tombstoned'::text]))),
CONSTRAINT ck_edge_type CHECK ((type = ANY (ARRAY['cites'::text, 'about'::text, 'draws_on'::text, 'rests_on'::text, 'serves'::text, 'watches'::text, 'closed_by'::text, 'merged_into'::text, 'grades'::text, 'carries'::text])))
CONSTRAINT ck_entity_basis CHECK ((basis = ANY (ARRAY['computed'::text, 'inferred'::text]))),
CONSTRAINT ck_entity_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_entity_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_entity_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_entity_kind CHECK ((kind = 'entity'::text)),
CONSTRAINT ck_entity_name CHECK (((state = 'tombstoned'::text) OR (name IS NOT NULL))),
CONSTRAINT ck_entity_pointer_basis CHECK (((pointer_kind IS NULL) OR (basis = 'computed'::text))),
CONSTRAINT ck_entity_pointer_kind CHECK (((pointer_kind IS NULL) OR (pointer_kind = ANY (ARRAY['identity'::text, 'room'::text, 'unit'::text, 'nora'::text, 'source'::text])))),
CONSTRAINT ck_entity_pointer_pair CHECK (((pointer_kind IS NULL) = (pointer_ref IS NULL))),
CONSTRAINT ck_entity_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_entity_source_ref_kind CHECK (((source_ref_kind IS NULL) OR (source_ref_kind = ANY (ARRAY['page'::text, 'account'::text, 'place'::text])))),
CONSTRAINT ck_entity_source_ref_pair CHECK (((source_ref_kind IS NULL) = (source_ref_value IS NULL))),
CONSTRAINT ck_entity_state CHECK ((state = ANY (ARRAY['admitted'::text, 'merged'::text, 'retired'::text, 'tombstoned'::text])))
CONSTRAINT ck_entry_kind CHECK ((kind = 'topic'::text)),
CONSTRAINT ck_entry_revision_base CHECK (((seq = 1) = (base_revision_id IS NULL))),
CONSTRAINT ck_entry_revision_seq CHECK ((seq >= 1))
CONSTRAINT ck_entry_unit CHECK ((length(btrim(unit)) > 0))
CONSTRAINT ck_event_revision_citations_shape CHECK (((citations IS NULL) OR (jsonb_typeof(citations) = 'object'::text))),
CONSTRAINT ck_event_revision_confidence_is_a_level CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_event_revision_field_meta_shape CHECK ((jsonb_typeof(field_meta) = 'object'::text)),
CONSTRAINT ck_event_revision_lineage_shape CHECK ((jsonb_typeof(lineage) = 'object'::text)),
CONSTRAINT ck_event_revision_reasoning_is_a_mode CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'abduced'::text])))),
CONSTRAINT ck_event_revision_status CHECK ((status = ANY (ARRAY['staged'::text, 'proposed'::text, 'confirmed'::text, 'happened'::text, 'cancelled'::text, 'lapsed'::text, 'evicted'::text])))
CONSTRAINT ck_event_rsvps_response CHECK ((response = ANY (ARRAY['yes'::text, 'no'::text, 'maybe'::text])))
CONSTRAINT ck_events_confidence_is_a_level CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_events_field_meta_shape CHECK ((jsonb_typeof(field_meta) = 'object'::text)),
CONSTRAINT ck_events_lineage_shape CHECK ((jsonb_typeof(lineage) = 'object'::text)),
CONSTRAINT ck_events_reasoning_is_a_mode CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'abduced'::text])))),
CONSTRAINT ck_events_status CHECK ((status = ANY (ARRAY['staged'::text, 'proposed'::text, 'confirmed'::text, 'happened'::text, 'cancelled'::text, 'lapsed'::text, 'evicted'::text])))
CONSTRAINT ck_expired_coverage_order CHECK (("from" <= "to"))
CONSTRAINT ck_extraction_state CHECK ((state = ANY (ARRAY['pending'::text, 'done'::text, 'retired'::text, 'failed'::text])))
CONSTRAINT ck_face_operation_ids CHECK (((length(actor) > 0) AND (length(subject) > 0))),
CONSTRAINT ck_face_operation_kind CHECK ((kind = ANY (ARRAY['name_own_face'::text, 'refuse_name'::text, 'remove_reference'::text]))),
CONSTRAINT ck_face_operation_outcome CHECK ((outcome = ANY (ARRAY['complete'::text, 'rejected'::text]))),
CONSTRAINT ck_face_operation_outcome_reason CHECK (((outcome = 'rejected'::text) = (reason IS NOT NULL))),
CONSTRAINT ck_face_operation_reason CHECK (((reason IS NULL) OR (reason = ANY (ARRAY['no_such_mark'::text, 'no_such_medium'::text, 'no_such_reference'::text, 'recognition_off'::text, 'already_named'::text, 'taken_back'::text])))),
CONSTRAINT ck_face_operation_turned_off CHECK (((NOT turned_off) OR ((outcome = 'complete'::text) AND (kind = 'remove_reference'::text))))
CONSTRAINT ck_face_reference_ids CHECK (((length(unit) > 0) AND (length(person_id) > 0) AND (length(matcher) > 0) AND (length(source) > 0))),
CONSTRAINT ck_face_reference_picture CHECK ((picture_sha256 ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_face_reference_quality CHECK ((jsonb_typeof(quality) = 'object'::text))
CONSTRAINT ck_face_refusal_person CHECK ((length(person_id) > 0)),
CONSTRAINT ck_face_refusal_picture CHECK ((picture_sha256 ~ '^[0-9a-f]{64}$'::text))
CONSTRAINT ck_fetched_pages_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_fetched_pages_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_fetched_pages_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_fetched_pages_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_fetched_pages_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_fetched_pages_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_fetched_pages_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_fetched_pages_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((blob_key IS NOT NULL) AND (provenance IS NOT NULL))))
CONSTRAINT ck_file_uploads_held CHECK (((media_type IS NULL) = (size IS NULL))),
CONSTRAINT ck_file_uploads_measures CHECK (((width IS NULL) = (height IS NULL))),
CONSTRAINT ck_file_uploads_read CHECK (((read_sha256 IS NULL) = (read_size IS NULL))),
CONSTRAINT ck_file_uploads_sha256 CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))
CONSTRAINT ck_forget_request_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_forget_request_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_forget_request_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_forget_request_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_forget_request_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_forget_request_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_forget_request_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_forget_request_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_graph_deed_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_graph_deed_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_graph_deed_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_graph_deed_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_graph_deed_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_graph_deed_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_graph_deed_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_graph_deed_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_graph_deed_outcome CHECK ((outcome = ANY (ARRAY['answered'::text, 'silent'::text, 'failed'::text, 'cut_off'::text]))),
CONSTRAINT ck_graph_deed_revision CHECK ((revision >= 1))
CONSTRAINT ck_graph_exchange_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_graph_exchange_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_graph_exchange_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_graph_exchange_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_graph_exchange_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_graph_exchange_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_graph_exchange_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_graph_exchange_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_graph_search_embed_input CHECK (((embed_input IS NULL) OR (embed_input = ANY (ARRAY['text'::text, 'bytes'::text])))),
CONSTRAINT ck_graph_search_lineage_room CHECK (((lineage_room IS NOT NULL) AND (lineage_room = public.nora_graph_lineage_room(lineage))))
CONSTRAINT ck_graph_stimulus_claim_close_reason CHECK (((close_reason IS NULL) OR (state = 'closed'::text))),
CONSTRAINT ck_graph_stimulus_claim_settled CHECK (((state = 'claimed'::text) = (settled IS NULL))),
CONSTRAINT ck_graph_stimulus_claim_state CHECK ((state = ANY (ARRAY['claimed'::text, 'closed'::text, 'released'::text, 'parked'::text])))
CONSTRAINT ck_graph_stimulus_kind CHECK ((kind = ANY (ARRAY['new_item'::text, 'strong_cue'::text, 'failed_act'::text, 'dependency'::text, 'aggregate_crossing'::text, 'intention_due'::text, 'review_time'::text, 'valid_to'::text, 'deadline'::text, 'watched_source_changed'::text, 'absence'::text, 'verdict'::text, 'presence_change'::text, 'leftovers'::text, 'job_outcome'::text])))
CONSTRAINT ck_instagram_summons_mode CHECK ((mode = ANY (ARRAY['dry_run'::text, 'live'::text]))),
CONSTRAINT ck_instagram_summons_state CHECK ((state = ANY (ARRAY['claimed'::text, 'unresolved'::text, 'ignored_summoner'::text, 'stale'::text, 'unreadable'::text, 'silent'::text, 'staged'::text, 'flushing'::text, 'published'::text, 'refused'::text, 'capped'::text, 'duplicate'::text, 'ambiguous'::text, 'failed'::text])))
CONSTRAINT ck_intention_achieve_ending CHECK (((form <> 'achieve'::text) OR (ending IS NULL) OR (ending = ANY (ARRAY['achieved'::text, 'dropped'::text, 'leaked'::text, 'unknown'::text])))),
CONSTRAINT ck_intention_basis CHECK ((basis = 'committed'::text)),
CONSTRAINT ck_intention_condition_pair CHECK (((state = 'tombstoned'::text) OR ((done_when_form IS NULL) <> (holds_while_form IS NULL)))),
CONSTRAINT ck_intention_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_intention_date_moves CHECK ((date_moves >= 0)),
CONSTRAINT ck_intention_delivery_mode CHECK ((delivery_mode = ANY (ARRAY['choose_moment'::text, 'when_it_comes_up'::text]))),
CONSTRAINT ck_intention_done_pair CHECK (((done_when_form IS NULL) = (done_when IS NULL))),
CONSTRAINT ck_intention_done_when_form CHECK (((done_when_form IS NULL) OR (done_when_form = ANY (ARRAY['act_event'::text, 'identity_event'::text, 'predicate'::text, 'untyped'::text])))),
CONSTRAINT ck_intention_drop_pair CHECK (((drop_when_form IS NULL) = (drop_when IS NULL))),
CONSTRAINT ck_intention_drop_when_form CHECK (((drop_when_form IS NULL) OR (drop_when_form = ANY (ARRAY['act_event'::text, 'identity_event'::text, 'predicate'::text, 'deadline'::text, 'untyped'::text])))),
CONSTRAINT ck_intention_ended CHECK (((state = 'tombstoned'::text) OR ((state = 'ended'::text) = ((ending IS NOT NULL) AND (ended_at IS NOT NULL))))),
CONSTRAINT ck_intention_ended_pair CHECK (((ending IS NULL) = (ended_at IS NULL))),
CONSTRAINT ck_intention_event CHECK (((event IS NULL) OR (jsonb_typeof(event) = 'object'::text))),
CONSTRAINT ck_intention_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_intention_form CHECK ((form = ANY (ARRAY['achieve'::text, 'maintain'::text]))),
CONSTRAINT ck_intention_form_pair CHECK (((state = 'tombstoned'::text) OR ((form = 'achieve'::text) = (done_when_form IS NOT NULL)))),
CONSTRAINT ck_intention_holds_pair CHECK (((holds_while_form IS NULL) = (holds_while IS NULL))),
CONSTRAINT ck_intention_holds_while_form CHECK (((holds_while_form IS NULL) OR (holds_while_form = ANY (ARRAY['act_event'::text, 'identity_event'::text, 'predicate'::text, 'deadline'::text, 'untyped'::text])))),
CONSTRAINT ck_intention_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_intention_kind CHECK ((kind = 'intention'::text)),
CONSTRAINT ck_intention_maintain_ending CHECK (((form <> 'maintain'::text) OR (ending IS NULL) OR (ending = ANY (ARRAY['ceased'::text, 'dropped'::text])))),
CONSTRAINT ck_intention_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_intention_state CHECK ((state = ANY (ARRAY['open'::text, 'ended'::text, 'superseded'::text, 'tombstoned'::text]))),
CONSTRAINT ck_intention_stop_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_intention_stop_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_intention_stop_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_intention_stop_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_intention_stop_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_intention_stop_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_intention_stop_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_intention_stop_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_intention_trigger CHECK (((state = 'tombstoned'::text) OR ((delivery_mode = 'choose_moment'::text) = (trigger IS NOT NULL)))),
CONSTRAINT ck_intention_untyped_deadline CHECK (((state = 'tombstoned'::text) OR (done_when_form <> 'untyped'::text) OR (deadline IS NOT NULL))),
CONSTRAINT ck_intention_untyped_drop CHECK (((state = 'tombstoned'::text) OR (holds_while_form <> 'untyped'::text) OR ((drop_when_form IS NOT NULL) AND (drop_when_form = 'deadline'::text))))
CONSTRAINT ck_intention_verdict_condition_form CHECK ((condition_form = ANY (ARRAY['act_event'::text, 'identity_event'::text, 'predicate'::text, 'deadline'::text, 'untyped'::text]))),
CONSTRAINT ck_intention_verdict_ending CHECK ((ending = ANY (ARRAY['achieved'::text, 'dropped'::text, 'leaked'::text, 'unknown'::text]))),
CONSTRAINT ck_intention_verdict_form CHECK ((form = 'achieve'::text)),
CONSTRAINT ck_intention_verdict_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_intention_verdict_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_intention_verdict_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_intention_verdict_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_intention_verdict_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_intention_verdict_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_intention_verdict_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_intention_verdict_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_lesson_has_a_unit CHECK ((length(btrim(unit)) > 0))
CONSTRAINT ck_lesson_revision_body_ceiling CHECK ((length(body) <= 2000)),
CONSTRAINT ck_lesson_revision_cites_something CHECK ((cardinality(citations) >= 1)),
CONSTRAINT ck_lesson_revision_has_a_body CHECK ((length(btrim(body)) > 0)),
CONSTRAINT ck_lesson_revision_instruction_sha256 CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT ck_lesson_revision_names_its_writer CHECK ((length(btrim(established_by)) > 0)),
CONSTRAINT ck_lesson_revision_relearn_after CHECK (((retired_by = 'operator'::text) = (relearn_after IS NOT NULL))),
CONSTRAINT ck_lesson_revision_retired_by CHECK (((state = 'retired'::text) = (retired_by IS NOT NULL))),
CONSTRAINT ck_lesson_revision_retired_by_who CHECK (((retired_by IS NULL) OR (retired_by = ANY (ARRAY['session'::text, 'operator'::text])))),
CONSTRAINT ck_lesson_revision_seq CHECK ((seq >= 1)),
CONSTRAINT ck_lesson_revision_state CHECK ((state = ANY (ARRAY['active'::text, 'retired'::text])))
CONSTRAINT ck_lesson_tally_counts CHECK (((support >= 0) AND (contradiction >= 0))),
CONSTRAINT ck_lesson_tally_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_lesson_tally_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_lesson_tally_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_lesson_tally_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_lesson_tally_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_lesson_tally_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_lesson_tally_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_lesson_tally_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_managed_account_state CHECK ((state = ANY (ARRAY['bound'::text, 'revoked'::text])))
CONSTRAINT ck_managed_authority_block_operation_id CHECK ((length(btrim(operation_id)) > 0)),
CONSTRAINT ck_managed_authority_block_subject_id CHECK (((subject_id IS NULL) OR ((length(btrim(subject_id)) > 0) AND (subject_id = btrim(subject_id)))))
CONSTRAINT ck_managed_link_delivery_side CHECK ((side = ANY (ARRAY['initiating'::text, 'receiving'::text])))
CONSTRAINT ck_managed_membership_scope_kind CHECK ((scope_kind = ANY (ARRAY['instance'::text, 'unit'::text, 'space'::text, 'room'::text]))),
CONSTRAINT ck_managed_membership_state CHECK ((state = ANY (ARRAY['member'::text, 'left'::text])))
CONSTRAINT ck_managed_observation_scope_kind CHECK ((scope_kind = ANY (ARRAY['instance'::text, 'unit'::text, 'space'::text, 'room'::text]))),
CONSTRAINT ck_managed_observation_unnamed CHECK ((unnamed >= 0))
CONSTRAINT ck_managed_operation_state CHECK ((state = ANY (ARRAY['pending'::text, 'incomplete'::text, 'complete'::text, 'blocked'::text])))
CONSTRAINT ck_managed_person_lifecycle CHECK ((lifecycle = ANY (ARRAY['active'::text, 'suspended'::text])))
CONSTRAINT ck_managed_scoped_name_scope_kind CHECK ((scope_kind = ANY (ARRAY['instance'::text, 'unit'::text, 'space'::text, 'room'::text])))
CONSTRAINT ck_media_item_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_media_item_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_media_item_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_media_item_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_media_item_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_media_item_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_media_item_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_media_item_visual CHECK ((split_part(media_type, '/'::text, 1) = ANY (ARRAY['image'::text, 'video'::text])))
CONSTRAINT ck_memo_has_a_unit CHECK ((length(btrim(unit)) > 0))
CONSTRAINT ck_memo_revision_body_ceiling CHECK ((length(body) <= 4000)),
CONSTRAINT ck_memo_revision_cites_something CHECK ((cardinality(citations) >= 1)),
CONSTRAINT ck_memo_revision_has_a_body CHECK ((length(btrim(body)) > 0)),
CONSTRAINT ck_memo_revision_has_a_title CHECK ((length(btrim(title)) > 0)),
CONSTRAINT ck_memo_revision_mode CHECK ((mode = ANY (ARRAY['told'::text, 'deduced'::text, 'abduced'::text]))),
CONSTRAINT ck_memo_revision_names_its_writer CHECK ((length(btrim(established_by)) > 0)),
CONSTRAINT ck_memo_revision_seq CHECK ((seq >= 1)),
CONSTRAINT ck_memo_revision_state CHECK ((state = ANY (ARRAY['kept'::text, 'withdrawn'::text]))),
CONSTRAINT ck_memo_revision_title_ceiling CHECK ((length(title) <= 200))
CONSTRAINT ck_memory_edge_rel CHECK ((rel = ANY (ARRAY['authored_by'::text, 'in_room'::text, 'shared_by'::text, 'attached_to'::text, 'during'::text, 'about'::text, 'cites'::text, 'supersedes'::text, 'tracks'::text, 'closes_into'::text, 'leaves_behind'::text, 'draws_on'::text, 'informed_by'::text, 'disputes'::text, 'feedback_on'::text, 'depicts'::text, 'mentions'::text, 'located_in'::text, 'outcome_of'::text])))
CONSTRAINT ck_memory_index_state_one_row CHECK (id),
CONSTRAINT ck_memory_index_state_status CHECK ((status = ANY (ARRAY['never'::text, 'building'::text, 'complete'::text])))
CONSTRAINT ck_memory_node_embed_input CHECK (((embed_input IS NULL) OR (embed_input = ANY (ARRAY['text'::text, 'bytes'::text])))),
CONSTRAINT ck_memory_node_has_a_scope CHECK (((kind = ANY (ARRAY['person'::text, 'room'::text, 'unit'::text, 'nora'::text, 'place'::text])) OR (unit IS NOT NULL) OR (origin_room IS NOT NULL) OR (cardinality(persons) > 0))),
CONSTRAINT ck_memory_node_kind CHECK ((kind = ANY (ARRAY['message'::text, 'media'::text, 'note'::text, 'memo'::text, 'event'::text, 'lesson'::text, 'character'::text, 'outing'::text, 'stay'::text, 'trip'::text, 'person'::text, 'room'::text, 'unit'::text, 'nora'::text, 'place'::text, 'social'::text, 'social_media'::text, 'social_location'::text, 'profile_line'::text]))),
CONSTRAINT ck_memory_node_state CHECK ((state = ANY (ARRAY['live'::text, 'retired'::text, 'superseded'::text])))
CONSTRAINT ck_memory_operation_digest CHECK ((digest ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_memory_operation_ids CHECK (((length(actor) > 0) AND (length(unit) > 0) AND (length(subject) > 0))),
CONSTRAINT ck_memory_operation_kind CHECK ((kind = ANY (ARRAY['dispute'::text, 'forget'::text, 'stop'::text]))),
CONSTRAINT ck_memory_operation_outcome CHECK ((outcome = ANY (ARRAY['complete'::text, 'rejected'::text]))),
CONSTRAINT ck_memory_operation_outcome_reason CHECK ((((outcome = 'complete'::text) AND (reason IS NULL)) OR ((outcome = 'rejected'::text) AND (reason IS NOT NULL)))),
CONSTRAINT ck_memory_operation_reason CHECK (((reason IS NULL) OR ((kind <> 'stop'::text) AND (reason = 'no_such_claim'::text)) OR ((kind = 'stop'::text) AND (reason = ANY (ARRAY['no_such_thread'::text, 'already_ended'::text, 'owed_to_someone_else'::text, 'owed_to_no_one_person'::text, 'being_delivered'::text])))))
CONSTRAINT ck_message_delete_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_message_delete_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_message_delete_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_message_delete_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_message_delete_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_message_delete_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_message_delete_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_message_edit_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_message_edit_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_message_edit_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_message_edit_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_message_edit_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_message_edit_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_message_edit_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_message_reaction_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_message_reaction_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_message_reaction_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_message_reaction_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_message_reaction_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_message_reaction_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_message_reaction_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_messages_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_messages_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_messages_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_messages_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_messages_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_messages_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_messages_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_model_call_cached CHECK (((cached_tokens >= 0) AND (cached_tokens <= input_tokens))),
CONSTRAINT ck_model_call_duration CHECK ((duration_ms >= 0)),
CONSTRAINT ck_model_call_input CHECK ((input_tokens >= 0)),
CONSTRAINT ck_model_call_of_a_pass CHECK (((pass_id IS NOT NULL) OR ((woken_by IS NULL) AND (taken_up_by IS NULL)))),
CONSTRAINT ck_model_call_outcome CHECK ((outcome = ANY (ARRAY['ok'::text, 'failed'::text, 'timeout'::text]))),
CONSTRAINT ck_model_call_output CHECK ((output_tokens >= 0)),
CONSTRAINT ck_model_call_private CHECK (((unit_key IS NOT NULL) OR ((pass_id IS NULL) AND (trace_id IS NULL) AND (occasion IS NULL))))
CONSTRAINT ck_model_price_amounts CHECK (((input_per_million >= (0)::numeric) AND (cached_per_million >= (0)::numeric) AND (output_per_million >= (0)::numeric))),
CONSTRAINT ck_model_price_currency CHECK ((currency ~ '^[A-Z]{3}$'::text)),
CONSTRAINT ck_model_price_source CHECK ((source = ANY (ARRAY['listed'::text, 'set'::text])))
CONSTRAINT ck_music_lists_report CHECK ((((report_id IS NULL) = (report_actor IS NULL)) AND ((report_id IS NULL) = (report_number IS NULL)) AND ((report_id IS NULL) = (report_digest IS NULL)) AND ((report_id IS NULL) = (report_recorded_at IS NULL)))),
CONSTRAINT ck_music_lists_revision CHECK ((revision >= 0)),
CONSTRAINT ck_music_lists_unit CHECK ((length(unit) > 0))
CONSTRAINT ck_music_operations_digest CHECK ((digest ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_music_operations_kind CHECK (((kind = ANY (ARRAY['add'::text, 'go_past'::text, 'pause'::text, 'resume'::text, 'put_next'::text, 'remove'::text, 'play_on'::text, 'stop_on'::text, 'report'::text])) AND (kind <> 'report'::text))),
CONSTRAINT ck_music_operations_outcome CHECK ((((outcome = 'complete'::text) AND (reason IS NULL)) OR ((outcome = 'rejected'::text) AND (reason = ANY (ARRAY['no_such_song'::text, 'list_full'::text])))))
CONSTRAINT ck_music_queue_position_non_negative CHECK (("position" >= 0))
CONSTRAINT ck_music_session_volume_range CHECK (((volume >= (0.0)::double precision) AND (volume <= (2.0)::double precision)))
CONSTRAINT ck_music_songs_seconds CHECK ((seconds > 0))
CONSTRAINT ck_music_sounds_heard CHECK ((((0)::double precision <= sounds_from) AND (sounds_from <= sounds_to))),
CONSTRAINT ck_music_sounds_sha256 CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_music_sounds_size CHECK ((size > 0))
CONSTRAINT ck_music_work_claim CHECK (((owner IS NULL) = (expires IS NULL))),
CONSTRAINT ck_music_work_kind CHECK ((kind = ANY (ARRAY['sound'::text, 'pick'::text, 'drop'::text])))
CONSTRAINT ck_nora_act_act_kind CHECK ((act_kind = ANY (ARRAY['delivery'::text, 'effect'::text, 'delegation'::text]))),
CONSTRAINT ck_nora_act_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_nora_act_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_nora_act_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_nora_act_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_nora_act_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_nora_act_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_nora_act_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_nora_act_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_nora_act_guarantee CHECK ((guarantee = ANY (ARRAY['idempotent_effect'::text, 'read_back'::text, 'unknown'::text]))),
CONSTRAINT ck_nora_act_key CHECK (((guarantee = 'idempotent_effect'::text) = (idempotency_key IS NOT NULL))),
CONSTRAINT ck_nora_act_ordinal CHECK ((ordinal >= 0))
CONSTRAINT ck_nora_act_outcome_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_nora_act_outcome_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_nora_act_outcome_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_nora_act_outcome_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_nora_act_outcome_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_nora_act_outcome_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_nora_act_outcome_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_nora_act_outcome_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_nora_act_outcome_verdict CHECK ((verdict = ANY (ARRAY['done'::text, 'failed'::text, 'uncertain'::text])))
CONSTRAINT ck_nora_pass_output_content CHECK (((output_kind <> 'silence'::text) = (content IS NOT NULL))),
CONSTRAINT ck_nora_pass_output_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_nora_pass_output_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_nora_pass_output_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_nora_pass_output_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_nora_pass_output_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_nora_pass_output_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_nora_pass_output_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_nora_pass_output_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_nora_pass_output_kind CHECK ((output_kind = ANY (ARRAY['expression'::text, 'silence'::text, 'tool_call'::text, 'failure'::text, 'handoff_note'::text, 'deed_answer'::text, 'lost_tool'::text, 'started'::text])))
CONSTRAINT ck_notified_device_due CHECK (((due_at IS NULL) OR (owed_line IS NOT NULL))),
CONSTRAINT ck_notified_device_ids CHECK (((length(person_id) > 0) AND (length(session_id) > 0))),
CONSTRAINT ck_notified_device_operation_digest CHECK ((digest ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_notified_device_operation_kind CHECK ((kind = ANY (ARRAY['add_notified_device'::text, 'renew_notified_device'::text, 'remove_notified_device'::text]))),
CONSTRAINT ck_notified_device_operation_outcome CHECK ((((outcome = 'complete'::text) AND (reason IS NULL)) OR ((outcome = 'rejected'::text) AND (reason = 'no_such_device'::text))))
CONSTRAINT ck_notified_device_owed CHECK (((owed_line IS NULL) = (owed_at IS NULL)))
CONSTRAINT ck_occupancy_how CHECK (((hour_of_week >= 0) AND (hour_of_week < 168))),
CONSTRAINT ck_otp_challenge_code_hash CHECK ((code_hash ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_otp_challenge_expiry CHECK ((expires_at > issued_at)),
CONSTRAINT ck_otp_challenge_platform CHECK (((platform = ANY (ARRAY['signal'::text, 'whatsapp'::text])) OR ((purpose = 'adopt'::text) AND (platform = ANY (ARRAY['discord'::text, 'instagram'::text, 'telegram'::text]))))),
CONSTRAINT ck_otp_challenge_purpose CHECK ((purpose = ANY (ARRAY['sign_in'::text, 'adopt'::text])))
CONSTRAINT ck_otp_claim_code_hash CHECK ((code_hash ~ '^[0-9a-f]{64}$'::text))
CONSTRAINT ck_person_consent_consent CHECK ((consent = 'recognition'::text)),
CONSTRAINT ck_person_consent_ids CHECK (((length(person_id) > 0) AND (length(set_by) > 0))),
CONSTRAINT ck_person_consent_state CHECK ((state = ANY (ARRAY['off'::text, 'on'::text])))
CONSTRAINT ck_place_operation_actor CHECK ((length(actor) > 0)),
CONSTRAINT ck_place_operation_digest CHECK ((digest ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT ck_place_operation_kind CHECK ((kind = ANY (ARRAY['save_place'::text, 'rename_place'::text, 'remove_place'::text]))),
CONSTRAINT ck_place_operation_outcome CHECK ((((outcome = 'complete'::text) AND (reason IS NULL) AND (subject IS NOT NULL)) OR ((outcome = ANY (ARRAY['denied'::text, 'rejected'::text])) AND (reason IS NOT NULL) AND (reason = ANY (ARRAY['no_such_unit'::text, 'no_such_place'::text, 'name_taken'::text, 'not_yours'::text, 'stale_revision'::text])))))
CONSTRAINT ck_platform_address_main CHECK (((use = 'room'::text) OR (NOT is_main))),
CONSTRAINT ck_platform_address_native_id CHECK (((native_id <> ''::text) AND (native_id = btrim(native_id)))),
CONSTRAINT ck_platform_address_room CHECK (((use = 'room'::text) = (room_id IS NOT NULL))),
CONSTRAINT ck_platform_address_space CHECK (((use = 'room'::text) <> (space_id IS NOT NULL))),
CONSTRAINT ck_platform_address_use CHECK ((use = ANY (ARRAY['space'::text, 'room'::text, 'music'::text, 'excluded'::text])))
CONSTRAINT ck_platform_object_state_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_platform_object_state_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_platform_object_state_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_platform_object_state_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_platform_object_state_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_platform_object_state_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_platform_object_state_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_platform_object_state_ordering CHECK ((ordering = ANY (ARRAY['ordered'::text, 'arrival'::text, 'gap'::text]))),
CONSTRAINT ck_platform_object_state_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((source_state IS NOT NULL) AND (coverage IS NOT NULL))))
CONSTRAINT ck_platform_observation_actor CHECK ((actor_status = ANY (ARRAY['known'::text, 'anonymous'::text, 'not_supplied'::text, 'not_applicable'::text]))),
CONSTRAINT ck_platform_observation_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_platform_observation_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_platform_observation_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_platform_observation_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_platform_observation_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_platform_observation_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_platform_observation_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_platform_observation_kind CHECK ((source_kind = ANY (ARRAY['reaction'::text, 'message_metadata'::text, 'poll'::text, 'room'::text, 'membership'::text, 'pin'::text, 'artifact'::text, 'offer'::text]))),
CONSTRAINT ck_platform_observation_op CHECK ((operation = ANY (ARRAY['create'::text, 'revise'::text, 'withdraw'::text, 'add'::text, 'remove'::text, 'clear'::text, 'snapshot'::text]))),
CONSTRAINT ck_platform_observation_timeq CHECK ((time_quality = ANY (ARRAY['upstream'::text, 'bridge_local'::text, 'unknown'::text]))),
CONSTRAINT ck_platform_observation_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((payload IS NOT NULL) AND (coverage IS NOT NULL))))
CONSTRAINT ck_portal_open_person CHECK ((length(person_id) > 0))
CONSTRAINT ck_presence_corridors_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_corridors_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_corridors_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_corridors_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_corridors_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_corridors_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_corridors_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_corridors_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((sequence IS NOT NULL) AND (sample_count IS NOT NULL))))
CONSTRAINT ck_presence_derived_places_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_derived_places_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_derived_places_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_derived_places_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_derived_places_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_derived_places_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_derived_places_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_derived_places_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((lat IS NOT NULL) AND (lng IS NOT NULL) AND (radius_m IS NOT NULL) AND (place_confidence IS NOT NULL))))
CONSTRAINT ck_presence_event_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_presence_event_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_event_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_event_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_event_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_presence_event_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_event_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_event_kind CHECK ((event = ANY (ARRAY['stay_began'::text, 'stay_ended'::text, 'trip_began'::text, 'trip_ended'::text])))
CONSTRAINT ck_presence_occupancy_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_occupancy_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_occupancy_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_occupancy_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_occupancy_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_occupancy_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_occupancy_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_occupancy_tombstone_content CHECK (((state = 'tombstoned'::text) OR (dwell_ms IS NOT NULL)))
CONSTRAINT ck_presence_place_rhythm_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_place_rhythm_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_place_rhythm_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_place_rhythm_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_place_rhythm_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_place_rhythm_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_place_rhythm_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_place_rhythm_tombstone_content CHECK (((state = 'tombstoned'::text) OR (sample_count IS NOT NULL)))
CONSTRAINT ck_presence_places_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_places_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_places_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_places_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_places_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_places_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_places_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_places_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((name IS NOT NULL) AND (lat IS NOT NULL) AND (lng IS NOT NULL))))
CONSTRAINT ck_presence_stays_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_stays_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_stays_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_stays_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_stays_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_stays_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_stays_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_stays_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((lat IS NOT NULL) AND (lng IS NOT NULL) AND (radius_m IS NOT NULL) AND (fix_count IS NOT NULL))))
CONSTRAINT ck_presence_trips_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_presence_trips_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_presence_trips_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_presence_trips_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_presence_trips_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_presence_trips_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_presence_trips_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_presence_trips_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((distance_m IS NOT NULL) AND (avg_speed_kmh IS NOT NULL) AND (fix_count IS NOT NULL))))
CONSTRAINT ck_profile_dispute_claim CHECK (((length(btrim(claim)) > 0) AND (length(claim) <= 300))),
CONSTRAINT ck_profile_dispute_has_a_key CHECK ((length(btrim(profile_key)) > 0)),
CONSTRAINT ck_profile_dispute_has_a_unit CHECK ((length(btrim(unit)) > 0)),
CONSTRAINT ck_profile_dispute_kind CHECK ((kind = ANY (ARRAY['dispute'::text, 'forget'::text]))),
CONSTRAINT ck_profile_dispute_who CHECK ((length(btrim(disputed_by)) > 0))
CONSTRAINT ck_profile_entity_kind CHECK ((entity_kind = ANY (ARRAY['human'::text, 'nora'::text, 'agent'::text, 'room'::text, 'unit'::text]))),
CONSTRAINT ck_profile_has_a_key CHECK ((length(btrim(key)) > 0)),
CONSTRAINT ck_profile_has_a_unit CHECK ((length(btrim(unit)) > 0)),
CONSTRAINT ck_profile_line_abduced_explains CHECK (((mode <> 'abduced'::text) OR (cardinality(draws_on) >= 1))),
CONSTRAINT ck_profile_line_cites CHECK ((cardinality(citations) >= 1)),
CONSTRAINT ck_profile_line_deduced_premises CHECK (((mode <> 'deduced'::text) OR ((cardinality(citations) + cardinality(draws_on)) >= 2))),
CONSTRAINT ck_profile_line_draws_on CHECK (((mode = ANY (ARRAY['deduced'::text, 'abduced'::text])) OR (cardinality(draws_on) = 0))),
CONSTRAINT ck_profile_line_has_a_unit CHECK ((length(btrim(unit)) > 0)),
CONSTRAINT ck_profile_line_kind_part CHECK ((((part = 'facts'::text) AND (kind = ANY (ARRAY['name'::text, 'role'::text, 'relationship'::text, 'attribute'::text, 'instruction'::text, 'purpose'::text, 'norm'::text]))) OR ((part = 'traits'::text) AND (kind = ANY (ARRAY['trait'::text, 'topic'::text, 'habit'::text, 'skill'::text, 'preference'::text, 'disposition'::text, 'style'::text, 'value'::text, 'social'::text, 'goal'::text]))) OR ((part = 'guesses'::text) AND (kind = 'explanation'::text)))),
CONSTRAINT ck_profile_line_mode_part CHECK ((((part = 'facts'::text) AND (mode = ANY (ARRAY['told'::text, 'deduced'::text]))) OR ((part = 'traits'::text) AND (mode = ANY (ARRAY['deduced'::text, 'induced'::text]))) OR ((part = 'guesses'::text) AND (mode = 'abduced'::text)))),
CONSTRAINT ck_profile_line_names_its_writer CHECK ((length(btrim(written_by_session)) > 0)),
CONSTRAINT ck_profile_line_not_self CHECK (((supersedes IS NULL) OR (supersedes <> id))),
CONSTRAINT ck_profile_line_part CHECK ((part = ANY (ARRAY['facts'::text, 'traits'::text, 'guesses'::text]))),
CONSTRAINT ck_profile_line_prediction CHECK (
CONSTRAINT ck_profile_line_state CHECK ((state = ANY (ARRAY['current'::text, 'disputed'::text, 'outranked'::text, 'hidden'::text, 'superseded'::text, 'retired'::text, 'refuted'::text]))),
CONSTRAINT ck_profile_line_support_count CHECK ((support_count >= 1)),
CONSTRAINT ck_profile_line_text CHECK (((length(btrim(text)) > 0) AND (length(text) <= 300))),
CONSTRAINT ck_profile_line_told_by CHECK (((mode = 'told'::text) = (told_by IS NOT NULL))),
CONSTRAINT ck_profile_line_verdict CHECK (((verdict IS NULL) OR (verdict = ANY (ARRAY['open'::text, 'confirmed'::text, 'refuted'::text, 'expired'::text, 'unknown'::text])))),
CONSTRAINT ck_profile_line_verdict_by CHECK (((verdict_by IS NULL) = (verdict_at IS NULL))),
CONSTRAINT ck_profile_line_verdict_part CHECK (((part = 'guesses'::text) = (verdict IS NOT NULL)))
CONSTRAINT ck_profile_revision CHECK ((revision >= 0))
CONSTRAINT ck_reasoning_strip_log_counts CHECK (((continuation_calls >= 1) AND (continuation_calls <= model_calls) AND (strip_calls >= 0) AND (strip_calls <= continuation_calls) AND (stripped_blocks >= 0) AND ((strip_calls = 0) = (stripped_blocks = 0)))),
CONSTRAINT ck_reasoning_strip_log_tag_id_not_empty CHECK (((tag_id IS NULL) OR (tag_id <> ''::text)))
CONSTRAINT ck_registry_kind CHECK ((kind = ANY (ARRAY['entity'::text, 'item'::text, 'aggregate'::text, 'claim'::text, 'intention'::text, 'edge'::text]))),
CONSTRAINT ck_registry_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_registry_tombstone_at CHECK (((state = 'tombstoned'::text) = (tombstoned_at IS NOT NULL))),
CONSTRAINT ck_registry_tombstone_hash CHECK (((state <> 'tombstoned'::text) OR (content_hash IS NOT NULL)))
CONSTRAINT ck_reminders_due_tick CHECK ((NOT (due_tick IS DISTINCT FROM (ceil(((EXTRACT(epoch FROM (due_at - '1970-01-01 00:00:00+00'::timestamp with time zone)) * (1000)::numeric) / (60000)::numeric)))::bigint))),
CONSTRAINT ck_reminders_recurrence CHECK ((((recurrence = 'none'::text) AND (recurrence_tz IS NULL) AND (recurrence_count IS NULL) AND (recurrence_until IS NULL) AND (series_id IS NULL) AND (series_anchor_at IS NULL) AND (occurrence = 0)) OR ((recurrence <> 'none'::text) AND (recurrence_tz IS NOT NULL) AND (recurrence_count >= 1) AND (series_id IS NOT NULL) AND (series_anchor_at IS NOT NULL) AND (occurrence >= 0) AND (occurrence < recurrence_count)))),
CONSTRAINT ck_reminders_recurrence_interval CHECK ((recurrence_interval >= 1)),
CONSTRAINT ck_reminders_recurrence_kind CHECK ((recurrence = ANY (ARRAY['none'::text, 'minutely'::text, 'hourly'::text, 'daily'::text, 'weekly'::text, 'monthly'::text, 'yearly'::text]))),
CONSTRAINT ck_reminders_state CHECK ((state = ANY (ARRAY['pending'::text, 'firing'::text, 'done'::text, 'cancelled'::text, 'failed'::text])))
CONSTRAINT ck_resource_has_slug CHECK (((kind <> ALL (ARRAY['instance'::text, 'unit'::text])) OR (slug IS NOT NULL))),
CONSTRAINT ck_resource_instance CHECK (((kind <> 'instance'::text) OR (state = 'active'::text))),
CONSTRAINT ck_resource_kind CHECK ((kind = ANY (ARRAY['instance'::text, 'unit'::text, 'space'::text, 'room'::text]))),
CONSTRAINT ck_resource_slug CHECK (((slug <> ''::text) AND (slug = btrim(slug)))),
CONSTRAINT ck_resource_state CHECK ((state = ANY (ARRAY['active'::text, 'waiting'::text, 'retired'::text, 'removed'::text]))),
CONSTRAINT ck_resource_waiting CHECK (((state <> 'waiting'::text) OR (kind = ANY (ARRAY['space'::text, 'room'::text])))),
CONSTRAINT ck_resource_waits_for CHECK ((((state = 'waiting'::text) = (waiting_since IS NOT NULL)) AND ((state = 'waiting'::text) = (waiting_for_id IS NOT NULL))))
CONSTRAINT ck_rollup_build_status CHECK ((status = ANY (ARRAY['building'::text, 'current'::text, 'superseded'::text, 'abandoned'::text])))
CONSTRAINT ck_rollup_colocation_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_rollup_colocation_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_rollup_colocation_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_rollup_colocation_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_rollup_colocation_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_rollup_colocation_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_rollup_colocation_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_rollup_colocation_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((lat IS NOT NULL) AND (lng IS NOT NULL) AND (radius_m IS NOT NULL) AND (at_home_of IS NOT NULL) AND (homes_unknown IS NOT NULL) AND (stay_count IS NOT NULL))))
CONSTRAINT ck_rollup_coplay_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_rollup_coplay_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_rollup_coplay_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_rollup_coplay_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_rollup_coplay_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_rollup_coplay_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_rollup_coplay_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_rollup_coplay_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_rollup_daybook_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_rollup_daybook_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_rollup_daybook_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_rollup_daybook_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_rollup_daybook_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_rollup_daybook_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_rollup_daybook_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_rollup_daybook_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((stays IS NOT NULL) AND (stay_ms IS NOT NULL) AND (home_ms IS NOT NULL) AND (colocation_ms IS NOT NULL) AND (with_persons IS NOT NULL) AND (outings IS NOT NULL) AND (rooms IS NOT NULL) AND (messages IS NOT NULL) AND (reactions IS NOT NULL))))
CONSTRAINT ck_rollup_outing_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_rollup_outing_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_rollup_outing_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_rollup_outing_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_rollup_outing_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_rollup_outing_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_rollup_outing_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_rollup_outing_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((lat IS NOT NULL) AND (lng IS NOT NULL))))
CONSTRAINT ck_rollup_response_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_rollup_response_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_rollup_response_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_rollup_response_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_rollup_response_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_rollup_response_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_rollup_response_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_rollup_response_outcome CHECK ((outcome = ANY (ARRAY['open'::text, 'responded'::text, 'silent'::text, 'unanswered'::text, 'unknown'::text]))),
CONSTRAINT ck_rollup_response_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((replies IS NOT NULL) AND (reactions IS NOT NULL) AND (edits IS NOT NULL) AND (follows IS NOT NULL) AND (responders IS NOT NULL) AND (named_persons IS NOT NULL) AND (outcome IS NOT NULL))))
CONSTRAINT ck_rollup_tie_graph_basis CHECK ((basis = 'computed'::text)),
CONSTRAINT ck_rollup_tie_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_rollup_tie_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_rollup_tie_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_rollup_tie_graph_kind CHECK ((kind = 'aggregate'::text)),
CONSTRAINT ck_rollup_tie_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_rollup_tie_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_rollup_tie_pair_order CHECK ((person_a < person_b)),
CONSTRAINT ck_rollup_tie_tombstone_content CHECK (((state = 'tombstoned'::text) OR ((replies_ab IS NOT NULL) AND (replies_ba IS NOT NULL) AND (mentions_ab IS NOT NULL) AND (mentions_ba IS NOT NULL) AND (reactions_ab IS NOT NULL) AND (reactions_ba IS NOT NULL) AND (colocation_ms IS NOT NULL))))
CONSTRAINT ck_room_label CHECK ((btrim(label) <> ''::text)),
CONSTRAINT ck_room_note CHECK (((btrim(note) <> ''::text) AND (length(note) <= 200))),
CONSTRAINT ck_room_switches CHECK (((space_id IS NOT NULL) OR ((location IS NOT NULL) AND (ambient IS NOT NULL)))),
CONSTRAINT ck_room_voice CHECK (((space_id IS NOT NULL) OR (NOT is_voice)))
CONSTRAINT ck_self_tension_has_a_unit CHECK ((length(btrim(unit)) > 0)),
CONSTRAINT ck_self_tension_names_its_writer CHECK ((length(btrim(established_by)) > 0)),
CONSTRAINT ck_self_tension_quotes_the_law CHECK ((length(btrim(doctrine_text)) > 0)),
CONSTRAINT ck_self_tension_says_what_it_would CHECK ((length(btrim(would_have_said)) > 0)),
CONSTRAINT ck_self_tension_source CHECK ((source = ANY (ARRAY['lesson'::text, 'skill'::text])))
CONSTRAINT ck_service_instance_service CHECK ((service ~ '^[a-z][a-z0-9_-]*$'::text)),
CONSTRAINT ck_service_instance_version CHECK ((version ~ '^[A-Za-z0-9._+-]+$'::text))
CONSTRAINT ck_setting_name CHECK ((btrim(name) <> ''::text)),
CONSTRAINT ck_setting_one_value CHECK ((num_nonnulls(text_value, number_value, flag_value) = 1))
CONSTRAINT ck_setting_request_refusal CHECK (((refusal IS NOT NULL) = (state = 'refused'::text))),
CONSTRAINT ck_setting_request_state CHECK ((state = ANY (ARRAY['asked'::text, 'taken'::text, 'complete'::text, 'refused'::text, 'denied'::text, 'undone'::text])))
CONSTRAINT ck_small_copy_attempts CHECK ((attempts >= 0)),
CONSTRAINT ck_small_copy_measured CHECK (((small_sha256 IS NULL) OR ((width > 0) AND (height > 0) AND (original_width > 0) AND (original_height > 0)))),
CONSTRAINT ck_small_copy_names_its_bytes CHECK (((state = 'failed'::text) = (small_sha256 IS NULL))),
CONSTRAINT ck_small_copy_sha256 CHECK (((original_sha256 ~ '^[0-9a-f]{64}$'::text) AND ((small_sha256 IS NULL) OR (small_sha256 ~ '^[0-9a-f]{64}$'::text)))),
CONSTRAINT ck_small_copy_state CHECK ((state = ANY (ARRAY['kept'::text, 'going'::text, 'failed'::text])))
CONSTRAINT ck_social_item_count_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_social_item_count_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_social_item_count_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_social_item_count_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_social_item_count_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_social_item_count_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_social_item_count_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_social_item_count_hidden CHECK (((likes IS NULL) OR (NOT likes_hidden)))
CONSTRAINT ck_social_item_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_social_item_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_social_item_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_social_item_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_social_item_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_social_item_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_social_item_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_social_item_has_an_id CHECK ((length(btrim(item_id)) > 0)),
CONSTRAINT ck_social_item_kind CHECK ((source_kind = ANY (ARRAY['story_frame'::text, 'post'::text, 'reel'::text, 'thread_post'::text]))),
CONSTRAINT ck_social_item_origin CHECK ((origin = ANY (ARRAY['poll'::text, 'backfill'::text]))),
CONSTRAINT ck_social_item_state_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_social_item_state_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_social_item_state_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_social_item_state_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_social_item_state_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_social_item_state_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_social_item_state_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_social_item_state_place CHECK (((place IS NULL) OR (source_state = 'place'::text))),
CONSTRAINT ck_social_item_state_state CHECK ((source_state = ANY (ARRAY['gone'::text, 'hidden'::text, 'place'::text])))
CONSTRAINT ck_social_item_story_frame_expires CHECK (((source_kind <> 'story_frame'::text) OR (expires_at IS NOT NULL)))
CONSTRAINT ck_social_perception_calls CHECK ((calls >= 0)),
CONSTRAINT ck_social_perception_faces CHECK ((faces = ANY (ARRAY['found'::text, 'nothing_found'::text, 'unavailable'::text]))),
CONSTRAINT ck_social_perception_origin CHECK ((origin = ANY (ARRAY['poll'::text, 'backfill'::text]))),
CONSTRAINT ck_social_perception_outcome CHECK ((outcome = ANY (ARRAY['ok'::text, 'nothing_found'::text, 'unavailable'::text, 'failed'::text, 'capped'::text])))
CONSTRAINT ck_social_poll_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_social_poll_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_social_poll_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_social_poll_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_social_poll_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_social_poll_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_social_poll_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text]))),
CONSTRAINT ck_social_poll_outcome CHECK ((outcome = ANY (ARRAY['unchanged'::text, 'story_due'::text, 'items_due'::text, 'partial'::text, 'count_fell'::text, 'read_ok'::text, 'halted'::text, 'backed_off'::text, 'error'::text, 'abandoned'::text, 'unavailable'::text]))),
CONSTRAINT ck_social_poll_stage CHECK ((stage = ANY (ARRAY['probe'::text, 'story'::text, 'items'::text, 'item'::text, 'backfill'::text, 'relist'::text, 'recount'::text])))
CONSTRAINT ck_source_health_event CHECK ((event = ANY (ARRAY['poll'::text, 'transition'::text])))
CONSTRAINT ck_space_label CHECK ((btrim(label) <> ''::text))
CONSTRAINT ck_stimulus_due_tick CHECK ((NOT (due_tick IS DISTINCT FROM
CONSTRAINT ck_stimulus_kind CHECK ((kind = ANY (ARRAY['message'::text, 'social'::text, 'play'::text, 'rollup'::text, 'time'::text, 'self'::text, 'observation'::text])))
CONSTRAINT ck_tool_call_log_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_tool_call_log_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_tool_call_log_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_tool_call_log_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_tool_call_log_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_tool_call_log_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_tool_call_log_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT ck_tool_permit_audience CHECK ((audience = ANY (ARRAY['group'::text, 'private'::text]))),
CONSTRAINT ck_tool_permit_place CHECK ((((audience = 'private'::text) AND (resource_kind = 'unit'::text)) OR ((audience = 'group'::text) AND (resource_kind = ANY (ARRAY['space'::text, 'room'::text]))))),
CONSTRAINT ck_tool_permit_tool_server CHECK ((btrim(tool_server) <> ''::text))
CONSTRAINT ck_unit_name CHECK ((btrim(name) <> ''::text))
CONSTRAINT ck_unit_place_named CHECK (((length(unit) > 0) AND (length(name_key) > 0) AND (length(saved_by) > 0)))
CONSTRAINT ck_version_announcements_state CHECK ((state = ANY (ARRAY['announcing'::text, 'done'::text, 'failed'::text])))
CONSTRAINT ck_watch_result_graph_basis CHECK ((basis = 'observed'::text)),
CONSTRAINT ck_watch_result_graph_confidence CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT ck_watch_result_graph_exposure CHECK ((exposure = ANY (ARRAY['external'::text, 'location'::text, 'internal'::text, 'operator'::text]))),
CONSTRAINT ck_watch_result_graph_inferred_detail CHECK (((basis = 'inferred'::text) = ((reasoning IS NOT NULL) AND (confidence IS NOT NULL)))),
CONSTRAINT ck_watch_result_graph_kind CHECK ((kind = 'item'::text)),
CONSTRAINT ck_watch_result_graph_pair CHECK (((unit IS NULL) = (graph_id IS NULL))),
CONSTRAINT ck_watch_result_graph_reasoning CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text])))),
CONSTRAINT ck_watch_result_graph_state CHECK ((state = ANY (ARRAY['live'::text, 'tombstoned'::text])))
CONSTRAINT config_revision_file_check CHECK ((file = ANY (ARRAY['config.toml'::text, 'policy.toml'::text, 'identity.toml'::text, 'circles'::text])))
CONSTRAINT connection_account_check CHECK ((btrim(account_key) <> ''::text)),
CONSTRAINT connection_service_check CHECK ((btrim(service) <> ''::text)),
CONSTRAINT connection_wanted_check CHECK ((wanted = ANY (ARRAY['on'::text, 'paused'::text])))
CONSTRAINT credential_event_act_check CHECK ((act = ANY (ARRAY['give'::text, 'replace'::text, 'remove'::text, 'refuse'::text, 'open'::text, 'relock'::text]))),
CONSTRAINT credential_event_failure_check CHECK ((failure = ANY (ARRAY['waiting'::text, 'already_given'::text, 'master_key'::text, 'seal'::text]))),
CONSTRAINT credential_event_who_check CHECK ((num_nonnulls(person_id, process) = 1))
CONSTRAINT credential_name_check CHECK ((btrim(name) <> ''::text)),
CONSTRAINT credential_state_check CHECK ((state = ANY (ARRAY['candidate'::text, 'active'::text])))
CONSTRAINT culture_has_a_key_check CHECK ((length(btrim(key)) > 0))
CONSTRAINT culture_revision_body_fits_the_ceiling_check CHECK ((length(body) <= 32000)),
CONSTRAINT culture_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT culture_revision_has_a_body_check CHECK ((length(btrim(body)) > 0)),
CONSTRAINT culture_revision_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT culture_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'object'::text)),
CONSTRAINT culture_revision_model_is_named_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
CONSTRAINT culture_revision_names_its_writer_check CHECK ((length(btrim(established_by)) > 0)),
CONSTRAINT culture_revision_parent_is_not_self_check CHECK (((parent_revision_id IS NULL) OR (parent_revision_id <> id))),
CONSTRAINT culture_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text]))))
CONSTRAINT decision_log_reason_fits_the_block_check CHECK ((length(reason) <= 80)),
CONSTRAINT decision_log_verdict_is_known_check CHECK ((verdict = ANY (ARRAY['spoke'::text, 'silent'::text, 'remind'::text, 'decline'::text, 'replied'::text, 'failed'::text]))),
CONSTRAINT decision_log_writer_is_known_check CHECK ((writer = ANY (ARRAY['participation'::text, 'proactive_decide'::text, 'proactive_act'::text, 'tag'::text])))
CONSTRAINT deploy_revision_manifest_status_check CHECK ((manifest_status = ANY (ARRAY['ok'::text, 'absent'::text, 'unreadable'::text])))
CONSTRAINT doctrine_revision_corpus_check CHECK ((corpus = ANY (ARRAY['doctrine'::text, 'dreamer'::text])))
CONSTRAINT exchange_observation_act_check CHECK ((act = ANY (ARRAY['insult_trade'::text, 'banter'::text, 'tease'::text, 'callback_joke'::text, 'agreement_ritual'::text, 'disagreement_ritual'::text, 'compliment_exchange'::text]))),
CONSTRAINT exchange_observation_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT exchange_observation_message_ids_check CHECK ((array_length(message_ids, 1) >= 2)),
CONSTRAINT exchange_observation_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
CONSTRAINT exchange_observation_participants_check CHECK ((array_length(participants, 1) >= 2))
CONSTRAINT fact_asserter_person_is_named_check CHECK ((length(btrim(person_id)) > 0))
CONSTRAINT fact_candidate_instruction_sha256_check CHECK ((instruction_sha256 ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT fact_candidate_model_is_named_check CHECK ((length(btrim(model)) > 0)),
CONSTRAINT fact_candidate_predicate_fits_the_ceiling_check CHECK ((length(predicate) <= 200)),
CONSTRAINT fact_candidate_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'adjudicated'::text, 'not_covered'::text]))),
CONSTRAINT fact_candidate_term_fits_the_ceiling_check CHECK (((length(subject_id) <= 800) AND (length(object) <= 800)))
CONSTRAINT fact_fidelity_check CHECK ((fidelity = ANY (ARRAY['tentative'::text, 'proven'::text, 'deprecated'::text]))),
CONSTRAINT fact_instruction_sha256_check CHECK ((instruction_sha256 ~ '^[0-9a-f]{64}$'::text)),
CONSTRAINT fact_model_is_named_check CHECK ((length(btrim(model)) > 0)),
CONSTRAINT fact_predicate_fits_the_ceiling_check CHECK ((length(predicate) <= 200)),
CONSTRAINT fact_premise_no_self_reference_check CHECK ((fact_id <> premise_fact_id))
CONSTRAINT fact_source_excerpt_warrant_check CHECK (((source_excerpt IS NOT NULL) = (warrant_kind = 'source'::text))),
CONSTRAINT fact_source_url_warrant_check CHECK (((source_url IS NOT NULL) = (warrant_kind = 'source'::text))),
CONSTRAINT fact_supersede_reason_check CHECK (((supersede_reason IS NULL) OR (supersede_reason = ANY (ARRAY['stale'::text, 'wrong'::text, 'merged'::text])))),
CONSTRAINT fact_supersede_reason_is_timed_check CHECK (((supersede_reason IS NULL) = (superseded_at IS NULL))),
CONSTRAINT fact_supersede_source_is_timed_check CHECK (((supersede_source IS NULL) OR (superseded_at IS NOT NULL))),
CONSTRAINT fact_supersession_is_timed_check CHECK (((superseded_by IS NULL) = (superseded_at IS NULL))),
CONSTRAINT fact_term_fits_the_ceiling_check CHECK (((length(subject_id) <= 800) AND (length(object_literal) <= 800))),
CONSTRAINT fact_warrant_kind_check CHECK ((warrant_kind = ANY (ARRAY['source'::text, 'premises'::text, 'observation'::text, 'stated'::text])))
CONSTRAINT host_connection_service_check CHECK ((btrim(service) <> ''::text))
CONSTRAINT language_observation_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT language_observation_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0)))
CONSTRAINT memory_work_item_attempts_check CHECK (((attempts >= 0) AND (attempts <= 5))),
CONSTRAINT memory_work_item_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'running'::text, 'settled'::text, 'failed'::text])))
CONSTRAINT messages_conversation_type_check CHECK ((conversation_type = ANY (ARRAY['group'::text, 'dm'::text])))
CONSTRAINT note_candidate_body_fits_the_ceiling_check CHECK (((body IS NULL) OR (length(body) <= 32000))),
CONSTRAINT note_candidate_body_has_content_check CHECK (((body IS NULL) OR (length(btrim(body)) > 0))),
CONSTRAINT note_candidate_closing_condition_check CHECK (((closing_condition IS NULL) OR (length(btrim(closing_condition)) > 0))),
CONSTRAINT note_candidate_create_fields_check CHECK (((kind <> 'create'::text) OR ((title IS NOT NULL) AND (description IS NOT NULL) AND (body IS NOT NULL) AND (closing_condition IS NOT NULL) AND (anchor_date IS NOT NULL) AND (status IS NOT NULL)))),
CONSTRAINT note_candidate_description_fits_the_index_check CHECK (((description IS NULL) OR ((length(btrim(description)) > 0) AND (length(description) <= 200)))),
CONSTRAINT note_candidate_kind_check CHECK ((kind = ANY (ARRAY['miss'::text, 'create'::text]))),
CONSTRAINT note_candidate_miss_fields_check CHECK (((kind <> 'miss'::text) OR ((probe IS NOT NULL) AND (first_seen_at IS NOT NULL) AND (last_seen_at IS NOT NULL)))),
CONSTRAINT note_candidate_status_check CHECK (((status IS NULL) OR (status = ANY (ARRAY['pending'::text, 'created'::text, 'refused'::text])))),
CONSTRAINT note_candidate_title_fits_the_index_check CHECK (((title IS NULL) OR ((length(btrim(title)) > 0) AND (length(title) <= 60))))
CONSTRAINT note_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT note_description_fits_the_index_check CHECK (((length(btrim(description)) > 0) AND (length(description) <= 200))),
CONSTRAINT note_has_a_closing_condition_check CHECK ((length(btrim(closing_condition)) > 0)),
CONSTRAINT note_has_an_anchor_check CHECK (((anchor_date IS NOT NULL) OR (cardinality(anchor_entity_ids) > 0))),
CONSTRAINT note_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT note_merge_decision_mode_is_known_check CHECK ((mode = ANY (ARRAY['shadow'::text, 'on'::text]))),
CONSTRAINT note_merge_decision_outcome_is_known_check CHECK ((outcome = ANY (ARRAY['would_merge'::text, 'merged'::text, 'stale'::text, 'too_long'::text, 'not_open'::text, 'overlap'::text, 'cross_room'::text, 'not_changed'::text]))),
CONSTRAINT note_merge_decision_reason_is_a_sentence_check CHECK ((length(reason) <= 500))
CONSTRAINT note_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT note_replacement_implies_retirement_check CHECK (((replaced_by IS NULL) OR (retired_at IS NOT NULL))),
CONSTRAINT note_revision_body_fits_the_ceiling_check CHECK ((length(body) <= 32000)),
CONSTRAINT note_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT note_revision_has_a_body_check CHECK ((length(btrim(body)) > 0)),
CONSTRAINT note_revision_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT note_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT note_revision_model_is_named_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
CONSTRAINT note_revision_names_its_writer_check CHECK ((length(btrim(established_by)) > 0)),
CONSTRAINT note_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text]))))
CONSTRAINT note_strikes_are_not_negative_check CHECK ((strikes >= 0)),
CONSTRAINT note_title_fits_the_index_check CHECK (((length(btrim(title)) > 0) AND (length(title) <= 60)))
CONSTRAINT relation_evidence_role_check CHECK ((role = ANY (ARRAY['supports'::text, 'contradicts'::text]))),
CONSTRAINT relation_evidence_target_check CHECK ((((relation_id IS NOT NULL) AND (entity_id IS NULL) AND (attribute IS NULL)) OR ((relation_id IS NULL) AND (entity_id IS NOT NULL) AND (attribute IS NOT NULL))))
CONSTRAINT relation_layer_check CHECK ((layer = ANY (ARRAY['record'::text, 'rollup'::text, 'notebook'::text]))),
CONSTRAINT relation_status_check CHECK ((status = ANY (ARRAY['current'::text, 'superseded'::text, 'disputed'::text, 'retired'::text])))
CONSTRAINT rendered_claim_kind_check CHECK ((kind = ANY (ARRAY['fact'::text, 'lexeme'::text]))),
CONSTRAINT rendered_claim_surface_is_named_check CHECK ((length(btrim(surface)) > 0))
CONSTRAINT revision_blob_sha256_check CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))
CONSTRAINT room_exchange_act_check CHECK ((act = ANY (ARRAY['insult_trade'::text, 'banter'::text, 'tease'::text, 'callback_joke'::text, 'agreement_ritual'::text, 'disagreement_ritual'::text, 'compliment_exchange'::text]))),
CONSTRAINT room_exchange_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT room_exchange_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
CONSTRAINT room_exchange_participants_check CHECK ((array_length(participants, 1) >= 2)),
CONSTRAINT room_exchange_state_check CHECK ((state = ANY (ARRAY['live'::text, 'fading'::text, 'stale'::text])))
CONSTRAINT room_lexeme_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
CONSTRAINT room_lexeme_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
CONSTRAINT room_lexeme_state_check CHECK ((state = ANY (ARRAY['live'::text, 'fading'::text, 'stale'::text])))
CONSTRAINT room_name_said_check CHECK ((btrim(name) <> ''::text))
CONSTRAINT room_roster_member_names_check CHECK (((status = 'ok'::text) OR (member_names IS NULL))),
CONSTRAINT room_roster_members_check CHECK (((status = 'ok'::text) = (members IS NOT NULL))),
CONSTRAINT room_roster_status_check CHECK ((status = ANY (ARRAY['ok'::text, 'unreadable'::text])))
CONSTRAINT row_history_op_is_known_check CHECK ((op = ANY (ARRAY['backfill'::text, 'insert'::text, 'update'::text, 'delete'::text]))),
CONSTRAINT row_history_supersession_is_whole_check CHECK (((superseded_at IS NULL) = (superseded_by IS NULL)))
CONSTRAINT standing_body_fits_the_ceiling_check CHECK (((length(btrim(body)) > 0) AND (length(body) <= 4000))),
CONSTRAINT standing_commitment_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_commitment_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT standing_commitment_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
CONSTRAINT standing_commitment_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_commitment_revision_check CHECK ((revision > 0)),
CONSTRAINT standing_commitment_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_commitment_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT standing_commitment_revision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
CONSTRAINT standing_commitment_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_commitment_revision_revision_check CHECK ((revision > 0)),
CONSTRAINT standing_commitment_revision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
CONSTRAINT standing_commitment_revision_status_check CHECK ((status = ANY (ARRAY['open'::text, 'done'::text, 'released'::text]))),
CONSTRAINT standing_commitment_revision_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
CONSTRAINT standing_commitment_revision_unit_check CHECK ((length(btrim(unit)) > 0))
CONSTRAINT standing_commitment_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
CONSTRAINT standing_commitment_status_check CHECK ((status = ANY (ARRAY['open'::text, 'done'::text, 'released'::text]))),
CONSTRAINT standing_commitment_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
CONSTRAINT standing_commitment_unit_check CHECK ((length(btrim(unit)) > 0))
CONSTRAINT standing_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_decision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_decision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT standing_decision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
CONSTRAINT standing_decision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_decision_revision_check CHECK ((revision > 0)),
CONSTRAINT standing_decision_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_decision_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT standing_decision_revision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
CONSTRAINT standing_decision_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_decision_revision_revision_check CHECK ((revision > 0)),
CONSTRAINT standing_decision_revision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
CONSTRAINT standing_decision_revision_status_check CHECK ((status = ANY (ARRAY['open'::text, 'closed'::text, 'dropped'::text]))),
CONSTRAINT standing_decision_revision_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
CONSTRAINT standing_decision_revision_unit_check CHECK ((length(btrim(unit)) > 0))
CONSTRAINT standing_decision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
CONSTRAINT standing_decision_status_check CHECK ((status = ANY (ARRAY['open'::text, 'closed'::text, 'dropped'::text]))),
CONSTRAINT standing_decision_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
CONSTRAINT standing_decision_unit_check CHECK ((length(btrim(unit)) > 0))
CONSTRAINT standing_fold_count_is_not_negative_check CHECK ((fold_count >= 0)),
CONSTRAINT standing_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'object'::text)),
CONSTRAINT standing_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_revision_body_fits_the_ceiling_check CHECK (((length(btrim(body)) > 0) AND (length(body) <= 4000))),
CONSTRAINT standing_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_revision_fold_count_is_not_negative_check CHECK ((fold_count >= 0)),
CONSTRAINT standing_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'object'::text)),
CONSTRAINT standing_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_revision_sections_are_not_blank_when_given_check CHECK ((((hold_open IS NULL) OR (length(btrim(hold_open)) > 0)) AND ((i_owe IS NULL) OR (length(btrim(i_owe)) > 0)))),
CONSTRAINT standing_revision_source_check CHECK ((source = ANY (ARRAY['fold'::text, 'operator'::text, 'cognition'::text]))),
CONSTRAINT standing_revision_working_set_fits_the_ceiling_check CHECK (((jsonb_array_length(working_set) <= 20) AND (octet_length((working_set)::text) <= 2400)))
CONSTRAINT standing_sections_are_not_blank_when_given_check CHECK ((((hold_open IS NULL) OR (length(btrim(hold_open)) > 0)) AND ((i_owe IS NULL) OR (length(btrim(i_owe)) > 0)))),
CONSTRAINT standing_thread_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_thread_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT standing_thread_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
CONSTRAINT standing_thread_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_thread_revision_check CHECK ((revision > 0)),
CONSTRAINT standing_thread_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
CONSTRAINT standing_thread_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
CONSTRAINT standing_thread_revision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
CONSTRAINT standing_thread_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
CONSTRAINT standing_thread_revision_revision_check CHECK ((revision > 0)),
CONSTRAINT standing_thread_revision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
CONSTRAINT standing_thread_revision_status_check CHECK ((status = 'open'::text)),
CONSTRAINT standing_thread_revision_subject_check CHECK (((length(btrim(topic)) > 0) AND (POSITION((chr(10)) IN (topic)) = 0))),
CONSTRAINT standing_thread_revision_unit_check CHECK ((length(btrim(unit)) > 0))
CONSTRAINT standing_thread_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
CONSTRAINT standing_thread_status_check CHECK ((status = 'open'::text)),
CONSTRAINT standing_thread_subject_check CHECK (((length(btrim(topic)) > 0) AND (POSITION((chr(10)) IN (topic)) = 0))),
CONSTRAINT standing_thread_unit_check CHECK ((length(btrim(unit)) > 0))
CONSTRAINT standing_working_set_fits_the_ceiling_check CHECK (((jsonb_array_length(working_set) <= 20) AND (octet_length((working_set)::text) <= 2400)))
CONSTRAINT tag_trace_outcome_check CHECK ((outcome = ANY (ARRAY['send_reply'::text, 'recovered'::text, 'silent'::text, 'vetoed'::text, 'timeout'::text, 'llm_error'::text])))
CONSTRAINT turn_verdict_grounded_has_no_unsupported_check CHECK ((NOT (grounded AND (cardinality(unsupported) > 0)))),
CONSTRAINT turn_verdict_unsupported_fits_the_list_check CHECK ((cardinality(unsupported) <= 10))
CONTINUE WHEN octet_length(first) + octet_length(piece) >= room;
CREATE CONSTRAINT TRIGGER graph_route_compatible_insert AFTER INSERT ON public.registry DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN ((new.table_name IS NULL)) EXECUTE FUNCTION public.nora_graph_route_compatible_insert();
CREATE DOMAIN public.chat_platform AS text
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
CREATE FUNCTION public.audit_log_allows_a_part() RETURNS trigger
CREATE FUNCTION public.audit_log_close_left(no_sign_for interval, asks uuid) RETURNS bigint
CREATE FUNCTION public.audit_log_finds_its_place() RETURNS trigger
CREATE FUNCTION public.audit_log_first_id(moment timestamp with time zone) RETURNS uuid
CREATE FUNCTION public.audit_log_forget_old(batch integer) RETURNS bigint
CREATE FUNCTION public.audit_log_keeps_what_happened() RETURNS trigger
CREATE FUNCTION public.computer_events_refuse_change() RETURNS trigger
CREATE FUNCTION public.computer_exports_refuse_change() RETURNS trigger
CREATE FUNCTION public.extraction_retire(source integer) RETURNS void
CREATE FUNCTION public.extraction_source_changed() RETURNS trigger
CREATE FUNCTION public.nora_aggregate_unavailable(p_unit text, p_family text, p_native text) RETURNS boolean
CREATE FUNCTION public.nora_ask_connection(p_id text, p_kind text, p_person text, p_asked jsonb) RETURNS boolean
CREATE FUNCTION public.nora_attachment_digests(p_media text) RETURNS SETOF text
CREATE FUNCTION public.nora_connection_operation_is_mains() RETURNS trigger
CREATE FUNCTION public.nora_credential_event_refuse_change() RETURNS trigger
CREATE FUNCTION public.nora_deed_revoked(p_unit text, p_started text, p_intention text, p_items jsonb) RETURNS boolean
CREATE FUNCTION public.nora_document_anchor(dest text) RETURNS public.nora_act_outcome
CREATE FUNCTION public.nora_document_image(p_unit text, p_id text) RETURNS jsonb
CREATE FUNCTION public.nora_document_sync() RETURNS trigger
CREATE FUNCTION public.nora_episode_search_build_switch() RETURNS trigger
CREATE FUNCTION public.nora_episode_search_sync() RETURNS trigger
CREATE FUNCTION public.nora_episode_search_sync_build(p_build bigint) RETURNS void
CREATE FUNCTION public.nora_erasing(of_unit text, VARIADIC places text[]) RETURNS boolean
CREATE FUNCTION public.nora_exchange_revoked(p_unit text, p_members jsonb) RETURNS boolean
CREATE FUNCTION public.nora_forgotten_message_media(p_unit text, p_targets text[]) RETURNS SETOF text
CREATE FUNCTION public.nora_graph_claim_family(p_unit text, p_id text) RETURNS SETOF text
CREATE FUNCTION public.nora_graph_claim_forgotten(p_unit text, p_id text) RETURNS boolean
CREATE FUNCTION public.nora_graph_episode_image(p_source text, p_unit text, p_id text) RETURNS jsonb
CREATE FUNCTION public.nora_graph_forget_notices() RETURNS trigger
CREATE FUNCTION public.nora_graph_holding_notices() RETURNS trigger
CREATE FUNCTION public.nora_graph_inherit_claim_hide() RETURNS trigger
CREATE FUNCTION public.nora_graph_line_notices() RETURNS trigger
CREATE FUNCTION public.nora_graph_lineage_room(lineage jsonb) RETURNS text
CREATE FUNCTION public.nora_graph_notice_image(p_kind text, p_part text, p_exposure text, p_room text, p_identities text[], p_lineage jsonb) RETURNS jsonb
CREATE FUNCTION public.nora_graph_notice_send(p_kind text, p_payload text) RETURNS boolean
CREATE FUNCTION public.nora_graph_notice_sent(p_kind text) RETURNS text[]
CREATE FUNCTION public.nora_graph_notice_shown(p_kind text, p_state text, p_exposure text, p_part text) RETURNS boolean
CREATE FUNCTION public.nora_graph_notice_spent() RETURNS boolean
CREATE FUNCTION public.nora_graph_notify(p_kind text, p_keys jsonb) RETURNS void
CREATE FUNCTION public.nora_graph_receipt_membership() RETURNS trigger
CREATE FUNCTION public.nora_graph_refresh_claim_revocation(p_unit text, p_id text) RETURNS void
CREATE FUNCTION public.nora_graph_revoked(p_unit text, p_id text, p_source text DEFAULT NULL::text, p_key text DEFAULT NULL::text) RETURNS boolean
CREATE FUNCTION public.nora_graph_route_compatible_insert() RETURNS trigger
CREATE FUNCTION public.nora_graph_search_evict_forgotten() RETURNS trigger
CREATE FUNCTION public.nora_graph_search_project(p_unit text, p_id text, p_source text, p_image jsonb, p_fields text[]) RETURNS public.graph_search
CREATE FUNCTION public.nora_graph_search_refresh(p_unit text, p_id text, p_source text) RETURNS void
CREATE FUNCTION public.nora_graph_search_refresh_before_exchange(p_unit text, p_id text, p_source text) RETURNS void
CREATE FUNCTION public.nora_graph_search_refresh_before_media(p_unit text, p_id text, p_source text) RETURNS void
CREATE FUNCTION public.nora_graph_search_room_key() RETURNS trigger
CREATE FUNCTION public.nora_graph_search_short_vector() RETURNS trigger
CREATE FUNCTION public.nora_graph_search_sync() RETURNS trigger
CREATE FUNCTION public.nora_graph_search_text(image jsonb, fields text[]) RETURNS text
CREATE FUNCTION public.nora_graph_sync_claim_revocation() RETURNS trigger
CREATE FUNCTION public.nora_graph_sync_forget_revocation() RETURNS trigger
CREATE FUNCTION public.nora_graph_visibility_hold() RETURNS void
CREATE FUNCTION public.nora_graph_visibility_lock(p_unit text, p_id text) RETURNS void
CREATE FUNCTION public.nora_handoff_note_revoked(p_unit text, p_started text, p_intention text) RETURNS boolean
CREATE FUNCTION public.nora_mark_aggregate_target(p_unit text, p_graph text, p_native_message bigint, p_at timestamp with time zone, p_restored boolean) RETURNS void
CREATE FUNCTION public.nora_mark_message_rollups(p_unit text, p_item jsonb, p_at timestamp with time zone, p_restored boolean, p_family text) RETURNS void
CREATE FUNCTION public.nora_mark_presence_rollups(p_unit text, p_subject text, p_start bigint, p_end bigint, p_at timestamp with time zone, p_restored boolean) RETURNS void
CREATE FUNCTION public.nora_media_keys(ref text) RETURNS text[]
CREATE FUNCTION public.nora_media_reading(p_sha256 text) RETURNS jsonb
CREATE FUNCTION public.nora_media_reading_of(p_object jsonb) RETURNS jsonb
CREATE FUNCTION public.nora_media_reading_search_sync() RETURNS trigger
CREATE FUNCTION public.nora_media_revocation_search_sync() RETURNS trigger
CREATE FUNCTION public.nora_media_revoked(p_unit text, p_sha text) RETURNS boolean
CREATE FUNCTION public.nora_refuse_act_mutation() RETURNS trigger
CREATE FUNCTION public.nora_rollup_input_revoked() RETURNS trigger
CREATE FUNCTION public.nora_row_history() RETURNS trigger
CREATE FUNCTION public.nora_row_history_refuse_truncate() RETURNS trigger
CREATE FUNCTION public.nora_source_health_fold() RETURNS void
CREATE FUNCTION public.nora_source_health_stretch() RETURNS trigger
CREATE FUNCTION public.nora_source_health_told(p_source text, p_scope text, p_outcome text, p_at bigint) RETURNS void
CREATE FUNCTION public.nora_sync_forgotten_media() RETURNS trigger
CREATE FUNCTION public.nora_sync_hidden_message_media() RETURNS trigger
CREATE INDEX audit_log_kind ON public.audit_log USING btree (kind, id DESC);
CREATE INDEX audit_log_open ON public.audit_log USING btree (service_instance_id) WHERE (status IS NULL);
CREATE INDEX audit_log_parent ON public.audit_log USING btree (parent_id) WHERE (parent_id IS NOT NULL);
CREATE INDEX audit_log_pass ON public.audit_log USING btree (pass_id) WHERE (pass_id IS NOT NULL);
CREATE INDEX audit_log_person ON public.audit_log USING btree (person_id, id DESC) WHERE (person_id IS NOT NULL);
CREATE INDEX audit_log_status ON public.audit_log USING btree (status, id DESC) WHERE (status <> 'success'::text);
CREATE INDEX audit_log_taken ON public.audit_log USING btree (taken_up_by_id) WHERE (taken_up_by_id IS NOT NULL);
CREATE INDEX audit_log_target_name ON public.audit_log_target USING btree (type, name, entry_id DESC) WHERE (name IS NOT NULL);
CREATE INDEX audit_log_target_object ON public.audit_log_target USING btree (object_id, entry_id DESC) WHERE (object_id IS NOT NULL);
CREATE INDEX audit_log_target_person ON public.audit_log_target USING btree (person_id, entry_id DESC) WHERE (person_id IS NOT NULL);
CREATE INDEX audit_log_target_resource ON public.audit_log_target USING btree (resource_id, entry_id DESC) WHERE (resource_id IS NOT NULL);
CREATE INDEX audit_log_unit ON public.audit_log USING btree (unit_id, id DESC);
CREATE INDEX idx_activity_admitted ON public.activity_admission USING btree (person_id, admitted_at);
CREATE INDEX idx_activity_milestone ON public.activity_event USING btree (unit, person_id, event, occurred_at);
CREATE INDEX idx_activity_overlap ON public.activity_session USING btree (unit, activity_key, valid_to);
CREATE INDEX idx_activity_timeline ON public.activity_session USING btree (unit, person_id, valid_from);
CREATE INDEX idx_assess_report_kind_run ON public.assess_report USING btree (kind, run_at_ms);
CREATE INDEX idx_blob_tombstone_sha ON public.blob_tombstone USING btree (sha256, recorded_at);
CREATE INDEX idx_bridge_action_owner ON public.bridge_action USING btree (owner_kind, owner_id);
CREATE INDEX idx_bridge_event_conv ON public.bridge_event USING btree (platform, account_key, conversation_id, seq);
CREATE INDEX idx_bridge_work_claim ON public.bridge_work USING btree (state, due_at);
CREATE INDEX idx_bridge_work_conv ON public.bridge_work USING btree (platform, account_key, conversation_id, ordinal);
CREATE INDEX idx_browser_tasks_scope_open ON public.browser_tasks USING btree (scope, instance) WHERE (status = 'open'::text);
CREATE INDEX idx_claim_pass ON public.claim USING btree (unit, pass);
CREATE INDEX idx_cognition_carry_unit_stimulus ON public.cognition_carry USING btree (unit, stimulus_id, id);
CREATE INDEX idx_cognition_self_wake_unit_recorded ON public.cognition_self_wake USING btree (unit, recorded_at);
CREATE INDEX idx_cognition_self_wake_unit_ref ON public.cognition_self_wake USING btree (unit, wake_ref);
CREATE INDEX idx_cognition_session_close_session ON public.cognition_session_close USING btree (session_id);
CREATE INDEX idx_cognition_session_unit_id ON public.cognition_session USING btree (unit, id);
CREATE INDEX idx_cognition_wake_unit_mode_id ON public.cognition_wake USING btree (unit, mode, id);
CREATE INDEX idx_comprehend_result_work ON public.comprehend_result USING btree (work_id, input_hash);
CREATE INDEX idx_compute_jobs_state ON public.compute_jobs USING btree (state);
CREATE INDEX idx_computer_events_conv_ts ON public.computer_events USING btree (conversation_id, created_at);
CREATE INDEX idx_computer_events_session_ts ON public.computer_events USING btree (session_id, created_at);
CREATE INDEX idx_computer_exports_artifact ON public.computer_exports USING btree (artifact_id, created_at);
CREATE INDEX idx_computer_exports_room ON public.computer_exports USING btree (conversation_id, created_at);
CREATE INDEX idx_computer_sessions_room ON public.computer_sessions USING btree (conversation_id, last_activity_at);
CREATE INDEX idx_computer_tasks_scope_open ON public.computer_tasks USING btree (scope, created_at) WHERE (status = ANY (ARRAY['queued'::text, 'running'::text]));
CREATE INDEX idx_config_revision_file_loaded ON public.config_revision USING btree (file, loaded_at);
CREATE INDEX idx_credential_event_place ON public.credential_event USING btree (service, name, id);
CREATE INDEX idx_culture_revision_key_written ON public.culture_revision USING btree (culture_key, written_at DESC, id DESC);
CREATE INDEX idx_decision_log_conv_ts ON public.decision_log USING btree (conversation_id, ts DESC, id DESC);
CREATE INDEX idx_decision_log_unit_ts ON public.decision_log USING btree (unit, ts DESC, id DESC);
CREATE INDEX idx_doctrine_revision_corpus_loaded ON public.doctrine_revision USING btree (corpus, loaded_at);
CREATE INDEX idx_document_act_destination ON public.nora_act USING btree (destination) WHERE (executor = 'document.write'::text);
CREATE INDEX idx_document_state_latest ON public.document_state USING btree (document_id, id);
CREATE INDEX idx_documents_creator ON public.documents USING btree (created_by);
CREATE INDEX idx_documents_room ON public.documents USING btree (platform, conversation_id);
CREATE INDEX idx_drafts_asker ON public.drafts USING btree (asker, made_at DESC, id DESC);
CREATE INDEX idx_drafts_owed ON public.drafts USING btree (approved_at) WHERE (state = ANY (ARRAY['approved'::text, 'sending'::text]));
CREATE INDEX idx_drafts_waiting ON public.drafts USING btree (open_until) WHERE (state = 'waiting'::text);
CREATE INDEX idx_edge_dst ON public.edge USING btree (dst_id, type);
CREATE INDEX idx_edge_src ON public.edge USING btree (src_id, type);
CREATE INDEX idx_entity_name_trgm ON public.legacy_entity USING gin (name public.gin_trgm_ops);
CREATE INDEX idx_event_revision_event ON public.event_revision USING btree (event_id, recorded_at);
CREATE INDEX idx_event_rsvps_event_person ON public.event_rsvps USING btree (event_id, person_id, recorded_at);
CREATE INDEX idx_events_conversation ON public.events USING btree (conversation_id, status);
CREATE INDEX idx_events_unit ON public.events USING btree (unit_id, status);
CREATE INDEX idx_exchange_observation_scope ON public.exchange_observation USING btree (scope_id);
CREATE INDEX idx_expired_coverage_unit_to ON public.expired_coverage USING btree (unit, "to");
CREATE INDEX idx_extraction_due ON public.extraction USING btree (state, due_at);
CREATE INDEX idx_extraction_queue_pending ON public.extraction_queue USING btree (extraction_id, queued_at);
CREATE INDEX idx_face_reference_person ON public.face_reference USING btree (person_id);
CREATE INDEX idx_face_reference_unit_person ON public.face_reference USING btree (unit, person_id);
CREATE INDEX idx_fact_disputed ON public.fact USING btree (unit) WHERE (disputed_at IS NOT NULL);
CREATE INDEX idx_fact_premise_premise_fact_id ON public.fact_premise USING btree (premise_fact_id);
CREATE INDEX idx_fact_standing ON public.fact USING btree (unit, subject_id) WHERE (superseded_at IS NULL);
CREATE INDEX idx_file_uploads_sha256 ON public.file_uploads USING btree (sha256);
CREATE INDEX idx_forget_request_targets ON public.forget_request USING gin (targets);
CREATE INDEX idx_graph_aggregate_revocation_build ON public.graph_aggregate_revocation USING btree (build_id);
CREATE INDEX idx_graph_arrival_pending ON public.legacy_graph_arrival USING btree (unit, room, queued_at) WHERE (batched IS FALSE);
CREATE INDEX idx_graph_deed_intention ON public.graph_deed USING btree (unit, intention_id, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE (intention_id IS NOT NULL);
CREATE INDEX idx_graph_deed_room_time ON public.graph_deed USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id);
CREATE INDEX idx_graph_deed_unit_time ON public.graph_deed USING btree (unit, COALESCE(occurred_at, asserted_at) DESC, graph_id);
CREATE INDEX idx_graph_exchange_room_start ON public.graph_exchange USING btree (unit, platform, conversation_id, first_ts, first_id);
CREATE INDEX idx_graph_media_revocation_digest ON public.graph_media_revocation USING btree (sha256);
CREATE INDEX idx_graph_media_revocation_owner ON public.graph_media_revocation USING btree (owner_kind, owner_id);
CREATE INDEX idx_graph_replay_ready_input_order ON public.graph_replay_ready_input USING btree (unit, event_time, graph_id);
CREATE INDEX idx_graph_replay_receipt_input_parent ON public.graph_replay_receipt_input USING btree (unit, pass_id);
CREATE INDEX idx_graph_search_embedding_256 ON public.graph_search USING hnsw (((public.subvector(embedding, 1, 256))::public.halfvec(256)) public.halfvec_cosine_ops);
CREATE INDEX idx_graph_search_lexical_room_time ON public.graph_search USING btree (unit, lineage_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) INCLUDE (occurred_at, asserted_at, origin_room, table_name) WHERE (table_name IS NOT NULL);
CREATE INDEX idx_graph_search_scope ON public.graph_search USING btree (unit, exposure, origin_room, occurred_at, graph_id);
CREATE INDEX idx_graph_search_text_trgm ON public.graph_search USING gin (text public.gin_trgm_ops);
CREATE INDEX idx_graph_search_vector_room_time ON public.graph_search USING btree (unit, embedding_model, lineage_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) INCLUDE (occurred_at, asserted_at) WHERE (embedding IS NOT NULL);
CREATE INDEX idx_graph_stimulus_claim_pass ON public.graph_stimulus_claim USING btree (pass_id);
CREATE INDEX idx_graph_stimulus_claim_trigger ON public.graph_stimulus_claim USING btree (unit, trigger_rule, settled) WHERE ((trigger_rule IS NOT NULL) AND (state = 'closed'::text));
CREATE INDEX idx_graph_stimulus_eligible ON public.graph_stimulus USING btree (unit, eligible_at);
CREATE INDEX idx_instagram_summons_state ON public.instagram_summons USING btree (state, mode);
CREATE INDEX idx_intention_pass ON public.intention USING btree (unit, pass);
CREATE INDEX idx_intention_settled ON public.intention USING btree (unit, ended_at DESC, id) WHERE (state = 'ended'::text);
CREATE INDEX idx_intention_verdict_unit_ended ON public.intention_verdict USING btree (unit, ended_at);
CREATE INDEX idx_language_observation_scope ON public.language_observation USING btree (scope_id);
CREATE INDEX idx_lesson_unit ON public.lesson USING btree (unit);
CREATE INDEX idx_managed_identifier_account ON public.managed_identifier USING btree (account_id);
CREATE INDEX idx_managed_link_decision_request ON public.managed_link_decision USING btree (request_id);
CREATE INDEX idx_managed_membership_scope ON public.managed_membership USING btree (scope_kind, scope_id);
CREATE INDEX idx_managed_operation_claims ON public.managed_operation USING btree (created_at) WHERE (kind = 'claim_first_account'::text);
CREATE INDEX idx_managed_operation_state ON public.managed_operation USING btree (state);
CREATE INDEX idx_media_item_digest ON public.media_item USING btree (sha256);
CREATE INDEX idx_media_item_message ON public.media_item USING btree (message_id);
CREATE INDEX idx_memo_unit ON public.memo USING btree (unit);
CREATE INDEX idx_memory_edge_dst ON public.memory_edge USING btree (dst_kind, dst_id);
CREATE INDEX idx_memory_node_embedding_256 ON public.memory_node USING hnsw (((public.subvector(embedding, 1, 256))::public.halfvec(256)) public.halfvec_cosine_ops);
CREATE INDEX idx_memory_node_origin_room ON public.memory_node USING btree (origin_room);
CREATE INDEX idx_memory_node_sha256 ON public.memory_node USING btree (sha256);
CREATE INDEX idx_memory_node_text_trgm ON public.memory_node USING gin (text public.gin_trgm_ops);
CREATE INDEX idx_memory_node_unembedded ON public.memory_node USING btree (embed_attempts, id DESC) WHERE ((embedding IS NULL) AND (state = 'live'::text) AND (kind = ANY (ARRAY['message'::text, 'media'::text, 'note'::text, 'memo'::text, 'event'::text, 'lesson'::text, 'character'::text, 'social'::text, 'social_media'::text, 'social_location'::text, 'profile_line'::text])));
CREATE INDEX idx_memory_node_unit ON public.memory_node USING btree (unit);
CREATE INDEX idx_memory_work_item_claim ON public.legacy_memory_work_item USING btree (historical, state, due_at, as_of);
CREATE INDEX idx_message_delete_message ON public.message_delete USING btree (message_id);
CREATE INDEX idx_message_edit_message_ts ON public.message_edit USING btree (message_id, ts);
CREATE INDEX idx_message_reaction_message ON public.message_reaction USING btree (message_id);
CREATE INDEX idx_messages_body_trgm ON public.messages USING gin (body public.gin_trgm_ops);
CREATE INDEX idx_messages_conv_platform_message_id ON public.messages USING btree (conversation_id, platform_message_id);
CREATE INDEX idx_messages_conv_ts ON public.messages USING btree (conversation_id, ts DESC);
CREATE INDEX idx_messages_direct_owner ON public.messages USING btree (direct_owner, ts, id) WHERE (direct_owner IS NOT NULL);
CREATE INDEX idx_messages_dream_lag ON public.messages USING btree (conversation_id, id) WHERE (is_nora = 0);
CREATE INDEX idx_messages_is_nora ON public.messages USING btree (is_nora);
CREATE INDEX idx_messages_room_kind ON public.messages USING btree (conversation_id, platform, conversation_type);
CREATE INDEX idx_messages_unowned_direct ON public.messages USING btree (person_id) WHERE ((conversation_type = 'dm'::text) AND (direct_owner IS NULL));
CREATE INDEX idx_music_songs_played ON public.music_songs USING btree (unit, played_at DESC, id DESC) WHERE (played_at IS NOT NULL);
CREATE INDEX idx_music_sounds_key ON public.music_sounds USING btree (blob_key);
CREATE INDEX idx_music_work_due ON public.music_work USING btree (not_before);
CREATE INDEX idx_nora_act_outcome_act ON public.nora_act_outcome USING btree (act_id, id);
CREATE INDEX idx_nora_act_pass ON public.nora_act USING btree (unit, pass);
CREATE INDEX idx_nora_pass_output_pass ON public.nora_pass_output USING btree (unit, pass);
CREATE INDEX idx_note_anchor ON public.note USING btree (unit, anchor_date) WHERE (retired_at IS NULL);
CREATE INDEX idx_note_merge_decision_unit_ts ON public.note_merge_decision USING btree (unit, ts);
CREATE INDEX idx_note_revision_body_trgm ON public.note_revision USING gin (body public.gin_trgm_ops);
CREATE INDEX idx_note_revision_note_id ON public.note_revision USING btree (note_id);
CREATE INDEX idx_note_standing ON public.note USING btree (unit) WHERE (retired_at IS NULL);
CREATE INDEX idx_notebook_entry_unit ON public.notebook_entry USING btree (unit);
CREATE INDEX idx_notified_device_person ON public.notified_device USING btree (person_id);
CREATE INDEX idx_otp_challenge_person ON public.otp_challenge USING btree (person_id, purpose, issued_at);
CREATE INDEX idx_otp_challenge_waiting ON public.otp_challenge USING btree (expires_at) WHERE (code_hash IS NULL);
CREATE INDEX idx_platform_object_state_room ON public.platform_object_state USING btree (platform, account_key, conversation_id, source_kind);
CREATE INDEX idx_platform_observation_object ON public.platform_observation USING btree (platform, account_key, conversation_id, source_kind, object_ref, id);
CREATE INDEX idx_platform_observation_pick ON public.platform_observation USING btree (event_id) WHERE (source_kind = 'offer'::text);
CREATE INDEX idx_platform_observation_target ON public.platform_observation USING btree (source_kind, target_message_id);
CREATE INDEX idx_platform_observation_unresolved ON public.platform_observation USING btree (platform, account_key, conversation_id, target_key) WHERE (target_message_id IS NULL);
CREATE INDEX idx_portal_open_person ON public.portal_open USING btree (person_id);
CREATE INDEX idx_presence_corridors_build_subject ON public.presence_corridors USING btree (build_id, subject_id);
CREATE INDEX idx_presence_corridors_subject ON public.presence_corridors USING btree (subject_id);
CREATE INDEX idx_presence_derived_places_build_subject ON public.presence_derived_places USING btree (build_id, subject_id);
CREATE INDEX idx_presence_derived_places_subject_kind ON public.presence_derived_places USING btree (subject_id, source_kind);
CREATE INDEX idx_presence_member_state_at ON public.presence_member_state USING btree (circle_id, person_id, at_ms);
CREATE INDEX idx_presence_member_ts ON public.presence_fixes USING btree (circle_id, person_id, ts DESC);
CREATE INDEX idx_presence_person_recorded ON public.presence_fixes USING btree (person_id, recorded_at, id);
CREATE INDEX idx_presence_person_ts ON public.presence_fixes USING btree (person_id, ts);
CREATE INDEX idx_presence_stays_build_subject ON public.presence_stays USING btree (build_id, subject_id, started_ts);
CREATE INDEX idx_presence_stays_place ON public.presence_stays USING btree (place_id);
CREATE INDEX idx_presence_stays_subject_ts ON public.presence_stays USING btree (subject_id, started_ts DESC);
CREATE INDEX idx_presence_trips_build_subject ON public.presence_trips USING btree (build_id, subject_id, started_ts);
CREATE INDEX idx_presence_trips_corridor ON public.presence_trips USING btree (corridor_id);
CREATE INDEX idx_presence_trips_subject_started ON public.presence_trips USING btree (subject_id, started_ts DESC);
CREATE INDEX idx_profile_dispute_key ON public.profile_dispute USING btree (profile_key, written_at);
CREATE INDEX idx_profile_line_key ON public.profile_line USING btree (profile_key, written_at);
CREATE INDEX idx_q_activity_event_graph ON public.activity_event USING btree (unit, graph_id);
CREATE INDEX idx_q_activity_session_graph ON public.activity_session USING btree (unit, graph_id);
CREATE INDEX idx_q_claim_holdings ON public.claim USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, id) WHERE ((state = ANY (ARRAY['live'::text, 'awaiting_weighing'::text, 'retired'::text])) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])) AND (part = ANY (ARRAY['fact'::text, 'trait'::text, 'guess'::text, 'situation'::text])));
CREATE INDEX idx_q_claim_review ON public.claim USING btree (unit, state, valid_to, id);
CREATE INDEX idx_q_claim_room_time ON public.claim USING btree (unit, origin_room, occurred_at, id);
CREATE INDEX idx_q_claim_support_graph ON public.claim_support USING btree (unit, graph_id);
CREATE INDEX idx_q_computer_events_graph ON public.computer_events USING btree (unit, graph_id);
CREATE INDEX idx_q_dispute_graph ON public.dispute USING btree (unit, graph_id);
CREATE INDEX idx_q_due_guess_window ON public.claim USING btree (unit, window_end, id) WHERE ((part = 'guess'::text) AND (state = ANY (ARRAY['live'::text, 'awaiting_weighing'::text])));
CREATE INDEX idx_q_edge_dst_id_time ON public.edge USING btree (unit, dst_id, type, occurred_at, id);
CREATE INDEX idx_q_edge_src_id_time ON public.edge USING btree (unit, src_id, type, occurred_at, id);
CREATE INDEX idx_q_entity_pointer ON public.entity USING btree (unit, pointer_kind, pointer_ref);
CREATE INDEX idx_q_fetched_pages_graph ON public.fetched_pages USING btree (unit, graph_id);
CREATE INDEX idx_q_fetched_pages_holdings ON public.fetched_pages USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_forget_request_graph ON public.forget_request USING btree (unit, graph_id);
CREATE INDEX idx_q_graph_deed_graph ON public.graph_deed USING btree (unit, graph_id);
CREATE INDEX idx_q_graph_exchange_graph ON public.graph_exchange USING btree (unit, graph_id);
CREATE INDEX idx_q_graph_exchange_holdings ON public.graph_exchange USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_history_graph_at ON public.row_history USING btree (table_name, ((image ->> 'unit'::text)), COALESCE((image ->> 'graph_id'::text), (image ->> 'id'::text)), recorded_at);
CREATE INDEX idx_q_intention_holdings ON public.intention USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, id) WHERE ((state = ANY (ARRAY['open'::text, 'ended'::text])) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_intention_review ON public.intention USING btree (unit, state, review_time, id);
CREATE INDEX idx_q_intention_room_time ON public.intention USING btree (unit, origin_room, occurred_at, id);
CREATE INDEX idx_q_intention_stop_graph ON public.intention_stop USING btree (unit, graph_id);
CREATE INDEX idx_q_intention_verdict_graph ON public.intention_verdict USING btree (unit, graph_id);
CREATE INDEX idx_q_lesson_tally_graph ON public.lesson_tally USING btree (unit, graph_id);
CREATE INDEX idx_q_live_situation ON public.claim USING btree (unit, id, valid_to) WHERE ((part = 'situation'::text) AND (state = 'live'::text));
CREATE INDEX idx_q_live_skill ON public.claim USING btree (unit, asserted_at DESC, id) WHERE ((part = 'skill'::text) AND (state = 'live'::text));
CREATE INDEX idx_q_media_item_graph ON public.media_item USING btree (unit, graph_id);
CREATE INDEX idx_q_media_item_holdings ON public.media_item USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_message_delete_graph ON public.message_delete USING btree (unit, graph_id);
CREATE INDEX idx_q_message_delete_holdings ON public.message_delete USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_message_edit_graph ON public.message_edit USING btree (unit, graph_id);
CREATE INDEX idx_q_message_edit_holdings ON public.message_edit USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_message_reaction_graph ON public.message_reaction USING btree (unit, graph_id);
CREATE INDEX idx_q_message_reaction_holdings ON public.message_reaction USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_messages_graph ON public.messages USING btree (unit, graph_id);
CREATE INDEX idx_q_messages_room_time ON public.messages USING btree (unit, origin_room, occurred_at, graph_id);
CREATE INDEX idx_q_messages_subjects ON public.messages USING gin (identities);
CREATE INDEX idx_q_nora_act_graph ON public.nora_act USING btree (unit, graph_id);
CREATE INDEX idx_q_nora_act_outcome_graph ON public.nora_act_outcome USING btree (unit, graph_id);
CREATE INDEX idx_q_nora_pass_output_graph ON public.nora_pass_output USING btree (unit, graph_id);
CREATE INDEX idx_q_nora_pass_output_room_time ON public.nora_pass_output USING btree (unit, origin_room, occurred_at, graph_id);
CREATE INDEX idx_q_platform_object_state_graph ON public.platform_object_state USING btree (unit, graph_id);
CREATE INDEX idx_q_platform_object_state_holdings ON public.platform_object_state USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_platform_observation_graph ON public.platform_observation USING btree (unit, graph_id);
CREATE INDEX idx_q_platform_observation_holdings ON public.platform_observation USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_presence_corridors_graph ON public.presence_corridors USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_derived_places_graph ON public.presence_derived_places USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_event_graph ON public.presence_event USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_occupancy_graph ON public.presence_occupancy USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_place_rhythm_graph ON public.presence_place_rhythm USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_places_graph ON public.presence_places USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_stays_graph ON public.presence_stays USING btree (unit, graph_id);
CREATE INDEX idx_q_presence_trips_graph ON public.presence_trips USING btree (unit, graph_id);
CREATE INDEX idx_q_registry_ready ON public.registry USING btree (unit, id) WHERE ((kind = 'item'::text) AND (state = 'live'::text) AND (table_name IS DISTINCT FROM 'source_health'::text));
CREATE INDEX idx_q_rollup_colocation_graph ON public.rollup_colocation USING btree (unit, graph_id);
CREATE INDEX idx_q_rollup_coplay_graph ON public.rollup_coplay USING btree (unit, graph_id);
CREATE INDEX idx_q_rollup_daybook_graph ON public.rollup_daybook USING btree (unit, graph_id);
CREATE INDEX idx_q_rollup_outing_graph ON public.rollup_outing USING btree (unit, graph_id);
CREATE INDEX idx_q_rollup_response_graph ON public.rollup_response USING btree (unit, graph_id);
CREATE INDEX idx_q_rollup_response_holdings ON public.rollup_response USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_rollup_tie_graph ON public.rollup_tie USING btree (unit, graph_id);
CREATE INDEX idx_q_social_item_count_graph ON public.social_item_count USING btree (unit, graph_id);
CREATE INDEX idx_q_social_item_graph ON public.social_item USING btree (unit, graph_id);
CREATE INDEX idx_q_social_item_holdings ON public.social_item USING btree (unit, origin_room, COALESCE(occurred_at, asserted_at) DESC, graph_id) WHERE ((state = 'live'::text) AND (exposure = ANY (ARRAY['external'::text, 'location'::text])));
CREATE INDEX idx_q_social_item_state_graph ON public.social_item_state USING btree (unit, graph_id);
CREATE INDEX idx_q_social_poll_graph ON public.social_poll USING btree (unit, graph_id);
CREATE INDEX idx_q_tool_call_log_graph ON public.tool_call_log USING btree (unit, graph_id);
CREATE INDEX idx_q_watch_result_graph ON public.watch_result USING btree (unit, graph_id);
CREATE INDEX idx_q_watch_result_room_time ON public.watch_result USING btree (unit, origin_room, occurred_at, graph_id);
CREATE INDEX idx_reasoning_strip_log_path_ts ON public.reasoning_strip_log USING btree (path, created_at);
CREATE INDEX idx_relation_dst_walk ON public.legacy_relation USING btree (dst_kind, dst_id, rel) INCLUDE (unit);
CREATE INDEX idx_relation_evidence_entity ON public.legacy_relation_evidence USING btree (entity_id, attribute);
CREATE INDEX idx_relation_evidence_relation ON public.legacy_relation_evidence USING btree (relation_id);
CREATE INDEX idx_relation_src_walk ON public.legacy_relation USING btree (src_kind, src_id, rel) INCLUDE (unit);
CREATE INDEX idx_reminders_due ON public.reminders USING btree (state, due_at);
CREATE INDEX idx_reminders_due_tick ON public.reminders USING btree (state, due_tick);
CREATE INDEX idx_rendered_claim_window ON public.rendered_claim USING btree (conversation_id, last_rendered_at DESC);
CREATE INDEX idx_rollup_colocation_key ON public.rollup_colocation USING btree (build_id, unit, valid_from_ms);
CREATE INDEX idx_rollup_daybook_key ON public.rollup_daybook USING btree (build_id, unit, person_id, local_date);
CREATE INDEX idx_rollup_outing_key ON public.rollup_outing USING btree (build_id, unit, valid_from_ms);
CREATE INDEX idx_rollup_response_key ON public.rollup_response USING btree (build_id, unit, message_id);
CREATE INDEX idx_rollup_tie_key ON public.rollup_tie USING btree (build_id, unit, iso_week);
CREATE INDEX idx_room_roster_room_observed ON public.room_roster USING btree (platform, conversation_id, observed_at);
CREATE INDEX idx_row_history_key ON public.row_history USING btree (table_name, row_key, recorded_at);
CREATE INDEX idx_row_history_table_recorded ON public.row_history USING btree (table_name, recorded_at);
CREATE INDEX idx_self_tension_unit ON public.self_tension USING btree (unit, written_at);
CREATE INDEX idx_setting_request_open ON public.setting_request USING btree (asked_at) WHERE (state = ANY (ARRAY['asked'::text, 'taken'::text]));
CREATE INDEX idx_small_copy_small ON public.small_copy USING btree (small_sha256);
CREATE INDEX idx_social_item_count_item ON public.social_item_count USING btree (network, item_id, recorded_at);
CREATE INDEX idx_social_item_person ON public.social_item USING btree (network, person, taken_at);
CREATE INDEX idx_social_item_read ON public.social_item USING btree (read_id);
CREATE INDEX idx_social_item_state_item ON public.social_item_state USING btree (network, item_id, recorded_at);
CREATE INDEX idx_social_perception_at ON public.social_perception USING btree (at);
CREATE INDEX idx_social_perception_item ON public.social_perception USING btree (network, item_id, at);
CREATE INDEX idx_social_poll_person ON public.social_poll USING btree (network, person, recorded_at);
CREATE INDEX idx_source_health_scope_at ON public.source_health USING btree (source, scope, at_ms, id);
CREATE INDEX idx_source_health_stretch ON public.source_health_stretch USING btree (source, scope, from_ms, id);
CREATE INDEX idx_standing_commitment_revision_scope ON public.standing_commitment_revision USING btree (unit, scope, platform, conversation_id);
CREATE INDEX idx_standing_commitment_scope ON public.standing_commitment USING btree (unit, scope, platform, conversation_id);
CREATE INDEX idx_standing_decision_revision_scope ON public.standing_decision_revision USING btree (unit, scope, platform, conversation_id);
CREATE INDEX idx_standing_decision_scope ON public.standing_decision USING btree (unit, scope, platform, conversation_id);
CREATE INDEX idx_standing_revision_room_updated ON public.standing_revision USING btree (platform, conversation_id, updated_at DESC, id DESC);
CREATE INDEX idx_standing_thread_revision_scope ON public.standing_thread_revision USING btree (unit, scope, platform, conversation_id);
CREATE INDEX idx_standing_thread_scope ON public.standing_thread USING btree (unit, scope, platform, conversation_id);
CREATE INDEX idx_stimulus_claim_stimulus ON public.stimulus_claim USING btree (stimulus_id);
CREATE INDEX idx_stimulus_claim_wake ON public.stimulus_claim USING btree (wake_id);
CREATE INDEX idx_stimulus_unit_due ON public.stimulus USING btree (unit, due_tick) WHERE (due_tick IS NOT NULL);
CREATE INDEX idx_stimulus_unit_id ON public.stimulus USING btree (unit, id);
CREATE INDEX idx_stimulus_unit_message_recorded ON public.stimulus USING btree (unit, recorded_at) WHERE (kind = 'message'::text);
CREATE INDEX idx_stimulus_unit_self_item ON public.stimulus USING btree (unit, item) WHERE (kind = 'self'::text);
CREATE INDEX idx_stimulus_unit_undated_recorded ON public.stimulus USING btree (unit, recorded_at) WHERE (due_ms IS NULL);
CREATE INDEX idx_tag_trace_conversation_created ON public.tag_trace USING btree (conversation_id, created_at);
CREATE INDEX idx_tag_trace_sent_messages ON public.tag_trace USING gin (sent_message_ids);
CREATE INDEX idx_tool_call_log_conv_ts ON public.tool_call_log USING btree (conversation_id, created_at DESC);
CREATE INDEX idx_turn_verdict_ungrounded ON public.turn_verdict USING btree (conversation_id, created_at) WHERE (grounded = false);
CREATE INDEX idx_watch_result_latest ON public.watch_result USING btree (unit, watch_edge, id);
CREATE INDEX model_call_at ON public.model_call USING btree (at);
CREATE INDEX model_call_pass ON public.model_call USING btree (pass_id, at, id) WHERE (pass_id IS NOT NULL);
CREATE INDEX model_call_taken_up_by ON public.model_call USING btree (taken_up_by) WHERE (taken_up_by IS NOT NULL);
CREATE INDEX service_instance_service ON public.service_instance USING btree (service, id DESC);
CREATE SEQUENCE public.relation_evidence_id_seq
CREATE TABLE public.access_statement (
CREATE TABLE public.account_relink (
CREATE TABLE public.activity_admission (
CREATE TABLE public.activity_event (
CREATE TABLE public.activity_head (
CREATE TABLE public.activity_session (
CREATE TABLE public.alembic_version (
CREATE TABLE public.analytics_watermark (
CREATE TABLE public.artifacts (
CREATE TABLE public.assess_report (
CREATE TABLE public.audit_log (
CREATE TABLE public.audit_log_count (
CREATE TABLE public.audit_log_target (
CREATE TABLE public.audit_log_usage (
CREATE TABLE public.blob_tombstone (
CREATE TABLE public.bridge_action (
CREATE TABLE public.bridge_event (
CREATE TABLE public.bridge_event_alias (
CREATE TABLE public.bridge_work (
CREATE TABLE public.browser_tasks (
CREATE TABLE public.claim (
CREATE TABLE public.claim_support (
CREATE TABLE public.cognition_carry (
CREATE TABLE public.cognition_self_wake (
CREATE TABLE public.cognition_session (
CREATE TABLE public.cognition_session_close (
CREATE TABLE public.cognition_wake (
CREATE TABLE public.cognition_wake_outcome (
CREATE TABLE public.comprehend_result (
CREATE TABLE public.comprehend_web_page (
CREATE TABLE public.compute_job_lease (
CREATE TABLE public.compute_jobs (
CREATE TABLE public.computer_events (
CREATE TABLE public.computer_exports (
CREATE TABLE public.computer_sessions (
CREATE TABLE public.computer_tasks (
CREATE TABLE public.config_revision (
CREATE TABLE public.connection (
CREATE TABLE public.consolidation_watermark (
CREATE TABLE public.credential (
CREATE TABLE public.credential_event (
CREATE TABLE public.culture (
CREATE TABLE public.culture_revision (
CREATE TABLE public.decision_log (
CREATE TABLE public.deploy_revision (
CREATE TABLE public.dispute (
CREATE TABLE public.doctrine_revision (
CREATE TABLE public.document_operation (
CREATE TABLE public.document_revision (
CREATE TABLE public.document_state (
CREATE TABLE public.documents (
CREATE TABLE public.drafts (
CREATE TABLE public.dream_schedule_state (
CREATE TABLE public.edge (
CREATE TABLE public.entity (
CREATE TABLE public.event_revision (
CREATE TABLE public.event_rsvps (
CREATE TABLE public.events (
CREATE TABLE public.exchange_observation (
CREATE TABLE public.expired_coverage (
CREATE TABLE public.extraction (
CREATE TABLE public.extraction_attempt (
CREATE TABLE public.extraction_claim (
CREATE TABLE public.extraction_queue (
CREATE TABLE public.face_operation (
CREATE TABLE public.face_reference (
CREATE TABLE public.face_refusal (
CREATE TABLE public.face_weighed (
CREATE TABLE public.fact (
CREATE TABLE public.fact_asserter (
CREATE TABLE public.fact_candidate (
CREATE TABLE public.fact_entity (
CREATE TABLE public.fact_premise (
CREATE TABLE public.feature_change (
CREATE TABLE public.fetched_pages (
CREATE TABLE public.file_uploads (
CREATE TABLE public.forget_request (
CREATE TABLE public.geocode_cache (
CREATE TABLE public.graph_aggregate_revocation (
CREATE TABLE public.graph_claim_revocation (
CREATE TABLE public.graph_deed (
CREATE TABLE public.graph_exchange (
CREATE TABLE public.graph_media_revocation (
CREATE TABLE public.graph_replay_ready_input (
CREATE TABLE public.graph_replay_ready_state (
CREATE TABLE public.graph_replay_receipt (
CREATE TABLE public.graph_replay_receipt_input (
CREATE TABLE public.graph_replay_unknown_input (
CREATE TABLE public.graph_restore_revocation (
CREATE TABLE public.graph_search (
CREATE TABLE public.graph_stimulus (
CREATE TABLE public.graph_stimulus_claim (
CREATE TABLE public.host_connection (
CREATE TABLE public.instagram_summons (
CREATE TABLE public.intention (
CREATE TABLE public.intention_stop (
CREATE TABLE public.intention_verdict (
CREATE TABLE public.language_observation (
CREATE TABLE public.legacy_entity (
CREATE TABLE public.legacy_graph_arrival (
CREATE TABLE public.legacy_graph_refusal (
CREATE TABLE public.legacy_memory_work_item (
CREATE TABLE public.legacy_relation (
CREATE TABLE public.legacy_relation_evidence (
CREATE TABLE public.lesson (
CREATE TABLE public.lesson_revision (
CREATE TABLE public.lesson_tally (
CREATE TABLE public.managed_account (
CREATE TABLE public.managed_alias (
CREATE TABLE public.managed_authority_block (
CREATE TABLE public.managed_identifier (
CREATE TABLE public.managed_identity_hold (
CREATE TABLE public.managed_link_decision (
CREATE TABLE public.managed_link_delivery (
CREATE TABLE public.managed_link_request (
CREATE TABLE public.managed_membership (
CREATE TABLE public.managed_membership_support (
CREATE TABLE public.managed_observation (
CREATE TABLE public.managed_operation (
CREATE TABLE public.managed_person (
CREATE TABLE public.managed_scoped_name (
CREATE TABLE public.media_item (
CREATE TABLE public.media_objects (
CREATE TABLE public.memo (
CREATE TABLE public.memo_revision (
CREATE TABLE public.memory_edge (
CREATE TABLE public.memory_index_state (
CREATE TABLE public.memory_node (
CREATE TABLE public.memory_operation (
CREATE TABLE public.memory_projection_queue (
CREATE TABLE public.message_delete (
CREATE TABLE public.message_edit (
CREATE TABLE public.message_reaction (
CREATE TABLE public.messages (
CREATE TABLE public.model_call (
CREATE TABLE public.model_price (
CREATE TABLE public.music_lists (
CREATE TABLE public.music_operations (
CREATE TABLE public.music_queue (
CREATE TABLE public.music_session (
CREATE TABLE public.music_songs (
CREATE TABLE public.music_sounds (
CREATE TABLE public.music_work (
CREATE TABLE public.nora_act (
CREATE TABLE public.nora_act_outcome (
CREATE TABLE public.nora_pass_output (
CREATE TABLE public.note (
CREATE TABLE public.note_candidate (
CREATE TABLE public.note_entity (
CREATE TABLE public.note_merge_decision (
CREATE TABLE public.note_revision (
CREATE TABLE public.notebook_entry (
CREATE TABLE public.notebook_entry_revision (
CREATE TABLE public.notified_device (
CREATE TABLE public.notified_device_operation (
CREATE TABLE public.otp_attempt (
CREATE TABLE public.otp_challenge (
CREATE TABLE public.otp_claim (
CREATE TABLE public.pending_pass_stimulus (
CREATE TABLE public.person_consent (
CREATE TABLE public.person_look (
CREATE TABLE public.place_operation (
CREATE TABLE public.platform_address (
CREATE TABLE public.platform_object_state (
CREATE TABLE public.platform_observation (
CREATE TABLE public.portal_open (
CREATE TABLE public.presence_corridor_speed (
CREATE TABLE public.presence_corridors (
CREATE TABLE public.presence_derived_places (
CREATE TABLE public.presence_event (
CREATE TABLE public.presence_fixes (
CREATE TABLE public.presence_member_state (
CREATE TABLE public.presence_occupancy (
CREATE TABLE public.presence_place_rhythm (
CREATE TABLE public.presence_places (
CREATE TABLE public.presence_stays (
CREATE TABLE public.presence_trips (
CREATE TABLE public.profile (
CREATE TABLE public.profile_dispute (
CREATE TABLE public.profile_line (
CREATE TABLE public.reasoning_strip_log (
CREATE TABLE public.registry (
CREATE TABLE public.reminders (
CREATE TABLE public.rendered_claim (
CREATE TABLE public.resource (
CREATE TABLE public.resource_channel_listing (
CREATE TABLE public.resource_channel_observation (
CREATE TABLE public.revision_blob (
CREATE TABLE public.rollup_build (
CREATE TABLE public.rollup_colocation (
CREATE TABLE public.rollup_coplay (
CREATE TABLE public.rollup_daybook (
CREATE TABLE public.rollup_fold_state (
CREATE TABLE public.rollup_outing (
CREATE TABLE public.rollup_response (
CREATE TABLE public.rollup_tie (
CREATE TABLE public.room (
CREATE TABLE public.room_exchange (
CREATE TABLE public.room_hold (
CREATE TABLE public.room_lexeme (
CREATE TABLE public.room_name (
CREATE TABLE public.room_portrait (
CREATE TABLE public.room_roster (
CREATE TABLE public.row_history (
CREATE TABLE public.self_tension (
CREATE TABLE public.service_instance (
CREATE TABLE public.setting (
CREATE TABLE public.setting_request (
CREATE TABLE public.small_copy (
CREATE TABLE public.social_item (
CREATE TABLE public.social_item_count (
CREATE TABLE public.social_item_state (
CREATE TABLE public.social_perception (
CREATE TABLE public.social_poll (
CREATE TABLE public.source_health (
CREATE TABLE public.source_health_stretch (
CREATE TABLE public.space (
CREATE TABLE public.standing (
CREATE TABLE public.standing_commitment (
CREATE TABLE public.standing_commitment_revision (
CREATE TABLE public.standing_decision (
CREATE TABLE public.standing_decision_revision (
CREATE TABLE public.standing_revision (
CREATE TABLE public.standing_thread (
CREATE TABLE public.standing_thread_revision (
CREATE TABLE public.sticker_index (
CREATE TABLE public.stimulus (
CREATE TABLE public.stimulus_claim (
CREATE TABLE public.stimulus_pending (
CREATE TABLE public.stimulus_retraction (
CREATE TABLE public.tag_debounce_state (
CREATE TABLE public.tag_trace (
CREATE TABLE public.tool_call_log (
CREATE TABLE public.tool_permit (
CREATE TABLE public.turn_verdict (
CREATE TABLE public.unit (
CREATE TABLE public.unit_erasure (
CREATE TABLE public.unit_place (
CREATE TABLE public.version_announcements (
CREATE TABLE public.video_readings (
CREATE TABLE public.watch_result (
CREATE TABLE public.work_hold (
CREATE TRIGGER audit_log_allows_a_part BEFORE INSERT ON public.audit_log_count FOR EACH ROW EXECUTE FUNCTION public.audit_log_allows_a_part();
CREATE TRIGGER audit_log_allows_a_part BEFORE INSERT ON public.audit_log_target FOR EACH ROW EXECUTE FUNCTION public.audit_log_allows_a_part();
CREATE TRIGGER audit_log_allows_a_part BEFORE INSERT ON public.audit_log_usage FOR EACH ROW EXECUTE FUNCTION public.audit_log_allows_a_part();
CREATE TRIGGER audit_log_finds_its_place BEFORE INSERT ON public.audit_log FOR EACH ROW EXECUTE FUNCTION public.audit_log_finds_its_place();
CREATE TRIGGER audit_log_keeps_what_happened BEFORE UPDATE ON public.audit_log FOR EACH ROW EXECUTE FUNCTION public.audit_log_keeps_what_happened();
CREATE TRIGGER audit_log_keeps_what_happened BEFORE UPDATE ON public.service_instance FOR EACH ROW EXECUTE FUNCTION public.audit_log_keeps_what_happened();
CREATE TRIGGER computer_events_append_only BEFORE DELETE OR UPDATE ON public.computer_events FOR EACH ROW EXECUTE FUNCTION public.computer_events_refuse_change();
CREATE TRIGGER computer_events_no_truncate BEFORE TRUNCATE ON public.computer_events FOR EACH STATEMENT EXECUTE FUNCTION public.computer_events_refuse_change();
CREATE TRIGGER computer_exports_append_only BEFORE DELETE OR UPDATE ON public.computer_exports FOR EACH ROW EXECUTE FUNCTION public.computer_exports_refuse_change();
CREATE TRIGGER computer_exports_no_truncate BEFORE TRUNCATE ON public.computer_exports FOR EACH STATEMENT EXECUTE FUNCTION public.computer_exports_refuse_change();
CREATE TRIGGER connection_operation_is_mains BEFORE INSERT OR DELETE OR UPDATE ON public.managed_operation FOR EACH ROW EXECUTE FUNCTION public.nora_connection_operation_is_mains();
CREATE TRIGGER credential_event_append_only BEFORE DELETE OR UPDATE OR TRUNCATE ON public.credential_event FOR EACH STATEMENT EXECUTE FUNCTION public.nora_credential_event_refuse_change();
CREATE TRIGGER document_search AFTER INSERT ON public.document_revision FOR EACH ROW EXECUTE FUNCTION public.nora_document_sync();
CREATE TRIGGER document_search AFTER INSERT ON public.document_state FOR EACH ROW EXECUTE FUNCTION public.nora_document_sync();
CREATE TRIGGER document_search AFTER INSERT ON public.nora_act_outcome FOR EACH ROW WHEN (((new.verdict = 'done'::text) AND (new.graph_id IS NOT NULL))) EXECUTE FUNCTION public.nora_document_sync();
CREATE TRIGGER episode_search_build_switch AFTER UPDATE OF status ON public.rollup_build FOR EACH ROW EXECUTE FUNCTION public.nora_episode_search_build_switch();
CREATE TRIGGER episode_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.presence_stays FOR EACH ROW EXECUTE FUNCTION public.nora_episode_search_sync();
CREATE TRIGGER episode_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.presence_trips FOR EACH ROW EXECUTE FUNCTION public.nora_episode_search_sync();
CREATE TRIGGER episode_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.rollup_colocation FOR EACH ROW EXECUTE FUNCTION public.nora_episode_search_sync();
CREATE TRIGGER episode_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.rollup_outing FOR EACH ROW EXECUTE FUNCTION public.nora_episode_search_sync();
CREATE TRIGGER extraction_changed BEFORE DELETE OR UPDATE ON public.messages FOR EACH ROW EXECUTE FUNCTION public.extraction_source_changed();
CREATE TRIGGER extraction_changed BEFORE INSERT ON public.message_delete FOR EACH ROW EXECUTE FUNCTION public.extraction_source_changed();
CREATE TRIGGER extraction_changed BEFORE INSERT ON public.message_edit FOR EACH ROW EXECUTE FUNCTION public.extraction_source_changed();
CREATE TRIGGER graph_claim_revocation_forget AFTER INSERT OR DELETE OR UPDATE OF state, targets ON public.forget_request FOR EACH ROW EXECUTE FUNCTION public.nora_graph_sync_forget_revocation();
CREATE TRIGGER graph_claim_revocation_inherit BEFORE INSERT ON public.claim FOR EACH ROW EXECUTE FUNCTION public.nora_graph_inherit_claim_hide();
CREATE TRIGGER graph_claim_revocation_insert AFTER INSERT ON public.claim FOR EACH ROW EXECUTE FUNCTION public.nora_graph_sync_claim_revocation();
CREATE TRIGGER graph_claim_revocation_update AFTER UPDATE OF state ON public.claim FOR EACH ROW WHEN (((old.state IS DISTINCT FROM new.state) AND ((old.state = 'hidden'::text) OR (new.state = 'hidden'::text)))) EXECUTE FUNCTION public.nora_graph_sync_claim_revocation();
CREATE TRIGGER graph_media_forget AFTER INSERT OR DELETE OR UPDATE OF targets, state, unit ON public.forget_request FOR EACH ROW EXECUTE FUNCTION public.nora_sync_forgotten_media();
CREATE TRIGGER graph_media_message_hide AFTER INSERT OR UPDATE OF hidden_at, state, unit, media_json ON public.messages FOR EACH ROW EXECUTE FUNCTION public.nora_sync_hidden_message_media();
CREATE TRIGGER graph_notices_delete AFTER DELETE ON public.claim REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_holding_notices();
CREATE TRIGGER graph_notices_delete AFTER DELETE ON public.edge REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_line_notices();
CREATE TRIGGER graph_notices_delete AFTER DELETE ON public.forget_request REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_forget_notices();
CREATE TRIGGER graph_notices_delete AFTER DELETE ON public.graph_claim_revocation REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_forget_notices();
CREATE TRIGGER graph_notices_delete AFTER DELETE ON public.intention REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_holding_notices();
CREATE TRIGGER graph_notices_insert AFTER INSERT ON public.claim REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_holding_notices();
CREATE TRIGGER graph_notices_insert AFTER INSERT ON public.edge REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_line_notices();
CREATE TRIGGER graph_notices_insert AFTER INSERT ON public.forget_request REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_forget_notices();
CREATE TRIGGER graph_notices_insert AFTER INSERT ON public.graph_claim_revocation REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_forget_notices();
CREATE TRIGGER graph_notices_insert AFTER INSERT ON public.intention REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_holding_notices();
CREATE TRIGGER graph_notices_update AFTER UPDATE ON public.claim REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_holding_notices();
CREATE TRIGGER graph_notices_update AFTER UPDATE ON public.edge REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_line_notices();
CREATE TRIGGER graph_notices_update AFTER UPDATE ON public.forget_request REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_forget_notices();
CREATE TRIGGER graph_notices_update AFTER UPDATE ON public.graph_claim_revocation REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_forget_notices();
CREATE TRIGGER graph_notices_update AFTER UPDATE ON public.intention REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.nora_graph_holding_notices();
CREATE TRIGGER graph_receipt_membership AFTER INSERT OR UPDATE OF inputs ON public.graph_replay_receipt FOR EACH ROW EXECUTE FUNCTION public.nora_graph_receipt_membership();
CREATE TRIGGER graph_search_evict_forgotten AFTER INSERT OR UPDATE ON public.forget_request FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_evict_forgotten();
CREATE TRIGGER graph_search_graph_exchange AFTER INSERT OR DELETE OR UPDATE ON public.graph_exchange FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id');
CREATE TRIGGER graph_search_media_item AFTER INSERT OR DELETE OR UPDATE ON public.media_item FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id');
CREATE TRIGGER graph_search_media_reading AFTER INSERT OR UPDATE OF title, description, content, provenance ON public.media_objects FOR EACH ROW EXECUTE FUNCTION public.nora_media_reading_search_sync();
CREATE TRIGGER graph_search_media_revocation AFTER INSERT OR DELETE OR UPDATE ON public.graph_media_revocation FOR EACH ROW EXECUTE FUNCTION public.nora_media_revocation_search_sync();
CREATE TRIGGER graph_search_room_key BEFORE INSERT OR UPDATE ON public.graph_search FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_room_key();
CREATE TRIGGER graph_search_short_vector BEFORE INSERT OR UPDATE OF embedding, embedding_prefix ON public.graph_search FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_short_vector();
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.activity_event FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id', 'activity', 'title');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.activity_session FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id', 'activity', 'title');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.claim FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('id', 'content');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.entity FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('id', 'name', 'aliases');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.fetched_pages FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id', 'url');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.graph_deed FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id', 'text');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.intention FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('id', 'done_when', 'holds_while', 'drop_when');
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON public.social_item FOR EACH ROW EXECUTE FUNCTION public.nora_graph_search_sync('graph_id', 'caption', 'alt_text');
CREATE TRIGGER nora_act_append_only BEFORE DELETE OR UPDATE ON public.nora_act FOR EACH ROW EXECUTE FUNCTION public.nora_refuse_act_mutation();
CREATE TRIGGER nora_act_outcome_append_only BEFORE DELETE OR UPDATE ON public.nora_act_outcome FOR EACH ROW EXECUTE FUNCTION public.nora_refuse_act_mutation();
CREATE TRIGGER nora_graph_replay_receipt_append_only BEFORE DELETE OR UPDATE ON public.graph_replay_receipt FOR EACH ROW EXECUTE FUNCTION public.nora_refuse_act_mutation();
CREATE TRIGGER nora_pass_output_append_only BEFORE DELETE OR UPDATE ON public.nora_pass_output FOR EACH ROW EXECUTE FUNCTION public.nora_refuse_act_mutation();
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.access_statement FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('subject_id', 'action', 'resource_kind', 'resource_key', 'effect', 'source');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.activity_event FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.activity_session FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.analytics_watermark FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('deriver_name', 'subject_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.claim FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.claim_support FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('claim_id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.compute_jobs FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.computer_sessions FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.consolidation_watermark FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('consolidator_name', 'scope_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.culture FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('key');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.dispute FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.dream_schedule_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('adaptor_name', 'scope_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.edge FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.entity FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.events FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.expired_coverage FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction_attempt FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction_claim FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction_queue FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.fetched_pages FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('conversation_id', 'url');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.forget_request FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.geocode_cache FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('lat_rounded', 'lng_rounded');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.graph_deed FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('unit', 'graph_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.graph_exchange FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('unit', 'graph_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.graph_stimulus_claim FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('unit', 'kind', 'graph_id', 'occurrence', 'claimant');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.instagram_summons FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.intention FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.intention_stop FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.intention_verdict FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('intention_id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.legacy_entity FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.legacy_graph_arrival FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('unit', 'message_id', 'revision');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.legacy_memory_work_item FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.legacy_relation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.legacy_relation_evidence FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.lesson_tally FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('claim_id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_account FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('account_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_alias FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('former_person_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_authority_block FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('subject_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_identifier FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'kind', 'value');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_identity_hold FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'operation_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_link_request FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('request_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_membership FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_membership_support FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id', 'source');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_observation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('service', 'collection', 'scope_kind', 'scope_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_operation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('operation_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_person FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_scoped_name FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.media_item FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('message_id', 'sha256');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.media_objects FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('sha256');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.message_delete FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.message_edit FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.message_reaction FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.messages FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.music_queue FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.music_session FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('guild_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.note FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.note_candidate FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.notebook_entry FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.pending_pass_stimulus FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('unit', 'pass_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.platform_address FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.platform_object_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.platform_observation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_corridors FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_derived_places FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_event FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_fixes FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_occupancy FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_place_rhythm FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('subject_id', 'place_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_places FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('circle_id', 'place_id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_stays FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_trips FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.profile FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('key');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.registry FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id', 'unit');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.reminders FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.resource FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.resource_channel_observation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('guild_id', 'channel_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_build FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_colocation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_coplay FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_daybook FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_fold_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('build_id', 'subject_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_outing FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_response FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_tie FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.room FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.setting FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('name');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.social_item FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.social_item_count FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.social_item_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.social_poll FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.space FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'conversation_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing_commitment FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing_decision FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing_thread FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.sticker_index FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'fetch_token');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.tag_debounce_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'conversation_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.tool_call_log FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.tool_permit FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('resource_id', 'audience', 'tool_server');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.unit FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.unit_place FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.version_announcements FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('version', 'platform', 'conversation_id');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.video_readings FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('sha256', 'provider', 'model', 'chunk_seconds', 'chunk_max', 'reading_digest');
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.watch_result FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.access_statement FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.activity_event FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.activity_session FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.analytics_watermark FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.claim FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.claim_support FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.compute_jobs FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.computer_sessions FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.consolidation_watermark FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.culture FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.dispute FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.dream_schedule_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.edge FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.entity FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.events FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.expired_coverage FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction_attempt FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction_claim FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction_queue FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.forget_request FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.geocode_cache FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.graph_deed FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.graph_exchange FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.graph_replay_receipt FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.graph_stimulus_claim FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.instagram_summons FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.intention FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.intention_stop FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.intention_verdict FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.legacy_entity FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.legacy_graph_arrival FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.legacy_memory_work_item FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.legacy_relation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.legacy_relation_evidence FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.lesson_tally FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_account FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_alias FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_authority_block FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_identifier FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_identity_hold FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_link_request FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_membership FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_membership_support FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_observation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_operation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_person FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_scoped_name FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.media_item FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.media_objects FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.message_delete FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.message_edit FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.message_reaction FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.messages FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.music_queue FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.music_session FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.note FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.note_candidate FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.notebook_entry FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.pending_pass_stimulus FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.platform_address FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.platform_object_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.platform_observation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_corridors FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_derived_places FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_event FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_fixes FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_occupancy FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_place_rhythm FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_places FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_stays FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_trips FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.profile FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.registry FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.reminders FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.resource FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.resource_channel_observation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_build FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_colocation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_coplay FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_daybook FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_fold_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_outing FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_response FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_tie FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.room FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.setting FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.space FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing_commitment FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing_decision FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing_thread FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.sticker_index FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.tag_debounce_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.tool_call_log FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.tool_permit FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.unit FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.unit_place FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.version_announcements FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.video_readings FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.watch_result FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();
CREATE TRIGGER nora_source_health_stretch AFTER INSERT ON public.source_health FOR EACH ROW WHEN ((current_setting('nora.row_history'::text, true) IS DISTINCT FROM 'off'::text)) EXECUTE FUNCTION public.nora_source_health_stretch();
CREATE TRIGGER rollup_input_forgotten AFTER INSERT OR UPDATE OF state, targets ON public.forget_request FOR EACH ROW WHEN ((new.state = 'live'::text)) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_message_hidden AFTER UPDATE OF hidden_at, state ON public.messages FOR EACH ROW WHEN ((((new.hidden_at IS NOT NULL) AND (old.hidden_at IS DISTINCT FROM new.hidden_at)) OR ((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state)))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_message_hidden_on_insert AFTER INSERT ON public.messages FOR EACH ROW WHEN (((new.hidden_at IS NOT NULL) OR (new.state = 'hidden'::text))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_corridors FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_derived_places FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_occupancy FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_place_rhythm FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_places FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_stays FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON public.presence_trips FOR EACH ROW WHEN (((new.state = 'hidden'::text) AND (old.state IS DISTINCT FROM new.state))) EXECUTE FUNCTION public.nora_rollup_input_revoked();
CREATE UNIQUE INDEX address_one_main ON public.platform_address USING btree (room_id) WHERE is_main;
CREATE UNIQUE INDEX address_one_music ON public.platform_address USING btree (space_id) WHERE (use = 'music'::text);
CREATE UNIQUE INDEX address_one_space ON public.platform_address USING btree (space_id) WHERE (use = 'space'::text);
CREATE UNIQUE INDEX idx_bridge_event_stream ON public.bridge_event USING btree (stream, stream_id);
CREATE UNIQUE INDEX note_candidate_create_anchor_key ON public.note_candidate USING btree (unit, anchor_date, anchor_entity_ids, lower(btrim(title))) WHERE (kind = 'create'::text);
CREATE UNIQUE INDEX resource_one_instance ON public.resource USING btree (kind) WHERE (kind = 'instance'::text);
CREATE UNIQUE INDEX room_one_home ON public.room USING btree (unit_id) WHERE is_home;
CREATE UNIQUE INDEX room_one_voice ON public.room USING btree (space_id) WHERE is_voice;
CREATE UNIQUE INDEX unit_one_primary ON public.unit USING btree (is_primary) WHERE is_primary;
CREATE UNIQUE INDEX uq_activity_event_graph ON public.activity_event USING btree (unit, graph_id);
CREATE UNIQUE INDEX uq_activity_session_graph ON public.activity_session USING btree (unit, graph_id);
CREATE UNIQUE INDEX uq_cognition_wake_outcome_wake ON public.cognition_wake_outcome USING btree (wake_id);
CREATE UNIQUE INDEX uq_computer_sessions_open_scope ON public.computer_sessions USING btree (scope) WHERE (status = 'open'::text);
CREATE UNIQUE INDEX uq_drafts_approval ON public.drafts USING btree (asker, approval_id) WHERE (approval_id IS NOT NULL);
CREATE UNIQUE INDEX uq_drafts_waiting ON public.drafts USING btree (asker, platform, conversation_id) WHERE (state = 'waiting'::text);
CREATE UNIQUE INDEX uq_entry_live_subject ON public.notebook_entry USING btree (unit, subject) WHERE (NOT retired);
CREATE UNIQUE INDEX uq_entry_revision_seq ON public.notebook_entry_revision USING btree (entry_id, seq);
CREATE UNIQUE INDEX uq_graph_deed_pass_room ON public.graph_deed USING btree (unit, pass_id, room_key);
CREATE UNIQUE INDEX uq_leftovers_pass ON public.graph_stimulus USING btree (unit, occurrence) WHERE (kind = 'leftovers'::text);
CREATE UNIQUE INDEX uq_lesson_revision_seq ON public.lesson_revision USING btree (lesson_id, seq);
CREATE UNIQUE INDEX uq_memo_revision_seq ON public.memo_revision USING btree (memo_id, seq);
CREATE UNIQUE INDEX uq_messages_portal_operation ON public.messages USING btree (platform, conversation_id, platform_message_id) WHERE (platform = 'portal'::text);
CREATE UNIQUE INDEX uq_nora_act_executor_key ON public.nora_act USING btree (executor, idempotency_key);
CREATE UNIQUE INDEX uq_otp_attempt_ok ON public.otp_attempt USING btree (challenge_id) WHERE ok;
CREATE UNIQUE INDEX uq_presence_event_key ON public.presence_event USING btree (unit, subject_id, event, episode_ts) NULLS NOT DISTINCT;
CREATE UNIQUE INDEX uq_profile_line_supersedes ON public.profile_line USING btree (supersedes) WHERE (supersedes IS NOT NULL);
CREATE UNIQUE INDEX uq_reminders_proactive_open_note ON public.reminders USING btree (((payload ->> 'note_id'::text))) WHERE ((kind = 'proactive'::text) AND (state = ANY (ARRAY['pending'::text, 'firing'::text])));
CREATE UNIQUE INDEX uq_reminders_proactive_open_subject ON public.reminders USING btree (((payload ->> 'subject_kind'::text)), ((payload ->> 'subject_id'::text)), COALESCE((payload ->> 'action'::text), ''::text), platform, conversation_id) WHERE ((kind = 'proactive'::text) AND (state = ANY (ARRAY['pending'::text, 'firing'::text])));
CREATE UNIQUE INDEX uq_rollup_build_current ON public.rollup_build USING btree (status) WHERE (status = 'current'::text);
CREATE UNIQUE INDEX uq_rollup_coplay_graph ON public.rollup_coplay USING btree (unit, graph_id);
CREATE UNIQUE INDEX uq_row_history_open ON public.row_history USING btree (table_name, row_key) WHERE (superseded_at IS NULL);
CREATE UNIQUE INDEX uq_social_item_key ON public.social_item USING btree (network, item_id, unit) NULLS NOT DISTINCT;
CREATE UNIQUE INDEX uq_stimulus_pending ON public.stimulus_pending USING btree (unit, mode, stimulus_id);
CREATE UNIQUE INDEX uq_stimulus_retraction_stimulus ON public.stimulus_retraction USING btree (stimulus_id);
CREATE UNIQUE INDEX uq_stimulus_rollup_ref ON public.stimulus USING btree (unit, ref) WHERE (kind = 'rollup'::text);
CREATE UNIQUE INDEX uq_stimulus_social_ref ON public.stimulus USING btree (unit, ref) WHERE (kind = 'social'::text);
CREATE UNIQUE INDEX uq_stimulus_time_ref ON public.stimulus USING btree (unit, ref) WHERE (kind = 'time'::text);
CREATE VIEW public.first_account_door AS
CREATE VIEW public.graph_media_revocation_candidates AS
CREATE VIEW public.resource_tree AS
CROSS JOIN LATERAL jsonb_array_elements(
CROSS JOIN LATERAL jsonb_path_query(
CROSS JOIN LATERAL nora_attachment_digests(h.image->>'media_json') AS digest
CROSS JOIN LATERAL nora_attachment_digests(m.media_json) AS digest
CROSS JOIN LATERAL public.nora_attachment_digests(m.media_json) digest(digest))
CROSS JOIN LATERAL public.nora_forgotten_message_media(f.unit, f.targets) digest(digest))
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE
DECLARE candidate graph_search;
DECLARE retired bigint[];
DECLARE row record;
DECLARE row record;
DELETE FROM audit_log WHERE id IN (
DELETE FROM graph_claim_revocation
DELETE FROM graph_media_revocation
DELETE FROM graph_media_revocation
DELETE FROM graph_replay_receipt_input
DELETE FROM graph_search WHERE (unit, graph_id) = (p_unit, p_id)
DELETE FROM graph_search WHERE (unit, graph_id) = (p_unit, p_id);
DELETE FROM graph_search WHERE graph_id = target_id AND unit = NEW.unit;
DELETE FROM graph_search WHERE unit = p_unit AND graph_id = ANY(members);
DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
DELETE FROM graph_search search USING media_item mi
DELETE FROM source_health_stretch s
DELETE FROM source_health_stretch;
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE
ELSE ''
ELSE '(SELECT * FROM old_rows LIMIT 10000) UNION ALL '
ELSE 'space'::text
ELSE ((due_ms / 60000) +
ELSE ((prediction IS NULL) AND (prediction_observable IS NULL) AND (prediction_window_end IS NULL))
ELSE (grade IS NULL)
ELSE 0
ELSE false END
ELSE nullif(p_object->>'content', '') END) AS summary,
ELSIF NEW.unit IS NOT NULL THEN
ELSIF TG_OP = 'DELETE' THEN
ELSIF TG_TABLE_NAME = 'messages' THEN
ELSIF source IS NOT NULL THEN
ELSIF source NOT IN ('presence_stays', 'presence_trips', 'presence_derived_places', 'presence_places', 'presence_corridors', 'presence_occupancy', 'presence_place_rhythm') OR source IS NULL THEN
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END
END $$;
END $$;
END $$;
END $$;
END $$;
END AS parent_kind,
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END IF;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END LOOP;
END)
END))),
END),
END),
END;
ERRCODE = 'check_violation';
ERRCODE = 'insufficient_privilege';
ERRCODE = 'insufficient_privilege';
ERRCODE = 'insufficient_privilege';
EXECUTE format(
EXECUTE format(
EXECUTE format($q$
EXECUTE format($q$
EXECUTE format($q$
EXECUTE format($q$
EXECUTE format($q$
EXECUTE format('SELECT to_jsonb(t) FROM %I t WHERE unit = $1 AND graph_id = $2 '
EXISTS (SELECT FROM graph_claim_revocation
EXIT WHEN touched = 0;
FOR piece IN
FOR place IN SELECT DISTINCT e->>0 FROM jsonb_array_elements(p_keys) e ORDER BY 1 LOOP
FOR row IN EXECUTE format(
FOR row IN SELECT unit, graph_id FROM media_item
FOR row IN SELECT unit, graph_id FROM media_item
FOR source IN SELECT unnest(ARRAY[
FOR target_id IN SELECT DISTINCT unnest(NEW.targets) ORDER BY 1 LOOP
FOR target_id IN SELECT DISTINCT unnest(previous || next_targets) ORDER BY 1 LOOP
FOREACH col IN ARRAY TG_ARGV LOOP
FOREACH target IN ARRAY NEW.targets LOOP
FROM (%s) e
FROM ((public.managed_operation said
FROM (SELECT
FROM (SELECT * FROM %s LIMIT 10000) r
FROM (SELECT * FROM new_rows LIMIT 10000) n
FROM (SELECT * FROM old_rows LIMIT 10000) o
FROM (SELECT * FROM old_rows LIMIT 10000) o
FROM (SELECT coalesce(lineage->'row'->0, lineage->0) AS entry) head
FROM (SELECT n.unit, unnest(n.targets) AS id FROM new_rows n
FROM (SELECT o.unit, unnest(o.targets) AS id FROM old_rows o
FROM (SELECT pg_advisory_xact_lock_shared(781507, 0)) AS every_item
FROM (public.forget_request f
FROM (public.messages m
FROM (public.unit u
FROM claim c WHERE c.unit = e.unit AND c.id = e.src_id
FROM generate_series(1, length(ref) - 63) AS pos
FROM graph_exchange e CROSS JOIN LATERAL
FROM intention i WHERE i.unit = e.unit AND i.id = e.src_id
FROM jsonb_path_query(r.spec, 'strict $.root.** ? (@.type() == "object" && @.type == "Section")')
FROM media_item mi
FROM nora_act_outcome o JOIN nora_act a ON o.act_id = a.id
FROM nora_attachment_digests(NEW.media_json) AS digest
FROM nora_forgotten_message_media(NEW.unit, NEW.targets) AS digest
FROM nora_graph_claim_family(p_unit, p_id) AS member(graph_id)
FROM nora_graph_claim_family(p_unit, p_id) AS member(graph_id);
FROM parent
FROM presence_corridors a JOIN rollup_build b ON b.id = a.build_id
FROM presence_derived_places a JOIN rollup_build b ON b.id = a.build_id
FROM presence_occupancy a JOIN rollup_build b ON b.id = a.build_id
FROM presence_place_rhythm a JOIN rollup_build b ON b.id = a.build_id
FROM presence_stays a JOIN rollup_build b ON b.id = a.build_id
FROM presence_stays s
FROM presence_trips a JOIN rollup_build b ON b.id = a.build_id
FROM public.managed_operation
FROM public.room;
FROM public.space
FROM rollup_colocation a JOIN rollup_build b ON b.id = a.build_id
FROM rollup_daybook a JOIN rollup_build b ON b.id = a.build_id
FROM rollup_daybook a JOIN rollup_build b ON b.id = a.build_id
FROM rollup_outing a JOIN rollup_build b ON b.id = a.build_id
FROM rollup_response a JOIN rollup_build b ON b.id = a.build_id
FROM rollup_tie a JOIN rollup_build b ON b.id = a.build_id
FROM rollup_tie a JOIN rollup_build b ON b.id = a.build_id
FROM service_instance i
FROM source_health h WHERE h.source = p_source AND h.scope = p_scope AND h.at_ms BETWEEN low AND high
FROM source_health h WHERE true
FROM unnest(fields) WITH ORDINALITY AS f(field, ord)
FULL JOIN (SELECT * FROM new_rows LIMIT 10000) n USING (unit, id)
IF ((TG_OP <> 'DELETE' AND NEW.kind IN ('give_credential', 'accept_account', 'leave_connecting', 'pause_connection', 'resume_connection', 'disconnect'))
IF (NEW.id, NEW.kind, NEW.cause, NEW.actor, NEW.service_instance_id, NEW.unit_id,
IF (SELECT count(*) = 1 AND min(near.outcome) = p_outcome FROM (
IF (old_id, OLD.unit) IS DISTINCT FROM (new_id, new_unit) THEN
IF EXISTS (SELECT 1 FROM public.unit_erasure e
IF EXISTS (SELECT FROM claim
IF NEW.build_id IS DISTINCT FROM current_build THEN RETURN NULL; END IF;
IF NEW.hidden_at IS DISTINCT FROM OLD.hidden_at
IF NEW.hidden_at IS NULL AND NEW.state <> 'hidden' THEN
IF NEW.hidden_at IS NULL AND NEW.state <> 'hidden' THEN
IF NEW.parent_id IS NOT NULL THEN
IF NEW.room_id IS NOT NULL THEN
IF NEW.state = 'live' AND (
IF NEW.status = 'current' AND OLD.status IS DISTINCT FROM NEW.status THEN
IF NOT EXISTS (SELECT FROM registry WHERE id = NEW.id AND unit = NEW.unit
IF NOT EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_graph) THEN
IF NOT FOUND OR p_at > newest.until_ms THEN
IF NOT by_owner AND EXISTS (SELECT FROM public.service_instance
IF NOT by_owner AND OLD.written_by <> SESSION_USER THEN
IF NOT by_owner AND entry.written_by <> SESSION_USER THEN
IF NOT nora_graph_notice_send(p_kind, head || body || tail) THEN
IF NOT p_restored THEN
IF NOT visible THEN
IF OLD.build_id IS DISTINCT FROM current_build THEN RETURN NULL; END IF;
IF OLD.hidden_at IS NULL AND OLD.state <> 'hidden' THEN RETURN NULL; END IF;
IF OLD.unit IS NULL AND EXISTS (
IF TG_OP <> 'DELETE' AND NEW.state = 'live' THEN
IF TG_OP <> 'DELETE' AND NEW.state = 'live' THEN
IF TG_OP <> 'DELETE' THEN
IF TG_OP <> 'DELETE' THEN
IF TG_OP <> 'DELETE' THEN
IF TG_OP <> 'DELETE' THEN
IF TG_OP <> 'DELETE' THEN
IF TG_OP <> 'INSERT' AND OLD.state = 'live' THEN
IF TG_OP <> 'INSERT' THEN
IF TG_OP <> 'INSERT' THEN
IF TG_OP <> 'INSERT' THEN
IF TG_OP <> 'INSERT' THEN
IF TG_OP <> 'INSERT' THEN
IF TG_OP <> 'INSERT' THEN
IF TG_OP = 'DELETE' AND TG_TABLE_NAME = 'nora_act_outcome' THEN
IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND new_key <> old_key) THEN
IF TG_OP = 'DELETE' THEN
IF TG_OP = 'DELETE' THEN
IF TG_OP = 'DELETE' THEN IF public.nora_erasing(NULL, OLD.scope, OLD.platform || ':' || OLD.conversation_id) THEN RETURN OLD; END IF; END IF;
IF TG_OP = 'DELETE' THEN IF public.nora_erasing(OLD.unit, OLD.scope, OLD.platform || ':' || OLD.conversation_id) THEN RETURN OLD; END IF; END IF;
IF TG_OP = 'DELETE' THEN IF public.nora_erasing(OLD.unit, to_jsonb(OLD)->>'origin_room') THEN RETURN OLD; END IF; END IF;
IF TG_OP = 'INSERT' THEN
IF TG_OP = 'INSERT' THEN RETURN NULL; END IF;
IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
IF TG_OP = 'UPDATE' AND new_image = old_image THEN
IF TG_OP = 'UPDATE' THEN
IF TG_TABLE_NAME <> 'audit_log_usage'
IF TG_TABLE_NAME = 'forget_request' THEN
IF TG_TABLE_NAME = 'graph_claim_revocation' THEN
IF TG_TABLE_NAME = 'messages' THEN
IF TG_TABLE_NAME = 'nora_act_outcome' THEN
IF TG_TABLE_NAME = 'service_instance' THEN
IF anchor.graph_id IS NOT NULL THEN
IF body <> first AND NOT nora_graph_notice_send(p_kind, head || body || tail) THEN
IF candidate.text IS NULL THEN
IF candidate.text IS NULL THEN
IF cardinality(candidates) = 1 THEN
IF cardinality(sent) >= 16 THEN
IF current_setting('nora.row_history', true) <> 'off'
IF current_setting('nora.row_history', true) = 'off'
IF current_setting('nora.row_history', true) = 'off' THEN
IF current_setting('nora.row_history', true) = 'off' THEN
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NEW; END IF;
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
IF dest IS NULL THEN RETURN NULL; END IF;
IF digest = ANY(sent) THEN
IF item IS NULL THEN
IF members IS NULL THEN RETURN; END IF;
IF new_image IS NOT NULL THEN
IF nora_graph_notice_spent() THEN
IF nora_graph_notice_spent() THEN
IF nora_graph_notice_spent() THEN
IF octet_length(body) + octet_length(piece) >= room THEN
IF old_image IS NOT NULL THEN
IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
IF p_keys IS NULL THEN
IF p_kind IS NULL OR p_kind NOT IN ('give_credential', 'accept_account', 'leave_connecting', 'pause_connection', 'resume_connection', 'disconnect') THEN
IF p_native_message IS NOT NULL THEN
IF p_outcome = newest.outcome AND p_at - newest.until_ms <= 300000 THEN
IF p_source = 'activity_event' AND image->>'event' <> 'milestone' THEN
IF p_source = 'nora_act_outcome' THEN image := nora_document_image(p_unit, p_id); ELSIF p_source IN ('presence_stays', 'presence_trips', 'rollup_colocation', 'rollup_outing') THEN
IF p_source IS DISTINCT FROM 'graph_exchange' THEN
IF p_source IS DISTINCT FROM 'media_item' THEN
IF parts IS NOT NULL THEN
IF source IN ('message_edit', 'message_reaction', 'message_delete') THEN
IF source IN ('messages', 'message_edit', 'message_reaction', 'message_delete', 'presence_stays', 'presence_trips', 'presence_derived_places', 'presence_places', 'presence_corridors', 'presence_occupancy', 'presence_place_rhythm', 'social_item', 'social_poll') THEN
IF source IN ('presence_stays', 'presence_trips', 'presence_derived_places', 'presence_places', 'presence_corridors', 'presence_occupancy', 'presence_place_rhythm') OR source IS NULL THEN
IF source IN ('social_item', 'social_poll') THEN
IF target IS NOT NULL THEN
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INCREMENT BY 1
INSERT INTO graph_aggregate_revocation
INSERT INTO graph_aggregate_revocation
INSERT INTO graph_aggregate_revocation
INSERT INTO graph_claim_revocation(unit, graph_id)
INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
INSERT INTO graph_replay_receipt_input (unit, graph_id, pass_id)
INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
INSERT INTO graph_search (unit, graph_id, text, table_name, state, exposure, origin_room, identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
INSERT INTO managed_operation (operation_id, kind, state, snapshot, actor)
INSERT INTO row_history (id, table_name, row_key, op, image, recorded_at)
INSERT INTO row_history (id, table_name, row_key, op, image, recorded_at)
INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
INTO item USING p_unit, p_graph;
INTO keys
INTO keys
INTO low, high, touched FROM around;
IS DISTINCT FROM
IS DISTINCT FROM
JOIN LATERAL (
JOIN LATERAL (SELECT * FROM document_revision WHERE document_id = d.id
JOIN claim c ON c.unit = r.unit AND c.id = r.graph_id
JOIN documents d ON d.id = substring(a.destination FROM
JOIN intention i ON i.unit = t.unit AND i.id = t.id
JOIN intention i ON i.unit = t.unit AND i.id = t.id
JOIN message_delete d ON d.message_id = p.id
JOIN message_edit e ON e.message_id = p.id
JOIN message_reaction r ON r.message_id = p.id
JOIN messages r ON (r.platform, r.conversation_id, r.quoted_ts) =
JOIN pg_catalog.pg_class c
JOIN pg_catalog.pg_class c ON c.oid = 'public.unit_erasure'::regclass
JOIN public.managed_account account ON ((((account.account_id)::text = (said.snapshot ->> 'account_id'::text)) AND (account.person_id = (said.snapshot ->> 'person_id'::text)) AND (account.state = 'bound'::text))))
JOIN public.managed_identifier held ON ((held.account_id = account.account_id)))
JOIN public.resource r ON ((r.kind = 'instance'::text)))
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql
LANGUAGE plpgsql SECURITY DEFINER
LANGUAGE plpgsql SECURITY DEFINER
LANGUAGE plpgsql STRICT
LANGUAGE sql
LANGUAGE sql
LANGUAGE sql
LANGUAGE sql
LANGUAGE sql IMMUTABLE
LANGUAGE sql IMMUTABLE
LANGUAGE sql IMMUTABLE
LANGUAGE sql IMMUTABLE PARALLEL SAFE
LANGUAGE sql IMMUTABLE PARALLEL SAFE
LANGUAGE sql IMMUTABLE PARALLEL SAFE
LANGUAGE sql IMMUTABLE STRICT
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
LANGUAGE sql SECURITY DEFINER
LANGUAGE sql SECURITY DEFINER
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE
LANGUAGE sql STABLE STRICT
LANGUAGE sql STABLE STRICT
LANGUAGE sql STRICT
LIMIT 1
LIMIT 1
LIMIT 1
LIMIT 1
LOOP
LOOP
LOOP
LOOP
MESSAGE = 'computer_events is append-only: ' || TG_OP || ' refused',
MESSAGE = 'computer_exports is append-only: ' || TG_OP || ' refused',
MESSAGE = 'credential_event is append-only: ' || TG_OP || ' refused',
NEW.embedding_prefix := subvector(NEW.embedding, 1, 256)::halfvec(256);
NEW.lineage_room := nora_graph_lineage_room(NEW.lineage);
NEW.parent_id := (SELECT id FROM public.audit_log WHERE id = NEW.parent_id
NEW.state := 'hidden';
NEW.unplaced, NEW.pass_id, NEW.trace_id, NEW.span_id, NEW.written_by)
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MAXVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NO MINVALUE
NULL::text AS platform,
NULL::text AS value
OLD.unplaced, OLD.pass_id, OLD.trace_id, OLD.span_id, OLD.written_by)
ON CONFLICT (graph_id, unit) DO UPDATE SET
ON CONFLICT (graph_id, unit) DO UPDATE SET
ON CONFLICT (graph_id, unit) DO UPDATE SET state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to;
ON CONFLICT (operation_id) DO NOTHING;
ON CONFLICT (unit, family, native_key) DO UPDATE SET
ON CONFLICT (unit, family, native_key) DO UPDATE SET
ON CONFLICT (unit, family, native_key) DO UPDATE SET
ON CONFLICT DO NOTHING;
ON CONFLICT DO NOTHING;
ON CONFLICT DO NOTHING;
ON c.oid = 'public.unit_erasure'::regclass
OR (NEW.status, NEW.status_code, NEW.error_type, NEW.ended_at, NEW.duration_ms)
OR (TG_OP <> 'INSERT' AND OLD.kind IN ('give_credential', 'accept_account', 'leave_connecting', 'pause_connection', 'resume_connection', 'disconnect')))
OR (p_state = 'retired' AND p_part = 'situation'))
OR EXISTS (SELECT FROM edge e
OR EXISTS (SELECT FROM forget_request
OR EXISTS (SELECT FROM graph_restore_revocation r
OR EXISTS (SELECT FROM jsonb_array_elements_text(p_items) item(id)
OR EXISTS (SELECT FROM registry r
OR NEW.body IS DISTINCT FROM OLD.body
OR NEW.mention_persons_json IS DISTINCT FROM OLD.mention_persons_json THEN
OR NEW.parent_id IS NOT NULL AND NEW.parent_id IS DISTINCT FROM OLD.parent_id
OR NEW.person_id IS DISTINCT FROM OLD.person_id
OR NEW.person_id IS NOT NULL AND NEW.person_id IS DISTINCT FROM OLD.person_id
OR NEW.room_id IS DISTINCT FROM OLD.room_id AND NOT (by_owner AND NEW.room_id IS NULL
OR NEW.status IS NULL
OR NEW.taken_up_by_id IS DISTINCT FROM OLD.taken_up_by_id AND OLD.taken_up_by_id IS NOT NULL
OR NEW.ts IS DISTINCT FROM OLD.ts
OR NOT EXISTS (SELECT FROM registry r
OR at_ms - lag(at_ms) OVER told > 300000 AS begins
OR at_ms - lag(at_ms) OVER told > 300000 AS begins
OR coalesce(NEW.status_code IN ('restart', 'lost'), false))
OR coalesce(OLD.status_code IN ('restart', 'lost'), false))
OR current_setting('nora.row_history', true) IS NULL THEN
OR nora_graph_revoked(NEW.unit, NEW.replaces)
ORDER BY h.recorded_at DESC, h.id DESC LIMIT 1;
ORDER BY id DESC LIMIT 1), 'active') = 'active'
ORDER BY id LIMIT batch)
ORDER BY o.id LIMIT 1
ORDER BY revision DESC LIMIT 1) r ON true
ORDER BY s.from_ms DESC, s.id DESC LIMIT 1;
ORDER BY s.from_ms DESC, s.id DESC LIMIT 3) near
PERFORM FROM documents WHERE id = substring(dest FROM 10)::uuid FOR UPDATE;
PERFORM extraction_retire(NEW.id);
PERFORM extraction_retire(NEW.message_id);
PERFORM extraction_retire(OLD.id);
PERFORM id FROM messages WHERE id = NEW.message_id FOR UPDATE;
PERFORM nora_episode_search_sync_build(NEW.id);
PERFORM nora_graph_notify(
PERFORM nora_graph_notify('access_changed', access);
PERFORM nora_graph_notify('access_changed', keys);
PERFORM nora_graph_notify('content_changed', content);
PERFORM nora_graph_notify('content_changed', content);
PERFORM nora_graph_notify('content_changed', keys);
PERFORM nora_graph_refresh_claim_revocation(NEW.unit, NEW.id);
PERFORM nora_graph_refresh_claim_revocation(target_unit, target_id);
PERFORM nora_graph_search_refresh(OLD.unit, OLD.graph_id, TG_TABLE_NAME::text COLLATE "default");
PERFORM nora_graph_search_refresh(OLD.unit, old_id, TG_TABLE_NAME::text COLLATE "default");
PERFORM nora_graph_search_refresh(anchor.unit, anchor.graph_id, 'nora_act_outcome');
PERFORM nora_graph_search_refresh(new_unit, new_id, TG_TABLE_NAME::text COLLATE "default");
PERFORM nora_graph_search_refresh(row.unit, row.graph_id, 'media_item');
PERFORM nora_graph_search_refresh(row.unit, row.graph_id, 'media_item');
PERFORM nora_graph_search_refresh(row.unit, row.graph_id, source);
PERFORM nora_graph_search_refresh(target_unit, target, TG_TABLE_NAME::text COLLATE "default");
PERFORM nora_graph_search_refresh_before_exchange(p_unit, p_id, p_source);
PERFORM nora_graph_search_refresh_before_media(p_unit, p_id, p_source);
PERFORM nora_graph_visibility_hold();
PERFORM nora_graph_visibility_lock(NEW.unit, target_id);
PERFORM nora_graph_visibility_lock(p_unit, p_id);
PERFORM nora_graph_visibility_lock(p_unit, p_id);
PERFORM nora_graph_visibility_lock(p_unit, p_id);
PERFORM nora_mark_aggregate_target(NEW.unit, NEW.graph_id, NULL, instant, false);
PERFORM nora_mark_aggregate_target(NEW.unit, NULL, NEW.id, instant, false);
PERFORM nora_mark_aggregate_target(NEW.unit, target, NULL, instant, false);
PERFORM nora_mark_message_rollups(p_unit, NULL, p_at, p_restored, 'rollup_daybook');
PERFORM nora_mark_message_rollups(p_unit, item, p_at, p_restored, NULL);
PERFORM nora_mark_presence_rollups(
PERFORM nora_source_health_told(NEW.source, NEW.scope, NEW.outcome, NEW.at_ms);
PERFORM pg_advisory_xact_lock(190197);
PERFORM pg_advisory_xact_lock(190203);
PERFORM pg_advisory_xact_lock(190203);
PERFORM pg_advisory_xact_lock(hashtext(p_source), hashtext(p_scope));
PERFORM pg_advisory_xact_lock(hashtextextended(NEW.unit, 190193));
PERFORM pg_advisory_xact_lock(hashtextextended(p_unit, 190193));
PERFORM pg_notify('nora_changes', p_payload);
PERFORM set_config('nora.graph_notices_' || p_kind,
PERFORM set_config('nora.row_history', 'off', true);
PERFORM set_config('nora.row_history', coalesce(history_setting, ''), true);
RAISE EXCEPTION 'another login wrote this'
RAISE EXCEPTION 'another login wrote this'
RAISE EXCEPTION 'the main process alone records what became of a connection'
RAISE EXCEPTION 'this entry has no %', TG_TABLE_NAME
RAISE EXCEPTION 'this kind is not asked of a connection'
RAISE EXCEPTION 'this run is of another login'
RAISE EXCEPTION 'what happened is not written again'
RAISE EXCEPTION USING
RAISE EXCEPTION USING
RAISE EXCEPTION USING
RAISE EXCEPTION USING MESSAGE = 'TRUNCATE ' || TG_TABLE_NAME
RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' is append-only',
RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
RETURN FOUND;
RETURN NEW;
RETURN NEW;
RETURN NEW;
RETURN NEW;
RETURN NEW;
RETURN NEW;
RETURN NEW;
RETURN NEW;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN NULL;
RETURN OLD;
RETURN OLD;
RETURN OLD;
RETURN false;
RETURN true;
RETURN true;
RETURN;
RETURN;
RETURN;
RETURN;
RETURN;
RETURN;
RETURN;
RETURN;
RETURN;
RETURN;
RETURNING 1)
RETURNING 1)
RETURNING id
RETURNING s.from_ms, s.until_ms
SELECT
SELECT '', 'rollup_build', id::text, id, p_at, false FROM rollup_build
SELECT 'room'::text AS kind,
SELECT 'space'::text AS kind,
SELECT 'unit'::text AS kind,
SELECT (managed_operation.snapshot ->> 'until'::text) AS waits_until,
SELECT (p_item->>'id')::bigint AS id, p_item->>'platform' AS platform,
SELECT * INTO entry FROM public.audit_log WHERE id = NEW.entry_id;
SELECT * INTO newest FROM source_health_stretch s
SELECT *, count(*) FILTER (WHERE begins) OVER told AS part FROM (
SELECT *, count(*) FILTER (WHERE begins) OVER told AS part FROM (
SELECT 1 FROM public.nora_act a WHERE a.id = to_jsonb(OLD)->>'act_id'
SELECT 1 FROM public.unit_erasure e
SELECT ARRAY(
SELECT CASE
SELECT CASE WHEN pg_input_is_valid(p_media, 'jsonb')
SELECT CASE WHEN room IS NOT NULL THEN concat(platform, ':', room) END, ts
SELECT CASE p_source
SELECT DISTINCT item->>'sha256' FROM decoded
SELECT DISTINCT substr(ref, pos, 64)
SELECT DISTINCT to_json(e->>1)::text FROM jsonb_array_elements(p_keys) e
SELECT EXISTS (
SELECT EXISTS (
SELECT EXISTS (
SELECT EXISTS (
SELECT EXISTS (SELECT FROM graph_aggregate_revocation r
SELECT EXISTS (SELECT FROM graph_media_revocation r
SELECT FROM claim c WHERE c.unit = p_unit AND c.id = p_id
SELECT FROM forget_request f
SELECT FROM forget_request f, family
SELECT FROM graph_claim_revocation r
SELECT FROM graph_restore_revocation o
SELECT FROM graph_restore_revocation o WHERE
SELECT FROM graph_restore_revocation o, family
SELECT FROM jsonb_array_elements_text(p_members) member(id)
SELECT FROM messages m WHERE m.unit = p_unit AND m.graph_id = p_id AND (
SELECT NEW.unit, digest, 'forget', NEW.id::text
SELECT NEW.unit, digest, 'hide', NEW.id::text
SELECT NEW.unit, key, NEW.pass_id FROM jsonb_object_keys(NEW.inputs) key
SELECT NULL::text AS waits_until,
SELECT array_agg(graph_id) INTO members
SELECT array_agg(member.graph_id) AS ids
SELECT array_agg(route) INTO candidates FROM (SELECT 'claim' AS route WHERE NEW.kind = 'claim' AND EXISTS (SELECT FROM claim WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'edge' AS route WHERE NEW.kind = 'edge' AND EXISTS (SELECT FROM edge WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'entity' AS route WHERE NEW.kind = 'entity' AND EXISTS (SELECT FROM entity WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'intention' AS route WHERE NEW.kind = 'intention' AND EXISTS (SELECT FROM intention WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'messages' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM messages WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'message_edit' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM message_edit WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'message_reaction' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM message_reaction WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'message_delete' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM message_delete WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'fetched_pages' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM fetched_pages WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_item' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_item WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_item_count' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_item_count WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_item_state' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_item_state WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_poll' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_poll WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'platform_observation' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM platform_observation WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'watch_result' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM watch_result WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'nora_act' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM nora_act WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'nora_act_outcome' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM nora_act_outcome WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'nora_pass_output' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM nora_pass_output WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'computer_events' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM computer_events WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'tool_call_log' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM tool_call_log WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'forget_request' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM forget_request WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'dispute' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM dispute WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_stays' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_stays WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_trips' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_trips WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_derived_places' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_derived_places WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_occupancy' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_occupancy WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_place_rhythm' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_place_rhythm WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_corridors' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_corridors WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_colocation' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_colocation WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_outing' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_outing WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_response' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_response WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_tie' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_tie WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_daybook' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_daybook WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_places' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_places WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'platform_object_state' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM platform_object_state WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'claim_support' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM claim_support WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'intention_verdict' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM intention_verdict WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'lesson_tally' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM lesson_tally WHERE unit = NEW.unit AND graph_id = NEW.id)) possible;
SELECT c.id FROM claim c JOIN family f ON c.replaces = f.id
SELECT c.replaces FROM claim c JOIN preceding p ON c.id = p.id
SELECT cardinality(nora_graph_notice_sent('access_changed')) >= 16
SELECT coalesce(a.unit, p_unit, ''), 'presence_corridors', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'presence_derived_places', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'presence_occupancy', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'presence_place_rhythm', jsonb_build_array(a.subject_id, a.place_id)::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'presence_stays', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'presence_trips', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_colocation', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_daybook', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_daybook', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_outing', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_response', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_tie', a.id::text, a.build_id, p_at,
SELECT coalesce(a.unit, p_unit, ''), 'rollup_tie', a.id::text, a.build_id, p_at,
SELECT coalesce(n.unit, o.unit) AS unit, n.state AS now_state,
SELECT coalesce(string_to_array(
SELECT concat(p.platform, ':', p.room), d.ts FROM parent p
SELECT concat(p.platform, ':', p.room), e.ts FROM parent p
SELECT concat(p.platform, ':', p.room), r.ts FROM parent p
SELECT concat(r.platform, ':', r.conversation_id), r.ts FROM parent p
SELECT count(*) FROM closed
SELECT count(*) FROM gone
SELECT destination INTO dest FROM nora_act
SELECT digest FROM messages m
SELECT digest FROM row_history h
SELECT e.dst_id FROM edge e
SELECT f.unit,
SELECT h.image INTO item FROM row_history h
SELECT id FROM audit_log
SELECT id FROM claim WHERE unit = p_unit AND id = p_id
SELECT id FROM family
SELECT id FROM preceding
SELECT id, source, scope, outcome, at_ms,
SELECT id, source, scope, outcome, at_ms,
SELECT jsonb_agg(DISTINCT jsonb_build_array(c.unit, jsonb_build_array(
SELECT jsonb_agg(DISTINCT jsonb_build_array(e.unit, jsonb_build_array(
SELECT jsonb_agg(DISTINCT jsonb_build_array(i.unit, jsonb_build_array(
SELECT jsonb_agg(DISTINCT jsonb_build_array(i.unit, jsonb_build_array(
SELECT jsonb_agg(DISTINCT jsonb_build_array(n.unit, jsonb_build_array(%s)::text))
SELECT jsonb_agg(DISTINCT jsonb_build_array(o.unit, jsonb_build_array(%s)::text))
SELECT jsonb_build_array(
SELECT jsonb_build_array(unit, now) FROM pairs WHERE now IS NOT NULL
SELECT jsonb_build_array(unit, was) FROM pairs
SELECT jsonb_build_object(
SELECT jsonb_populate_record(NULL::graph_search, p_image || jsonb_build_object(
SELECT m.unit,
SELECT nora_deed_revoked(p_unit, p_started, p_intention, '[]'::jsonb)
SELECT nora_graph_notice_image('claim', c.part, c.exposure, c.origin_room,
SELECT nora_graph_notice_image('intention', NULL, i.exposure, i.origin_room,
SELECT nora_graph_revoked(p_unit, p_started) OR nora_graph_revoked(p_unit, p_intention)
SELECT nora_media_reading_of(
SELECT o.* FROM nora_act a JOIN nora_act_outcome o ON o.act_id = a.id
SELECT p.* INTO candidate
SELECT p_exposure IN ('external', 'location') AND CASE p_kind
SELECT p_unit, unnest(members) ON CONFLICT DO NOTHING;
SELECT pg_advisory_xact_lock(781507, 0);
SELECT pg_advisory_xact_lock(hashtextextended(
SELECT pg_get_userbyid(relowner) FROM pg_catalog.pg_class WHERE oid = TG_RELID);
SELECT pg_get_userbyid(relowner) FROM pg_catalog.pg_class WHERE oid = TG_RELID);
SELECT pg_get_userbyid(relowner) FROM pg_catalog.pg_class WHERE oid = TG_RELID);
SELECT place.label FROM presence_derived_places place
SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID), 'MEMBER') THEN
SELECT rpad(lpad(to_hex(floor(extract(epoch FROM greatest(moment, 'epoch')) * 1000)::bigint),
SELECT s.outcome, s.until_ms FROM source_health_stretch s
SELECT set_config('nora.graph_visibility', 'held', true);
SELECT source, scope, outcome, min(at_ms), max(at_ms) FROM (
SELECT source, scope, outcome, min(at_ms), max(at_ms) FROM (
SELECT string_agg(leaf #>> '{}', ' ' ORDER BY f.ord, l.ord)
SELECT table_name INTO source FROM registry WHERE unit = p_unit AND id = p_graph;
SELECT to_jsonb(m) INTO item FROM messages m WHERE id = p_native_message;
SELECT to_jsonb(m) INTO parent FROM messages m
SELECT to_jsonb(mi) || nora_media_reading(mi.sha256) INTO image
SELECT to_jsonb(o) || jsonb_build_object(
SELECT to_jsonb(s) FROM presence_trips s
SELECT to_jsonb(s) FROM rollup_colocation s
SELECT to_jsonb(s) FROM rollup_outing s
SELECT to_jsonb(s) || jsonb_build_object(
SELECT unit_id INTO NEW.unit_id FROM public.room WHERE id = NEW.room_id;
SEQUENCE NAME public.activity_event_id_seq
SEQUENCE NAME public.activity_session_id_seq
SEQUENCE NAME public.assess_report_id_seq
SEQUENCE NAME public.bridge_event_seq_seq
SEQUENCE NAME public.bridge_work_id_seq
SEQUENCE NAME public.cognition_carry_id_seq
SEQUENCE NAME public.cognition_self_wake_id_seq
SEQUENCE NAME public.cognition_session_close_id_seq
SEQUENCE NAME public.cognition_session_id_seq
SEQUENCE NAME public.cognition_wake_id_seq
SEQUENCE NAME public.cognition_wake_outcome_id_seq
SEQUENCE NAME public.comprehend_result_id_seq
SEQUENCE NAME public.config_revision_id_seq
SEQUENCE NAME public.credential_event_id_seq
SEQUENCE NAME public.deploy_revision_id_seq
SEQUENCE NAME public.dispute_id_seq
SEQUENCE NAME public.doctrine_revision_id_seq
SEQUENCE NAME public.document_state_id_seq
SEQUENCE NAME public.exchange_observation_id_seq
SEQUENCE NAME public.expired_coverage_id_seq
SEQUENCE NAME public.extraction_attempt_id_seq
SEQUENCE NAME public.extraction_claim_id_seq
SEQUENCE NAME public.extraction_id_seq
SEQUENCE NAME public.extraction_queue_id_seq
SEQUENCE NAME public.feature_change_number_seq
SEQUENCE NAME public.forget_request_id_seq
SEQUENCE NAME public.graph_refusal_id_seq
SEQUENCE NAME public.intention_stop_id_seq
SEQUENCE NAME public.language_observation_id_seq
SEQUENCE NAME public.memory_node_id_seq
SEQUENCE NAME public.message_delete_id_seq
SEQUENCE NAME public.message_edit_id_seq
SEQUENCE NAME public.message_reaction_id_seq
SEQUENCE NAME public.messages_id_seq
SEQUENCE NAME public.model_call_id_seq
SEQUENCE NAME public.nora_act_outcome_id_seq
SEQUENCE NAME public.otp_attempt_id_seq
SEQUENCE NAME public.platform_object_state_id_seq
SEQUENCE NAME public.platform_observation_id_seq
SEQUENCE NAME public.presence_corridors_id_seq
SEQUENCE NAME public.presence_derived_places_id_seq
SEQUENCE NAME public.presence_event_id_seq
SEQUENCE NAME public.presence_fixes_id_seq
SEQUENCE NAME public.presence_member_state_id_seq
SEQUENCE NAME public.presence_occupancy_id_seq
SEQUENCE NAME public.presence_stays_id_seq
SEQUENCE NAME public.presence_trips_id_seq
SEQUENCE NAME public.rollup_build_id_seq
SEQUENCE NAME public.rollup_colocation_id_seq
SEQUENCE NAME public.rollup_coplay_id_seq
SEQUENCE NAME public.rollup_daybook_id_seq
SEQUENCE NAME public.rollup_outing_id_seq
SEQUENCE NAME public.rollup_response_id_seq
SEQUENCE NAME public.rollup_tie_id_seq
SEQUENCE NAME public.room_roster_id_seq
SEQUENCE NAME public.row_history_id_seq
SEQUENCE NAME public.source_health_id_seq
SEQUENCE NAME public.source_health_stretch_id_seq
SEQUENCE NAME public.stimulus_claim_id_seq
SEQUENCE NAME public.stimulus_id_seq
SEQUENCE NAME public.stimulus_pending_id_seq
SEQUENCE NAME public.stimulus_retraction_id_seq
SEQUENCE NAME public.tag_trace_turn_id_seq
SEQUENCE NAME public.watch_result_id_seq
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
START WITH 1
THEN
THEN
THEN '],"kind":"access_changed"}' ELSE ']}' END;
THEN entry->>2
THEN graph_search.embed_attempts ELSE 0 END,
THEN graph_search.embed_attempts ELSE 0 END,
THEN graph_search.embed_error END,
THEN graph_search.embed_error END,
THEN graph_search.embed_input END
THEN graph_search.embed_input END;
THEN graph_search.embedded_at END,
THEN graph_search.embedded_at END,
THEN graph_search.embedding END,
THEN graph_search.embedding END,
THEN graph_search.embedding_model END,
THEN graph_search.embedding_model END,
THEN jsonb_array_length(entry) = 3 ELSE false END
THEN jsonb_build_array(%1$s)::text END AS was,
THEN jsonb_build_array(%2$s)::text END AS now
THEN left(p_object->>'content', 1000) || '…'
THEN nora_graph_search_text(p_image, CASE WHEN p_source = 'intention' AND NOT 'content' = ANY(p_fields) THEN array_prepend('content', p_fields) ELSE p_fields END)
THEN p_media::jsonb END AS data
UNION
UNION
UNION
UNION
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UNION ALL
UPDATE audit_log l SET
UPDATE extraction SET state = 'retired', retired_at = now()
UPDATE extraction_claim SET retired_at = now()
UPDATE extraction_queue SET extraction_id = NULL
UPDATE registry SET table_name = candidates[1]
UPDATE row_history SET superseded_at = at, superseded_by = version_id
UPDATE row_history SET superseded_at = at, superseded_by = version_id
UPDATE source_health_stretch SET until_ms = p_at WHERE id = newest.id;
USING ERRCODE = 'insufficient_privilege';
USING ERRCODE = 'insufficient_privilege';
USING ERRCODE = 'integrity_constraint_violation';
USING ERRCODE = 'integrity_constraint_violation';
USING ERRCODE = 'integrity_constraint_violation';
USING ERRCODE = 'integrity_constraint_violation';
USING ERRCODE = 'integrity_constraint_violation';
VALUES (p_id, p_kind, 'pending', p_asked, p_person)
VALUES (p_source, p_scope, p_outcome, p_at, p_at);
VALUES (p_unit, p_id, candidate.text, candidate.table_name, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
VALUES (p_unit, p_id, p_source, candidate.text, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
VALUES (p_unit, p_id, p_source, coalesce(candidate.text, ''), candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
VALUES (version_id, TG_TABLE_NAME, new_key, lower(TG_OP), new_image, at);
VALUES (version_id, TG_TABLE_NAME, old_key, 'delete', old_image, at);
WHEN 'DELETE' THEN 'SELECT * FROM old_rows LIMIT 10000'
WHEN 'INSERT' THEN 'SELECT * FROM new_rows LIMIT 10000'
WHEN 'activity_event' THEN ARRAY['graph_id', 'activity', 'title'] WHEN 'nora_act_outcome' THEN ARRAY['graph_id', 'document'] WHEN 'presence_stays' THEN ARRAY['graph_id', 'subject_id', 'place_label', 'valid_from', 'valid_to']
WHEN 'activity_session' THEN ARRAY['graph_id', 'activity', 'title']
WHEN 'claim' THEN ARRAY['id', 'content']
WHEN 'claim' THEN p_part IN ('fact', 'trait', 'guess', 'situation') AND (p_state IN ('live', 'awaiting_weighing')
WHEN 'edge' THEN p_state = 'live'
WHEN 'entity' THEN ARRAY['id', 'name', 'aliases'] ELSE NULL END;
WHEN 'fetched_pages' THEN ARRAY['graph_id', 'url']
WHEN 'graph_deed' THEN ARRAY['graph_id', 'text']
WHEN 'intention' THEN ARRAY['id', 'done_when', 'holds_while', 'drop_when']
WHEN 'intention' THEN p_state IN ('open', 'ended')
WHEN 'presence_stays' THEN (
WHEN 'presence_trips' THEN (
WHEN 'presence_trips' THEN ARRAY['graph_id', 'subject_id', 'sequence', 'valid_from', 'valid_to']
WHEN 'rollup_colocation' THEN (
WHEN 'rollup_colocation' THEN ARRAY['graph_id', 'persons', 'place_label', 'valid_from', 'valid_to']
WHEN 'rollup_outing' THEN (
WHEN 'rollup_outing' THEN ARRAY['graph_id', 'persons', 'place_label', 'district', 'city', 'valid_from', 'valid_to']
WHEN 'social_item' THEN ARRAY['graph_id', 'caption', 'alt_text']
WHEN ((part = 'grade'::text) AND (state <> 'tombstoned'::text)) THEN ((grade IS NOT NULL) AND (grade = ANY (ARRAY['confirmed'::text, 'refuted'::text, 'expired'::text, 'holds'::text, 'weakened'::text])))
WHEN (due_ms IS NULL) THEN NULL::bigint
WHEN (mod(due_ms, (60000)::bigint) > 0) THEN 1
WHEN (mode = 'abduced'::text) THEN ((prediction IS NOT NULL) AND (prediction_observable IS NOT NULL) AND (prediction_window_end IS NOT NULL))
WHEN (room.space_id IS NULL) THEN 'unit'::text
WHEN CASE WHEN jsonb_typeof(entry) = 'array'
WHEN p_image->>'hidden_at' IS NULL
WHERE ((m.unit IS NOT NULL) AND ((m.hidden_at IS NOT NULL) OR (m.state = 'hidden'::text)))
WHERE ((managed_operation.kind = 'first_account_wait'::text) AND (managed_operation.state = 'pending'::text))
WHERE (e.unit, e.graph_id) = (p_unit, p_id) AND e.state = 'live';
WHERE (f.state = 'live'::text);
WHERE (graph_search.text, graph_search.table_name, graph_search.state, graph_search.exposure, graph_search.origin_room, graph_search.identities, graph_search.lineage, graph_search.occurred_at, graph_search.asserted_at, graph_search.valid_from, graph_search.valid_to) IS DISTINCT FROM
WHERE (o.unit = p_unit OR o.unit = '') AND o.key_kind = 'messages'
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
WHERE (r.unit, r.id) = (p_unit, member.id)
WHERE (said.kind = 'claim_first_account'::text);
WHERE a.executor = 'document.write' AND a.destination = dest
WHERE btrim(leaf #>> '{}') <> ''
WHERE c.unit = p_unit
WHERE c.unit = p_unit AND c.replaces IS NOT NULL
WHERE current_setting('nora.graph_visibility', true) IS DISTINCT FROM 'held'
WHERE e->>0 = place ORDER BY 1
WHERE e.slug = current_setting('nora.erasing_unit', true)
WHERE e.slug = current_setting('nora.erasing_unit', true)) THEN
WHERE e.type IN ('cites', 'draws_on', 'rests_on', 'serves', 'closed_by') AND nora_graph_notice_shown('edge', e.state, e.exposure, NULL)
WHERE e.unit = p_unit AND e.src_id = p_intention
WHERE e.unit = p_unit AND e.src_id = p_intention AND e.state = 'live'
WHERE extraction_id = ANY(retired) AND retired_at IS NULL;
WHERE extraction_id = ANY(retired);
WHERE f.unit = p_unit AND f.state = 'live' AND f.targets && family.ids
WHERE f.unit = p_unit AND f.state = 'live' AND f.targets @> ARRAY[p_id]
WHERE h.table_name = 'messages' AND h.image->>'unit' = p_unit
WHERE h.table_name = source AND h.image->>'unit' = p_unit
WHERE i.id = l.service_instance_id AND l.status IS NULL AND i.id <> asks
WHERE id < audit_log_first_id(now() - interval '13 months')
WHERE id = NEW.act_id AND executor = 'document.write';
WHERE id = NEW.id AND unit = NEW.unit AND table_name IS NULL;
WHERE id = NEW.service_instance_id AND written_by <> SESSION_USER)
WHERE m.id = (item->>'message_id')::bigint;
WHERE m.unit = p_unit AND m.graph_id = ANY(p_targets)
WHERE mi.unit = p_unit AND mi.graph_id = p_id AND mi.state = 'live';
WHERE n.state = 'live' LIMIT 10000) t
WHERE near.until_ms >= p_at) THEN
WHERE nora_graph_notice_shown(%L, n.state, n.exposure, %s)
WHERE nora_graph_notice_shown(%L, o.state, o.exposure, %s)
WHERE nora_graph_notice_shown('claim', c.state, c.exposure, c.part)
WHERE nora_graph_notice_shown('intention', i.state, i.exposure, NULL);
WHERE nora_graph_notice_shown('intention', i.state, i.exposure, NULL);
WHERE nora_graph_revoked(p_unit, item.id))
WHERE nora_graph_revoked(p_unit, member.id)
WHERE o.state = 'live' LIMIT 10000) t
WHERE o.unit = p_unit AND o.graph_id = p_id AND a.executor = 'document.write'
WHERE o.unit = p_unit AND o.key_kind = 'graph' AND o.key_value = ANY(family.ids)
WHERE oid = 'public.row_history'::regclass), 'MEMBER') THEN
WHERE owner_kind = 'forget' AND owner_id = OLD.id::text;
WHERE owner_kind = 'hide' AND owner_id = NEW.id::text;
WHERE place.id = s.place_id AND place.unit = s.unit
WHERE r.key_kind = 'media_objects' AND r.key_value = p_sha
WHERE r.sha256 = p_sha AND (p_unit IS NULL OR r.unit = p_unit))
WHERE r.unit = p_unit AND r.graph_id = p_id
WHERE r.unit = p_unit AND r.state = 'tombstoned'
WHERE r.unit IN (coalesce(p_unit, ''), '')
WHERE s.source = p_source AND s.scope = p_scope
WHERE s.source = p_source AND s.scope = p_scope
WHERE s.source = p_source AND s.scope = p_scope AND s.from_ms <= p_at
WHERE s.unit = p_unit AND s.graph_id = p_id
WHERE s.unit = p_unit AND s.graph_id = p_id
WHERE s.unit = p_unit AND s.graph_id = p_id
WHERE s.unit = p_unit AND s.graph_id = p_id
WHERE search.unit = mi.unit AND search.graph_id = mi.graph_id
WHERE sha256 = NEW.sha256 AND unit IS NOT NULL AND graph_id IS NOT NULL
WHERE sha256 = OLD.sha256 AND unit = OLD.unit
WHERE state <> 'retired'
WHERE status IN ('current', 'building') AND created_at <= p_at
WHERE substr(ref, pos, 64) ~ '^[0-9a-f]{64}$'
WHERE table_name = TG_TABLE_NAME::text COLLATE "default" AND row_key = new_key
WHERE table_name = TG_TABLE_NAME::text COLLATE "default" AND row_key = old_key
WHERE unit = NEW.unit AND graph_id = NEW.replaces)
WHERE unit = NEW.unit AND pass_id = NEW.pass_id AND NOT (NEW.inputs ? graph_id);
WHERE unit = p_unit AND graph_id = ANY(members);
WHERE unit = p_unit AND id = ANY(members) AND state = 'hidden')
WHERE unit = p_unit AND state = 'live' AND targets && members) THEN
WHERE was IS NOT NULL AND now IS NULL
WHERE was IS NOT NULL AND was IS DISTINCT FROM now
WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
WITH ORDINALITY AS headings(node, ord)),
WITH RECURSIVE preceding(id) AS (
WITH around AS (
WITH changed AS (
WITH closed AS (
WITH decoded AS (
WITH family AS (
WITH gone AS (
WITH pairs AS (
WITH parent AS (
]) LOOP
access jsonb;
account text NOT NULL,
account_id uuid NOT NULL,
account_id uuid NOT NULL,
account_key text NOT NULL,
account_key text NOT NULL,
account_key text NOT NULL,
account_key text NOT NULL,
account_key text NOT NULL,
account_key text NOT NULL,
account_key text,
account_name text,
account_name text,
account_proof jsonb,
accuracy_m double precision,
act text NOT NULL,
act text NOT NULL,
act text NOT NULL,
act_id text NOT NULL,
act_id text,
act_id text,
act_kind text NOT NULL,
action text NOT NULL,
action_id text NOT NULL,
activities jsonb NOT NULL,
activity text NOT NULL,
activity text NOT NULL,
activity text NOT NULL,
activity_key text NOT NULL,
activity_key text NOT NULL,
activity_key text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text NOT NULL,
actor text,
actor_id text,
actor_status text NOT NULL,
adaptor_name text NOT NULL,
added_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
added_at timestamp with time zone NOT NULL,
added_by_person_id text NOT NULL,
address text NOT NULL,
address text NOT NULL,
address text,
address text,
address text,
admission jsonb,
admission_rev bigint,
admitted_at timestamp with time zone NOT NULL
advanced_counts boolean DEFAULT false NOT NULL,
advanced_marker boolean DEFAULT false NOT NULL,
agenda jsonb NOT NULL,
aliases text[] DEFAULT '{}'::text[] CONSTRAINT entity_aliases_not_null NOT NULL,
aliases text[] DEFAULT '{}'::text[] NOT NULL,
aliases text[],
allowed boolean NOT NULL,
alt_text text,
ambient boolean DEFAULT false NOT NULL,
ambient boolean,
anchor := nora_document_anchor(dest);
anchor nora_act_outcome;
anchor_date integer,
anchor_date integer,
anchor_entity_ids text[] DEFAULT '{}'::text[] NOT NULL,
anchor_entity_ids text[] DEFAULT '{}'::text[] NOT NULL,
announced_at timestamp with time zone NOT NULL,
applied integer DEFAULT 0 NOT NULL,
approval_id uuid,
approved_at timestamp with time zone,
array_to_string(sent || digest, ','), true);
arrived_ms bigint
artifact_id text,
artifact_id text,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of bigint,
as_of timestamp with time zone CONSTRAINT memory_work_item_as_of_not_null NOT NULL,
as_of timestamp with time zone NOT NULL,
as_of timestamp with time zone,
as_of_ms bigint NOT NULL,
as_of_ms bigint NOT NULL,
as_of_ms bigint NOT NULL,
as_of_ms bigint NOT NULL,
as_of_ms bigint NOT NULL,
asked_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
asked_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
asker text NOT NULL,
assembled_sha256 text,
asserted_at bigint NOT NULL,
asserted_at bigint,
asserted_at bigint,
asserted_at timestamp with time zone CONSTRAINT relation_asserted_at_not_null NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone DEFAULT now() NOT NULL,
asserted_at timestamp with time zone,
asserted_by text,
asserted_by text,
at double precision DEFAULT '0'::double precision NOT NULL,
at timestamp with time zone NOT NULL,
at timestamp with time zone NOT NULL,
at timestamptz := clock_timestamp();
at_home_of text[] DEFAULT '{}'::text[],
at_ms bigint CONSTRAINT signal_at_ms_not_null NOT NULL,
at_ms bigint NOT NULL,
at_ms bigint NOT NULL,
at_ms bigint NOT NULL,
at_ms bigint NOT NULL,
at_ms bigint,
at_ms bigint,
at_ts bigint NOT NULL,
attempt integer NOT NULL,
attempted_at timestamp with time zone NOT NULL,
attempts integer DEFAULT 0 CONSTRAINT memory_work_item_attempts_not_null NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 0 NOT NULL,
attempts integer DEFAULT 1 NOT NULL,
attribute text,
attribute text,
attributes jsonb DEFAULT '{}'::jsonb CONSTRAINT entity_attributes_not_null NOT NULL,
audience text NOT NULL,
author text NOT NULL,
author text NOT NULL,
author text NOT NULL,
author_igid text NOT NULL,
authority_identity text,
authority_intention text,
authority_intention text,
availability text NOT NULL,
avg_speed_kmh double precision,
backend_job_id text NOT NULL,
base_revision_id text,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'computed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text DEFAULT 'observed'::text NOT NULL,
basis text NOT NULL,
basis text NOT NULL,
basis text NOT NULL,
basis text NOT NULL,
batched boolean DEFAULT false CONSTRAINT graph_arrival_batched_not_null NOT NULL
battery double precision,
began_at timestamp with time zone GENERATED ALWAYS AS (uuid_extract_timestamp(id)),
begin_event text NOT NULL,
begun_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
begun_at timestamp with time zone DEFAULT now() NOT NULL
blob_key text NOT NULL,
blob_key text,
blob_key text,
blocked jsonb DEFAULT '[]'::jsonb NOT NULL,
body := body || ',' || piece;
body := first;
body := first;
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text NOT NULL,
body text,
body text,
body text,
body text,
body text;
bound_rooms jsonb DEFAULT '[]'::jsonb NOT NULL,
bridge_code text,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_id bigint NOT NULL,
build_lineage jsonb CONSTRAINT presence_corridors_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT presence_derived_places_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT presence_occupancy_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT presence_place_rhythm_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT presence_stays_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT presence_trips_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT rollup_colocation_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT rollup_daybook_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT rollup_outing_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT rollup_response_lineage_not_null NOT NULL,
build_lineage jsonb CONSTRAINT rollup_tie_lineage_not_null NOT NULL,
built_at text,
built_at timestamp with time zone DEFAULT now() NOT NULL,
built_at timestamp with time zone,
by_name text,
by_owner boolean := CURRENT_USER = (
by_owner boolean := CURRENT_USER = (
by_owner boolean := CURRENT_USER = (
c.identities, c.lineage) AS image
c.identities, c.lineage))::text))
cache_write_tokens bigint,
cached_per_million numeric NOT NULL,
cached_tokens bigint,
cached_tokens bigint,
calls integer DEFAULT 0 NOT NULL,
cancel_requested_at timestamp with time zone,
candidate := nora_graph_search_project(
candidate := nora_graph_search_project(p_unit, p_id, p_source,
candidate graph_search;
candidate graph_search;
candidates text[];
canonical_form text NOT NULL,
canonical_form text NOT NULL,
canonical_name text NOT NULL,
caption text,
category text
category text,
cause text DEFAULT 'infra'::text NOT NULL,
cause text,
challenge_id uuid NOT NULL,
challenge_id uuid NOT NULL,
challenge_id uuid NOT NULL,
changed_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
channel_id text NOT NULL,
chat_id text NOT NULL,
chats text[] NOT NULL,
check_model text,
checkpoint jsonb,
checkpoint_at timestamp with time zone,
chosen_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
chunk_max integer NOT NULL,
chunk_seconds integer NOT NULL,
circle_id text NOT NULL,
circle_id text NOT NULL,
circle_id text NOT NULL,
circle_id text NOT NULL,
circle_id text NOT NULL,
circle_id text NOT NULL,
circle_id text NOT NULL,
citations jsonb,
citations text[] DEFAULT '{}'::text[] NOT NULL,
citations text[] NOT NULL,
citations text[] NOT NULL,
citations text[] NOT NULL,
citations text[] NOT NULL,
citations text[] NOT NULL,
city text
city text,
claim text NOT NULL,
claim_id text NOT NULL,
claim_id text NOT NULL,
claim_id text NOT NULL,
claimant text NOT NULL,
claimed timestamp with time zone NOT NULL,
claimed_at timestamp with time zone,
client_sign_ins_ended bigint DEFAULT '0'::bigint NOT NULL,
clock timestamp with time zone NOT NULL,
close_reason text,
closed_at bigint,
closed_at bigint,
closed_at bigint,
closed_at bigint,
closed_at bigint,
closed_at bigint,
closing_condition text NOT NULL,
closing_condition text,
coalesce(item->>'ended_ts', item->>'last_seen_ts')::bigint,
coalesce(item->>'started_ts', item->>'first_seen_ts')::bigint,
coalesce(nullif(p_object->>'description', ''),
code_hash text,
code_hash text,
code_version text NOT NULL,
col text;
collab boolean DEFAULT false NOT NULL,
collection text NOT NULL,
colocation_ms bigint,
colocation_ms bigint,
comment_id text,
comments bigint,
completed_at timestamp with time zone,
completed_at timestamp with time zone,
completed_at timestamp with time zone,
condition_form text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
confidence text,
config_revision_id bigint,
confirmed boolean DEFAULT false NOT NULL,
consent text NOT NULL,
consolidator_name text NOT NULL,
consumed_verdict_tag text,
consumed_verdict_tag text,
content jsonb DEFAULT '{}'::jsonb NOT NULL,
content jsonb NOT NULL,
content jsonb NOT NULL,
content jsonb,
content jsonb,
content jsonb;
content jsonb;
content text DEFAULT ''::text NOT NULL
content text NOT NULL,
content text,
content_hash text NOT NULL,
content_hash text NOT NULL,
content_hash text,
content_sha256 text NOT NULL,
content_sha256 text NOT NULL,
context text NOT NULL,
context_ids integer[] NOT NULL,
context_sha256 text DEFAULT ''::text NOT NULL,
continuation_calls integer NOT NULL,
contract integer NOT NULL,
contradiction integer NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text NOT NULL,
conversation_id text,
conversation_type text NOT NULL,
conversation_type text NOT NULL,
conversation_type text NOT NULL,
conversation_type text NOT NULL,
conversation_type text NOT NULL,
conversation_type text NOT NULL,
corpus text NOT NULL,
corridor_id integer NOT NULL,
corridor_id integer,
coverage jsonb DEFAULT '{}'::jsonb,
coverage jsonb NOT NULL,
coverage jsonb NOT NULL,
coverage jsonb,
coverage jsonb,
coverage jsonb,
coverage jsonb,
created_at bigint NOT NULL
created_at bigint NOT NULL,
created_at bigint NOT NULL,
created_at bigint NOT NULL,
created_at bigint NOT NULL,
created_at bigint NOT NULL,
created_at bigint NOT NULL,
created_at text DEFAULT (now())::text NOT NULL,
created_at text DEFAULT (now())::text NOT NULL,
created_at text DEFAULT (now())::text NOT NULL,
created_at text DEFAULT (now())::text NOT NULL,
created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
created_at timestamp with time zone DEFAULT now() CONSTRAINT entity_created_at_not_null NOT NULL,
created_at timestamp with time zone DEFAULT now() CONSTRAINT graph_refusal_created_at_not_null NOT NULL
created_at timestamp with time zone DEFAULT now() CONSTRAINT memory_work_item_created_at_not_null NOT NULL,
created_at timestamp with time zone DEFAULT now() CONSTRAINT relation_created_at_not_null NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL
created_at timestamp with time zone DEFAULT now() NOT NULL
created_at timestamp with time zone DEFAULT now() NOT NULL
created_at timestamp with time zone DEFAULT now() NOT NULL
created_at timestamp with time zone DEFAULT now() NOT NULL
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone DEFAULT now() NOT NULL,
created_at timestamp with time zone NOT NULL,
created_at timestamp with time zone NOT NULL,
created_at timestamp with time zone NOT NULL,
created_at timestamp with time zone NOT NULL,
created_at timestamp with time zone NOT NULL,
created_at_ms bigint NOT NULL,
created_by text NOT NULL,
created_by text NOT NULL,
created_by_tag text NOT NULL,
cues text[] DEFAULT '{}'::text[] CONSTRAINT signal_cues_not_null NOT NULL,
cues text[] DEFAULT '{}'::text[] NOT NULL,
culture_key text NOT NULL,
currency text NOT NULL,
current_build := (SELECT id FROM rollup_build WHERE status = 'current');
current_build bigint;
cursor text,
cut_cooldown integer DEFAULT 0 NOT NULL,
d.id || ' revision ' || r.revision,
date_moves integer DEFAULT 0 NOT NULL,
deadline timestamp with time zone,
deadline_at timestamp with time zone,
decision_ids text[] NOT NULL,
decision_ids text[] NOT NULL,
deferred integer DEFAULT 0 NOT NULL,
delete_now boolean NOT NULL,
deleted_at timestamp with time zone NOT NULL,
delivered_at timestamp with time zone,
delivered_message_id bigint,
delivery_mode text NOT NULL,
delivery_status text DEFAULT 'pending'::text NOT NULL,
dependents text[] DEFAULT '{}'::text[] NOT NULL,
deriver_name text NOT NULL,
describe_model text,
description text DEFAULT ''::text NOT NULL,
description text NOT NULL,
description text,
dest := 'document:' || NEW.document_id;
dest text;
destination text NOT NULL,
destination text NOT NULL,
detail jsonb DEFAULT '{}'::jsonb NOT NULL,
detail jsonb DEFAULT '{}'::jsonb NOT NULL,
detail jsonb DEFAULT '{}'::jsonb NOT NULL,
detail text DEFAULT ''::text NOT NULL,
detail text DEFAULT ''::text NOT NULL,
detail text DEFAULT ''::text NOT NULL,
detail text,
device uuid NOT NULL,
digest constant text := md5(p_payload);
digest text NOT NULL,
digest text NOT NULL,
digest text NOT NULL,
digest text NOT NULL,
digest text NOT NULL,
digest.digest AS sha256,
digest.digest AS sha256,
direct_owner text,
display_name text DEFAULT ''::text NOT NULL,
disputed_at bigint,
disputed_at bigint,
disputed_by text NOT NULL,
disputed_by text,
disputed_by text,
disputed_reason text,
disputed_reason text,
disputed_tag_id text,
disputed_tag_id text,
distance_m double precision,
distinct_speakers integer DEFAULT 0 NOT NULL,
district text,
district text,
doctrine_file text NOT NULL,
doctrine_line integer NOT NULL,
doctrine_sha256 text,
doctrine_text text NOT NULL,
document_id uuid NOT NULL,
document_id uuid NOT NULL,
done_when jsonb,
done_when_form text,
doubled text[] NOT NULL,
draws_on uuid[] DEFAULT '{}'::uuid[] NOT NULL,
drop_when jsonb,
drop_when_form text,
dropped_claims jsonb DEFAULT '{}'::jsonb NOT NULL
dst_id text CONSTRAINT relation_dst_id_not_null NOT NULL,
dst_id text NOT NULL,
dst_id text NOT NULL,
dst_kind text CONSTRAINT relation_dst_kind_not_null NOT NULL,
dst_kind text NOT NULL,
due date,
due_at bigint,
due_at bigint,
due_at timestamp with time zone DEFAULT now() CONSTRAINT memory_work_item_due_at_not_null NOT NULL,
due_at timestamp with time zone DEFAULT now() NOT NULL,
due_at timestamp with time zone DEFAULT now() NOT NULL,
due_at timestamp with time zone NOT NULL,
due_at timestamp with time zone,
due_ms bigint,
due_tick bigint NOT NULL,
due_tick bigint,
duplicate_id uuid NOT NULL,
duplicate_title text NOT NULL,
duration_mad_ms bigint,
duration_median_ms bigint,
duration_ms bigint,
duration_ms integer NOT NULL,
dwell_ms bigint DEFAULT 0,
e.identities, e.lineage),
e.unit, e.graph_id, p_source, to_jsonb(e), ARRAY['text']
echoes jsonb NOT NULL,
edits integer,
effect text NOT NULL,
effect text NOT NULL,
effect_id text NOT NULL,
eligible_at timestamp with time zone NOT NULL,
eligible_at timestamp with time zone NOT NULL,
eligible_count integer NOT NULL,
embed_attempts = CASE WHEN graph_search.embed_input = 'bytes'
embed_attempts = CASE WHEN graph_search.text = excluded.text
embed_attempts integer DEFAULT 0 NOT NULL,
embed_attempts integer DEFAULT 0 NOT NULL,
embed_error = CASE WHEN graph_search.embed_input = 'bytes'
embed_error = CASE WHEN graph_search.text = excluded.text
embed_error text,
embed_error text,
embed_input = CASE WHEN graph_search.embed_input = 'bytes'
embed_input = CASE WHEN graph_search.text = excluded.text
embed_input text,
embed_input text,
embedded_at = CASE WHEN graph_search.embed_input = 'bytes'
embedded_at = CASE WHEN graph_search.text = excluded.text
embedded_at bigint,
embedded_at bigint,
embedding = CASE WHEN graph_search.embed_input = 'bytes'
embedding = CASE WHEN graph_search.text = excluded.text
embedding public.halfvec(2048),
embedding public.halfvec(2048),
embedding_model = CASE WHEN graph_search.embed_input = 'bytes'
embedding_model = CASE WHEN graph_search.text = excluded.text
embedding_model text,
embedding_model text,
embedding_prefix public.halfvec(256),
emoji text NOT NULL,
end_event text,
end_reason text,
ended_at    = greatest(coalesce(i.ended_at, i.last_sign_at),
ended_at timestamp with time zone NOT NULL,
ended_at timestamp with time zone,
ended_at timestamp with time zone,
ended_at timestamp with time zone,
ended_ts bigint NOT NULL,
ended_ts bigint NOT NULL,
ending text NOT NULL,
ending text,
entity_id text,
entity_id uuid NOT NULL
entity_kind text NOT NULL,
entry public.audit_log;
entry_id text NOT NULL,
entry_id uuid NOT NULL,
entry_id uuid NOT NULL,
entry_id uuid NOT NULL,
episode_ts bigint NOT NULL,
erased bigint DEFAULT 0 NOT NULL,
error jsonb,
error text,
error_type text,
error_type text,
established_by text NOT NULL,
established_by text NOT NULL,
established_by text NOT NULL,
established_by text NOT NULL,
established_by text NOT NULL,
established_by text NOT NULL,
established_by text NOT NULL,
established_by text NOT NULL,
established_in text NOT NULL,
event jsonb,
event text NOT NULL,
event text NOT NULL,
event text NOT NULL,
event_id text NOT NULL,
event_id text NOT NULL,
event_id text,
event_id uuid NOT NULL,
event_id uuid NOT NULL,
event_id uuid,
event_key text NOT NULL,
event_kind text,
event_ref text NOT NULL
event_time timestamp with time zone NOT NULL,
event_time timestamp with time zone,
evidence jsonb NOT NULL,
examples jsonb DEFAULT '[]'::jsonb NOT NULL,
examples jsonb DEFAULT '[]'::jsonb NOT NULL,
exchange_basis text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
excluded.revoked_at);
executor text NOT NULL,
expired_at timestamp with time zone,
expired_reason text,
expires timestamp with time zone,
expires_at bigint
expires_at timestamp with time zone NOT NULL,
expires_at timestamp with time zone NOT NULL,
expires_at timestamp with time zone,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'external'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'internal'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text DEFAULT 'location'::text NOT NULL,
exposure text NOT NULL,
exposure text NOT NULL,
exposure text NOT NULL,
exposure text NOT NULL,
exposure text,
external_files_json text,
extraction_id bigint NOT NULL,
extraction_id bigint NOT NULL,
extraction_id bigint,
extractor_confidence double precision NOT NULL,
extractor_confidence double precision NOT NULL,
eyes text,
faces text,
fact_id uuid NOT NULL,
fact_id uuid NOT NULL,
fact_key text,
fact_value jsonb,
failed_at timestamp with time zone,
failing_since timestamp with time zone,
failure text,
failure_reason text,
failure_stage text,
family text NOT NULL,
feature text NOT NULL,
fetch_token text NOT NULL,
fetched_at timestamp with time zone NOT NULL,
fetched_at timestamp with time zone NOT NULL,
fidelity text DEFAULT 'tentative'::text NOT NULL,
field_meta jsonb DEFAULT '{}'::jsonb NOT NULL,
field_meta jsonb DEFAULT '{}'::jsonb NOT NULL,
file text NOT NULL,
filename text,
files jsonb NOT NULL,
finished_at timestamp with time zone,
finished_at timestamp with time zone,
finished_at timestamp with time zone,
finished_at timestamp with time zone,
fired_at timestamp with time zone,
first := to_json(place)::text;
first text;
first_failed_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
first_id bigint NOT NULL,
first_seen timestamp with time zone DEFAULT now() NOT NULL,
first_seen_at bigint NOT NULL,
first_seen_at bigint NOT NULL,
first_seen_at bigint NOT NULL,
first_seen_at bigint,
first_seen_ts bigint NOT NULL,
first_seen_ts bigint NOT NULL,
first_ts bigint NOT NULL,
fix_count integer,
fix_count integer,
flag_value boolean,
fold_count integer DEFAULT 0 NOT NULL,
fold_count integer NOT NULL,
follows integer DEFAULT 0,
form text NOT NULL,
form text NOT NULL,
former_person_id text NOT NULL,
found_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
from_ms bigint NOT NULL,
from_stimulus_id bigint CONSTRAINT cognition_wake_from_signal_id_not_null NOT NULL,
from_stimulus_id bigint NOT NULL,
frontier_ts bigint NOT NULL,
fulfils boolean,
generation integer DEFAULT 0 NOT NULL,
git_sha text,
grade text,
graph_id text NOT NULL
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text NOT NULL,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
graph_id text,
grounded boolean NOT NULL,
guarantee text NOT NULL,
guild_id text NOT NULL,
guild_id text NOT NULL,
guild_id text NOT NULL,
guild_id text NOT NULL,
guilds text[] NOT NULL,
handles text[] NOT NULL,
handoff_note_id text,
hashes text[] DEFAULT '{}'::text[] NOT NULL,
head constant text := '{"contract":"graph","collections":["holdings","threads"],"scope":[';
head_observation_id bigint,
head_revision_id uuid NOT NULL,
head_revision_id uuid NOT NULL,
head_revision_id uuid,
heard timestamp with time zone,
height integer,
height integer,
held.platform,
held.value
held_until timestamp with time zone NOT NULL
held_until timestamp with time zone NOT NULL
hidden_at bigint,
high bigint := p_at + 300000;
historical boolean DEFAULT false CONSTRAINT memory_work_item_historical_not_null NOT NULL,
historical boolean DEFAULT false NOT NULL
history_setting := current_setting('nora.row_history', true);
history_setting text;
hits integer DEFAULT 0 NOT NULL
hold_open text,
hold_open text,
holder text NOT NULL,
holder text NOT NULL,
holds_while jsonb,
holds_while_form text,
home_ms bigint,
homes_unknown text[] DEFAULT '{}'::text[],
hostname text DEFAULT ''::text NOT NULL,
hostname text DEFAULT ''::text NOT NULL,
hostname text DEFAULT ''::text NOT NULL,
hour_of_week integer NOT NULL,
hour_of_week integer NOT NULL,
hue double precision,
i.identities, i.lineage)
i.identities, i.lineage))::text))
i.identities, i.lineage))::text))
i_owe text,
i_owe text,
id bigint CONSTRAINT graph_refusal_id_not_null NOT NULL,
id bigint CONSTRAINT relation_evidence_id_not_null NOT NULL,
id bigint CONSTRAINT signal_id_not_null NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id bigint NOT NULL,
id boolean DEFAULT true NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id integer NOT NULL,
id text CONSTRAINT entity_id_not_null NOT NULL,
id text CONSTRAINT entity_id_not_null1 NOT NULL,
id text CONSTRAINT memory_work_item_id_not_null NOT NULL,
id text CONSTRAINT relation_id_not_null NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id text NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT gen_random_uuid() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid DEFAULT uuidv7() NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
id uuid NOT NULL,
idempotency_key text,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[] DEFAULT '{}'::text[] NOT NULL,
identities text[],
identity text,
identity text,
image -> f.field, 'strict $.** ? (@.type() == "string")'
image := NULL;
image := nora_graph_episode_image(p_source, p_unit, p_id);
image constant text := 'nora_graph_notice_image(%L, %s, %s.exposure, %s.origin_room, '
image jsonb NOT NULL,
image jsonb;
image jsonb;
image, parts[2:]);
image_id text,
incomplete boolean DEFAULT false NOT NULL,
input_hash text CONSTRAINT memory_work_item_input_hash_not_null NOT NULL,
input_hash text NOT NULL,
input_per_million numeric NOT NULL,
input_tokens bigint,
input_tokens bigint,
input_tokens bigint,
inputs jsonb NOT NULL,
instance text NOT NULL,
instant := clock_timestamp();
instant timestamptz;
instruction_sha256 text NOT NULL,
instruction_sha256 text NOT NULL,
instruction_sha256 text,
instruction_sha256 text,
instruction_sha256 text,
instruction_sha256 text,
instruction_sha256 text,
instruction_sha256 text,
instruction_sha256 text,
instruction_sha256 text,
intent text,
intention_id text NOT NULL,
intention_id text NOT NULL,
intention_id text,
is_driving integer,
is_home boolean DEFAULT false NOT NULL,
is_main boolean DEFAULT false NOT NULL,
is_nora integer DEFAULT 0 NOT NULL,
is_primary boolean DEFAULT false NOT NULL,
is_source boolean DEFAULT true NOT NULL,
is_voice boolean DEFAULT false NOT NULL,
iso_week text NOT NULL,
issued_at timestamp with time zone NOT NULL,
item := jsonb_build_object('platform', parent->>'platform',
item jsonb;
item text CONSTRAINT signal_item_not_null NOT NULL,
item_id text NOT NULL,
item_id text NOT NULL,
item_id text NOT NULL,
item_id text NOT NULL,
item_index integer NOT NULL,
items text[] DEFAULT '{}'::text[] NOT NULL,
items_posted integer,
job text NOT NULL,
job text NOT NULL,
job_id uuid NOT NULL,
jsonb_build_array(p_unit, p_id)::text, 781507
key text NOT NULL,
key text NOT NULL,
key text NOT NULL,
key uuid NOT NULL,
key_kind text NOT NULL,
key_value text NOT NULL
keys jsonb;
keys text[] NOT NULL,
kind text CONSTRAINT entity_kind_not_null NOT NULL,
kind text CONSTRAINT entity_kind_not_null1 NOT NULL,
kind text CONSTRAINT graph_refusal_kind_not_null NOT NULL,
kind text CONSTRAINT signal_kind_not_null NOT NULL,
kind text DEFAULT 'aggregate'::text CONSTRAINT platform_object_state_kind_not_null1 NOT NULL,
kind text DEFAULT 'aggregate'::text CONSTRAINT presence_derived_places_kind_not_null1 NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'aggregate'::text NOT NULL,
kind text DEFAULT 'item'::text CONSTRAINT platform_observation_kind_not_null1 NOT NULL,
kind text DEFAULT 'item'::text CONSTRAINT social_item_kind_not_null1 NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'item'::text NOT NULL,
kind text DEFAULT 'miss'::text NOT NULL,
kind text DEFAULT 'reminder'::text NOT NULL,
kind text GENERATED ALWAYS AS ('room'::text) STORED NOT NULL,
kind text GENERATED ALWAYS AS ('space'::text) STORED NOT NULL,
kind text GENERATED ALWAYS AS ('unit'::text) STORED NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
kind text NOT NULL,
known text,
kratos_identity_id text,
label text NOT NULL,
label text,
label text,
label text,
label text,
last_activity_at timestamp with time zone NOT NULL,
last_activity_at timestamp with time zone NOT NULL,
last_added_by text,
last_adjudicated_at bigint,
last_allowed_at bigint NOT NULL,
last_cluster_id integer DEFAULT 0 NOT NULL,
last_confirmed_at timestamp with time zone NOT NULL,
last_error text NOT NULL
last_error text,
last_evidenced_at timestamp with time zone,
last_fired_at bigint NOT NULL,
last_fix_id integer DEFAULT 0 NOT NULL,
last_folded_row_id bigint,
last_folded_row_id bigint,
last_id bigint NOT NULL,
last_message_id bigint DEFAULT 0 NOT NULL,
last_moved_at bigint,
last_moved_at bigint,
last_played_locator text,
last_played_source text,
last_played_title text,
last_rendered_at bigint NOT NULL,
last_revised_at bigint NOT NULL,
last_revised_at bigint NOT NULL,
last_revised_at bigint NOT NULL,
last_revised_at bigint NOT NULL,
last_revised_at bigint NOT NULL,
last_revised_at bigint NOT NULL,
last_seen timestamp with time zone DEFAULT now() NOT NULL,
last_seen_at bigint NOT NULL,
last_seen_at bigint NOT NULL,
last_seen_at bigint NOT NULL,
last_seen_at bigint,
last_seen_ts bigint NOT NULL,
last_seen_ts bigint NOT NULL,
last_sign_at timestamp with time zone DEFAULT now() NOT NULL,
last_supported_at bigint,
last_tag_id text NOT NULL,
last_title text DEFAULT ''::text NOT NULL,
last_ts bigint NOT NULL,
last_url text DEFAULT ''::text NOT NULL,
last_wake_revision_id uuid,
lat double precision NOT NULL,
lat double precision NOT NULL,
lat double precision,
lat double precision,
lat double precision,
lat double precision,
lat double precision,
lat_rounded double precision NOT NULL,
late_fixes integer DEFAULT 0 NOT NULL,
latency_ms integer,
latest_reel_media bigint,
layer text CONSTRAINT relation_layer_not_null NOT NULL,
learned boolean DEFAULT true NOT NULL,
lease_owner text,
leased_until timestamp with time zone NOT NULL
leased_until timestamp with time zone,
left(jsonb_path_query_first(r.spec,
lesson_id uuid NOT NULL,
levels bytea NOT NULL,
lexeme_basis text[] DEFAULT '{}'::text[] NOT NULL,
lifecycle text DEFAULT 'active'::text NOT NULL,
likes bigint,
likes_hidden boolean NOT NULL,
line_id uuid,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT presence_corridors_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT presence_derived_places_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT presence_occupancy_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT presence_place_rhythm_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT presence_stays_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT presence_trips_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT rollup_colocation_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT rollup_daybook_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT rollup_outing_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT rollup_response_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb CONSTRAINT rollup_tie_lineage_not_null1 NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
lineage jsonb,
lineage_room text,
listed_at timestamp with time zone NOT NULL
listed_at timestamp with time zone,
lng double precision NOT NULL,
lng double precision NOT NULL,
lng double precision,
lng double precision,
lng double precision,
lng double precision,
lng double precision,
lng_rounded double precision NOT NULL,
loaded_at timestamp with time zone NOT NULL,
loaded_at timestamp with time zone NOT NULL,
local_date text NOT NULL,
location boolean DEFAULT false NOT NULL,
location boolean DEFAULT false NOT NULL,
location boolean,
location text,
locator text NOT NULL,
logical_now_ms bigint NOT NULL,
lost_intention text
lost_room text,
lost_tools integer DEFAULT 0 NOT NULL,
low bigint := p_at - 300000;
m.hidden_at IS NOT NULL OR EXISTS (
made_at bigint NOT NULL,
made_at bigint NOT NULL,
made_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
made_at timestamp with time zone NOT NULL,
manifest_status text NOT NULL,
master_key_id text NOT NULL,
matcher text NOT NULL,
mean_arrival_minute double precision,
mean_departure_minute double precision,
media text[] DEFAULT '{}'::text[] NOT NULL,
media_count integer,
media_id text NOT NULL,
media_json text,
media_ref text,
media_type text DEFAULT ''::text NOT NULL,
media_type text DEFAULT ''::text NOT NULL,
media_type text DEFAULT ''::text NOT NULL,
media_type text NOT NULL,
media_type text NOT NULL,
media_type text,
member_names jsonb,
members jsonb,
members text[] NOT NULL,
members text[];
memo_id uuid NOT NULL,
mention_at timestamp with time zone,
mention_persons_json text,
mention_persons_json text,
mentioned text[] DEFAULT '{}'::text[] NOT NULL,
mentions_ab integer,
mentions_ba integer,
mentions_json text,
mentions_json text,
merged_into text
message_id bigint CONSTRAINT graph_arrival_message_id_not_null NOT NULL,
message_id bigint NOT NULL,
message_id bigint,
message_id bigint,
message_id integer NOT NULL,
message_id integer NOT NULL,
message_id integer NOT NULL,
message_id integer NOT NULL,
message_id integer NOT NULL,
message_id integer NOT NULL,
message_id integer NOT NULL,
message_id integer,
message_id text NOT NULL,
message_ids integer[] DEFAULT '{}'::integer[] NOT NULL,
message_ids integer[] NOT NULL,
message_ids integer[] NOT NULL,
message_ids integer[] NOT NULL,
messages integer,
messages jsonb NOT NULL,
mode text NOT NULL,
mode text NOT NULL,
mode text NOT NULL,
mode text NOT NULL,
mode text NOT NULL,
mode text NOT NULL,
mode text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text NOT NULL,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model text,
model_calls integer NOT NULL,
model_id text,
model_route text,
mouth text,
n bigint NOT NULL,
name text CONSTRAINT entity_name_not_null NOT NULL,
name text NOT NULL,
name text NOT NULL,
name text NOT NULL,
name text NOT NULL,
name text NOT NULL,
name text NOT NULL,
name text NOT NULL,
name text,
name text,
name text,
name text,
name text,
name text,
name_key text NOT NULL,
named_persons text[] DEFAULT '{}'::text[],
names text[] NOT NULL,
narrative text NOT NULL,
native_id text NOT NULL,
native_key text NOT NULL,
needs_answer boolean DEFAULT false NOT NULL,
network text NOT NULL,
network text NOT NULL,
network text NOT NULL,
network text NOT NULL,
network text NOT NULL,
new_id := to_jsonb(NEW) ->> TG_ARGV[0];
new_id text;
new_image := to_jsonb(NEW);
new_image jsonb;
new_key := new_key || jsonb_build_object(col, new_image -> col);
new_key constant text := format(image, TG_TABLE_NAME, format(part, 'n'), 'n', 'n', 'n', 'n');
new_key jsonb := '{}'::jsonb;
new_part constant text := format(part, 'n');
new_unit := NEW.unit;
new_unit text;
newest source_health_stretch;
next_targets := NEW.targets;
next_targets text[];
nickname text NOT NULL,
nonce text NOT NULL,
nora_graph_notice_image('claim', c.part, c.exposure, c.origin_room,
nora_graph_notice_image('edge', NULL, e.exposure, e.origin_room,
nora_graph_notice_image('intention', NULL, i.exposure, i.origin_room,
nora_graph_notice_image('intention', NULL, i.exposure, i.origin_room,
nora_graph_search_project(
not_before timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
note text,
note text,
note text,
note_id text,
note_id text,
note_id text,
note_id uuid NOT NULL,
note_id uuid NOT NULL,
note_ids text[] NOT NULL,
note_ids text[] NOT NULL,
notify_channel_id text NOT NULL,
now_playing_locator text,
now_playing_source text,
now_playing_title text,
nullif(current_setting('nora.graph_notices_' || p_kind, true), ''), ','), '{}')
nullif(p_object->'provenance'->>'media_caveat', '') AS caveat
number bigint NOT NULL,
number_value numeric,
object text NOT NULL,
object_entity_id uuid,
object_id uuid,
object_literal text NOT NULL,
object_ref text NOT NULL,
object_ref text NOT NULL,
object_refs jsonb DEFAULT '[]'::jsonb NOT NULL,
objective text NOT NULL,
observed_at bigint NOT NULL,
observed_at bigint NOT NULL,
observed_at timestamp with time zone NOT NULL,
observed_at timestamp with time zone NOT NULL,
observed_in text[] DEFAULT '{}'::text[] NOT NULL,
observed_in text[] DEFAULT '{}'::text[] NOT NULL,
observed_ms bigint NOT NULL,
observed_ms bigint,
occasion text DEFAULT 'tag'::text NOT NULL,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occasion text,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_at timestamp with time zone,
occurred_ms bigint,
occurrence integer DEFAULT 0 NOT NULL,
occurrence text DEFAULT ''::text NOT NULL,
occurrence text NOT NULL,
occurrence_count integer DEFAULT 0 NOT NULL,
occurrence_count integer DEFAULT 0 NOT NULL,
occurrence_count integer DEFAULT 1 NOT NULL,
occurrence_count integer DEFAULT 1 NOT NULL,
of_space boolean GENERATED ALWAYS AS ((use = 'space'::text)) STORED NOT NULL,
ok boolean NOT NULL,
old_id := to_jsonb(OLD) ->> TG_ARGV[0];
old_id text;
old_image := to_jsonb(OLD);
old_image jsonb;
old_key := old_key || jsonb_build_object(col, old_image -> col);
old_key constant text := format(image, TG_TABLE_NAME, format(part, 'o'), 'o', 'o', 'o', 'o');
old_key jsonb := '{}'::jsonb;
old_part constant text := format(part, 'o');
oldest_pending_ms bigint,
op text NOT NULL,
op text NOT NULL,
open integer DEFAULT 0 NOT NULL,
open integer DEFAULT 0 NOT NULL,
open_stay jsonb,
open_until timestamp with time zone NOT NULL,
opened_at bigint NOT NULL,
opened_at bigint NOT NULL,
opened_at bigint NOT NULL,
opened_at bigint NOT NULL,
operation text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text NOT NULL,
operation_id text,
operation_id uuid NOT NULL,
operation_id uuid NOT NULL,
operation_id uuid NOT NULL,
operation_id uuid NOT NULL,
ordering text DEFAULT 'arrival'::text NOT NULL,
ordinal integer NOT NULL,
ordinal integer NOT NULL,
ordinal integer NOT NULL,
origin jsonb DEFAULT '{}'::jsonb NOT NULL,
origin text NOT NULL,
origin text NOT NULL,
origin_room text
origin_room text NOT NULL,
origin_room text NOT NULL,
origin_room text NOT NULL,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
origin_room text,
original_height integer,
original_sha256 text NOT NULL,
original_width integer,
outcome IS DISTINCT FROM lag(outcome) OVER told
outcome IS DISTINCT FROM lag(outcome) OVER told
outcome text DEFAULT ''::text NOT NULL,
outcome text DEFAULT 'started'::text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text NOT NULL,
outcome text,
outcome text,
outcome text,
outcome_reason text,
outings integer,
output_kind text NOT NULL,
output_per_million numeric NOT NULL,
output_ref jsonb DEFAULT '{}'::jsonb NOT NULL,
output_tokens bigint,
output_tokens bigint,
output_tokens bigint,
owed_at timestamp with time zone,
owed_by text,
owed_line bigint,
owed_since timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
owed_to text NOT NULL,
owed_to text NOT NULL,
owed_to text,
owed_to text[] NOT NULL,
owed_to text[] NOT NULL,
owner text NOT NULL,
owner text NOT NULL,
owner text,
owner_generation integer,
owner_id text NOT NULL
owner_id text NOT NULL,
owner_kind text NOT NULL,
owner_kind text NOT NULL,
p50_kmh double precision NOT NULL,
p90_kmh double precision NOT NULL,
p_at, p_restored);
p_item->>'conversation_id' AS room, (p_item->>'ts')::bigint AS ts
p_kind, p_part, p_exposure, p_room, to_jsonb(coalesce(p_identities, '{}')), p_lineage)
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_restored
p_source, parts[1]
p_unit := coalesce(item->>'unit', p_unit);
p_unit, item->>'subject_id',
p_unit, p_id, p_source, image, ARRAY['title', 'description']
params_sha256 text NOT NULL,
parent jsonb;
parent uuid,
parent_id uuid,
parent_revision integer,
parent_revision integer,
parent_revision integer,
parent_revision integer,
parent_revision integer,
parent_revision integer,
parent_revision_id uuid,
parent_revision_id uuid,
parent_revision_id uuid,
part constant text := CASE TG_TABLE_NAME WHEN 'claim' THEN '%s.part' ELSE 'NULL::text' END;
part text NOT NULL,
part text NOT NULL,
part text NOT NULL,
part text NOT NULL,
part_id text CONSTRAINT graph_refusal_part_id_not_null NOT NULL,
part_of_day text,
part_of_speech text,
participants text[] NOT NULL,
participants text[] NOT NULL,
parts := CASE p_source
parts text[];
parts_checked_at timestamp with time zone,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass text,
pass_id text NOT NULL
pass_id text NOT NULL,
pass_id text NOT NULL,
pass_id text NOT NULL,
pass_id text NOT NULL,
pass_id text,
pass_id text,
path text NOT NULL,
path text NOT NULL,
path text NOT NULL,
path text NOT NULL,
paused boolean NOT NULL,
payload jsonb DEFAULT '{}'::jsonb NOT NULL,
payload jsonb NOT NULL,
payload jsonb NOT NULL,
payload jsonb NOT NULL,
payload jsonb NOT NULL,
payload jsonb,
payload jsonb,
people text[] DEFAULT '{}'::text[] NOT NULL,
people text[] DEFAULT '{}'::text[] NOT NULL,
person text NOT NULL,
person text NOT NULL,
person text NOT NULL,
person_a text NOT NULL,
person_b text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text NOT NULL,
person_id text,
person_id text,
person_id text,
person_id text,
person_id text,
person_id text,
person_id text,
person_id uuid,
person_id uuid,
persons text[] DEFAULT '{}'::text[] CONSTRAINT relation_persons_not_null NOT NULL,
persons text[] DEFAULT '{}'::text[] NOT NULL,
persons text[] NOT NULL,
persons text[] NOT NULL,
phase text NOT NULL,
picture_sha256 text NOT NULL,
picture_sha256 text NOT NULL,
piece text;
place text,
place text;
place_confidence double precision,
place_id integer NOT NULL,
place_id integer NOT NULL,
place_id integer,
place_id text NOT NULL,
place_label text,
place_label text,
places jsonb,
platform public.chat_platform NOT NULL,
platform public.chat_platform NOT NULL,
platform public.chat_platform NOT NULL,
platform text DEFAULT ''::text NOT NULL,
platform text DEFAULT ''::text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text NOT NULL,
platform text,
platform text,
platform text,
platform_message_id text,
platform_message_ids_json jsonb,
platform_ms bigint,
platform_ref text,
platform_refs jsonb,
played_at timestamp with time zone,
pointer_kind text,
pointer_ref text,
pos_id bigint NOT NULL,
pos_rank integer NOT NULL,
pos_recorded_ms bigint NOT NULL,
predicate text NOT NULL,
predicate text NOT NULL,
prediction text,
prediction text,
prediction_observable text,
prediction_window_end bigint,
premise_fact_id uuid NOT NULL,
previous := OLD.targets;
previous text[];
proactive boolean DEFAULT false NOT NULL,
proactive boolean NOT NULL,
probe text,
process text,
profile_key text NOT NULL,
profile_key text NOT NULL,
projected_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
projection_rev integer DEFAULT 1 NOT NULL,
proof_from_ts bigint NOT NULL,
proof_to_ts bigint NOT NULL,
provenance jsonb DEFAULT '{}'::jsonb NOT NULL,
provenance jsonb DEFAULT '{}'::jsonb,
provenance text NOT NULL,
provider text NOT NULL,
provider text,
provider_model text,
public_key text NOT NULL,
purpose text NOT NULL,
quality jsonb NOT NULL,
queued_at timestamp with time zone DEFAULT now() CONSTRAINT graph_arrival_queued_at_not_null NOT NULL,
queued_at timestamp with time zone DEFAULT now() NOT NULL,
queued_ms bigint NOT NULL,
quoted_ts bigint,
r.id AS parent_id
r.title,
radius_m double precision NOT NULL,
radius_m double precision,
radius_m double precision,
radius_m double precision,
radius_m double precision,
raw_json text,
raw_json text,
raw_json text,
raw_json text,
reactions integer,
reactions integer,
reactions_ab integer,
reactions_ba integer,
read_id uuid,
read_id uuid,
read_sha256 text,
read_size bigint,
reading text NOT NULL,
reading_digest text NOT NULL,
reason text CONSTRAINT graph_refusal_reason_not_null NOT NULL,
reason text DEFAULT ''::text NOT NULL,
reason text DEFAULT ''::text NOT NULL,
reason text NOT NULL,
reason text NOT NULL,
reason text NOT NULL,
reason text NOT NULL,
reason text,
reason text,
reason text,
reason text,
reason text,
reason text,
reason text,
reason text,
reason text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning text,
reasoning_effort text NOT NULL,
rebuilt boolean DEFAULT false NOT NULL,
received_ms bigint NOT NULL,
received_ms bigint NOT NULL,
recheck_reason text,
recognition_score double precision DEFAULT 0 NOT NULL,
recognition_score double precision DEFAULT 0 NOT NULL,
recorded_at bigint NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() CONSTRAINT signal_recorded_at_not_null NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
recorded_at timestamp with time zone DEFAULT now() NOT NULL
recorded_at timestamp with time zone DEFAULT now() NOT NULL
recorded_at timestamp with time zone DEFAULT now() NOT NULL,
recorded_at timestamp with time zone DEFAULT now() NOT NULL,
recorded_at timestamp with time zone DEFAULT now() NOT NULL,
recorded_at timestamp with time zone NOT NULL,
recurrence text DEFAULT 'none'::text NOT NULL,
recurrence_count integer,
recurrence_interval integer DEFAULT 1 NOT NULL,
recurrence_tz text,
recurrence_until timestamp with time zone,
ref text CONSTRAINT signal_ref_not_null NOT NULL,
refusal jsonb,
refusal_detail text,
refusal_reason text,
registered boolean NOT NULL,
registered_at timestamp with time zone DEFAULT now() NOT NULL,
registrations jsonb,
rel text CONSTRAINT relation_rel_not_null NOT NULL,
rel text NOT NULL,
relation_id text,
relearn_after bigint,
reminder_id uuid,
reminder_id uuid,
removed integer DEFAULT 0 NOT NULL,
repeats jsonb,
replaced_by uuid,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replaces text,
replies integer,
replies_ab integer,
replies_ba integer,
reply_comment_id text,
reply_text text,
report_actor text,
report_digest text,
report_id uuid,
report_number bigint,
report_recorded_at timestamp with time zone,
reposts bigint,
request jsonb DEFAULT '{}'::jsonb NOT NULL,
request jsonb NOT NULL,
request_hash text NOT NULL,
request_id text NOT NULL,
request_id text NOT NULL,
request_id text NOT NULL,
requester_person_id text NOT NULL,
requester_person_id text NOT NULL,
requester_person_id text,
requirements jsonb DEFAULT '{}'::jsonb NOT NULL,
resolved_at timestamp with time zone DEFAULT now() NOT NULL,
resource_id uuid NOT NULL,
resource_id uuid,
resource_key text NOT NULL,
resource_kind text NOT NULL,
resource_kind text NOT NULL,
responded_at timestamp with time zone NOT NULL,
responders text[] DEFAULT '{}'::text[],
response text NOT NULL,
restored = graph_aggregate_revocation.restored OR excluded.restored;
restored = graph_aggregate_revocation.restored OR excluded.restored;
restored boolean NOT NULL
result jsonb DEFAULT '{}'::jsonb NOT NULL,
result jsonb DEFAULT '{}'::jsonb NOT NULL,
result jsonb,
result jsonb,
result_document_ids jsonb,
result_report text,
result_summary text,
result_url text,
results jsonb DEFAULT '[]'::jsonb NOT NULL,
retire_reason text,
retired boolean DEFAULT false NOT NULL,
retired boolean NOT NULL,
retired_at bigint,
retired_at timestamp with time zone
retired_at timestamp with time zone,
retired_by text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_code text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_config text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_identity text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_instruction text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_policy text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
rev_skill text,
review_time timestamp with time zone,
revised boolean DEFAULT false NOT NULL,
revision bigint DEFAULT '0'::bigint NOT NULL,
revision bigint DEFAULT '1'::bigint NOT NULL,
revision bigint DEFAULT '1'::bigint NOT NULL,
revision bigint DEFAULT '1'::bigint NOT NULL,
revision bigint DEFAULT '1'::bigint NOT NULL,
revision bigint NOT NULL,
revision bigint,
revision integer DEFAULT 0 NOT NULL,
revision integer DEFAULT 1 NOT NULL,
revision integer NOT NULL,
revision integer NOT NULL,
revision integer NOT NULL,
revision integer NOT NULL,
revision integer NOT NULL,
revision integer NOT NULL,
revision integer NOT NULL,
revision integer,
revision text CONSTRAINT graph_arrival_revision_not_null NOT NULL,
revision_id text,
revision_scope text,
revision_scope text,
revisit_at bigint,
revoked boolean DEFAULT false NOT NULL,
revoked_at = greatest(graph_aggregate_revocation.revoked_at,
revoked_at = greatest(graph_aggregate_revocation.revoked_at, excluded.revoked_at),
revoked_at = greatest(graph_aggregate_revocation.revoked_at, excluded.revoked_at),
revoked_at timestamp with time zone NOT NULL,
revoked_at timestamp with time zone,
role text CONSTRAINT relation_evidence_role_not_null NOT NULL,
role text DEFAULT ''::text NOT NULL,
role text DEFAULT 'target'::text NOT NULL,
room constant integer := 7900 - octet_length(head) - octet_length(tail) - 1;
room text CONSTRAINT graph_arrival_room_not_null NOT NULL,
room text NOT NULL,
room text,
room.id,
room_id uuid,
room_id uuid,
room_key text DEFAULT ''::text NOT NULL,
rooms jsonb,
rooms text[] NOT NULL,
row record;
row_key jsonb NOT NULL,
row_key text NOT NULL,
rows_query constant text := CASE TG_OP
run_at_ms bigint NOT NULL,
s.image)::text))
said_as text NOT NULL,
sample_count integer DEFAULT 0,
sample_count integer DEFAULT 0,
sample_count integer NOT NULL,
saved_at timestamp with time zone NOT NULL,
saved_by text NOT NULL,
saved_place_id text,
saved_place_id text,
saved_place_id text,
scope text DEFAULT ''::text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_id text NOT NULL,
scope_kind text NOT NULL,
scope_kind text NOT NULL,
scope_kind text NOT NULL,
scope_kind text NOT NULL,
sealed text,
sealed_data_key bytea NOT NULL,
sealed_value bytea NOT NULL,
seconds double precision,
seconds integer NOT NULL,
seen jsonb,
seen_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
seen_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
seen_at timestamp with time zone DEFAULT now() NOT NULL,
seen_at timestamp with time zone NOT NULL,
sender_id text NOT NULL,
sender_id text NOT NULL,
sender_id text NOT NULL,
sender_id text NOT NULL,
sender_name text,
sense text NOT NULL,
sense text NOT NULL,
sent constant text[] := nora_graph_notice_sent(p_kind);
sent_message_ids jsonb DEFAULT '[]'::jsonb NOT NULL,
sent_ts bigint NOT NULL,
seq bigint NOT NULL,
seq integer NOT NULL,
seq integer NOT NULL,
seq integer NOT NULL,
sequence jsonb,
sequence jsonb,
series_anchor_at timestamp with time zone,
series_id uuid,
served_model text,
served_model text,
service text NOT NULL,
service text NOT NULL,
service text NOT NULL,
service text NOT NULL,
service text NOT NULL,
service text NOT NULL,
service_instance_id uuid NOT NULL,
session_id bigint NOT NULL,
session_id bigint NOT NULL,
session_id bigint,
session_id bigint,
session_id bigint,
session_id bigint,
session_id text NOT NULL,
session_id uuid,
session_id uuid,
sessions jsonb NOT NULL
set_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
set_by text NOT NULL,
set_by text NOT NULL,
settings jsonb,
settled timestamp with time zone,
settled_at bigint,
settled_at timestamp with time zone,
settled_at timestamp with time zone,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text NOT NULL,
sha256 text,
shape text,
shortcode text NOT NULL,
side text NOT NULL,
silence_reason text,
situation jsonb NOT NULL,
size bigint DEFAULT '0'::bigint NOT NULL,
size bigint DEFAULT '0'::bigint NOT NULL,
size bigint NOT NULL,
size bigint,
size integer DEFAULT 0 NOT NULL,
size_bytes bigint NOT NULL,
size_bytes bigint NOT NULL,
skill_versions jsonb DEFAULT '{}'::jsonb NOT NULL,
slug text NOT NULL,
slug text NOT NULL,
slug text,
small_sha256 text,
snapshot jsonb DEFAULT '{}'::jsonb NOT NULL,
snapshot jsonb NOT NULL
snapshot jsonb NOT NULL,
song uuid NOT NULL,
sort text NOT NULL,
sort text,
sounds_from double precision NOT NULL,
sounds_to double precision NOT NULL,
source := 'messages';
source text DEFAULT 'fold'::text NOT NULL,
source text NOT NULL
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text NOT NULL,
source text;
source text;
source)
source, p_build
source, source, p_build
source_at timestamp with time zone NOT NULL,
source_conversation_id text NOT NULL,
source_digest text NOT NULL,
source_digest text NOT NULL,
source_excerpt text,
source_healthy boolean NOT NULL,
source_id text CONSTRAINT memory_work_item_source_id_not_null NOT NULL,
source_id text CONSTRAINT relation_evidence_source_id_not_null NOT NULL,
source_id text NOT NULL,
source_id text NOT NULL,
source_ids integer[] NOT NULL,
source_ids integer[] NOT NULL,
source_key text NOT NULL,
source_key text NOT NULL,
source_kind text CONSTRAINT memory_work_item_source_kind_not_null NOT NULL,
source_kind text CONSTRAINT platform_object_state_kind_not_null NOT NULL,
source_kind text CONSTRAINT platform_observation_kind_not_null NOT NULL,
source_kind text CONSTRAINT presence_derived_places_kind_not_null NOT NULL,
source_kind text CONSTRAINT relation_evidence_source_kind_not_null NOT NULL,
source_kind text CONSTRAINT social_item_kind_not_null NOT NULL,
source_medium text[] DEFAULT '{}'::text[] NOT NULL,
source_platform text NOT NULL,
source_position bigint,
source_position bigint,
source_read_revision text
source_ref_kind text,
source_ref_value text,
source_revision text,
source_revision text,
source_state jsonb,
source_state text CONSTRAINT social_item_state_state_not_null NOT NULL,
source_url text,
space.id,
space.unit_id AS parent_id
space_id uuid,
space_id uuid,
span text,
span_id text NOT NULL,
span_id text,
spans jsonb NOT NULL,
spans jsonb NOT NULL,
spec jsonb NOT NULL,
speed_kmh double precision,
spelled jsonb NOT NULL,
src_id text CONSTRAINT relation_src_id_not_null NOT NULL,
src_id text NOT NULL,
src_id text NOT NULL,
src_kind text CONSTRAINT relation_src_kind_not_null NOT NULL,
src_kind text NOT NULL,
stage text NOT NULL,
started_at bigint,
started_at timestamp with time zone DEFAULT now() NOT NULL,
started_at timestamp with time zone GENERATED ALWAYS AS (uuid_extract_timestamp(id)),
started_at timestamp with time zone NOT NULL,
started_at timestamp with time zone NOT NULL,
started_at timestamp with time zone,
started_at timestamp with time zone,
started_at timestamp with time zone,
started_at_ms bigint NOT NULL,
started_by text,
started_ts bigint NOT NULL,
started_ts bigint NOT NULL,
state jsonb NOT NULL,
state text CONSTRAINT entity_state_not_null1 NOT NULL,
state text DEFAULT 'active'::text NOT NULL,
state text DEFAULT 'asked'::text NOT NULL,
state text DEFAULT 'asked'::text NOT NULL,
state text DEFAULT 'bound'::text NOT NULL,
state text DEFAULT 'candidate'::text NOT NULL,
state text DEFAULT 'live'::text CONSTRAINT entity_state_not_null NOT NULL,
state text DEFAULT 'live'::text CONSTRAINT platform_object_state_state_not_null1 NOT NULL,
state text DEFAULT 'live'::text CONSTRAINT social_item_state_state_not_null1 NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'live'::text NOT NULL,
state text DEFAULT 'open'::text NOT NULL,
state text DEFAULT 'pending'::text CONSTRAINT memory_work_item_state_not_null NOT NULL,
state text DEFAULT 'pending'::text NOT NULL,
state text DEFAULT 'pending'::text NOT NULL,
state text DEFAULT 'pending'::text NOT NULL,
state text DEFAULT 'prepared'::text NOT NULL,
state text DEFAULT 'waiting'::text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text NOT NULL,
state text,
state text,
status      = CASE WHEN i.ended_at IS NULL THEN 'unknown' ELSE 'failure' END,
status text DEFAULT 'current'::text CONSTRAINT relation_status_not_null NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text NOT NULL,
status text,
status text,
status_code = CASE WHEN i.ended_at IS NULL THEN 'lost' ELSE 'restart' END,
status_code text,
stay_count integer,
stay_ms bigint,
stays jsonb,
steps jsonb DEFAULT '{}'::jsonb NOT NULL,
stimulates boolean NOT NULL,
stimulus_count integer CONSTRAINT cognition_wake_signal_count_not_null NOT NULL,
stimulus_id bigint NOT NULL,
stimulus_id bigint NOT NULL,
stimulus_id bigint NOT NULL,
stimulus_id bigint NOT NULL,
stimulus_id bigint,
stopped_at_detail jsonb DEFAULT '{}'::jsonb NOT NULL,
stream text NOT NULL,
stream_id text NOT NULL,
strength jsonb DEFAULT '{}'::jsonb NOT NULL,
stretches jsonb NOT NULL,
strike integer DEFAULT 0 NOT NULL,
strike integer NOT NULL,
strikes integer DEFAULT 0 NOT NULL,
strip_calls integer NOT NULL,
stripped_blocks integer NOT NULL,
subject text DEFAULT ''::text NOT NULL,
subject text NOT NULL,
subject text NOT NULL,
subject text NOT NULL,
subject text NOT NULL,
subject text NOT NULL,
subject text NOT NULL,
subject text NOT NULL,
subject text,
subject uuid NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text NOT NULL,
subject_id text,
subject_id text,
subject_ref text,
subject_rows jsonb NOT NULL,
summary text,
supersede_reason text,
supersede_source text,
superseded_at bigint,
superseded_at timestamp with time zone,
superseded_at timestamp with time zone,
superseded_by bigint,
superseded_by bigint,
superseded_by text,
superseded_by uuid,
supersedes text,
supersedes uuid,
support integer NOT NULL,
support_count integer NOT NULL,
support_count integer NOT NULL,
surface text NOT NULL,
surface_form text NOT NULL,
survivor_id uuid NOT NULL,
survivor_title text NOT NULL,
switched_at timestamp with time zone,
synthesized_at bigint NOT NULL
table_name text NOT NULL,
table_name text,
table_name text,
tag_id text NOT NULL,
tag_id text NOT NULL,
tag_id text NOT NULL,
tag_id text NOT NULL,
tag_id text NOT NULL,
tag_id text,
tag_id text,
tag_id text,
tagged text[] DEFAULT '{}'::text[] NOT NULL,
tags_sha256 text,
tail constant text := CASE p_kind WHEN 'access_changed'
taken_at timestamp with time zone NOT NULL,
taken_up_by text,
taken_up_by_id uuid,
takes_new_channels boolean DEFAULT false NOT NULL,
target := NEW.graph_id;
target text;
target text;
target_author_id text,
target_id text NOT NULL,
target_id text;
target_id text;
target_key text,
target_message_id bigint,
target_unit := CASE WHEN TG_OP = 'DELETE' THEN OLD.unit ELSE NEW.unit END;
target_unit := NEW.unit;
target_unit text;
target_unit text;
targets text[] NOT NULL,
task text NOT NULL,
task_id uuid NOT NULL,
task_sha256 text DEFAULT ''::text NOT NULL,
text = excluded.text, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
text = excluded.text, table_name = excluded.table_name, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
text text DEFAULT ''::text NOT NULL,
text text NOT NULL,
text text NOT NULL,
text text NOT NULL,
text text NOT NULL,
text text NOT NULL,
text text NOT NULL,
text text NOT NULL,
text_value text,
thread text DEFAULT ''::text NOT NULL,
thread text DEFAULT ''::text NOT NULL,
through_ms bigint DEFAULT 0 NOT NULL,
through_stimulus_id bigint CONSTRAINT cognition_wake_through_signal_id_not_null NOT NULL,
through_stimulus_id bigint NOT NULL,
time_quality text NOT NULL,
time_quality text NOT NULL,
title text DEFAULT ''::text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text NOT NULL,
title text,
title text,
told_by text,
tombstoned_at timestamp with time zone,
tool text NOT NULL,
tool_call jsonb NOT NULL
tool_input jsonb NOT NULL,
tool_name text NOT NULL,
tool_result jsonb NOT NULL,
tool_server text NOT NULL,
topic text NOT NULL,
topic text NOT NULL,
total_clips_count integer,
touched bigint;
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace text,
trace_id text NOT NULL,
trace_id text,
trace_id text,
trace_id text,
trace_id text,
trace_id text,
tracked integer DEFAULT 0 NOT NULL,
transcript jsonb NOT NULL,
transition text NOT NULL,
tried_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
tries integer DEFAULT 0 NOT NULL,
trigger jsonb,
trigger_id text NOT NULL,
trigger_room text,
trigger_rule text,
ts bigint NOT NULL,
ts bigint NOT NULL,
ts bigint NOT NULL,
ts bigint NOT NULL,
ts bigint NOT NULL,
ts bigint NOT NULL,
ts bigint NOT NULL,
turn_id bigint NOT NULL,
turned_off boolean DEFAULT false NOT NULL,
turned_on boolean NOT NULL,
type text NOT NULL,
type text NOT NULL,
u.id,
unavailable_inputs jsonb NOT NULL
uncertainty text NOT NULL,
unit text CONSTRAINT entity_unit_not_null NOT NULL,
unit text CONSTRAINT entity_unit_not_null1 NOT NULL,
unit text CONSTRAINT graph_arrival_unit_not_null NOT NULL,
unit text CONSTRAINT memory_work_item_unit_not_null NOT NULL,
unit text CONSTRAINT relation_unit_not_null NOT NULL,
unit text CONSTRAINT signal_unit_not_null NOT NULL,
unit text DEFAULT ''::text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text NOT NULL,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit text,
unit_id text DEFAULT ''::text NOT NULL,
unit_id uuid NOT NULL,
unit_id uuid NOT NULL,
unit_id uuid,
unit_key text,
units text[] DEFAULT '{}'::text[] NOT NULL,
units text[] NOT NULL,
units text[],
unnamed integer,
unplaced boolean DEFAULT false NOT NULL,
unplayable boolean DEFAULT false NOT NULL,
unprojected integer DEFAULT 0 NOT NULL,
unsupported text[] DEFAULT '{}'::text[] NOT NULL,
until timestamp with time zone NOT NULL,
until_ms bigint NOT NULL
updated_at bigint NOT NULL,
updated_at bigint NOT NULL,
updated_at bigint NOT NULL,
updated_at bigint NOT NULL,
updated_at timestamp with time zone DEFAULT now() CONSTRAINT memory_work_item_updated_at_not_null NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL
updated_at timestamp with time zone DEFAULT now() NOT NULL
updated_at timestamp with time zone DEFAULT now() NOT NULL
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone DEFAULT now() NOT NULL,
updated_at timestamp with time zone NOT NULL,
updated_at timestamp with time zone NOT NULL,
updated_at timestamp with time zone NOT NULL,
updated_ms bigint NOT NULL,
updated_ts bigint NOT NULL,
updated_ts bigint NOT NULL,
updated_ts bigint NOT NULL,
url text NOT NULL,
url text NOT NULL,
url text NOT NULL,
url text,
use text NOT NULL,
uuid_extract_timestamp(l.id))
valid_from bigint NOT NULL,
valid_from bigint,
valid_from timestamp with time zone NOT NULL,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from timestamp with time zone,
valid_from_ms bigint NOT NULL,
valid_from_ms bigint NOT NULL,
valid_from_ms bigint NOT NULL,
valid_from_ms bigint NOT NULL,
valid_from_ms bigint NOT NULL,
valid_to bigint,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to timestamp with time zone,
valid_to_ms bigint NOT NULL,
valid_to_ms bigint NOT NULL,
valid_to_ms bigint NOT NULL,
valid_to_ms bigint NOT NULL,
valid_to_ms bigint NOT NULL,
valid_until bigint,
value jsonb,
value text NOT NULL,
value text,
vector public.vector(128) NOT NULL,
venue_address text,
venue_address text,
venue_city text,
venue_city text,
venue_district text,
venue_district text,
venue_maps_url text,
venue_maps_url text,
venue_name text,
venue_name text,
venue_place_id text,
venue_place_id text,
venue_price_level text DEFAULT ''::text NOT NULL,
venue_price_level text DEFAULT ''::text NOT NULL,
venue_rating double precision,
venue_rating double precision,
venue_resolved_at timestamp with time zone,
venue_text text,
venue_text text,
verb text NOT NULL,
verdict text NOT NULL,
verdict text NOT NULL,
verdict text,
verdict_at bigint,
verdict_by text,
version integer NOT NULL,
version text NOT NULL,
version text NOT NULL,
version text NOT NULL,
version text,
version_id := nextval('row_history_id_seq');
version_id := nextval('row_history_id_seq');
version_id bigint;
version_num character varying(32) NOT NULL
via text DEFAULT 'task'::text NOT NULL,
visibility text NOT NULL,
visible := image IS NOT NULL
visible boolean;
voice_channel_id text NOT NULL,
volume double precision NOT NULL,
waiting_for_id uuid,
waiting_since timestamp with time zone,
waits integer DEFAULT 0 CONSTRAINT signal_waits_not_null NOT NULL,
waits integer DEFAULT 0 NOT NULL,
wake_id bigint NOT NULL,
wake_id bigint NOT NULL,
wake_id bigint NOT NULL,
wake_id bigint,
wake_ref text,
wanted text DEFAULT 'on'::text NOT NULL,
warrant_kind text DEFAULT 'source'::text NOT NULL,
watch_edge text NOT NULL,
weighed_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
why text NOT NULL,
why text NOT NULL,
width integer,
width integer,
window_end timestamp with time zone,
window_fix_ids integer[] DEFAULT '{}'::integer[] NOT NULL,
wire_state text NOT NULL,
with_persons text[] DEFAULT '{}'::text[],
witness_id text,
woken_by jsonb,
work text NOT NULL,
work_id text NOT NULL,
working_set jsonb DEFAULT '[]'::jsonb NOT NULL,
working_set jsonb DEFAULT '[]'::jsonb NOT NULL,
would_have_said text NOT NULL,
writer text DEFAULT 'PresenceStore'::text NOT NULL,
writer text DEFAULT 'SqlActStore'::text NOT NULL,
writer text DEFAULT 'SqlActStore'::text NOT NULL,
writer text DEFAULT 'SqlActStore'::text NOT NULL,
writer text DEFAULT 'SqlActStore'::text NOT NULL,
writer text DEFAULT 'SqlActivityStore'::text NOT NULL,
writer text DEFAULT 'SqlActivityStore'::text NOT NULL,
writer text DEFAULT 'SqlActivityStore'::text NOT NULL,
writer text DEFAULT 'SqlClaimSupport'::text NOT NULL,
writer text DEFAULT 'SqlComputerEventStore'::text NOT NULL,
writer text DEFAULT 'SqlExchanges'::text NOT NULL,
writer text DEFAULT 'SqlFetchedPageStore'::text NOT NULL,
writer text DEFAULT 'SqlIntentionVerification'::text NOT NULL,
writer text DEFAULT 'SqlLessonTally'::text NOT NULL,
writer text DEFAULT 'SqlMemoryIntake'::text NOT NULL,
writer text DEFAULT 'SqlMemoryIntake'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlMobilityStore'::text NOT NULL,
writer text DEFAULT 'SqlObservationStore'::text NOT NULL,
writer text DEFAULT 'SqlObservationStore'::text NOT NULL,
writer text DEFAULT 'SqlRecordStore'::text NOT NULL,
writer text DEFAULT 'SqlRecordStore'::text NOT NULL,
writer text DEFAULT 'SqlRecordStore'::text NOT NULL,
writer text DEFAULT 'SqlRecordStore'::text NOT NULL,
writer text DEFAULT 'SqlRecordStore'::text NOT NULL,
writer text DEFAULT 'SqlRollupStore'::text NOT NULL,
writer text DEFAULT 'SqlRollupStore'::text NOT NULL,
writer text DEFAULT 'SqlRollupStore'::text NOT NULL,
writer text DEFAULT 'SqlRollupStore'::text NOT NULL,
writer text DEFAULT 'SqlRollupStore'::text NOT NULL,
writer text DEFAULT 'SqlSocialStreamStore'::text NOT NULL,
writer text DEFAULT 'SqlSocialStreamStore'::text NOT NULL,
writer text DEFAULT 'SqlSocialStreamStore'::text NOT NULL,
writer text DEFAULT 'SqlSocialStreamStore'::text NOT NULL,
writer text DEFAULT 'SqlThreadStops'::text NOT NULL,
writer text DEFAULT 'SqlToolCallLogStore'::text NOT NULL,
writer text DEFAULT 'SqlWatchResults'::text NOT NULL,
writer text NOT NULL,
writer text NOT NULL,
writer text NOT NULL,
writer text NOT NULL,
writer text NOT NULL,
written_at bigint NOT NULL,
written_at bigint NOT NULL,
written_at bigint NOT NULL,
written_at bigint NOT NULL,
written_at bigint NOT NULL,
written_at bigint NOT NULL,
written_at bigint NOT NULL,
written_at timestamp with time zone NOT NULL,
written_by text CONSTRAINT relation_written_by_not_null NOT NULL,
written_by text DEFAULT 'tag'::text NOT NULL,
written_by text DEFAULT SESSION_USER NOT NULL,
written_by text DEFAULT SESSION_USER NOT NULL,
written_by text DEFAULT SESSION_USER NOT NULL,
written_by text NOT NULL,
written_by_session text NOT NULL,
|| ' would bypass row_history; delete the rows (they are kept as history) '
|| 'or SET LOCAL nora.row_history = ''off'' deliberately';
