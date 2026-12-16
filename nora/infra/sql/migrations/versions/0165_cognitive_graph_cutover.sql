-- Ordered upgrade SQL from the graph chain on top of the resource registry.
-- No intermediate schema is visible. Build indexes transactionally so a failure
-- rolls the entire cutover back, including history capture and name changes.
SET LOCAL lock_timeout = '750ms';
SET LOCAL max_parallel_maintenance_workers = 0;

-- The Cognitive Graph's tables; the generic memory-graph stores go legacy_*.
ALTER TABLE "entity" RENAME TO "legacy_entity";
ALTER TABLE "relation" RENAME TO "legacy_relation";
ALTER TABLE "relation_evidence" RENAME TO "legacy_relation_evidence";
ALTER TABLE "memory_work_item" RENAME TO "legacy_memory_work_item";
ALTER TABLE "graph_refusal" RENAME TO "legacy_graph_refusal";
ALTER TABLE "graph_arrival" RENAME TO "legacy_graph_arrival";
UPDATE row_history SET table_name = 'legacy_' || table_name WHERE table_name IN ('entity', 'relation', 'relation_evidence', 'memory_work_item', 'graph_arrival');
CREATE TABLE registry (
	id TEXT NOT NULL,
	unit TEXT NOT NULL,
	kind TEXT NOT NULL,
	state TEXT DEFAULT 'live' NOT NULL,
	registered_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	content_hash TEXT,
	tombstoned_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_registry PRIMARY KEY (id, unit),
	CONSTRAINT uq_registry_id_unit_kind UNIQUE (id, unit, kind),
	CONSTRAINT ck_registry_kind CHECK (kind IN ('entity', 'item', 'aggregate', 'claim', 'intention', 'edge')),
	CONSTRAINT ck_registry_state CHECK (state IN ('live', 'tombstoned')),
	CONSTRAINT ck_registry_tombstone_hash CHECK (state <> 'tombstoned' OR content_hash IS NOT NULL),
	CONSTRAINT ck_registry_tombstone_at CHECK ((state = 'tombstoned') = (tombstoned_at IS NOT NULL))
);
CREATE TABLE entity (
	id TEXT NOT NULL,
	kind TEXT NOT NULL,
	basis TEXT NOT NULL,
	reasoning TEXT,
	confidence TEXT,
	unit TEXT NOT NULL,
	origin_room TEXT,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
	exposure TEXT NOT NULL,
	writer TEXT NOT NULL,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	occurred_at TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	replaces TEXT,
	state TEXT NOT NULL,
	name TEXT,
	aliases TEXT[],
	pointer_kind TEXT,
	pointer_ref TEXT,
	CONSTRAINT pk_entity PRIMARY KEY (id, unit),
	CONSTRAINT ck_entity_kind CHECK (kind = 'entity'),
	CONSTRAINT ck_entity_basis CHECK (basis IN ('computed', 'inferred')),
	CONSTRAINT ck_entity_state CHECK (state IN ('admitted', 'merged', 'retired', 'tombstoned')),
	CONSTRAINT ck_entity_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
	CONSTRAINT ck_entity_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_entity_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_entity_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
	CONSTRAINT fk_entity_registry FOREIGN KEY(id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_entity_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_entity_replaces UNIQUE (replaces),
	CONSTRAINT ck_entity_name CHECK (state = 'tombstoned' OR name IS NOT NULL),
	CONSTRAINT ck_entity_pointer_kind CHECK (pointer_kind IS NULL OR pointer_kind IN ('identity', 'room', 'unit', 'nora')),
	CONSTRAINT ck_entity_pointer_pair CHECK ((pointer_kind IS NULL) = (pointer_ref IS NULL)),
	CONSTRAINT ck_entity_pointer_basis CHECK (pointer_kind IS NULL OR basis = 'computed')
);
CREATE TABLE claim (
	id TEXT NOT NULL,
	kind TEXT NOT NULL,
	basis TEXT NOT NULL,
	reasoning TEXT,
	confidence TEXT,
	unit TEXT NOT NULL,
	origin_room TEXT,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
	exposure TEXT NOT NULL,
	writer TEXT NOT NULL,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	occurred_at TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	replaces TEXT,
	state TEXT NOT NULL,
	part TEXT NOT NULL,
	content JSONB,
	prediction TEXT,
	window_end TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_claim PRIMARY KEY (id, unit),
	CONSTRAINT ck_claim_kind CHECK (kind = 'claim'),
	CONSTRAINT ck_claim_basis CHECK (basis IN ('inferred')),
	CONSTRAINT ck_claim_state CHECK (state IN ('live', 'superseded', 'hidden', 'awaiting_weighing', 'retired', 'tombstoned')),
	CONSTRAINT ck_claim_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
	CONSTRAINT ck_claim_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_claim_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_claim_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
	CONSTRAINT fk_claim_registry FOREIGN KEY(id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_claim_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_claim_replaces UNIQUE (replaces),
	CONSTRAINT ck_claim_part CHECK (part IN ('fact', 'trait', 'guess')),
	CONSTRAINT ck_claim_content CHECK (state = 'tombstoned' OR content IS NOT NULL),
	CONSTRAINT ck_claim_guess CHECK (state = 'tombstoned' OR part <> 'guess' OR (prediction IS NOT NULL AND window_end IS NOT NULL)),
	CONSTRAINT ck_claim_non_guess CHECK (part = 'guess' OR (prediction IS NULL AND window_end IS NULL))
);
CREATE TABLE intention (
	id TEXT NOT NULL,
	kind TEXT NOT NULL,
	basis TEXT NOT NULL,
	reasoning TEXT,
	confidence TEXT,
	unit TEXT NOT NULL,
	origin_room TEXT,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
	exposure TEXT NOT NULL,
	writer TEXT NOT NULL,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	occurred_at TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	replaces TEXT,
	state TEXT NOT NULL,
	owner TEXT NOT NULL,
	owed_to TEXT NOT NULL,
	form TEXT NOT NULL,
	done_when_form TEXT,
	done_when JSONB,
	holds_while_form TEXT,
	holds_while JSONB,
	drop_when_form TEXT,
	drop_when JSONB,
	deadline TIMESTAMP WITH TIME ZONE,
	review_time TIMESTAMP WITH TIME ZONE,
	delivery_mode TEXT NOT NULL,
	trigger JSONB,
	ending TEXT,
	ended_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_intention PRIMARY KEY (id, unit),
	CONSTRAINT ck_intention_kind CHECK (kind = 'intention'),
	CONSTRAINT ck_intention_basis CHECK (basis IN ('committed')),
	CONSTRAINT ck_intention_state CHECK (state IN ('open', 'ended', 'superseded', 'tombstoned')),
	CONSTRAINT ck_intention_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
	CONSTRAINT ck_intention_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_intention_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_intention_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
	CONSTRAINT fk_intention_registry FOREIGN KEY(id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_intention_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_intention_replaces UNIQUE (replaces),
	CONSTRAINT ck_intention_form CHECK (form IN ('achieve', 'maintain')),
	CONSTRAINT ck_intention_done_when_form CHECK (done_when_form IS NULL OR done_when_form IN ('act_event', 'identity_event', 'predicate', 'untyped')),
	CONSTRAINT ck_intention_holds_while_form CHECK (holds_while_form IS NULL OR holds_while_form IN ('act_event', 'identity_event', 'predicate', 'deadline', 'untyped')),
	CONSTRAINT ck_intention_drop_when_form CHECK (drop_when_form IS NULL OR drop_when_form IN ('act_event', 'identity_event', 'predicate', 'deadline', 'untyped')),
	CONSTRAINT ck_intention_form_pair CHECK (state = 'tombstoned' OR (form = 'achieve') = (done_when_form IS NOT NULL)),
	CONSTRAINT ck_intention_condition_pair CHECK (state = 'tombstoned' OR (done_when_form IS NULL) <> (holds_while_form IS NULL)),
	CONSTRAINT ck_intention_done_pair CHECK ((done_when_form IS NULL) = (done_when IS NULL)),
	CONSTRAINT ck_intention_holds_pair CHECK ((holds_while_form IS NULL) = (holds_while IS NULL)),
	CONSTRAINT ck_intention_drop_pair CHECK ((drop_when_form IS NULL) = (drop_when IS NULL)),
	CONSTRAINT ck_intention_untyped_deadline CHECK (state = 'tombstoned' OR done_when_form <> 'untyped' OR deadline IS NOT NULL),
	CONSTRAINT ck_intention_untyped_drop CHECK (state = 'tombstoned' OR holds_while_form <> 'untyped' OR (drop_when_form IS NOT NULL AND drop_when_form = 'deadline')),
	CONSTRAINT ck_intention_delivery_mode CHECK (delivery_mode IN ('choose_moment', 'when_it_comes_up')),
	CONSTRAINT ck_intention_trigger CHECK (state = 'tombstoned' OR (delivery_mode = 'choose_moment') = (trigger IS NOT NULL)),
	CONSTRAINT ck_intention_achieve_ending CHECK (form <> 'achieve' OR ending IS NULL OR ending IN ('achieved', 'dropped', 'leaked', 'unknown')),
	CONSTRAINT ck_intention_maintain_ending CHECK (form <> 'maintain' OR ending IS NULL OR ending IN ('ceased', 'dropped')),
	CONSTRAINT ck_intention_ended_pair CHECK ((ending IS NULL) = (ended_at IS NULL)),
	CONSTRAINT ck_intention_ended CHECK (state = 'tombstoned' OR (state = 'ended') = (ending IS NOT NULL AND ended_at IS NOT NULL))
);
CREATE TABLE edge (
	id TEXT NOT NULL,
	kind TEXT NOT NULL,
	basis TEXT NOT NULL,
	reasoning TEXT,
	confidence TEXT,
	unit TEXT NOT NULL,
	origin_room TEXT,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
	exposure TEXT NOT NULL,
	writer TEXT NOT NULL,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	occurred_at TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	replaces TEXT,
	state TEXT NOT NULL,
	type TEXT NOT NULL,
	src_id TEXT NOT NULL,
	dst_id TEXT NOT NULL,
	CONSTRAINT pk_edge PRIMARY KEY (id, unit),
	CONSTRAINT ck_edge_kind CHECK (kind = 'edge'),
	CONSTRAINT ck_edge_basis CHECK (basis IN ('observed', 'computed', 'inferred', 'committed')),
	CONSTRAINT ck_edge_state CHECK (state IN ('live', 'superseded', 'retired', 'tombstoned')),
	CONSTRAINT ck_edge_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
	CONSTRAINT ck_edge_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_edge_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_edge_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
	CONSTRAINT fk_edge_registry FOREIGN KEY(id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_edge_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_edge_replaces UNIQUE (replaces),
	CONSTRAINT ck_edge_type CHECK (type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches', 'closed_by', 'interested_in')),
	CONSTRAINT fk_edge_src FOREIGN KEY(src_id, unit) REFERENCES registry (id, unit),
	CONSTRAINT fk_edge_dst FOREIGN KEY(dst_id, unit) REFERENCES registry (id, unit)
);
CREATE INDEX idx_edge_src ON edge (src_id, type);
CREATE INDEX idx_edge_dst ON edge (dst_id, type);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON registry FOR EACH ROW EXECUTE FUNCTION nora_row_history('id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON registry FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON entity FOR EACH ROW EXECUTE FUNCTION nora_row_history('id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON entity FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON claim FOR EACH ROW EXECUTE FUNCTION nora_row_history('id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON claim FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON intention FOR EACH ROW EXECUTE FUNCTION nora_row_history('id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON intention FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON edge FOR EACH ROW EXECUTE FUNCTION nora_row_history('id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON edge FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Add graph registration planes to observation and aggregate tables.
ALTER TABLE platform_object_state RENAME kind TO source_kind;
UPDATE row_history SET image = (image - 'kind') || jsonb_build_object(CAST('source_kind' AS text), image -> 'kind') WHERE table_name = 'platform_object_state' AND jsonb_exists(image, 'kind');
ALTER TABLE platform_object_state RENAME state TO source_state;
UPDATE row_history SET image = (image - 'state') || jsonb_build_object(CAST('source_state' AS text), image -> 'state') WHERE table_name = 'platform_object_state' AND jsonb_exists(image, 'state');
ALTER TABLE platform_observation RENAME kind TO source_kind;
UPDATE row_history SET image = (image - 'kind') || jsonb_build_object(CAST('source_kind' AS text), image -> 'kind') WHERE table_name = 'platform_observation' AND jsonb_exists(image, 'kind');
ALTER TABLE presence_corridors RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'presence_corridors' AND jsonb_exists(image, 'lineage');
ALTER TABLE presence_derived_places RENAME kind TO source_kind;
UPDATE row_history SET image = (image - 'kind') || jsonb_build_object(CAST('source_kind' AS text), image -> 'kind') WHERE table_name = 'presence_derived_places' AND jsonb_exists(image, 'kind');
ALTER TABLE presence_derived_places RENAME confidence TO place_confidence;
UPDATE row_history SET image = (image - 'confidence') || jsonb_build_object(CAST('place_confidence' AS text), image -> 'confidence') WHERE table_name = 'presence_derived_places' AND jsonb_exists(image, 'confidence');
ALTER TABLE presence_derived_places RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'presence_derived_places' AND jsonb_exists(image, 'lineage');
ALTER TABLE presence_occupancy RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'presence_occupancy' AND jsonb_exists(image, 'lineage');
ALTER TABLE presence_place_rhythm RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'presence_place_rhythm' AND jsonb_exists(image, 'lineage');
ALTER TABLE presence_stays RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'presence_stays' AND jsonb_exists(image, 'lineage');
ALTER TABLE presence_trips RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'presence_trips' AND jsonb_exists(image, 'lineage');
ALTER TABLE rollup_colocation RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'rollup_colocation' AND jsonb_exists(image, 'lineage');
ALTER TABLE rollup_daybook RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'rollup_daybook' AND jsonb_exists(image, 'lineage');
ALTER TABLE rollup_outing RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'rollup_outing' AND jsonb_exists(image, 'lineage');
ALTER TABLE rollup_response RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'rollup_response' AND jsonb_exists(image, 'lineage');
ALTER TABLE rollup_tie RENAME lineage TO build_lineage;
UPDATE row_history SET image = (image - 'lineage') || jsonb_build_object(CAST('build_lineage' AS text), image -> 'lineage') WHERE table_name = 'rollup_tie' AND jsonb_exists(image, 'lineage');
ALTER TABLE social_item RENAME kind TO source_kind;
UPDATE row_history SET image = (image - 'kind') || jsonb_build_object(CAST('source_kind' AS text), image -> 'kind') WHERE table_name = 'social_item' AND jsonb_exists(image, 'kind');
ALTER TABLE social_item_state RENAME state TO source_state;
UPDATE row_history SET image = (image - 'state') || jsonb_build_object(CAST('source_state' AS text), image -> 'state') WHERE table_name = 'social_item_state' AND jsonb_exists(image, 'state');
ALTER TABLE messages ADD COLUMN graph_id TEXT;
ALTER TABLE messages ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE messages ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE messages ADD COLUMN reasoning TEXT;
ALTER TABLE messages ADD COLUMN confidence TEXT;
ALTER TABLE messages ADD COLUMN unit TEXT;
ALTER TABLE messages ADD COLUMN origin_room TEXT;
ALTER TABLE messages ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE messages ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE messages ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE messages ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE messages ADD COLUMN writer TEXT DEFAULT 'SqlRecordStore' NOT NULL;
ALTER TABLE messages ADD COLUMN occasion TEXT;
ALTER TABLE messages ADD COLUMN pass TEXT;
ALTER TABLE messages ADD COLUMN trace TEXT;
ALTER TABLE messages ADD COLUMN model TEXT;
ALTER TABLE messages ADD COLUMN rev_code TEXT;
ALTER TABLE messages ADD COLUMN rev_instruction TEXT;
ALTER TABLE messages ADD COLUMN rev_skill TEXT;
ALTER TABLE messages ADD COLUMN rev_config TEXT;
ALTER TABLE messages ADD COLUMN rev_identity TEXT;
ALTER TABLE messages ADD COLUMN rev_policy TEXT;
ALTER TABLE messages ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE messages ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE messages ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE messages ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE messages ADD COLUMN replaces TEXT;
ALTER TABLE messages ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_basis CHECK (basis = 'observed');
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_kind CHECK (kind = 'item');
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE messages ADD CONSTRAINT fk_messages_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE messages ADD CONSTRAINT fk_messages_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE messages ADD CONSTRAINT uq_messages_graph_replaces UNIQUE (replaces);
ALTER TABLE message_edit ADD COLUMN graph_id TEXT;
ALTER TABLE message_edit ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE message_edit ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE message_edit ADD COLUMN reasoning TEXT;
ALTER TABLE message_edit ADD COLUMN confidence TEXT;
ALTER TABLE message_edit ADD COLUMN unit TEXT;
ALTER TABLE message_edit ADD COLUMN origin_room TEXT;
ALTER TABLE message_edit ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE message_edit ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE message_edit ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE message_edit ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE message_edit ADD COLUMN writer TEXT DEFAULT 'SqlRecordStore' NOT NULL;
ALTER TABLE message_edit ADD COLUMN occasion TEXT;
ALTER TABLE message_edit ADD COLUMN pass TEXT;
ALTER TABLE message_edit ADD COLUMN trace TEXT;
ALTER TABLE message_edit ADD COLUMN model TEXT;
ALTER TABLE message_edit ADD COLUMN rev_code TEXT;
ALTER TABLE message_edit ADD COLUMN rev_instruction TEXT;
ALTER TABLE message_edit ADD COLUMN rev_skill TEXT;
ALTER TABLE message_edit ADD COLUMN rev_config TEXT;
ALTER TABLE message_edit ADD COLUMN rev_identity TEXT;
ALTER TABLE message_edit ADD COLUMN rev_policy TEXT;
ALTER TABLE message_edit ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_edit ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE message_edit ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_edit ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_edit ADD COLUMN replaces TEXT;
ALTER TABLE message_edit ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_basis CHECK (basis = 'observed');
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_kind CHECK (kind = 'item');
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE message_edit ADD CONSTRAINT fk_message_edit_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE message_edit ADD CONSTRAINT fk_message_edit_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE message_edit ADD CONSTRAINT uq_message_edit_graph_replaces UNIQUE (replaces);
ALTER TABLE message_reaction ADD COLUMN graph_id TEXT;
ALTER TABLE message_reaction ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE message_reaction ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE message_reaction ADD COLUMN reasoning TEXT;
ALTER TABLE message_reaction ADD COLUMN confidence TEXT;
ALTER TABLE message_reaction ADD COLUMN unit TEXT;
ALTER TABLE message_reaction ADD COLUMN origin_room TEXT;
ALTER TABLE message_reaction ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE message_reaction ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE message_reaction ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE message_reaction ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE message_reaction ADD COLUMN writer TEXT DEFAULT 'SqlRecordStore' NOT NULL;
ALTER TABLE message_reaction ADD COLUMN occasion TEXT;
ALTER TABLE message_reaction ADD COLUMN pass TEXT;
ALTER TABLE message_reaction ADD COLUMN trace TEXT;
ALTER TABLE message_reaction ADD COLUMN model TEXT;
ALTER TABLE message_reaction ADD COLUMN rev_code TEXT;
ALTER TABLE message_reaction ADD COLUMN rev_instruction TEXT;
ALTER TABLE message_reaction ADD COLUMN rev_skill TEXT;
ALTER TABLE message_reaction ADD COLUMN rev_config TEXT;
ALTER TABLE message_reaction ADD COLUMN rev_identity TEXT;
ALTER TABLE message_reaction ADD COLUMN rev_policy TEXT;
ALTER TABLE message_reaction ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_reaction ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE message_reaction ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_reaction ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_reaction ADD COLUMN replaces TEXT;
ALTER TABLE message_reaction ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_basis CHECK (basis = 'observed');
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_kind CHECK (kind = 'item');
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE message_reaction ADD CONSTRAINT fk_message_reaction_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE message_reaction ADD CONSTRAINT fk_message_reaction_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE message_reaction ADD CONSTRAINT uq_message_reaction_graph_replaces UNIQUE (replaces);
ALTER TABLE message_delete ADD COLUMN graph_id TEXT;
ALTER TABLE message_delete ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE message_delete ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE message_delete ADD COLUMN reasoning TEXT;
ALTER TABLE message_delete ADD COLUMN confidence TEXT;
ALTER TABLE message_delete ADD COLUMN unit TEXT;
ALTER TABLE message_delete ADD COLUMN origin_room TEXT;
ALTER TABLE message_delete ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE message_delete ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE message_delete ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE message_delete ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE message_delete ADD COLUMN writer TEXT DEFAULT 'SqlRecordStore' NOT NULL;
ALTER TABLE message_delete ADD COLUMN occasion TEXT;
ALTER TABLE message_delete ADD COLUMN pass TEXT;
ALTER TABLE message_delete ADD COLUMN trace TEXT;
ALTER TABLE message_delete ADD COLUMN model TEXT;
ALTER TABLE message_delete ADD COLUMN rev_code TEXT;
ALTER TABLE message_delete ADD COLUMN rev_instruction TEXT;
ALTER TABLE message_delete ADD COLUMN rev_skill TEXT;
ALTER TABLE message_delete ADD COLUMN rev_config TEXT;
ALTER TABLE message_delete ADD COLUMN rev_identity TEXT;
ALTER TABLE message_delete ADD COLUMN rev_policy TEXT;
ALTER TABLE message_delete ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_delete ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE message_delete ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_delete ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE message_delete ADD COLUMN replaces TEXT;
ALTER TABLE message_delete ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_basis CHECK (basis = 'observed');
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_kind CHECK (kind = 'item');
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE message_delete ADD CONSTRAINT fk_message_delete_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE message_delete ADD CONSTRAINT fk_message_delete_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE message_delete ADD CONSTRAINT uq_message_delete_graph_replaces UNIQUE (replaces);
ALTER TABLE fetched_pages ADD COLUMN graph_id TEXT;
ALTER TABLE fetched_pages ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN reasoning TEXT;
ALTER TABLE fetched_pages ADD COLUMN confidence TEXT;
ALTER TABLE fetched_pages ADD COLUMN unit TEXT;
ALTER TABLE fetched_pages ADD COLUMN origin_room TEXT;
ALTER TABLE fetched_pages ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN writer TEXT DEFAULT 'SqlFetchedPageStore' NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN occasion TEXT;
ALTER TABLE fetched_pages ADD COLUMN pass TEXT;
ALTER TABLE fetched_pages ADD COLUMN trace TEXT;
ALTER TABLE fetched_pages ADD COLUMN model TEXT;
ALTER TABLE fetched_pages ADD COLUMN rev_code TEXT;
ALTER TABLE fetched_pages ADD COLUMN rev_instruction TEXT;
ALTER TABLE fetched_pages ADD COLUMN rev_skill TEXT;
ALTER TABLE fetched_pages ADD COLUMN rev_config TEXT;
ALTER TABLE fetched_pages ADD COLUMN rev_identity TEXT;
ALTER TABLE fetched_pages ADD COLUMN rev_policy TEXT;
ALTER TABLE fetched_pages ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE fetched_pages ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE fetched_pages ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE fetched_pages ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE fetched_pages ADD COLUMN replaces TEXT;
ALTER TABLE fetched_pages ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_basis CHECK (basis = 'observed');
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_kind CHECK (kind = 'item');
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE fetched_pages ADD CONSTRAINT fk_fetched_pages_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE fetched_pages ADD CONSTRAINT fk_fetched_pages_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE fetched_pages ADD CONSTRAINT uq_fetched_pages_graph_replaces UNIQUE (replaces);
ALTER TABLE social_item ADD COLUMN graph_id TEXT;
ALTER TABLE social_item ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE social_item ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE social_item ADD COLUMN reasoning TEXT;
ALTER TABLE social_item ADD COLUMN confidence TEXT;
ALTER TABLE social_item ADD COLUMN unit TEXT;
ALTER TABLE social_item ADD COLUMN origin_room TEXT;
ALTER TABLE social_item ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_item ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_item ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE social_item ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE social_item ADD COLUMN writer TEXT DEFAULT 'SqlSocialStreamStore' NOT NULL;
ALTER TABLE social_item ADD COLUMN occasion TEXT;
ALTER TABLE social_item ADD COLUMN pass TEXT;
ALTER TABLE social_item ADD COLUMN trace TEXT;
ALTER TABLE social_item ADD COLUMN model TEXT;
ALTER TABLE social_item ADD COLUMN rev_code TEXT;
ALTER TABLE social_item ADD COLUMN rev_instruction TEXT;
ALTER TABLE social_item ADD COLUMN rev_skill TEXT;
ALTER TABLE social_item ADD COLUMN rev_config TEXT;
ALTER TABLE social_item ADD COLUMN rev_identity TEXT;
ALTER TABLE social_item ADD COLUMN rev_policy TEXT;
ALTER TABLE social_item ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE social_item ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item ADD COLUMN replaces TEXT;
ALTER TABLE social_item ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_basis CHECK (basis = 'observed');
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_kind CHECK (kind = 'item');
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE social_item ADD CONSTRAINT fk_social_item_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_item ADD CONSTRAINT fk_social_item_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_item ADD CONSTRAINT uq_social_item_graph_replaces UNIQUE (replaces);
ALTER TABLE social_item_count ADD COLUMN graph_id TEXT;
ALTER TABLE social_item_count ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE social_item_count ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE social_item_count ADD COLUMN reasoning TEXT;
ALTER TABLE social_item_count ADD COLUMN confidence TEXT;
ALTER TABLE social_item_count ADD COLUMN unit TEXT;
ALTER TABLE social_item_count ADD COLUMN origin_room TEXT;
ALTER TABLE social_item_count ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_item_count ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_item_count ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE social_item_count ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE social_item_count ADD COLUMN writer TEXT DEFAULT 'SqlSocialStreamStore' NOT NULL;
ALTER TABLE social_item_count ADD COLUMN occasion TEXT;
ALTER TABLE social_item_count ADD COLUMN pass TEXT;
ALTER TABLE social_item_count ADD COLUMN trace TEXT;
ALTER TABLE social_item_count ADD COLUMN model TEXT;
ALTER TABLE social_item_count ADD COLUMN rev_code TEXT;
ALTER TABLE social_item_count ADD COLUMN rev_instruction TEXT;
ALTER TABLE social_item_count ADD COLUMN rev_skill TEXT;
ALTER TABLE social_item_count ADD COLUMN rev_config TEXT;
ALTER TABLE social_item_count ADD COLUMN rev_identity TEXT;
ALTER TABLE social_item_count ADD COLUMN rev_policy TEXT;
ALTER TABLE social_item_count ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item_count ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE social_item_count ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item_count ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item_count ADD COLUMN replaces TEXT;
ALTER TABLE social_item_count ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_basis CHECK (basis = 'observed');
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_kind CHECK (kind = 'item');
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE social_item_count ADD CONSTRAINT fk_social_item_count_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_item_count ADD CONSTRAINT fk_social_item_count_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_item_count ADD CONSTRAINT uq_social_item_count_graph_replaces UNIQUE (replaces);
ALTER TABLE social_item_state ADD COLUMN graph_id TEXT;
ALTER TABLE social_item_state ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE social_item_state ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE social_item_state ADD COLUMN reasoning TEXT;
ALTER TABLE social_item_state ADD COLUMN confidence TEXT;
ALTER TABLE social_item_state ADD COLUMN unit TEXT;
ALTER TABLE social_item_state ADD COLUMN origin_room TEXT;
ALTER TABLE social_item_state ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_item_state ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_item_state ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE social_item_state ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE social_item_state ADD COLUMN writer TEXT DEFAULT 'SqlSocialStreamStore' NOT NULL;
ALTER TABLE social_item_state ADD COLUMN occasion TEXT;
ALTER TABLE social_item_state ADD COLUMN pass TEXT;
ALTER TABLE social_item_state ADD COLUMN trace TEXT;
ALTER TABLE social_item_state ADD COLUMN model TEXT;
ALTER TABLE social_item_state ADD COLUMN rev_code TEXT;
ALTER TABLE social_item_state ADD COLUMN rev_instruction TEXT;
ALTER TABLE social_item_state ADD COLUMN rev_skill TEXT;
ALTER TABLE social_item_state ADD COLUMN rev_config TEXT;
ALTER TABLE social_item_state ADD COLUMN rev_identity TEXT;
ALTER TABLE social_item_state ADD COLUMN rev_policy TEXT;
ALTER TABLE social_item_state ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item_state ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE social_item_state ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item_state ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_item_state ADD COLUMN replaces TEXT;
ALTER TABLE social_item_state ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_basis CHECK (basis = 'observed');
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_kind CHECK (kind = 'item');
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE social_item_state ADD CONSTRAINT fk_social_item_state_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_item_state ADD CONSTRAINT fk_social_item_state_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_item_state ADD CONSTRAINT uq_social_item_state_graph_replaces UNIQUE (replaces);
ALTER TABLE social_poll ADD COLUMN graph_id TEXT;
ALTER TABLE social_poll ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE social_poll ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE social_poll ADD COLUMN reasoning TEXT;
ALTER TABLE social_poll ADD COLUMN confidence TEXT;
ALTER TABLE social_poll ADD COLUMN unit TEXT;
ALTER TABLE social_poll ADD COLUMN origin_room TEXT;
ALTER TABLE social_poll ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_poll ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE social_poll ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE social_poll ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE social_poll ADD COLUMN writer TEXT DEFAULT 'SqlSocialStreamStore' NOT NULL;
ALTER TABLE social_poll ADD COLUMN occasion TEXT;
ALTER TABLE social_poll ADD COLUMN pass TEXT;
ALTER TABLE social_poll ADD COLUMN trace TEXT;
ALTER TABLE social_poll ADD COLUMN model TEXT;
ALTER TABLE social_poll ADD COLUMN rev_code TEXT;
ALTER TABLE social_poll ADD COLUMN rev_instruction TEXT;
ALTER TABLE social_poll ADD COLUMN rev_skill TEXT;
ALTER TABLE social_poll ADD COLUMN rev_config TEXT;
ALTER TABLE social_poll ADD COLUMN rev_identity TEXT;
ALTER TABLE social_poll ADD COLUMN rev_policy TEXT;
ALTER TABLE social_poll ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_poll ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE social_poll ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_poll ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE social_poll ADD COLUMN replaces TEXT;
ALTER TABLE social_poll ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_basis CHECK (basis = 'observed');
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_kind CHECK (kind = 'item');
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE social_poll ADD CONSTRAINT fk_social_poll_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_poll ADD CONSTRAINT fk_social_poll_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE social_poll ADD CONSTRAINT uq_social_poll_graph_replaces UNIQUE (replaces);
ALTER TABLE platform_observation ADD COLUMN graph_id TEXT;
ALTER TABLE platform_observation ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE platform_observation ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE platform_observation ADD COLUMN reasoning TEXT;
ALTER TABLE platform_observation ADD COLUMN confidence TEXT;
ALTER TABLE platform_observation ADD COLUMN unit TEXT;
ALTER TABLE platform_observation ADD COLUMN origin_room TEXT;
ALTER TABLE platform_observation ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE platform_observation ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE platform_observation ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE platform_observation ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE platform_observation ADD COLUMN writer TEXT DEFAULT 'SqlObservationStore' NOT NULL;
ALTER TABLE platform_observation ADD COLUMN occasion TEXT;
ALTER TABLE platform_observation ADD COLUMN pass TEXT;
ALTER TABLE platform_observation ADD COLUMN trace TEXT;
ALTER TABLE platform_observation ADD COLUMN model TEXT;
ALTER TABLE platform_observation ADD COLUMN rev_code TEXT;
ALTER TABLE platform_observation ADD COLUMN rev_instruction TEXT;
ALTER TABLE platform_observation ADD COLUMN rev_skill TEXT;
ALTER TABLE platform_observation ADD COLUMN rev_config TEXT;
ALTER TABLE platform_observation ADD COLUMN rev_identity TEXT;
ALTER TABLE platform_observation ADD COLUMN rev_policy TEXT;
ALTER TABLE platform_observation ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE platform_observation ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE platform_observation ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE platform_observation ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE platform_observation ADD COLUMN replaces TEXT;
ALTER TABLE platform_observation ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_basis CHECK (basis = 'observed');
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_kind CHECK (kind = 'item');
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE platform_observation ADD CONSTRAINT fk_platform_observation_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE platform_observation ADD CONSTRAINT fk_platform_observation_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE platform_observation ADD CONSTRAINT uq_platform_observation_graph_replaces UNIQUE (replaces);
ALTER TABLE source_health ADD COLUMN graph_id TEXT;
ALTER TABLE source_health ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL;
ALTER TABLE source_health ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL;
ALTER TABLE source_health ADD COLUMN reasoning TEXT;
ALTER TABLE source_health ADD COLUMN confidence TEXT;
ALTER TABLE source_health ADD COLUMN unit TEXT;
ALTER TABLE source_health ADD COLUMN origin_room TEXT;
ALTER TABLE source_health ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE source_health ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE source_health ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE source_health ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE source_health ADD COLUMN writer TEXT DEFAULT 'SqlSourceHealthLog' NOT NULL;
ALTER TABLE source_health ADD COLUMN occasion TEXT;
ALTER TABLE source_health ADD COLUMN pass TEXT;
ALTER TABLE source_health ADD COLUMN trace TEXT;
ALTER TABLE source_health ADD COLUMN model TEXT;
ALTER TABLE source_health ADD COLUMN rev_code TEXT;
ALTER TABLE source_health ADD COLUMN rev_instruction TEXT;
ALTER TABLE source_health ADD COLUMN rev_skill TEXT;
ALTER TABLE source_health ADD COLUMN rev_config TEXT;
ALTER TABLE source_health ADD COLUMN rev_identity TEXT;
ALTER TABLE source_health ADD COLUMN rev_policy TEXT;
ALTER TABLE source_health ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE source_health ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE source_health ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE source_health ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE source_health ADD COLUMN replaces TEXT;
ALTER TABLE source_health ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_basis CHECK (basis = 'observed');
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_kind CHECK (kind = 'item');
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE source_health ADD CONSTRAINT fk_source_health_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE source_health ADD CONSTRAINT fk_source_health_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE source_health ADD CONSTRAINT uq_source_health_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_stays ADD COLUMN graph_id TEXT;
ALTER TABLE presence_stays ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_stays ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_stays ADD COLUMN reasoning TEXT;
ALTER TABLE presence_stays ADD COLUMN confidence TEXT;
ALTER TABLE presence_stays ADD COLUMN unit TEXT;
ALTER TABLE presence_stays ADD COLUMN origin_room TEXT;
ALTER TABLE presence_stays ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_stays ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_stays ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_stays ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_stays ADD COLUMN writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL;
ALTER TABLE presence_stays ADD COLUMN occasion TEXT;
ALTER TABLE presence_stays ADD COLUMN pass TEXT;
ALTER TABLE presence_stays ADD COLUMN trace TEXT;
ALTER TABLE presence_stays ADD COLUMN model TEXT;
ALTER TABLE presence_stays ADD COLUMN rev_code TEXT;
ALTER TABLE presence_stays ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_stays ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_stays ADD COLUMN rev_config TEXT;
ALTER TABLE presence_stays ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_stays ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_stays ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_stays ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_stays ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_stays ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_stays ADD COLUMN replaces TEXT;
ALTER TABLE presence_stays ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_stays ADD CONSTRAINT fk_presence_stays_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_stays ADD CONSTRAINT fk_presence_stays_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_stays ADD CONSTRAINT uq_presence_stays_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_trips ADD COLUMN graph_id TEXT;
ALTER TABLE presence_trips ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_trips ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_trips ADD COLUMN reasoning TEXT;
ALTER TABLE presence_trips ADD COLUMN confidence TEXT;
ALTER TABLE presence_trips ADD COLUMN unit TEXT;
ALTER TABLE presence_trips ADD COLUMN origin_room TEXT;
ALTER TABLE presence_trips ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_trips ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_trips ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_trips ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_trips ADD COLUMN writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL;
ALTER TABLE presence_trips ADD COLUMN occasion TEXT;
ALTER TABLE presence_trips ADD COLUMN pass TEXT;
ALTER TABLE presence_trips ADD COLUMN trace TEXT;
ALTER TABLE presence_trips ADD COLUMN model TEXT;
ALTER TABLE presence_trips ADD COLUMN rev_code TEXT;
ALTER TABLE presence_trips ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_trips ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_trips ADD COLUMN rev_config TEXT;
ALTER TABLE presence_trips ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_trips ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_trips ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_trips ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_trips ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_trips ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_trips ADD COLUMN replaces TEXT;
ALTER TABLE presence_trips ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_trips ADD CONSTRAINT fk_presence_trips_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_trips ADD CONSTRAINT fk_presence_trips_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_trips ADD CONSTRAINT uq_presence_trips_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_derived_places ADD COLUMN graph_id TEXT;
ALTER TABLE presence_derived_places ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN reasoning TEXT;
ALTER TABLE presence_derived_places ADD COLUMN confidence TEXT;
ALTER TABLE presence_derived_places ADD COLUMN unit TEXT;
ALTER TABLE presence_derived_places ADD COLUMN origin_room TEXT;
ALTER TABLE presence_derived_places ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN occasion TEXT;
ALTER TABLE presence_derived_places ADD COLUMN pass TEXT;
ALTER TABLE presence_derived_places ADD COLUMN trace TEXT;
ALTER TABLE presence_derived_places ADD COLUMN model TEXT;
ALTER TABLE presence_derived_places ADD COLUMN rev_code TEXT;
ALTER TABLE presence_derived_places ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_derived_places ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_derived_places ADD COLUMN rev_config TEXT;
ALTER TABLE presence_derived_places ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_derived_places ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_derived_places ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_derived_places ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_derived_places ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_derived_places ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_derived_places ADD COLUMN replaces TEXT;
ALTER TABLE presence_derived_places ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_derived_places ADD CONSTRAINT fk_presence_derived_places_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_derived_places ADD CONSTRAINT fk_presence_derived_places_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_derived_places ADD CONSTRAINT uq_presence_derived_places_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_occupancy ADD COLUMN graph_id TEXT;
ALTER TABLE presence_occupancy ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN reasoning TEXT;
ALTER TABLE presence_occupancy ADD COLUMN confidence TEXT;
ALTER TABLE presence_occupancy ADD COLUMN unit TEXT;
ALTER TABLE presence_occupancy ADD COLUMN origin_room TEXT;
ALTER TABLE presence_occupancy ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN occasion TEXT;
ALTER TABLE presence_occupancy ADD COLUMN pass TEXT;
ALTER TABLE presence_occupancy ADD COLUMN trace TEXT;
ALTER TABLE presence_occupancy ADD COLUMN model TEXT;
ALTER TABLE presence_occupancy ADD COLUMN rev_code TEXT;
ALTER TABLE presence_occupancy ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_occupancy ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_occupancy ADD COLUMN rev_config TEXT;
ALTER TABLE presence_occupancy ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_occupancy ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_occupancy ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_occupancy ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_occupancy ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_occupancy ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_occupancy ADD COLUMN replaces TEXT;
ALTER TABLE presence_occupancy ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_occupancy ADD CONSTRAINT fk_presence_occupancy_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_occupancy ADD CONSTRAINT fk_presence_occupancy_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_occupancy ADD CONSTRAINT uq_presence_occupancy_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_place_rhythm ADD COLUMN graph_id TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN reasoning TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN confidence TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN unit TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN origin_room TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN occasion TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN pass TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN trace TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN model TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN rev_code TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN rev_config TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_place_rhythm ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_place_rhythm ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_place_rhythm ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_place_rhythm ADD COLUMN replaces TEXT;
ALTER TABLE presence_place_rhythm ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_place_rhythm ADD CONSTRAINT fk_presence_place_rhythm_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_place_rhythm ADD CONSTRAINT fk_presence_place_rhythm_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_place_rhythm ADD CONSTRAINT uq_presence_place_rhythm_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_corridors ADD COLUMN graph_id TEXT;
ALTER TABLE presence_corridors ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN reasoning TEXT;
ALTER TABLE presence_corridors ADD COLUMN confidence TEXT;
ALTER TABLE presence_corridors ADD COLUMN unit TEXT;
ALTER TABLE presence_corridors ADD COLUMN origin_room TEXT;
ALTER TABLE presence_corridors ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN occasion TEXT;
ALTER TABLE presence_corridors ADD COLUMN pass TEXT;
ALTER TABLE presence_corridors ADD COLUMN trace TEXT;
ALTER TABLE presence_corridors ADD COLUMN model TEXT;
ALTER TABLE presence_corridors ADD COLUMN rev_code TEXT;
ALTER TABLE presence_corridors ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_corridors ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_corridors ADD COLUMN rev_config TEXT;
ALTER TABLE presence_corridors ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_corridors ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_corridors ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_corridors ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_corridors ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_corridors ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_corridors ADD COLUMN replaces TEXT;
ALTER TABLE presence_corridors ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_corridors ADD CONSTRAINT fk_presence_corridors_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_corridors ADD CONSTRAINT fk_presence_corridors_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_corridors ADD CONSTRAINT uq_presence_corridors_graph_replaces UNIQUE (replaces);
ALTER TABLE rollup_colocation ADD COLUMN graph_id TEXT;
ALTER TABLE rollup_colocation ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN reasoning TEXT;
ALTER TABLE rollup_colocation ADD COLUMN confidence TEXT;
ALTER TABLE rollup_colocation ADD COLUMN origin_room TEXT;
ALTER TABLE rollup_colocation ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN writer TEXT DEFAULT 'SqlRollupStore' NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN occasion TEXT;
ALTER TABLE rollup_colocation ADD COLUMN pass TEXT;
ALTER TABLE rollup_colocation ADD COLUMN trace TEXT;
ALTER TABLE rollup_colocation ADD COLUMN model TEXT;
ALTER TABLE rollup_colocation ADD COLUMN rev_code TEXT;
ALTER TABLE rollup_colocation ADD COLUMN rev_instruction TEXT;
ALTER TABLE rollup_colocation ADD COLUMN rev_skill TEXT;
ALTER TABLE rollup_colocation ADD COLUMN rev_config TEXT;
ALTER TABLE rollup_colocation ADD COLUMN rev_identity TEXT;
ALTER TABLE rollup_colocation ADD COLUMN rev_policy TEXT;
ALTER TABLE rollup_colocation ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_colocation ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE rollup_colocation ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_colocation ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_colocation ADD COLUMN replaces TEXT;
ALTER TABLE rollup_colocation ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_basis CHECK (basis = 'computed');
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE rollup_colocation ADD CONSTRAINT fk_rollup_colocation_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_colocation ADD CONSTRAINT fk_rollup_colocation_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_colocation ADD CONSTRAINT uq_rollup_colocation_graph_replaces UNIQUE (replaces);
ALTER TABLE rollup_outing ADD COLUMN graph_id TEXT;
ALTER TABLE rollup_outing ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN reasoning TEXT;
ALTER TABLE rollup_outing ADD COLUMN confidence TEXT;
ALTER TABLE rollup_outing ADD COLUMN origin_room TEXT;
ALTER TABLE rollup_outing ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN writer TEXT DEFAULT 'SqlRollupStore' NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN occasion TEXT;
ALTER TABLE rollup_outing ADD COLUMN pass TEXT;
ALTER TABLE rollup_outing ADD COLUMN trace TEXT;
ALTER TABLE rollup_outing ADD COLUMN model TEXT;
ALTER TABLE rollup_outing ADD COLUMN rev_code TEXT;
ALTER TABLE rollup_outing ADD COLUMN rev_instruction TEXT;
ALTER TABLE rollup_outing ADD COLUMN rev_skill TEXT;
ALTER TABLE rollup_outing ADD COLUMN rev_config TEXT;
ALTER TABLE rollup_outing ADD COLUMN rev_identity TEXT;
ALTER TABLE rollup_outing ADD COLUMN rev_policy TEXT;
ALTER TABLE rollup_outing ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_outing ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE rollup_outing ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_outing ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_outing ADD COLUMN replaces TEXT;
ALTER TABLE rollup_outing ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_basis CHECK (basis = 'computed');
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE rollup_outing ADD CONSTRAINT fk_rollup_outing_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_outing ADD CONSTRAINT fk_rollup_outing_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_outing ADD CONSTRAINT uq_rollup_outing_graph_replaces UNIQUE (replaces);
ALTER TABLE rollup_response ADD COLUMN graph_id TEXT;
ALTER TABLE rollup_response ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE rollup_response ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE rollup_response ADD COLUMN reasoning TEXT;
ALTER TABLE rollup_response ADD COLUMN confidence TEXT;
ALTER TABLE rollup_response ADD COLUMN origin_room TEXT;
ALTER TABLE rollup_response ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_response ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_response ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE rollup_response ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE rollup_response ADD COLUMN writer TEXT DEFAULT 'SqlRollupStore' NOT NULL;
ALTER TABLE rollup_response ADD COLUMN occasion TEXT;
ALTER TABLE rollup_response ADD COLUMN pass TEXT;
ALTER TABLE rollup_response ADD COLUMN trace TEXT;
ALTER TABLE rollup_response ADD COLUMN model TEXT;
ALTER TABLE rollup_response ADD COLUMN rev_code TEXT;
ALTER TABLE rollup_response ADD COLUMN rev_instruction TEXT;
ALTER TABLE rollup_response ADD COLUMN rev_skill TEXT;
ALTER TABLE rollup_response ADD COLUMN rev_config TEXT;
ALTER TABLE rollup_response ADD COLUMN rev_identity TEXT;
ALTER TABLE rollup_response ADD COLUMN rev_policy TEXT;
ALTER TABLE rollup_response ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_response ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE rollup_response ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_response ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_response ADD COLUMN replaces TEXT;
ALTER TABLE rollup_response ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_basis CHECK (basis = 'computed');
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE rollup_response ADD CONSTRAINT fk_rollup_response_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_response ADD CONSTRAINT fk_rollup_response_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_response ADD CONSTRAINT uq_rollup_response_graph_replaces UNIQUE (replaces);
ALTER TABLE rollup_tie ADD COLUMN graph_id TEXT;
ALTER TABLE rollup_tie ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN reasoning TEXT;
ALTER TABLE rollup_tie ADD COLUMN confidence TEXT;
ALTER TABLE rollup_tie ADD COLUMN origin_room TEXT;
ALTER TABLE rollup_tie ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN writer TEXT DEFAULT 'SqlRollupStore' NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN occasion TEXT;
ALTER TABLE rollup_tie ADD COLUMN pass TEXT;
ALTER TABLE rollup_tie ADD COLUMN trace TEXT;
ALTER TABLE rollup_tie ADD COLUMN model TEXT;
ALTER TABLE rollup_tie ADD COLUMN rev_code TEXT;
ALTER TABLE rollup_tie ADD COLUMN rev_instruction TEXT;
ALTER TABLE rollup_tie ADD COLUMN rev_skill TEXT;
ALTER TABLE rollup_tie ADD COLUMN rev_config TEXT;
ALTER TABLE rollup_tie ADD COLUMN rev_identity TEXT;
ALTER TABLE rollup_tie ADD COLUMN rev_policy TEXT;
ALTER TABLE rollup_tie ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_tie ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE rollup_tie ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_tie ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_tie ADD COLUMN replaces TEXT;
ALTER TABLE rollup_tie ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_basis CHECK (basis = 'computed');
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE rollup_tie ADD CONSTRAINT fk_rollup_tie_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_tie ADD CONSTRAINT fk_rollup_tie_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_tie ADD CONSTRAINT uq_rollup_tie_graph_replaces UNIQUE (replaces);
ALTER TABLE rollup_daybook ADD COLUMN graph_id TEXT;
ALTER TABLE rollup_daybook ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN reasoning TEXT;
ALTER TABLE rollup_daybook ADD COLUMN confidence TEXT;
ALTER TABLE rollup_daybook ADD COLUMN origin_room TEXT;
ALTER TABLE rollup_daybook ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN writer TEXT DEFAULT 'SqlRollupStore' NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN occasion TEXT;
ALTER TABLE rollup_daybook ADD COLUMN pass TEXT;
ALTER TABLE rollup_daybook ADD COLUMN trace TEXT;
ALTER TABLE rollup_daybook ADD COLUMN model TEXT;
ALTER TABLE rollup_daybook ADD COLUMN rev_code TEXT;
ALTER TABLE rollup_daybook ADD COLUMN rev_instruction TEXT;
ALTER TABLE rollup_daybook ADD COLUMN rev_skill TEXT;
ALTER TABLE rollup_daybook ADD COLUMN rev_config TEXT;
ALTER TABLE rollup_daybook ADD COLUMN rev_identity TEXT;
ALTER TABLE rollup_daybook ADD COLUMN rev_policy TEXT;
ALTER TABLE rollup_daybook ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_daybook ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE rollup_daybook ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_daybook ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE rollup_daybook ADD COLUMN replaces TEXT;
ALTER TABLE rollup_daybook ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_basis CHECK (basis = 'computed');
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE rollup_daybook ADD CONSTRAINT fk_rollup_daybook_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_daybook ADD CONSTRAINT fk_rollup_daybook_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE rollup_daybook ADD CONSTRAINT uq_rollup_daybook_graph_replaces UNIQUE (replaces);
ALTER TABLE presence_places ADD COLUMN graph_id TEXT;
ALTER TABLE presence_places ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE presence_places ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE presence_places ADD COLUMN reasoning TEXT;
ALTER TABLE presence_places ADD COLUMN confidence TEXT;
ALTER TABLE presence_places ADD COLUMN unit TEXT;
ALTER TABLE presence_places ADD COLUMN origin_room TEXT;
ALTER TABLE presence_places ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_places ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE presence_places ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE presence_places ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL;
ALTER TABLE presence_places ADD COLUMN writer TEXT DEFAULT 'PresenceStore' NOT NULL;
ALTER TABLE presence_places ADD COLUMN occasion TEXT;
ALTER TABLE presence_places ADD COLUMN pass TEXT;
ALTER TABLE presence_places ADD COLUMN trace TEXT;
ALTER TABLE presence_places ADD COLUMN model TEXT;
ALTER TABLE presence_places ADD COLUMN rev_code TEXT;
ALTER TABLE presence_places ADD COLUMN rev_instruction TEXT;
ALTER TABLE presence_places ADD COLUMN rev_skill TEXT;
ALTER TABLE presence_places ADD COLUMN rev_config TEXT;
ALTER TABLE presence_places ADD COLUMN rev_identity TEXT;
ALTER TABLE presence_places ADD COLUMN rev_policy TEXT;
ALTER TABLE presence_places ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_places ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE presence_places ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_places ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE presence_places ADD COLUMN replaces TEXT;
ALTER TABLE presence_places ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_basis CHECK (basis = 'computed');
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE presence_places ADD CONSTRAINT fk_presence_places_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_places ADD CONSTRAINT fk_presence_places_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE presence_places ADD CONSTRAINT uq_presence_places_graph_replaces UNIQUE (replaces);
ALTER TABLE platform_object_state ADD COLUMN graph_id TEXT;
ALTER TABLE platform_object_state ADD COLUMN kind TEXT DEFAULT 'aggregate' NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN basis TEXT DEFAULT 'computed' NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN reasoning TEXT;
ALTER TABLE platform_object_state ADD COLUMN confidence TEXT;
ALTER TABLE platform_object_state ADD COLUMN unit TEXT;
ALTER TABLE platform_object_state ADD COLUMN origin_room TEXT;
ALTER TABLE platform_object_state ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN exposure TEXT DEFAULT 'external' NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN writer TEXT DEFAULT 'SqlObservationStore' NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN occasion TEXT;
ALTER TABLE platform_object_state ADD COLUMN pass TEXT;
ALTER TABLE platform_object_state ADD COLUMN trace TEXT;
ALTER TABLE platform_object_state ADD COLUMN model TEXT;
ALTER TABLE platform_object_state ADD COLUMN rev_code TEXT;
ALTER TABLE platform_object_state ADD COLUMN rev_instruction TEXT;
ALTER TABLE platform_object_state ADD COLUMN rev_skill TEXT;
ALTER TABLE platform_object_state ADD COLUMN rev_config TEXT;
ALTER TABLE platform_object_state ADD COLUMN rev_identity TEXT;
ALTER TABLE platform_object_state ADD COLUMN rev_policy TEXT;
ALTER TABLE platform_object_state ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE platform_object_state ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL;
ALTER TABLE platform_object_state ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE platform_object_state ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
ALTER TABLE platform_object_state ADD COLUMN replaces TEXT;
ALTER TABLE platform_object_state ADD COLUMN state TEXT DEFAULT 'live' NOT NULL;
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_basis CHECK (basis = 'computed');
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high'));
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'));
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL));
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_kind CHECK (kind = 'aggregate');
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced'));
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_state CHECK (state IN ('live', 'tombstoned'));
ALTER TABLE platform_object_state ADD CONSTRAINT fk_platform_object_state_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE platform_object_state ADD CONSTRAINT fk_platform_object_state_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind);
ALTER TABLE platform_object_state ADD CONSTRAINT uq_platform_object_state_graph_replaces UNIQUE (replaces);

-- Deduplicate a social observation independently within each observing unit.
DROP INDEX uq_social_item_key;
CREATE UNIQUE INDEX uq_social_item_key ON social_item (network, item_id, unit) NULLS NOT DISTINCT;

-- Store one saved-place head per observing unit, preserving its old history.
ALTER TABLE platform_object_state DROP CONSTRAINT uq_platform_object_state_object;
ALTER TABLE platform_object_state ADD CONSTRAINT uq_platform_object_state_object UNIQUE NULLS NOT DISTINCT (platform, account_key, conversation_id, thread, source_kind, object_ref, unit);
ALTER TABLE presence_places DROP CONSTRAINT presence_places_pkey;
ALTER TABLE presence_places ADD CONSTRAINT uq_presence_places_unit UNIQUE NULLS NOT DISTINCT (circle_id, place_id, unit);
UPDATE row_history
           SET row_key = row_key || '{"unit": null}'::jsonb
           WHERE table_name = 'presence_places' AND NOT jsonb_exists(row_key, 'unit');
DROP TRIGGER nora_row_history ON presence_places;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON presence_places FOR EACH ROW EXECUTE FUNCTION nora_row_history('circle_id', 'place_id', 'unit');
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'fetched_pages', jsonb_build_object('conversation_id', x.conversation_id, 'url', x.url), 'backfill', to_jsonb(x), x.fetched_at FROM "fetched_pages" x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON "fetched_pages" FOR EACH ROW EXECUTE FUNCTION nora_row_history('conversation_id', 'url');
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'social_item', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.recorded_at FROM "social_item" x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON "social_item" FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'social_item_count', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.recorded_at FROM "social_item_count" x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON "social_item_count" FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'social_item_state', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.recorded_at FROM "social_item_state" x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON "social_item_state" FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'social_poll', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.recorded_at FROM "social_poll" x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON "social_poll" FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'source_health', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.recorded_at FROM "source_health" x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON "source_health" FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
ALTER TABLE presence_places ALTER COLUMN name DROP NOT NULL;
ALTER TABLE presence_places ALTER COLUMN lat DROP NOT NULL;
ALTER TABLE presence_places ALTER COLUMN lng DROP NOT NULL;
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_tombstone_content CHECK (state = 'tombstoned' OR (name IS NOT NULL AND lat IS NOT NULL AND lng IS NOT NULL));
ALTER TABLE fetched_pages ALTER COLUMN blob_key DROP NOT NULL;
ALTER TABLE fetched_pages ALTER COLUMN provenance DROP NOT NULL;
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_tombstone_content CHECK (state = 'tombstoned' OR (blob_key IS NOT NULL AND provenance IS NOT NULL));
ALTER TABLE platform_object_state ALTER COLUMN source_state DROP NOT NULL;
ALTER TABLE platform_object_state ALTER COLUMN coverage DROP NOT NULL;
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_tombstone_content CHECK (state = 'tombstoned' OR (source_state IS NOT NULL AND coverage IS NOT NULL));
ALTER TABLE platform_observation ALTER COLUMN payload DROP NOT NULL;
ALTER TABLE platform_observation ALTER COLUMN coverage DROP NOT NULL;
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_tombstone_content CHECK (state = 'tombstoned' OR (payload IS NOT NULL AND coverage IS NOT NULL));
ALTER TABLE presence_corridors ALTER COLUMN sequence DROP NOT NULL;
ALTER TABLE presence_corridors ALTER COLUMN sample_count DROP NOT NULL;
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_tombstone_content CHECK (state = 'tombstoned' OR (sequence IS NOT NULL AND sample_count IS NOT NULL));
ALTER TABLE presence_derived_places ALTER COLUMN lat DROP NOT NULL;
ALTER TABLE presence_derived_places ALTER COLUMN lng DROP NOT NULL;
ALTER TABLE presence_derived_places ALTER COLUMN radius_m DROP NOT NULL;
ALTER TABLE presence_derived_places ALTER COLUMN place_confidence DROP NOT NULL;
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_tombstone_content CHECK (state = 'tombstoned' OR (lat IS NOT NULL AND lng IS NOT NULL AND radius_m IS NOT NULL AND place_confidence IS NOT NULL));
ALTER TABLE presence_occupancy ALTER COLUMN dwell_ms DROP NOT NULL;
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_tombstone_content CHECK (state = 'tombstoned' OR (dwell_ms IS NOT NULL));
ALTER TABLE presence_place_rhythm ALTER COLUMN sample_count DROP NOT NULL;
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_tombstone_content CHECK (state = 'tombstoned' OR (sample_count IS NOT NULL));
ALTER TABLE presence_stays ALTER COLUMN lat DROP NOT NULL;
ALTER TABLE presence_stays ALTER COLUMN lng DROP NOT NULL;
ALTER TABLE presence_stays ALTER COLUMN radius_m DROP NOT NULL;
ALTER TABLE presence_stays ALTER COLUMN fix_count DROP NOT NULL;
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_tombstone_content CHECK (state = 'tombstoned' OR (lat IS NOT NULL AND lng IS NOT NULL AND radius_m IS NOT NULL AND fix_count IS NOT NULL));
ALTER TABLE presence_trips ALTER COLUMN distance_m DROP NOT NULL;
ALTER TABLE presence_trips ALTER COLUMN avg_speed_kmh DROP NOT NULL;
ALTER TABLE presence_trips ALTER COLUMN fix_count DROP NOT NULL;
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_tombstone_content CHECK (state = 'tombstoned' OR (distance_m IS NOT NULL AND avg_speed_kmh IS NOT NULL AND fix_count IS NOT NULL));
ALTER TABLE rollup_colocation ALTER COLUMN lat DROP NOT NULL;
ALTER TABLE rollup_colocation ALTER COLUMN lng DROP NOT NULL;
ALTER TABLE rollup_colocation ALTER COLUMN radius_m DROP NOT NULL;
ALTER TABLE rollup_colocation ALTER COLUMN at_home_of DROP NOT NULL;
ALTER TABLE rollup_colocation ALTER COLUMN homes_unknown DROP NOT NULL;
ALTER TABLE rollup_colocation ALTER COLUMN stay_count DROP NOT NULL;
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_tombstone_content CHECK (state = 'tombstoned' OR (lat IS NOT NULL AND lng IS NOT NULL AND radius_m IS NOT NULL AND at_home_of IS NOT NULL AND homes_unknown IS NOT NULL AND stay_count IS NOT NULL));
ALTER TABLE rollup_daybook ALTER COLUMN stays DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN stay_ms DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN home_ms DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN colocation_ms DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN with_persons DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN outings DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN rooms DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN messages DROP NOT NULL;
ALTER TABLE rollup_daybook ALTER COLUMN reactions DROP NOT NULL;
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_tombstone_content CHECK (state = 'tombstoned' OR (stays IS NOT NULL AND stay_ms IS NOT NULL AND home_ms IS NOT NULL AND colocation_ms IS NOT NULL AND with_persons IS NOT NULL AND outings IS NOT NULL AND rooms IS NOT NULL AND messages IS NOT NULL AND reactions IS NOT NULL));
ALTER TABLE rollup_outing ALTER COLUMN lat DROP NOT NULL;
ALTER TABLE rollup_outing ALTER COLUMN lng DROP NOT NULL;
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_tombstone_content CHECK (state = 'tombstoned' OR (lat IS NOT NULL AND lng IS NOT NULL));
ALTER TABLE rollup_response ALTER COLUMN replies DROP NOT NULL;
ALTER TABLE rollup_response ALTER COLUMN reactions DROP NOT NULL;
ALTER TABLE rollup_response ALTER COLUMN edits DROP NOT NULL;
ALTER TABLE rollup_response ALTER COLUMN follows DROP NOT NULL;
ALTER TABLE rollup_response ALTER COLUMN responders DROP NOT NULL;
ALTER TABLE rollup_response ALTER COLUMN named_persons DROP NOT NULL;
ALTER TABLE rollup_response ALTER COLUMN outcome DROP NOT NULL;
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_tombstone_content CHECK (state = 'tombstoned' OR (replies IS NOT NULL AND reactions IS NOT NULL AND edits IS NOT NULL AND follows IS NOT NULL AND responders IS NOT NULL AND named_persons IS NOT NULL AND outcome IS NOT NULL));
ALTER TABLE rollup_tie ALTER COLUMN replies_ab DROP NOT NULL;
ALTER TABLE rollup_tie ALTER COLUMN replies_ba DROP NOT NULL;
ALTER TABLE rollup_tie ALTER COLUMN mentions_ab DROP NOT NULL;
ALTER TABLE rollup_tie ALTER COLUMN mentions_ba DROP NOT NULL;
ALTER TABLE rollup_tie ALTER COLUMN reactions_ab DROP NOT NULL;
ALTER TABLE rollup_tie ALTER COLUMN reactions_ba DROP NOT NULL;
ALTER TABLE rollup_tie ALTER COLUMN colocation_ms DROP NOT NULL;
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_tombstone_content CHECK (state = 'tombstoned' OR (replies_ab IS NOT NULL AND replies_ba IS NOT NULL AND mentions_ab IS NOT NULL AND mentions_ba IS NOT NULL AND reactions_ab IS NOT NULL AND reactions_ba IS NOT NULL AND colocation_ms IS NOT NULL));
ALTER TABLE source_health ALTER COLUMN detail DROP NOT NULL;
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_tombstone_content CHECK (state = 'tombstoned' OR (detail IS NOT NULL));

-- Declare the inferred entity merge edge.
ALTER TABLE edge DROP CONSTRAINT ck_edge_type;
ALTER TABLE edge ADD CONSTRAINT ck_edge_type CHECK (type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches', 'closed_by', 'interested_in', 'merged_into'));

-- Register acts, their observed outcomes and executor logs as items.
CREATE TABLE nora_act (
            id TEXT NOT NULL,
            executor TEXT NOT NULL,
            trigger_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            act_kind TEXT NOT NULL,
            destination TEXT NOT NULL,
            authority_identity TEXT,
            authority_intention TEXT,
            guarantee TEXT NOT NULL,
            idempotency_key TEXT,
            graph_id TEXT,
            kind TEXT DEFAULT 'item' NOT NULL,
            basis TEXT DEFAULT 'observed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlActStore' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_nora_act_ordinal CHECK (ordinal >= 0),
            CONSTRAINT ck_nora_act_act_kind CHECK (act_kind IN ('delivery', 'effect', 'delegation')),
            CONSTRAINT ck_nora_act_guarantee CHECK (guarantee IN ('idempotent_effect', 'read_back', 'unknown')),
            CONSTRAINT ck_nora_act_key CHECK ((guarantee = 'idempotent_effect') = (idempotency_key IS NOT NULL)),
            CONSTRAINT ck_nora_act_graph_kind CHECK (kind = 'item'),
            CONSTRAINT ck_nora_act_graph_basis CHECK (basis = 'observed'),
            CONSTRAINT ck_nora_act_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_nora_act_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_nora_act_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_nora_act_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_nora_act_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_nora_act_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_nora_act_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_nora_act_graph_replaces UNIQUE (replaces),
            CONSTRAINT uq_nora_act_id_unit UNIQUE (id, unit),
            CONSTRAINT ck_nora_act_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL))
        );
CREATE INDEX idx_nora_act_pass ON nora_act (unit, pass);
CREATE UNIQUE INDEX uq_nora_act_executor_key ON nora_act (executor, idempotency_key);
CREATE TABLE nora_act_outcome (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY,
            act_id TEXT NOT NULL,
            verdict TEXT NOT NULL,
            result JSONB,
            graph_id TEXT,
            kind TEXT DEFAULT 'item' NOT NULL,
            basis TEXT DEFAULT 'observed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlActStore' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_nora_act_outcome_verdict CHECK (verdict IN ('done', 'failed', 'uncertain')),
            CONSTRAINT ck_nora_act_outcome_graph_kind CHECK (kind = 'item'),
            CONSTRAINT ck_nora_act_outcome_graph_basis CHECK (basis = 'observed'),
            CONSTRAINT ck_nora_act_outcome_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_nora_act_outcome_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_nora_act_outcome_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_nora_act_outcome_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_nora_act_outcome_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_nora_act_outcome_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_nora_act_outcome_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_nora_act_outcome_graph_replaces UNIQUE (replaces),
            CONSTRAINT fk_nora_act_outcome_act FOREIGN KEY(act_id, unit) REFERENCES nora_act (id, unit),
            CONSTRAINT fk_nora_act_outcome_id FOREIGN KEY(act_id) REFERENCES nora_act (id),
            CONSTRAINT ck_nora_act_outcome_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL))
        );
CREATE INDEX idx_nora_act_outcome_act ON nora_act_outcome (act_id, id);
CREATE TABLE nora_pass_output (
            id TEXT NOT NULL,
            output_kind TEXT NOT NULL,
            content JSONB,
            graph_id TEXT,
            kind TEXT DEFAULT 'item' NOT NULL,
            basis TEXT DEFAULT 'observed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlActStore' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_nora_pass_output_kind CHECK (output_kind IN ('expression', 'silence')),
            CONSTRAINT ck_nora_pass_output_content CHECK ((output_kind = 'expression') = (content IS NOT NULL)),
            CONSTRAINT ck_nora_pass_output_graph_kind CHECK (kind = 'item'),
            CONSTRAINT ck_nora_pass_output_graph_basis CHECK (basis = 'observed'),
            CONSTRAINT ck_nora_pass_output_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_nora_pass_output_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_nora_pass_output_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_nora_pass_output_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_nora_pass_output_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_nora_pass_output_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_nora_pass_output_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_nora_pass_output_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_nora_pass_output_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL))
        );
CREATE INDEX idx_nora_pass_output_pass ON nora_pass_output (unit, pass);
ALTER TABLE computer_events
            ADD COLUMN act_id TEXT,
            ADD COLUMN graph_id TEXT,
            ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL,
            ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL,
            ADD COLUMN reasoning TEXT,
            ADD COLUMN confidence TEXT,
            ADD COLUMN unit TEXT,
            ADD COLUMN origin_room TEXT,
            ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL,
            ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL,
            ADD COLUMN writer TEXT DEFAULT 'SqlComputerEventStore' NOT NULL,
            ADD COLUMN occasion TEXT,
            ADD COLUMN pass TEXT,
            ADD COLUMN trace TEXT,
            ADD COLUMN model TEXT,
            ADD COLUMN rev_code TEXT,
            ADD COLUMN rev_instruction TEXT,
            ADD COLUMN rev_skill TEXT,
            ADD COLUMN rev_config TEXT,
            ADD COLUMN rev_identity TEXT,
            ADD COLUMN rev_policy TEXT,
            ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE,
            ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE,
            ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE,
            ADD COLUMN replaces TEXT,
            ADD COLUMN state TEXT DEFAULT 'live' NOT NULL,
            ADD CONSTRAINT ck_computer_events_graph_basis CHECK (basis = 'observed'),
            ADD CONSTRAINT ck_computer_events_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            ADD CONSTRAINT ck_computer_events_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            ADD CONSTRAINT ck_computer_events_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            ADD CONSTRAINT ck_computer_events_graph_kind CHECK (kind = 'item'),
            ADD CONSTRAINT ck_computer_events_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID,
            ADD CONSTRAINT ck_computer_events_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            ADD CONSTRAINT ck_computer_events_graph_state CHECK (state IN ('live', 'tombstoned')),
            ADD CONSTRAINT fk_computer_events_act FOREIGN KEY(act_id, unit) REFERENCES nora_act (id, unit),
            ADD CONSTRAINT fk_computer_events_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            ADD CONSTRAINT fk_computer_events_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            ADD CONSTRAINT uq_computer_events_graph_replaces UNIQUE (replaces);
ALTER TABLE tool_call_log
            ADD COLUMN act_id TEXT,
            ADD COLUMN graph_id TEXT,
            ADD COLUMN kind TEXT DEFAULT 'item' NOT NULL,
            ADD COLUMN basis TEXT DEFAULT 'observed' NOT NULL,
            ADD COLUMN reasoning TEXT,
            ADD COLUMN confidence TEXT,
            ADD COLUMN unit TEXT,
            ADD COLUMN origin_room TEXT,
            ADD COLUMN identities TEXT[] DEFAULT '{}' NOT NULL,
            ADD COLUMN excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            ADD COLUMN lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            ADD COLUMN exposure TEXT DEFAULT 'internal' NOT NULL,
            ADD COLUMN writer TEXT DEFAULT 'SqlToolCallLogStore' NOT NULL,
            ADD COLUMN occasion TEXT,
            ADD COLUMN pass TEXT,
            ADD COLUMN trace TEXT,
            ADD COLUMN model TEXT,
            ADD COLUMN rev_code TEXT,
            ADD COLUMN rev_instruction TEXT,
            ADD COLUMN rev_skill TEXT,
            ADD COLUMN rev_config TEXT,
            ADD COLUMN rev_identity TEXT,
            ADD COLUMN rev_policy TEXT,
            ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE,
            ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE,
            ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE,
            ADD COLUMN replaces TEXT,
            ADD COLUMN state TEXT DEFAULT 'live' NOT NULL,
            ADD CONSTRAINT ck_tool_call_log_graph_basis CHECK (basis = 'observed'),
            ADD CONSTRAINT ck_tool_call_log_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            ADD CONSTRAINT ck_tool_call_log_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            ADD CONSTRAINT ck_tool_call_log_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            ADD CONSTRAINT ck_tool_call_log_graph_kind CHECK (kind = 'item'),
            ADD CONSTRAINT ck_tool_call_log_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID,
            ADD CONSTRAINT ck_tool_call_log_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            ADD CONSTRAINT ck_tool_call_log_graph_state CHECK (state IN ('live', 'tombstoned')),
            ADD CONSTRAINT fk_tool_call_log_act FOREIGN KEY(act_id, unit) REFERENCES nora_act (id, unit),
            ADD CONSTRAINT fk_tool_call_log_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            ADD CONSTRAINT fk_tool_call_log_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            ADD CONSTRAINT uq_tool_call_log_graph_replaces UNIQUE (replaces);
CREATE FUNCTION nora_refuse_act_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' is append-only',
                ERRCODE = 'check_violation';
        END;
        $$;
CREATE TRIGGER nora_act_append_only BEFORE UPDATE OR DELETE ON nora_act
            FOR EACH ROW EXECUTE FUNCTION nora_refuse_act_mutation();
CREATE TRIGGER nora_act_outcome_append_only BEFORE UPDATE OR DELETE ON nora_act_outcome
            FOR EACH ROW EXECUTE FUNCTION nora_refuse_act_mutation();
CREATE TRIGGER nora_pass_output_append_only BEFORE UPDATE OR DELETE ON nora_pass_output
            FOR EACH ROW EXECUTE FUNCTION nora_refuse_act_mutation();

-- Durable per-unit Cognitive Graph stimuli.
CREATE TABLE graph_stimulus (
            unit TEXT NOT NULL,
            kind TEXT NOT NULL,
            graph_id TEXT NOT NULL,
            occurrence TEXT DEFAULT '' NOT NULL,
            eligible_at TIMESTAMP WITH TIME ZONE NOT NULL,
            recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            source TEXT NOT NULL,
            room TEXT,
            identity TEXT,
            cues TEXT[] DEFAULT '{}' NOT NULL,
            revision_id TEXT,
            dependents TEXT[] DEFAULT '{}' NOT NULL,
            CONSTRAINT pk_graph_stimulus PRIMARY KEY (unit, kind, graph_id, occurrence),
            CONSTRAINT ck_graph_stimulus_kind CHECK (kind IN (
                'new_item', 'strong_cue', 'failed_act', 'dependency', 'aggregate_crossing',
                'intention_due', 'review_time', 'valid_to', 'deadline',
                'watched_source_changed', 'absence', 'verdict', 'presence_change'
            )),
            CONSTRAINT fk_graph_stimulus_row FOREIGN KEY (graph_id, unit)
                REFERENCES registry (id, unit),
            CONSTRAINT fk_graph_stimulus_revision FOREIGN KEY (revision_id, unit)
                REFERENCES registry (id, unit)
        );
CREATE INDEX idx_graph_stimulus_eligible ON graph_stimulus (unit, eligible_at);

-- Record the results of watched source reads.
ALTER TABLE entity
            ADD COLUMN source_ref_kind TEXT,
            ADD COLUMN source_ref_value TEXT,
            ADD CONSTRAINT ck_entity_source_ref_kind
                CHECK (source_ref_kind IS NULL OR source_ref_kind IN ('page', 'account', 'place')),
            ADD CONSTRAINT ck_entity_source_ref_pair
                CHECK ((source_ref_kind IS NULL) = (source_ref_value IS NULL));
CREATE TABLE watch_result (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY,
            watch_edge TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            graph_id TEXT NOT NULL,
            kind TEXT DEFAULT 'item' NOT NULL,
            basis TEXT DEFAULT 'observed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT NOT NULL,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlWatchResults' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_watch_result_graph_kind CHECK (kind = 'item'),
            CONSTRAINT ck_watch_result_graph_basis CHECK (basis = 'observed'),
            CONSTRAINT ck_watch_result_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_watch_result_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_watch_result_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_watch_result_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_watch_result_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_watch_result_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_watch_result_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_watch_result_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_watch_result_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)),
            CONSTRAINT fk_watch_result_edge FOREIGN KEY(watch_edge, unit) REFERENCES edge (id, unit)
        );
CREATE INDEX idx_watch_result_latest ON watch_result (unit, watch_edge, id);

-- Keep item tombstone times and expired coverage.
ALTER TABLE registry ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
CREATE TABLE expired_coverage (
	id BIGINT GENERATED BY DEFAULT AS IDENTITY,
	unit TEXT NOT NULL,
	source TEXT NOT NULL,
	identity TEXT,
	"from" TIMESTAMP WITH TIME ZONE NOT NULL,
	"to" TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_expired_coverage_order CHECK ("from" <= "to")
);
CREATE INDEX idx_expired_coverage_unit_to ON expired_coverage (unit, "to");
LOCK TABLE tool_call_log, watch_result IN SHARE ROW EXCLUSIVE MODE;
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'tool_call_log', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.created_at FROM tool_call_log AS x;
INSERT INTO row_history (table_name, row_key, op, image, recorded_at) SELECT 'watch_result', jsonb_build_object('id', x.id), 'backfill', to_jsonb(x), x.asserted_at FROM watch_result AS x;
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON expired_coverage FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON expired_coverage FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON tool_call_log FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON tool_call_log FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON watch_result FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON watch_result FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Register forget_request and dispute on the graph.
CREATE TABLE forget_request (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY,
            author TEXT NOT NULL,
            targets TEXT[] NOT NULL,
            delete_now BOOLEAN NOT NULL,
            blocked JSONB DEFAULT '[]'::jsonb NOT NULL,
            graph_id TEXT NOT NULL,
            kind TEXT DEFAULT 'item' NOT NULL,
            basis TEXT DEFAULT 'observed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT NOT NULL,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlMemoryIntake' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_forget_request_graph_kind CHECK (kind = 'item'),
            CONSTRAINT ck_forget_request_graph_basis CHECK (basis = 'observed'),
            CONSTRAINT ck_forget_request_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_forget_request_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_forget_request_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_forget_request_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_forget_request_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_forget_request_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_forget_request_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_forget_request_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_forget_request_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL))
        );
CREATE INDEX idx_forget_request_targets ON forget_request USING gin (targets);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON forget_request FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON forget_request
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TABLE dispute (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY,
            author TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            graph_id TEXT NOT NULL,
            kind TEXT DEFAULT 'item' NOT NULL,
            basis TEXT DEFAULT 'observed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT NOT NULL,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlMemoryIntake' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_dispute_graph_kind CHECK (kind = 'item'),
            CONSTRAINT ck_dispute_graph_basis CHECK (basis = 'observed'),
            CONSTRAINT ck_dispute_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_dispute_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_dispute_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_dispute_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_dispute_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_dispute_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_dispute_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_dispute_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_dispute_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)),
            CONSTRAINT fk_dispute_claim FOREIGN KEY(claim_id, unit) REFERENCES claim (id, unit)
        );
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON dispute FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON dispute
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Register claim_support on the graph.
CREATE TABLE claim_support (
            claim_id TEXT NOT NULL,
            support_count INTEGER NOT NULL,
            last_evidenced_at TIMESTAMP WITH TIME ZONE,
            graph_id TEXT NOT NULL,
            kind TEXT DEFAULT 'aggregate' NOT NULL,
            basis TEXT DEFAULT 'computed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT NOT NULL,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlClaimSupport' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            PRIMARY KEY (claim_id, unit),
            CONSTRAINT ck_claim_support_tally CHECK (support_count >= 0 AND ((support_count = 0) = (last_evidenced_at IS NULL))),
            CONSTRAINT ck_claim_support_graph_kind CHECK (kind = 'aggregate'),
            CONSTRAINT ck_claim_support_graph_basis CHECK (basis = 'computed'),
            CONSTRAINT ck_claim_support_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_claim_support_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_claim_support_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_claim_support_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_claim_support_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_claim_support_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_claim_support_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_claim_support_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_claim_support_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)),
            CONSTRAINT fk_claim_support_claim FOREIGN KEY(claim_id, unit) REFERENCES claim (id, unit)
        );
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON claim_support FOR EACH ROW EXECUTE FUNCTION nora_row_history('claim_id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON claim_support
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Project searchable graph rows into one derived lexical and vector index.
CREATE TABLE graph_search (
            graph_id text NOT NULL,
            unit text NOT NULL,
            text text NOT NULL,
            embedding halfvec(2048),
            embedding_model text,
            embedded_at bigint,
            embed_attempts integer NOT NULL DEFAULT 0,
            embed_error text,
            embed_input text,
            CONSTRAINT pk_graph_search PRIMARY KEY (graph_id, unit),
            CONSTRAINT fk_graph_search_registry FOREIGN KEY (graph_id, unit)
                REFERENCES registry (id, unit),
            CONSTRAINT ck_graph_search_embed_input CHECK (embed_input = 'text')
        );
CREATE INDEX idx_graph_search_text_trgm ON graph_search USING gin (text gin_trgm_ops);
CREATE INDEX idx_graph_search_embedding_256 ON graph_search USING hnsw
            ((subvector(embedding, 1, 256)::halfvec(256)) halfvec_cosine_ops);
CREATE FUNCTION nora_graph_search_text(image jsonb, fields text[]) RETURNS text
        LANGUAGE sql IMMUTABLE AS $$
            SELECT string_agg(leaf #>> '{}', ' ' ORDER BY f.ord, l.ord)
            FROM unnest(fields) WITH ORDINALITY AS f(field, ord)
            CROSS JOIN LATERAL jsonb_path_query(
                image -> f.field, 'strict $.** ? (@.type() == "string")'
            ) WITH ORDINALITY AS l(leaf, ord)
            WHERE btrim(leaf #>> '{}') <> ''
              AND image ->> 'state' NOT IN ('tombstoned', 'hidden')
              AND image ->> 'exposure' <> 'operator'
        $$;
CREATE FUNCTION nora_graph_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            old_id text;
            new_id text;
            new_unit text;
            new_text text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN
                RETURN NULL;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                new_id := to_jsonb(NEW) ->> TG_ARGV[0];
                new_unit := NEW.unit;
            END IF;
            IF TG_OP <> 'INSERT' THEN
                old_id := to_jsonb(OLD) ->> TG_ARGV[0];
                IF old_id IS NOT NULL AND (old_id, OLD.unit) IS DISTINCT FROM (new_id, new_unit)
                THEN
                    DELETE FROM graph_search WHERE graph_id = old_id AND unit = OLD.unit;
                END IF;
            END IF;
            IF new_id IS NULL THEN
                RETURN NULL;
            END IF;
            new_text := nora_graph_search_text(to_jsonb(NEW), TG_ARGV[1:TG_NARGS-1]);
            IF new_text IS NULL THEN
                DELETE FROM graph_search WHERE graph_id = new_id AND unit = NEW.unit;
            ELSE
                INSERT INTO graph_search (graph_id, unit, text) VALUES (new_id, NEW.unit, new_text)
                ON CONFLICT (graph_id, unit) DO UPDATE
                    SET text = EXCLUDED.text, embedding = NULL, embedding_model = NULL,
                        embedded_at = NULL, embed_attempts = 0,
                        embed_error = NULL, embed_input = NULL
                    WHERE graph_search.text IS DISTINCT FROM EXCLUDED.text;
            END IF;
            RETURN NULL;
        END
        $$;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON messages FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'body');
INSERT INTO graph_search (graph_id, unit, text) SELECT graph_id, unit, lexical.text FROM messages AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['body']) AS text) AS lexical WHERE graph_id IS NOT NULL AND lexical.text IS NOT NULL;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON fetched_pages FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'url');
INSERT INTO graph_search (graph_id, unit, text) SELECT graph_id, unit, lexical.text FROM fetched_pages AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['url']) AS text) AS lexical WHERE graph_id IS NOT NULL AND lexical.text IS NOT NULL;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON social_item FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'caption', 'alt_text');
INSERT INTO graph_search (graph_id, unit, text) SELECT graph_id, unit, lexical.text FROM social_item AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['caption', 'alt_text']) AS text) AS lexical WHERE graph_id IS NOT NULL AND lexical.text IS NOT NULL;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON nora_pass_output FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'content');
INSERT INTO graph_search (graph_id, unit, text) SELECT graph_id, unit, lexical.text FROM nora_pass_output AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['content']) AS text) AS lexical WHERE graph_id IS NOT NULL AND lexical.text IS NOT NULL;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON claim FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('id', 'content');
INSERT INTO graph_search (graph_id, unit, text) SELECT id, unit, lexical.text FROM claim AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['content']) AS text) AS lexical WHERE id IS NOT NULL AND lexical.text IS NOT NULL;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON intention FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('id', 'done_when', 'holds_while', 'drop_when');
INSERT INTO graph_search (graph_id, unit, text) SELECT id, unit, lexical.text FROM intention AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['done_when', 'holds_while', 'drop_when']) AS text) AS lexical WHERE id IS NOT NULL AND lexical.text IS NOT NULL;
CREATE TRIGGER graph_search_sync AFTER INSERT OR UPDATE OR DELETE ON entity FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('id', 'name', 'aliases');
INSERT INTO graph_search (graph_id, unit, text) SELECT id, unit, lexical.text FROM entity AS source CROSS JOIN LATERAL (SELECT nora_graph_search_text(to_jsonb(source), ARRAY['name', 'aliases']) AS text) AS lexical WHERE id IS NOT NULL AND lexical.text IS NOT NULL;

-- Add lesson and situation claim parts and remove the interest edge type.
ALTER TABLE claim DROP CONSTRAINT ck_claim_part;
ALTER TABLE claim ADD CONSTRAINT ck_claim_part CHECK (part IN ('fact', 'trait', 'guess', 'lesson', 'situation'));
ALTER TABLE edge DROP CONSTRAINT ck_edge_type;
ALTER TABLE edge ADD CONSTRAINT ck_edge_type CHECK (type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches', 'closed_by', 'merged_into'));

-- Retain debrief obligations and individual tool calls made inside a pass.
ALTER TABLE nora_pass_output DROP CONSTRAINT ck_nora_pass_output_kind;
ALTER TABLE nora_pass_output ADD CONSTRAINT ck_nora_pass_output_kind CHECK (output_kind IN ('expression', 'silence', 'tool_call'));
ALTER TABLE nora_pass_output DROP CONSTRAINT ck_nora_pass_output_content;
ALTER TABLE nora_pass_output ADD CONSTRAINT ck_nora_pass_output_content CHECK ((output_kind <> 'silence') = (content IS NOT NULL));
CREATE TABLE debrief_obligation (
	unit TEXT NOT NULL,
	pass_id TEXT NOT NULL,
	room TEXT NOT NULL,
	occasion TEXT NOT NULL,
	intention TEXT,
	state TEXT DEFAULT 'pending' NOT NULL,
	attempts INTEGER DEFAULT '0' NOT NULL,
	created TIMESTAMP WITH TIME ZONE NOT NULL,
	settled TIMESTAMP WITH TIME ZONE,
	first_message_id BIGINT,
	last_message_id BIGINT,
	proposal_ids JSONB,
	PRIMARY KEY (unit, pass_id),
	CONSTRAINT ck_debrief_obligation_state CHECK (state IN ('pending', 'settled')),
	CONSTRAINT ck_debrief_obligation_settled CHECK ((state = 'settled') = (settled IS NOT NULL)),
	CONSTRAINT ck_debrief_obligation_attempts CHECK (attempts >= 0),
	CONSTRAINT ck_debrief_obligation_window CHECK ((first_message_id IS NULL) = (last_message_id IS NULL))
);
CREATE INDEX idx_debrief_obligation_room ON debrief_obligation (unit, room, created);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON debrief_obligation FOR EACH ROW EXECUTE FUNCTION nora_row_history('unit', 'pass_id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON debrief_obligation
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Track each graph stimulus's claims per consumer.
CREATE TABLE graph_stimulus_claim (
	unit TEXT NOT NULL,
	kind TEXT NOT NULL,
	graph_id TEXT NOT NULL,
	occurrence TEXT NOT NULL,
	claimant TEXT NOT NULL,
	pass_id TEXT NOT NULL,
	state TEXT NOT NULL,
	claimed TIMESTAMP WITH TIME ZONE NOT NULL,
	settled TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_graph_stimulus_claim PRIMARY KEY (unit, kind, graph_id, occurrence, claimant),
	CONSTRAINT fk_graph_stimulus_claim_stimulus FOREIGN KEY(unit, kind, graph_id, occurrence) REFERENCES graph_stimulus (unit, kind, graph_id, occurrence),
	CONSTRAINT uq_graph_stimulus_claim_pass UNIQUE (unit, pass_id),
	CONSTRAINT ck_graph_stimulus_claim_state CHECK (state IN ('claimed', 'closed', 'released')),
	CONSTRAINT ck_graph_stimulus_claim_settled CHECK ((state = 'claimed') = (settled IS NULL))
);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON graph_stimulus_claim
        FOR EACH ROW EXECUTE FUNCTION nora_row_history(
            'unit', 'kind', 'graph_id', 'occurrence', 'claimant'
        );
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON graph_stimulus_claim
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
ALTER TABLE nora_pass_output ADD COLUMN silence_reason TEXT;
ALTER TABLE nora_pass_output ADD COLUMN authority_intention TEXT;

-- Count unavailable rechecks and allow the proactive claim to park.
ALTER TABLE graph_stimulus_claim ADD COLUMN attempts INTEGER DEFAULT '0' NOT NULL;
ALTER TABLE graph_stimulus_claim DROP CONSTRAINT ck_graph_stimulus_claim_state;
ALTER TABLE graph_stimulus_claim ADD CONSTRAINT ck_graph_stimulus_claim_state CHECK (state IN ('claimed', 'closed', 'released', 'parked'));
ALTER TABLE nora_pass_output ADD COLUMN recheck_reason TEXT;

-- Register intention_verdict on the graph.
CREATE TABLE intention_verdict (
            intention_id TEXT NOT NULL,
            ending TEXT NOT NULL,
            ended_at TIMESTAMP WITH TIME ZONE NOT NULL,
            witness_id TEXT,
            form TEXT NOT NULL,
            owed_to TEXT NOT NULL,
            condition_form TEXT,
            graph_id TEXT NOT NULL,
            kind TEXT DEFAULT 'aggregate' NOT NULL,
            basis TEXT DEFAULT 'computed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT NOT NULL,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlIntentionVerification' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            CONSTRAINT pk_intention_verdict PRIMARY KEY (intention_id, unit),
            CONSTRAINT ck_intention_verdict_ending CHECK (ending IN ('achieved', 'dropped', 'leaked', 'unknown')),
            CONSTRAINT ck_intention_verdict_form CHECK (form = 'achieve'),
            CONSTRAINT ck_intention_verdict_condition_form CHECK (condition_form IN ('act_event', 'identity_event', 'predicate', 'deadline', 'untyped')),
            CONSTRAINT ck_intention_verdict_graph_kind CHECK (kind = 'aggregate'),
            CONSTRAINT ck_intention_verdict_graph_basis CHECK (basis = 'computed'),
            CONSTRAINT ck_intention_verdict_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_intention_verdict_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_intention_verdict_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_intention_verdict_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_intention_verdict_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_intention_verdict_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_intention_verdict_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_intention_verdict_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_intention_verdict_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)),
            CONSTRAINT fk_intention_verdict_intention FOREIGN KEY(intention_id, unit) REFERENCES intention (id, unit),
            CONSTRAINT fk_intention_verdict_witness FOREIGN KEY(witness_id, unit) REFERENCES registry (id, unit)
        );
        CREATE INDEX idx_intention_verdict_unit_ended ON intention_verdict (unit, ended_at);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON intention_verdict FOR EACH ROW EXECUTE FUNCTION nora_row_history('intention_id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON intention_verdict
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Allow one reflection pass to claim a set of stimuli.
ALTER TABLE graph_stimulus_claim DROP CONSTRAINT uq_graph_stimulus_claim_pass;
ALTER TABLE debrief_obligation DROP CONSTRAINT ck_debrief_obligation_state;
ALTER TABLE debrief_obligation ADD CONSTRAINT ck_debrief_obligation_state CHECK (state IN ('pending', 'settled', 'parked'));

-- Register lesson_tally on the graph.
CREATE TABLE lesson_tally (
            claim_id TEXT NOT NULL,
            support INTEGER NOT NULL,
            contradiction INTEGER NOT NULL,
            graph_id TEXT NOT NULL,
            kind TEXT DEFAULT 'aggregate' NOT NULL,
            basis TEXT DEFAULT 'computed' NOT NULL,
            reasoning TEXT,
            confidence TEXT,
            unit TEXT NOT NULL,
            origin_room TEXT,
            identities TEXT[] DEFAULT '{}' NOT NULL,
            excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
            lineage JSONB DEFAULT '{}'::jsonb NOT NULL,
            exposure TEXT DEFAULT 'internal' NOT NULL,
            writer TEXT DEFAULT 'SqlLessonTally' NOT NULL,
            occasion TEXT,
            pass TEXT,
            trace TEXT,
            model TEXT,
            rev_code TEXT,
            rev_instruction TEXT,
            rev_skill TEXT,
            rev_config TEXT,
            rev_identity TEXT,
            rev_policy TEXT,
            occurred_at TIMESTAMP WITH TIME ZONE,
            asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            valid_from TIMESTAMP WITH TIME ZONE,
            valid_to TIMESTAMP WITH TIME ZONE,
            replaces TEXT,
            state TEXT DEFAULT 'live' NOT NULL,
            CONSTRAINT pk_lesson_tally PRIMARY KEY (claim_id, unit),
            CONSTRAINT ck_lesson_tally_counts CHECK (support >= 0 AND contradiction >= 0),
            CONSTRAINT ck_lesson_tally_graph_kind CHECK (kind = 'aggregate'),
            CONSTRAINT ck_lesson_tally_graph_basis CHECK (basis = 'computed'),
            CONSTRAINT ck_lesson_tally_graph_state CHECK (state IN ('live', 'tombstoned')),
            CONSTRAINT ck_lesson_tally_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
            CONSTRAINT ck_lesson_tally_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
            CONSTRAINT ck_lesson_tally_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
            CONSTRAINT ck_lesson_tally_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
            CONSTRAINT fk_lesson_tally_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT fk_lesson_tally_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
            CONSTRAINT uq_lesson_tally_graph_replaces UNIQUE (replaces),
            CONSTRAINT ck_lesson_tally_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)),
            CONSTRAINT fk_lesson_tally_claim FOREIGN KEY(claim_id, unit) REFERENCES claim (id, unit)
        );
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON lesson_tally FOR EACH ROW EXECUTE FUNCTION nora_row_history('claim_id','unit');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON lesson_tally
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Record one immutable receipt for each closed historical graph wake.
CREATE TABLE graph_replay_receipt (
            unit TEXT NOT NULL,
            pass_id TEXT NOT NULL,
            clock TIMESTAMP WITH TIME ZONE NOT NULL,
            inputs JSONB NOT NULL,
            recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT pk_graph_replay_receipt PRIMARY KEY (unit, pass_id)
        );
CREATE TRIGGER nora_graph_replay_receipt_append_only
        BEFORE UPDATE OR DELETE ON graph_replay_receipt
        FOR EACH ROW EXECUTE FUNCTION nora_refuse_act_mutation();
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON graph_replay_receipt
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();

-- Store independent grades of guesses and lessons.
ALTER TABLE claim ADD COLUMN grade TEXT;
ALTER TABLE claim DROP CONSTRAINT ck_claim_part;
ALTER TABLE claim ADD CONSTRAINT ck_claim_part CHECK (part IN ('fact', 'trait', 'guess', 'lesson', 'situation', 'grade'));
ALTER TABLE edge DROP CONSTRAINT ck_edge_type;
ALTER TABLE edge ADD CONSTRAINT ck_edge_type CHECK (type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches', 'closed_by', 'merged_into', 'grades'));
ALTER TABLE claim ADD CONSTRAINT ck_claim_grade CHECK (CASE WHEN part = 'grade' AND state <> 'tombstoned' THEN grade IS NOT NULL AND grade IN ('confirmed', 'refuted', 'expired', 'holds', 'weakened') ELSE grade IS NULL END);

-- Scope each raw presence fix to the observing unit its collector copy belongs to.
ALTER TABLE presence_fixes ADD COLUMN unit TEXT;

-- Expand registry routing so existing writers can run during online backfill.
ALTER TABLE registry ADD COLUMN table_name TEXT;

-- Build the graph query access indexes before the reader cutover.
CREATE INDEX idx_q_messages_graph ON messages (unit, graph_id);
CREATE INDEX idx_q_message_edit_graph ON message_edit (unit, graph_id);
CREATE INDEX idx_q_message_reaction_graph ON message_reaction (unit, graph_id);
CREATE INDEX idx_q_message_delete_graph ON message_delete (unit, graph_id);
CREATE INDEX idx_q_fetched_pages_graph ON fetched_pages (unit, graph_id);
CREATE INDEX idx_q_social_item_graph ON social_item (unit, graph_id);
CREATE INDEX idx_q_social_item_count_graph ON social_item_count (unit, graph_id);
CREATE INDEX idx_q_social_item_state_graph ON social_item_state (unit, graph_id);
CREATE INDEX idx_q_social_poll_graph ON social_poll (unit, graph_id);
CREATE INDEX idx_q_platform_observation_graph ON platform_observation (unit, graph_id);
CREATE INDEX idx_q_source_health_graph ON source_health (unit, graph_id);
CREATE INDEX idx_q_watch_result_graph ON watch_result (unit, graph_id);
CREATE INDEX idx_q_nora_act_graph ON nora_act (unit, graph_id);
CREATE INDEX idx_q_nora_act_outcome_graph ON nora_act_outcome (unit, graph_id);
CREATE INDEX idx_q_nora_pass_output_graph ON nora_pass_output (unit, graph_id);
CREATE INDEX idx_q_computer_events_graph ON computer_events (unit, graph_id);
CREATE INDEX idx_q_tool_call_log_graph ON tool_call_log (unit, graph_id);
CREATE INDEX idx_q_forget_request_graph ON forget_request (unit, graph_id);
CREATE INDEX idx_q_dispute_graph ON dispute (unit, graph_id);
CREATE INDEX idx_q_presence_stays_graph ON presence_stays (unit, graph_id);
CREATE INDEX idx_q_presence_trips_graph ON presence_trips (unit, graph_id);
CREATE INDEX idx_q_presence_derived_places_graph ON presence_derived_places (unit, graph_id);
CREATE INDEX idx_q_presence_occupancy_graph ON presence_occupancy (unit, graph_id);
CREATE INDEX idx_q_presence_place_rhythm_graph ON presence_place_rhythm (unit, graph_id);
CREATE INDEX idx_q_presence_corridors_graph ON presence_corridors (unit, graph_id);
CREATE INDEX idx_q_rollup_colocation_graph ON rollup_colocation (unit, graph_id);
CREATE INDEX idx_q_rollup_outing_graph ON rollup_outing (unit, graph_id);
CREATE INDEX idx_q_rollup_response_graph ON rollup_response (unit, graph_id);
CREATE INDEX idx_q_rollup_tie_graph ON rollup_tie (unit, graph_id);
CREATE INDEX idx_q_rollup_daybook_graph ON rollup_daybook (unit, graph_id);
CREATE INDEX idx_q_presence_places_graph ON presence_places (unit, graph_id);
CREATE INDEX idx_q_platform_object_state_graph ON platform_object_state (unit, graph_id);
CREATE INDEX idx_q_claim_support_graph ON claim_support (unit, graph_id);
CREATE INDEX idx_q_intention_verdict_graph ON intention_verdict (unit, graph_id);
CREATE INDEX idx_q_lesson_tally_graph ON lesson_tally (unit, graph_id);
CREATE INDEX idx_q_edge_src_id_time ON edge (unit, src_id, type, occurred_at, id);
CREATE INDEX idx_q_edge_dst_id_time ON edge (unit, dst_id, type, occurred_at, id);
CREATE INDEX idx_q_messages_room_time ON messages (unit, origin_room, occurred_at, graph_id);
CREATE INDEX idx_q_nora_pass_output_room_time ON nora_pass_output (unit, origin_room, occurred_at, graph_id);
CREATE INDEX idx_q_intention_room_time ON intention (unit, origin_room, occurred_at, id);
CREATE INDEX idx_q_claim_room_time ON claim (unit, origin_room, occurred_at, id);
CREATE INDEX idx_q_watch_result_room_time ON watch_result (unit, origin_room, occurred_at, graph_id);
CREATE INDEX idx_q_messages_subjects ON messages USING gin (identities);
CREATE INDEX idx_q_source_health_time ON source_health (unit, source, scope, occurred_at);
CREATE INDEX idx_q_claim_review ON claim (unit, state, valid_to, id);
CREATE INDEX idx_q_intention_review ON intention (unit, state, review_time, id);
CREATE INDEX idx_q_entity_pointer ON entity (unit, pointer_kind, pointer_ref);
CREATE INDEX idx_q_history_graph_at ON row_history (table_name, (image ->> 'unit'), (coalesce(image ->> 'graph_id', image ->> 'id')), recorded_at);

-- Route inserts from compatible writers before the reader cutover.
CREATE FUNCTION nora_graph_route_compatible_insert() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            candidates text[];
            history_setting text;
        BEGIN
            IF NOT EXISTS (SELECT FROM registry WHERE id = NEW.id AND unit = NEW.unit
                           AND table_name IS NULL) THEN
                RETURN NULL;
            END IF;
            SELECT array_agg(route) INTO candidates FROM (SELECT 'claim' AS route WHERE NEW.kind = 'claim' AND EXISTS (SELECT FROM claim WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'edge' AS route WHERE NEW.kind = 'edge' AND EXISTS (SELECT FROM edge WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'entity' AS route WHERE NEW.kind = 'entity' AND EXISTS (SELECT FROM entity WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'intention' AS route WHERE NEW.kind = 'intention' AND EXISTS (SELECT FROM intention WHERE unit = NEW.unit AND id = NEW.id) UNION ALL SELECT 'messages' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM messages WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'message_edit' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM message_edit WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'message_reaction' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM message_reaction WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'message_delete' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM message_delete WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'fetched_pages' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM fetched_pages WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_item' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_item WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_item_count' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_item_count WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_item_state' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_item_state WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'social_poll' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM social_poll WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'platform_observation' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM platform_observation WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'source_health' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM source_health WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'watch_result' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM watch_result WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'nora_act' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM nora_act WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'nora_act_outcome' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM nora_act_outcome WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'nora_pass_output' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM nora_pass_output WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'computer_events' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM computer_events WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'tool_call_log' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM tool_call_log WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'forget_request' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM forget_request WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'dispute' AS route WHERE NEW.kind = 'item' AND EXISTS (SELECT FROM dispute WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_stays' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_stays WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_trips' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_trips WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_derived_places' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_derived_places WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_occupancy' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_occupancy WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_place_rhythm' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_place_rhythm WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_corridors' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_corridors WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_colocation' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_colocation WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_outing' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_outing WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_response' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_response WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_tie' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_tie WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'rollup_daybook' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM rollup_daybook WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'presence_places' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM presence_places WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'platform_object_state' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM platform_object_state WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'claim_support' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM claim_support WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'intention_verdict' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM intention_verdict WHERE unit = NEW.unit AND graph_id = NEW.id) UNION ALL SELECT 'lesson_tally' AS route WHERE NEW.kind = 'aggregate' AND EXISTS (SELECT FROM lesson_tally WHERE unit = NEW.unit AND graph_id = NEW.id)) possible;
            IF cardinality(candidates) = 1 THEN
                history_setting := current_setting('nora.row_history', true);
                PERFORM set_config('nora.row_history', 'off', true);
                UPDATE registry SET table_name = candidates[1]
                    WHERE id = NEW.id AND unit = NEW.unit AND table_name IS NULL;
                PERFORM set_config('nora.row_history', coalesce(history_setting, ''), true);
            END IF;
            RETURN NULL;
        END
        $$;
CREATE CONSTRAINT TRIGGER graph_route_compatible_insert AFTER INSERT ON registry
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.table_name IS NULL)
            EXECUTE FUNCTION nora_graph_route_compatible_insert();

-- Synchronize graph search scope and serialize projection with revocation.
ALTER TABLE graph_search ADD COLUMN table_name TEXT;
ALTER TABLE graph_search ADD COLUMN state TEXT;
ALTER TABLE graph_search ADD COLUMN exposure TEXT;
ALTER TABLE graph_search ADD COLUMN origin_room TEXT;
ALTER TABLE graph_search ADD COLUMN identities TEXT[];
ALTER TABLE graph_search ADD COLUMN excluded_identities TEXT[];
ALTER TABLE graph_search ADD COLUMN lineage JSONB;
ALTER TABLE graph_search ADD COLUMN occurred_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE graph_search ADD COLUMN asserted_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE graph_search ADD COLUMN valid_from TIMESTAMP WITH TIME ZONE;
ALTER TABLE graph_search ADD COLUMN valid_to TIMESTAMP WITH TIME ZONE;
-- Preparation historically projected the room before adding the vector prefix.
-- Preserve physical column order for both clients of this composite type.
DO $$
BEGIN
    IF current_setting('nora.prepare_graph') = 'on' THEN
        ALTER TABLE graph_search ADD COLUMN lineage_room text;
    END IF;
END
$$;
CREATE TABLE graph_restore_revocation (
	unit TEXT NOT NULL,
	key_kind TEXT NOT NULL,
	key_value TEXT NOT NULL,
	PRIMARY KEY (unit, key_kind, key_value)
);
CREATE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text) RETURNS void
        LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
        $$;
CREATE FUNCTION nora_graph_revoked(
            p_unit text, p_id text, p_source text DEFAULT NULL, p_key text DEFAULT NULL
        ) RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (
                SELECT FROM graph_restore_revocation o WHERE
                    (o.unit = p_unit AND o.key_kind = 'graph' AND o.key_value = p_id) OR
                    ((o.unit = p_unit OR o.unit = '' OR p_unit IS NULL) AND o.key_kind = p_source
                        AND o.key_value = p_key)
            ) OR EXISTS (
                SELECT FROM forget_request f
                 WHERE f.unit = p_unit AND f.state = 'live' AND f.targets @> ARRAY[p_id]
            ) OR EXISTS (
                SELECT FROM claim c WHERE c.unit = p_unit AND c.id = p_id
                   AND c.state = 'hidden'
            ) OR EXISTS (
                SELECT FROM messages m WHERE m.unit = p_unit AND m.graph_id = p_id AND (
                    m.hidden_at IS NOT NULL OR EXISTS (
                        SELECT FROM graph_restore_revocation o
                         WHERE (o.unit = p_unit OR o.unit = '') AND o.key_kind = 'messages'
                           AND o.key_value = m.id::text
                    )
                )
            )
        $$;
CREATE FUNCTION nora_graph_search_project(
            p_unit text, p_id text, p_source text, p_image jsonb, p_fields text[]
        ) RETURNS graph_search LANGUAGE sql STABLE AS $$
            SELECT jsonb_populate_record(NULL::graph_search, p_image || jsonb_build_object(
                'unit', p_unit, 'graph_id', p_id, 'table_name', p_source,
                'text', CASE
                    WHEN p_image->>'hidden_at' IS NULL
                     AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                                  AND state = 'live')
                     AND NOT nora_graph_revoked(p_unit, p_id, p_source, p_image->>'id')
                    THEN nora_graph_search_text(p_image, p_fields)
                END
            ))
        $$;
CREATE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
        RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            parts text[];
            image jsonb;
            candidate graph_search;
        BEGIN
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            parts := CASE p_source WHEN 'messages' THEN ARRAY['graph_id', 'body']
WHEN 'fetched_pages' THEN ARRAY['graph_id', 'url']
WHEN 'social_item' THEN ARRAY['graph_id', 'caption', 'alt_text']
WHEN 'nora_pass_output' THEN ARRAY['graph_id', 'content']
WHEN 'claim' THEN ARRAY['id', 'content']
WHEN 'intention' THEN ARRAY['id', 'done_when', 'holds_while', 'drop_when']
WHEN 'entity' THEN ARRAY['id', 'name', 'aliases'] ELSE NULL END;
            IF parts IS NOT NULL THEN
                EXECUTE format(
                    'SELECT to_jsonb(s) FROM %I s WHERE s.unit = $1 AND s.%I = $2',
                    p_source, parts[1]
                ) INTO image USING p_unit, p_id;
                candidate := nora_graph_search_project(p_unit, p_id, p_source,
                                                         image, parts[2:]);
            END IF;
            IF candidate.text IS NULL THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
            ELSE
                INSERT INTO graph_search (unit, graph_id, text, table_name, state, exposure, origin_room, identities, excluded_identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
                VALUES (p_unit, p_id, candidate.text, candidate.table_name, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.excluded_identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
                ON CONFLICT (graph_id, unit) DO UPDATE SET
                    text = excluded.text, table_name = excluded.table_name, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, excluded_identities = excluded.excluded_identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
                    embedding = CASE WHEN graph_search.text = excluded.text
                                     THEN graph_search.embedding END,
                    embedding_model = CASE WHEN graph_search.text = excluded.text
                                           THEN graph_search.embedding_model END,
                    embedded_at = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embedded_at END,
                    embed_attempts = CASE WHEN graph_search.text = excluded.text
                                          THEN graph_search.embed_attempts ELSE 0 END,
                    embed_error = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embed_error END,
                    embed_input = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embed_input END
                WHERE (graph_search.text, graph_search.table_name, graph_search.state, graph_search.exposure, graph_search.origin_room, graph_search.identities, graph_search.excluded_identities, graph_search.lineage, graph_search.occurred_at, graph_search.asserted_at, graph_search.valid_from, graph_search.valid_to) IS DISTINCT FROM
                      (excluded.text, excluded.table_name, excluded.state, excluded.exposure, excluded.origin_room, excluded.identities, excluded.excluded_identities, excluded.lineage, excluded.occurred_at, excluded.asserted_at, excluded.valid_from, excluded.valid_to);
            END IF;
        END
        $$;
CREATE OR REPLACE FUNCTION nora_graph_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            old_id text;
            new_id text;
            new_unit text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            IF TG_OP <> 'DELETE' THEN
                new_id := to_jsonb(NEW) ->> TG_ARGV[0];
                new_unit := NEW.unit;
            END IF;
            IF TG_OP <> 'INSERT' THEN
                old_id := to_jsonb(OLD) ->> TG_ARGV[0];
                IF (old_id, OLD.unit) IS DISTINCT FROM (new_id, new_unit) THEN
                    PERFORM nora_graph_search_refresh(OLD.unit, old_id, TG_TABLE_NAME);
                END IF;
            END IF;
            PERFORM nora_graph_search_refresh(new_unit, new_id, TG_TABLE_NAME);
            RETURN NULL;
        END
        $$;
CREATE FUNCTION nora_graph_search_evict_forgotten() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            target_id text;
        BEGIN
            FOR target_id IN SELECT DISTINCT unnest(NEW.targets) ORDER BY 1 LOOP
                PERFORM nora_graph_visibility_lock(NEW.unit, target_id);
                DELETE FROM graph_search WHERE graph_id = target_id AND unit = NEW.unit;
            END LOOP;
            RETURN NULL;
        END
        $$;

-- Index search scope and the replay bootstrap range online.
CREATE INDEX idx_graph_search_scope ON graph_search (unit, exposure, origin_room, occurred_at, graph_id);
CREATE INDEX idx_q_registry_ready ON registry (unit, id) WHERE kind = 'item' AND state = 'live' AND table_name IS DISTINCT FROM 'source_health';

-- Require synchronized search planes at graph query cutover.
DO $$
BEGIN
    IF (SELECT count(*) FROM graph_search WHERE table_name IS NULL) <> 0 THEN
        RAISE EXCEPTION 'incomplete graph preparation: search projections';
    END IF;
END
$$;

-- Expand the replay receipt and uncovered-input indexes.
CREATE TABLE graph_replay_receipt_input (
	unit TEXT NOT NULL,
	graph_id TEXT NOT NULL,
	pass_id TEXT NOT NULL,
	CONSTRAINT pk_graph_replay_receipt_input PRIMARY KEY (unit, graph_id, pass_id),
	CONSTRAINT fk_graph_replay_receipt_input_parent FOREIGN KEY(unit, pass_id) REFERENCES graph_replay_receipt (unit, pass_id) ON DELETE CASCADE
);
CREATE INDEX idx_graph_replay_receipt_input_parent ON graph_replay_receipt_input (unit, pass_id);
CREATE TABLE graph_replay_ready_input (
	unit TEXT NOT NULL,
	graph_id TEXT NOT NULL,
	event_time TIMESTAMP WITH TIME ZONE NOT NULL,
	source TEXT NOT NULL,
	CONSTRAINT pk_graph_replay_ready_input PRIMARY KEY (unit, graph_id)
);
CREATE INDEX idx_graph_replay_ready_input_order ON graph_replay_ready_input (unit, event_time, graph_id);
CREATE TABLE graph_replay_ready_state (
	unit TEXT NOT NULL,
	as_of TIMESTAMP WITH TIME ZONE NOT NULL,
	unavailable_inputs JSONB NOT NULL,
	PRIMARY KEY (unit)
);
CREATE FUNCTION nora_graph_receipt_membership() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                DELETE FROM graph_replay_receipt_input
                 WHERE unit = NEW.unit AND pass_id = NEW.pass_id AND NOT (NEW.inputs ? graph_id);
            END IF;
            INSERT INTO graph_replay_receipt_input (unit, graph_id, pass_id)
                SELECT NEW.unit, key, NEW.pass_id FROM jsonb_object_keys(NEW.inputs) key
                ON CONFLICT DO NOTHING;
            RETURN NULL;
        END
        $$;
CREATE TRIGGER graph_receipt_membership AFTER INSERT OR UPDATE OF inputs
            ON graph_replay_receipt FOR EACH ROW EXECUTE FUNCTION nora_graph_receipt_membership();

-- Route inserts from compatible writers before the reader cutover.
DO $$
BEGIN
    IF (SELECT count(*) FROM unnest(CAST('{idx_q_messages_graph,idx_q_message_edit_graph,idx_q_message_reaction_graph,idx_q_message_delete_graph,idx_q_fetched_pages_graph,idx_q_social_item_graph,idx_q_social_item_count_graph,idx_q_social_item_state_graph,idx_q_social_poll_graph,idx_q_platform_observation_graph,idx_q_source_health_graph,idx_q_watch_result_graph,idx_q_nora_act_graph,idx_q_nora_act_outcome_graph,idx_q_nora_pass_output_graph,idx_q_computer_events_graph,idx_q_tool_call_log_graph,idx_q_forget_request_graph,idx_q_dispute_graph,idx_q_presence_stays_graph,idx_q_presence_trips_graph,idx_q_presence_derived_places_graph,idx_q_presence_occupancy_graph,idx_q_presence_place_rhythm_graph,idx_q_presence_corridors_graph,idx_q_rollup_colocation_graph,idx_q_rollup_outing_graph,idx_q_rollup_response_graph,idx_q_rollup_tie_graph,idx_q_rollup_daybook_graph,idx_q_presence_places_graph,idx_q_platform_object_state_graph,idx_q_claim_support_graph,idx_q_intention_verdict_graph,idx_q_lesson_tally_graph,idx_q_edge_src_id_time,idx_q_edge_dst_id_time,idx_q_messages_room_time,idx_q_nora_pass_output_room_time,idx_q_intention_room_time,idx_q_claim_room_time,idx_q_watch_result_room_time,idx_q_messages_subjects,idx_q_source_health_time,idx_q_claim_review,idx_q_intention_review,idx_q_entity_pointer,idx_q_history_graph_at}' AS text[])) AS n(name)
          LEFT JOIN pg_index i ON i.indexrelid = to_regclass(n.name)
         WHERE i.indisvalid IS DISTINCT FROM TRUE OR i.indisready IS DISTINCT FROM TRUE) <> 0 THEN
        RAISE EXCEPTION 'incomplete graph preparation: registry routes or indexes';
    END IF;
END
$$;
DO $$
BEGIN
    IF (SELECT count(*) FROM registry WHERE table_name IS NULL) <> 0 THEN
        RAISE EXCEPTION 'incomplete graph preparation: registry routes or indexes';
    END IF;
END
$$;

-- Require synchronized search planes at graph query cutover.
DO $$
BEGIN
    IF (SELECT count(*) FROM graph_search WHERE table_name IS NULL) <> 0 THEN
        RAISE EXCEPTION 'incomplete graph preparation: search projections';
    END IF;
END
$$;

-- Validate derived receipt membership before its indexed reader is activated.
DO $$
BEGIN
    IF (SELECT count(*) FROM pg_index
         WHERE indexrelid IN (to_regclass('idx_graph_search_scope'),
                              to_regclass('idx_q_registry_ready'))
           AND indisvalid AND indisready) <> 2 THEN
        RAISE EXCEPTION 'incomplete graph preparation: replay inputs or indexes';
    END IF;
END
$$;
DO $$
BEGIN
    IF (WITH expected AS (
            SELECT unit, jsonb_object_keys(inputs) AS graph_id, pass_id
              FROM graph_replay_receipt
        )
        SELECT EXISTS (
            (SELECT * FROM expected EXCEPT SELECT * FROM graph_replay_receipt_input)
            UNION ALL
            (SELECT * FROM graph_replay_receipt_input EXCEPT SELECT * FROM expected)
        )) THEN
        RAISE EXCEPTION 'incomplete graph preparation: replay inputs or indexes';
    END IF;
END
$$;
CREATE TRIGGER graph_search_evict_forgotten AFTER INSERT OR UPDATE ON forget_request
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_evict_forgotten();
DELETE FROM graph_search AS search
         USING forget_request AS request
         CROSS JOIN LATERAL unnest(request.targets) AS target(graph_id)
         WHERE request.state = 'live'
           AND search.unit = request.unit
           AND search.graph_id = target.graph_id;

-- Maintain the indexed claim revocation projection while old readers run.
CREATE TABLE graph_claim_revocation (
	unit TEXT NOT NULL,
	graph_id TEXT NOT NULL,
	PRIMARY KEY (unit, graph_id)
);
CREATE FUNCTION nora_graph_claim_family(p_unit text, p_id text) RETURNS SETOF text
        LANGUAGE sql STABLE STRICT AS $$
            WITH RECURSIVE preceding(id) AS (
                SELECT id FROM claim WHERE unit = p_unit AND id = p_id
                UNION
                SELECT c.replaces FROM claim c JOIN preceding p ON c.id = p.id
                 WHERE c.unit = p_unit AND c.replaces IS NOT NULL
            ), family(id) AS (
                SELECT id FROM preceding
                UNION
                SELECT c.id FROM claim c JOIN family f ON c.replaces = f.id
                 WHERE c.unit = p_unit
            )
            SELECT id FROM family
        $$;
CREATE FUNCTION nora_graph_refresh_claim_revocation(p_unit text, p_id text)
        RETURNS void LANGUAGE plpgsql VOLATILE STRICT AS $$
        DECLARE
            members text[];
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended(p_unit, 190193));
            SELECT array_agg(graph_id) INTO members
              FROM nora_graph_claim_family(p_unit, p_id) AS member(graph_id);
            IF members IS NULL THEN RETURN; END IF;
            IF EXISTS (SELECT FROM claim
                       WHERE unit = p_unit AND id = ANY(members) AND state = 'hidden')
            OR EXISTS (SELECT FROM forget_request
                       WHERE unit = p_unit AND state = 'live' AND targets && members) THEN
                INSERT INTO graph_claim_revocation(unit, graph_id)
                  SELECT p_unit, unnest(members) ON CONFLICT DO NOTHING;
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = ANY(members);
            ELSE
                DELETE FROM graph_claim_revocation
                  WHERE unit = p_unit AND graph_id = ANY(members);
            END IF;
        END
        $$;
CREATE FUNCTION nora_graph_inherit_claim_hide() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NEW; END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended(NEW.unit, 190193));
            IF NEW.state = 'live' AND (
                EXISTS (SELECT FROM graph_claim_revocation
                         WHERE unit = NEW.unit AND graph_id = NEW.replaces)
                OR nora_graph_revoked(NEW.unit, NEW.replaces)
            ) THEN
                NEW.state := 'hidden';
            END IF;
            RETURN NEW;
        END
        $$;
CREATE TRIGGER graph_claim_revocation_inherit BEFORE INSERT ON claim FOR EACH ROW
        EXECUTE FUNCTION nora_graph_inherit_claim_hide();
CREATE FUNCTION nora_graph_sync_claim_revocation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) <> 'off'
               OR current_setting('nora.row_history', true) IS NULL THEN
                PERFORM nora_graph_refresh_claim_revocation(NEW.unit, NEW.id);
            END IF;
            RETURN NULL;
        END
        $$;
CREATE TRIGGER graph_claim_revocation_insert AFTER INSERT ON claim FOR EACH ROW
        EXECUTE FUNCTION nora_graph_sync_claim_revocation();
CREATE TRIGGER graph_claim_revocation_update AFTER UPDATE OF state ON claim FOR EACH ROW
        WHEN (OLD.state IS DISTINCT FROM NEW.state
              AND (OLD.state = 'hidden' OR NEW.state = 'hidden'))
        EXECUTE FUNCTION nora_graph_sync_claim_revocation();
CREATE FUNCTION nora_graph_sync_forget_revocation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            previous text[];
            next_targets text[];
            target_unit text;
            target_id text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            IF TG_OP <> 'INSERT' AND OLD.state = 'live' THEN
                previous := OLD.targets;
            END IF;
            IF TG_OP <> 'DELETE' AND NEW.state = 'live' THEN
                next_targets := NEW.targets;
            END IF;
            target_unit := CASE WHEN TG_OP = 'DELETE' THEN OLD.unit ELSE NEW.unit END;
            FOR target_id IN SELECT DISTINCT unnest(previous || next_targets) ORDER BY 1 LOOP
                PERFORM nora_graph_refresh_claim_revocation(target_unit, target_id);
            END LOOP;
            RETURN NULL;
        END
        $$;
CREATE TRIGGER graph_claim_revocation_forget
        AFTER INSERT OR UPDATE OF state, targets OR DELETE ON forget_request FOR EACH ROW
        EXECUTE FUNCTION nora_graph_sync_forget_revocation();

-- Require complete claim revocations and activate point probes in all readers.
DO $$
BEGIN
    IF (WITH seeds(unit, id) AS (
            SELECT unit, id FROM claim WHERE state = 'hidden'
            UNION
            SELECT unit, unnest(targets) FROM forget_request WHERE state = 'live'
        ), expected AS (
            SELECT s.unit, member.graph_id FROM seeds s
            CROSS JOIN LATERAL nora_graph_claim_family(s.unit, s.id) AS member(graph_id)
        )
        SELECT EXISTS (
            (SELECT * FROM expected EXCEPT SELECT * FROM graph_claim_revocation)
            UNION ALL
            (SELECT * FROM graph_claim_revocation EXCEPT SELECT * FROM expected)
        )) THEN
        RAISE EXCEPTION 'incomplete graph preparation: claim revocations';
    END IF;
END
$$;
CREATE OR REPLACE FUNCTION nora_graph_revoked(
            p_unit text, p_id text, p_source text DEFAULT NULL, p_key text DEFAULT NULL
        ) RETURNS boolean LANGUAGE sql STABLE AS E'
            SELECT EXISTS (
                SELECT FROM graph_restore_revocation o WHERE
                    (o.unit = p_unit AND o.key_kind = ''graph'' AND o.key_value = p_id) OR
                    ((o.unit = p_unit OR o.unit = '''' OR p_unit IS NULL) AND o.key_kind = p_source
                        AND o.key_value = p_key)
            ) OR EXISTS (
                SELECT FROM forget_request f
                 WHERE f.unit = p_unit AND f.state = ''live'' AND f.targets @> ARRAY[p_id]
            ) OR EXISTS (
                SELECT FROM claim c WHERE c.unit = p_unit AND c.id = p_id
                   AND c.state = ''hidden''
           \x20
            ) OR EXISTS (
                SELECT FROM graph_claim_revocation r
                 WHERE r.unit = p_unit AND r.graph_id = p_id
   \x20
            ) OR EXISTS (
                SELECT FROM messages m WHERE m.unit = p_unit AND m.graph_id = p_id AND (
                    m.hidden_at IS NOT NULL OR EXISTS (
                        SELECT FROM graph_restore_revocation o
                         WHERE (o.unit = p_unit OR o.unit = '''') AND o.key_kind = ''messages''
                           AND o.key_value = m.id::text
                    )
                )
            )
        ';

-- Build the due guess access path before the reader cutover.
CREATE INDEX idx_q_due_guess_window ON claim (unit, window_end, id) WHERE part = 'guess' AND state IN ('live', 'awaiting_weighing');

-- Add indexed availability for Rollup rows built before an input was revoked.
CREATE TABLE graph_aggregate_revocation (
	unit TEXT NOT NULL,
	family TEXT NOT NULL,
	native_key TEXT NOT NULL,
	build_id BIGINT NOT NULL,
	revoked_at TIMESTAMP WITH TIME ZONE NOT NULL,
	restored BOOLEAN NOT NULL,
	PRIMARY KEY (unit, family, native_key)
);
CREATE INDEX idx_graph_aggregate_revocation_build ON graph_aggregate_revocation (build_id);
CREATE FUNCTION nora_aggregate_unavailable(p_unit text, p_family text, p_native text)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (SELECT FROM graph_aggregate_revocation r
                           WHERE r.unit IN (coalesce(p_unit, ''), '')
                             AND r.family = p_family AND r.native_key = p_native)
        $$;
CREATE FUNCTION nora_mark_message_rollups(
            p_unit text, p_item jsonb, p_at timestamptz, p_restored boolean, p_family text
        ) RETURNS void LANGUAGE sql AS E'
            WITH parent AS (
                SELECT (p_item->>''id'')::bigint AS id, p_item->>''platform'' AS platform,
                       p_item->>''conversation_id'' AS room, (p_item->>''ts'')::bigint AS ts
            ), touches(room, ts) AS (
                SELECT CASE WHEN room IS NOT NULL THEN concat(platform, '':'', room) END, ts
                FROM parent
                UNION ALL
                SELECT concat(r.platform, '':'', r.conversation_id), r.ts FROM parent p
                JOIN messages r ON (r.platform, r.conversation_id, r.quoted_ts) =
                                   (p.platform, p.room, p.ts)
                UNION ALL
                SELECT concat(p.platform, '':'', p.room), r.ts FROM parent p
                JOIN message_reaction r ON r.message_id = p.id
                UNION ALL
                SELECT concat(p.platform, '':'', p.room), e.ts FROM parent p
                JOIN message_edit e ON e.message_id = p.id
                UNION ALL
                SELECT concat(p.platform, '':'', p.room), d.ts FROM parent p
                JOIN message_delete d ON d.message_id = p.id
            )
            INSERT INTO graph_aggregate_revocation
                (unit, family, native_key, build_id, revoked_at, restored)
           \x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_daybook'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_daybook a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_family IS NULL OR p_family = ''rollup_daybook'') AND EXISTS (SELECT FROM touches touch WHERE (touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) AND (touch.room IS NULL OR a.rooms ? touch.room)))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_tie'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_tie a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_family IS NULL OR p_family = ''rollup_tie'') AND EXISTS (SELECT FROM touches touch WHERE (touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) AND (touch.room IS NULL OR a.build_lineage @> jsonb_build_array(jsonb_build_array(''message'', NULL, touch.room)))))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_response'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_response a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_family IS NULL OR p_family = ''rollup_response'') AND EXISTS (SELECT FROM touches touch WHERE (touch.ts IS NULL OR (a.valid_from_ms <= touch.ts AND touch.ts <= a.valid_to_ms)) AND (touch.room IS NULL OR concat(a.platform, '':'', a.conversation_id) = touch.room)))
   \x20
            ON CONFLICT (unit, family, native_key) DO UPDATE SET
                revoked_at = greatest(graph_aggregate_revocation.revoked_at, excluded.revoked_at),
                restored = graph_aggregate_revocation.restored OR excluded.restored;
        ';
CREATE FUNCTION nora_mark_presence_rollups(
            p_unit text, p_subject text, p_start bigint, p_end bigint, p_at timestamptz,
            p_restored boolean
        ) RETURNS void LANGUAGE sql AS E'
            INSERT INTO graph_aggregate_revocation
                (unit, family, native_key, build_id, revoked_at, restored)
           \x20
        SELECT coalesce(a.unit, p_unit, ''''), ''presence_stays'', a.id::text, a.build_id, p_at,
               p_restored
        FROM presence_stays a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (a.started_ts IS NULL OR p_end IS NULL OR a.started_ts <= p_end) AND (a.ended_ts IS NULL OR p_start IS NULL OR a.ended_ts >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''presence_trips'', a.id::text, a.build_id, p_at,
               p_restored
        FROM presence_trips a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (a.started_ts IS NULL OR p_end IS NULL OR a.started_ts <= p_end) AND (a.ended_ts IS NULL OR p_start IS NULL OR a.ended_ts >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''presence_derived_places'', a.id::text, a.build_id, p_at,
               p_restored
        FROM presence_derived_places a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (a.first_seen_ts IS NULL OR p_end IS NULL OR a.first_seen_ts <= p_end) AND (a.last_seen_ts IS NULL OR p_start IS NULL OR a.last_seen_ts >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''presence_corridors'', a.id::text, a.build_id, p_at,
               p_restored
        FROM presence_corridors a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''presence_occupancy'', a.id::text, a.build_id, p_at,
               p_restored
        FROM presence_occupancy a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''presence_place_rhythm'', jsonb_build_array(a.subject_id, a.place_id)::text, a.build_id, p_at,
               p_restored
        FROM presence_place_rhythm a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.subject_id = p_subject)) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_colocation'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_colocation a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (p_subject = ANY(a.persons))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_outing'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_outing a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (p_subject = ANY(a.persons))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_daybook'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_daybook a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (a.person_id = p_subject OR p_subject = ANY(a.with_persons))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
     UNION ALL\x20
        SELECT coalesce(a.unit, p_unit, ''''), ''rollup_tie'', a.id::text, a.build_id, p_at,
               p_restored
        FROM rollup_tie a JOIN rollup_build b ON b.id = a.build_id
        WHERE (p_unit IS NULL OR a.unit IS NULL OR a.unit = p_unit)
            AND b.created_at <= p_at AND b.status <> ''abandoned'' AND ((p_subject IS NULL OR (p_subject IN (a.person_a, a.person_b))) AND (NULL IS NULL OR p_end IS NULL OR NULL <= p_end) AND (NULL IS NULL OR p_start IS NULL OR NULL >= p_start))
   \x20
            ON CONFLICT (unit, family, native_key) DO UPDATE SET
                revoked_at = greatest(graph_aggregate_revocation.revoked_at, excluded.revoked_at),
                restored = graph_aggregate_revocation.restored OR excluded.restored;
        ';
CREATE FUNCTION nora_mark_aggregate_target(
            p_unit text, p_graph text, p_native_message bigint, p_at timestamptz,
            p_restored boolean
        ) RETURNS void LANGUAGE plpgsql AS $$
        DECLARE
            source text;
            item jsonb;
            parent jsonb;
        BEGIN
            IF p_native_message IS NOT NULL THEN
                source := 'messages';
                SELECT to_jsonb(m) INTO item FROM messages m WHERE id = p_native_message;
            ELSE
                SELECT table_name INTO source FROM registry WHERE unit = p_unit AND id = p_graph;
                IF source IN ('messages', 'message_edit', 'message_reaction', 'message_delete', 'presence_stays', 'presence_trips', 'presence_derived_places', 'presence_places', 'presence_corridors', 'presence_occupancy', 'presence_place_rhythm', 'social_item', 'social_poll', 'source_health') THEN
                    EXECUTE format('SELECT to_jsonb(t) FROM %I t WHERE unit = $1 AND graph_id = $2 '
                                   'ORDER BY to_jsonb(t)->>''recorded_at'' DESC NULLS LAST LIMIT 1',
                                   source)
                    INTO item USING p_unit, p_graph;
                    IF item IS NULL THEN
                        SELECT h.image INTO item FROM row_history h
                        WHERE h.table_name = source AND h.image->>'unit' = p_unit
                          AND coalesce(h.image->>'graph_id', h.image->>'id') = p_graph
                        ORDER BY h.recorded_at DESC, h.id DESC LIMIT 1;
                    END IF;
                ELSIF source IS NOT NULL THEN
                    RETURN;
                ELSE
                    -- An old source with no typed route cannot prove which family it fed.
                    IF NOT EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_graph) THEN
                        RETURN;
                    END IF;
                END IF;
            END IF;
            p_unit := coalesce(item->>'unit', p_unit);
            IF source IN ('presence_stays', 'presence_trips', 'presence_derived_places', 'presence_places', 'presence_corridors', 'presence_occupancy', 'presence_place_rhythm', 'source_health') OR source IS NULL THEN
                PERFORM nora_mark_presence_rollups(
                    p_unit, item->>'subject_id',
                    coalesce(item->>'started_ts', item->>'first_seen_ts')::bigint,
                    coalesce(item->>'ended_ts', item->>'last_seen_ts')::bigint,
                    p_at, p_restored);
            END IF;
            IF source IN ('message_edit', 'message_reaction', 'message_delete') THEN
                SELECT to_jsonb(m) INTO parent FROM messages m
                WHERE m.id = (item->>'message_id')::bigint;
                item := jsonb_build_object('platform', parent->>'platform',
                                           'conversation_id', parent->>'conversation_id',
                                           'ts', item->>'ts');
            END IF;
            IF source IN ('social_item', 'social_poll') THEN
                -- Account history supplies the posted-count coverage for the daybook.
                PERFORM nora_mark_message_rollups(p_unit, NULL, p_at, p_restored, 'rollup_daybook');
            ELSIF source = 'source_health' THEN
                PERFORM nora_mark_message_rollups(
                    p_unit, NULL, p_at, p_restored, 'rollup_response');
            ELSIF source NOT IN ('presence_stays', 'presence_trips', 'presence_derived_places', 'presence_places', 'presence_corridors', 'presence_occupancy', 'presence_place_rhythm') OR source IS NULL THEN
                PERFORM nora_mark_message_rollups(p_unit, item, p_at, p_restored, NULL);
            END IF;
            IF NOT p_restored THEN
                INSERT INTO graph_aggregate_revocation
                    (unit, family, native_key, build_id, revoked_at, restored)
                SELECT '', 'rollup_build', id::text, id, p_at, false FROM rollup_build
                WHERE status IN ('current', 'building') AND created_at <= p_at
                ON CONFLICT (unit, family, native_key) DO UPDATE SET
                    revoked_at = greatest(graph_aggregate_revocation.revoked_at,
                                          excluded.revoked_at);
            END IF;
        END
        $$;
CREATE FUNCTION nora_rollup_input_revoked() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            target text;
            instant timestamptz;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN
                RETURN NULL;
            END IF;
            PERFORM pg_advisory_xact_lock(190197);
            instant := clock_timestamp();
            IF TG_TABLE_NAME = 'forget_request' THEN
                FOREACH target IN ARRAY NEW.targets LOOP
                    PERFORM nora_mark_aggregate_target(NEW.unit, target, NULL, instant, false);
                END LOOP;
            ELSIF TG_TABLE_NAME = 'messages' THEN
                PERFORM nora_mark_aggregate_target(NEW.unit, NULL, NEW.id, instant, false);
            ELSE
                PERFORM nora_mark_aggregate_target(NEW.unit, NEW.graph_id, NULL, instant, false);
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER rollup_input_forgotten AFTER INSERT OR UPDATE OF state, targets
            ON forget_request FOR EACH ROW WHEN (NEW.state = 'live')
            EXECUTE FUNCTION nora_rollup_input_revoked();
        CREATE TRIGGER rollup_message_hidden AFTER UPDATE OF hidden_at, state
            ON messages FOR EACH ROW WHEN (
                (NEW.hidden_at IS NOT NULL AND OLD.hidden_at IS DISTINCT FROM NEW.hidden_at)
                OR (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            ) EXECUTE FUNCTION nora_rollup_input_revoked();
        CREATE TRIGGER rollup_message_hidden_on_insert AFTER INSERT ON messages
            FOR EACH ROW WHEN (NEW.hidden_at IS NOT NULL OR NEW.state = 'hidden')
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_stays
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_trips
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_derived_places
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_places
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_corridors
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_occupancy
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();
CREATE TRIGGER rollup_presence_hidden AFTER UPDATE OF state ON presence_place_rhythm
            FOR EACH ROW WHEN (NEW.state = 'hidden' AND OLD.state IS DISTINCT FROM NEW.state)
            EXECUTE FUNCTION nora_rollup_input_revoked();

-- Validate the prepared Rollup revocation state before readers can use it.
-- The only revocations predating graph registration are native message hides.
-- Apply the preparation pass before activating readers, including its bound.
DO $$
DECLARE
    hidden record;
BEGIN
    IF current_setting('nora.prepare_graph') = 'on' OR (SELECT EXISTS (SELECT FROM rollup_build)
           AND (EXISTS (SELECT FROM forget_request WHERE state = 'live')
                OR EXISTS (SELECT FROM messages WHERE hidden_at IS NOT NULL OR state = 'hidden'))) THEN
        IF (SELECT count(*) FROM messages WHERE hidden_at IS NOT NULL) > 100000 THEN
            RAISE EXCEPTION 'the current Rollup revocation set exceeds the bound';
        END IF;
        FOR hidden IN SELECT id, hidden_at FROM messages WHERE hidden_at IS NOT NULL ORDER BY id LOOP
            PERFORM nora_mark_aggregate_target(NULL, NULL, hidden.id,
                                              to_timestamp(hidden.hidden_at / 1000.0), false);
        END LOOP;
        INSERT INTO graph_aggregate_revocation
            (unit, family, native_key, build_id, revoked_at, restored)
        VALUES ('', 'preparation', 'complete', 0, clock_timestamp(), false);
        IF NOT nora_aggregate_unavailable('', 'preparation', 'complete') THEN
            RAISE EXCEPTION 'Rollup revocation preparation is incomplete';
        END IF;
    END IF;
END
$$;

-- Index a message-room requirement from the existing graph search lineage.
CREATE OR REPLACE FUNCTION nora_graph_lineage_room(lineage jsonb)
    RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
        SELECT CASE
            WHEN CASE WHEN jsonb_typeof(entry) = 'array'
                      THEN jsonb_array_length(entry) = 3 ELSE false END
              AND entry->0 = '"message"'::jsonb
              AND jsonb_typeof(entry->1) IN ('null', 'string')
              AND jsonb_typeof(entry->2) = 'string'
            THEN entry->>2
            ELSE ''
        END
        FROM (SELECT coalesce(lineage->'row'->0, lineage->0) AS entry) head
    $$;
CREATE STATISTICS IF NOT EXISTS stat_graph_search_lineage_room
        ON (nora_graph_lineage_room(lineage)) FROM graph_search;
CREATE INDEX idx_graph_search_lineage_room ON graph_search (unit, embedding_model, nora_graph_lineage_room(lineage), graph_id) WHERE embedding IS NOT NULL;

-- Store the indexed vector prefix beside graph search's scope planes.
ALTER TABLE graph_search ADD COLUMN embedding_prefix halfvec(256);
ALTER TABLE graph_search ALTER COLUMN embedding_prefix SET STORAGE PLAIN;
CREATE FUNCTION nora_graph_search_short_vector() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.embedding_prefix := subvector(NEW.embedding, 1, 256)::halfvec(256);
            RETURN NEW;
        END
        $$;
CREATE TRIGGER graph_search_short_vector
        BEFORE INSERT OR UPDATE OF embedding, embedding_prefix ON graph_search
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_short_vector();

-- Reject cutover until every stored embedding has its inline prefix.
DO $$
BEGIN
    IF (SELECT EXISTS (
            SELECT 1 FROM graph_search WHERE embedding IS NOT NULL AND embedding_prefix IS NULL
        )) THEN
        RAISE EXCEPTION 'incomplete graph preparation: short vectors';
    END IF;
END
$$;

-- Build the lexical room range index.
CREATE INDEX idx_graph_search_lexical_room ON graph_search (unit, nora_graph_lineage_room(lineage), exposure, origin_room, occurred_at, graph_id) WHERE table_name IS NOT NULL;

-- Expand older prepared search tables with the shared scalar room key.
CREATE OR REPLACE FUNCTION nora_graph_lineage_room(lineage jsonb)
    RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
        SELECT CASE
            WHEN CASE WHEN jsonb_typeof(entry) = 'array'
                      THEN jsonb_array_length(entry) = 3 ELSE false END
              AND entry->0 = '"message"'::jsonb
              AND jsonb_typeof(entry->1) IN ('null', 'string')
              AND jsonb_typeof(entry->2) = 'string'
            THEN entry->>2
            ELSE ''
        END
        FROM (SELECT coalesce(lineage->'row'->0, lineage->0) AS entry) head
    $$;
ALTER TABLE graph_search ADD COLUMN IF NOT EXISTS lineage_room text;
CREATE FUNCTION nora_graph_search_room_key() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.lineage_room := nora_graph_lineage_room(NEW.lineage);
            RETURN NEW;
        END
        $$;
CREATE TRIGGER graph_search_room_key
        BEFORE INSERT OR UPDATE ON graph_search
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_room_key();
ALTER TABLE graph_search ADD CONSTRAINT ck_graph_search_lineage_room CHECK (lineage_room IS NOT NULL AND lineage_room = nora_graph_lineage_room(lineage)) NOT VALID;

-- Activate readers only after the shared room key and its access paths are ready.
DO $$
BEGIN
    IF (SELECT EXISTS (SELECT 1 FROM graph_search WHERE lineage_room IS NULL)) THEN
        RAISE EXCEPTION 'incomplete graph preparation: search room keys';
    END IF;
END
$$;
CREATE INDEX idx_graph_search_vector_room_key ON graph_search
            (unit, embedding_model, lineage_room, graph_id) WHERE embedding IS NOT NULL;
CREATE INDEX idx_graph_search_lexical_room_key ON graph_search
            (unit, lineage_room, exposure, origin_room, occurred_at, graph_id)
            WHERE table_name IS NOT NULL;
DROP INDEX IF EXISTS idx_graph_search_lexical_room;
DROP INDEX IF EXISTS idx_graph_search_lexical_room_time;
DROP INDEX IF EXISTS idx_graph_search_lineage_room;
DROP INDEX IF EXISTS idx_graph_search_vector_room_time;
DROP STATISTICS IF EXISTS stat_graph_search_lineage_room;
ALTER TABLE graph_search VALIDATE CONSTRAINT ck_graph_search_lineage_room;

-- Activate newest-first lexical scope reads.
CREATE INDEX idx_graph_search_lexical_room_time ON graph_search
        (unit, lineage_room, (coalesce(occurred_at, asserted_at)) DESC, graph_id)
        INCLUDE (occurred_at, asserted_at) WHERE table_name IS NOT NULL;
DROP INDEX IF EXISTS idx_graph_search_lexical_room;
DROP INDEX IF EXISTS idx_graph_search_lexical_room_key;
DROP INDEX IF EXISTS idx_graph_search_lineage_room;
DROP INDEX IF EXISTS idx_graph_search_vector_room_time;
DROP STATISTICS IF EXISTS stat_graph_search_lineage_room;

-- Seek the vector search window through the room-key index.
CREATE INDEX idx_graph_search_vector_room_time ON graph_search
        (unit, embedding_model, lineage_room, (coalesce(occurred_at, asserted_at)) DESC, graph_id)
        INCLUDE (occurred_at, asserted_at) WHERE embedding IS NOT NULL;
DROP INDEX IF EXISTS idx_graph_search_lexical_room;
DROP INDEX IF EXISTS idx_graph_search_lexical_room_key;
DROP INDEX IF EXISTS idx_graph_search_lineage_room;
DROP INDEX IF EXISTS idx_graph_search_vector_room_key;
DROP STATISTICS IF EXISTS stat_graph_search_lineage_room;

-- Track the unit and source of each live media revocation.
CREATE TABLE graph_media_revocation (
	unit TEXT NOT NULL,
	sha256 TEXT NOT NULL,
	owner_kind TEXT NOT NULL,
	owner_id TEXT NOT NULL,
	PRIMARY KEY (unit, sha256, owner_kind, owner_id)
);
CREATE INDEX idx_graph_media_revocation_owner ON graph_media_revocation (owner_kind, owner_id);
CREATE INDEX idx_graph_media_revocation_digest ON graph_media_revocation (sha256);
CREATE FUNCTION nora_attachment_digests(p_media text) RETURNS SETOF text
        LANGUAGE sql IMMUTABLE AS $$
            WITH decoded AS (
                SELECT CASE WHEN pg_input_is_valid(p_media, 'jsonb')
                            THEN p_media::jsonb END AS data
            )
            SELECT DISTINCT item->>'sha256' FROM decoded
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(data) = 'array' THEN data ELSE '[]'::jsonb END
            ) AS item WHERE item->>'sha256' ~ '^[0-9a-f]{64}$'
        $$;
        CREATE FUNCTION nora_forgotten_message_media(p_unit text, p_targets text[])
        RETURNS SETOF text LANGUAGE sql STABLE AS $$
            SELECT digest FROM messages m
            CROSS JOIN LATERAL nora_attachment_digests(m.media_json) AS digest
            WHERE m.unit = p_unit AND m.graph_id = ANY(p_targets)
            UNION
            SELECT digest FROM row_history h
            CROSS JOIN LATERAL nora_attachment_digests(h.image->>'media_json') AS digest
            WHERE h.table_name = 'messages' AND h.image->>'unit' = p_unit
              AND h.image->>'graph_id' = ANY(p_targets)
        $$;
        CREATE FUNCTION nora_media_revoked(p_unit text, p_sha text)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (SELECT FROM graph_media_revocation r
                           WHERE r.sha256 = p_sha AND (p_unit IS NULL OR r.unit = p_unit))
            OR EXISTS (SELECT FROM graph_restore_revocation r
                       WHERE r.key_kind = 'media_objects' AND r.key_value = p_sha
                         AND (p_unit IS NULL OR r.unit = p_unit OR r.unit = ''))
        $$;
        CREATE VIEW graph_media_revocation_candidates AS
            SELECT m.unit, digest AS sha256, 'hide'::text AS owner_kind, m.id::text AS owner_id
            FROM messages m
            CROSS JOIN LATERAL nora_attachment_digests(m.media_json) AS digest
            WHERE m.unit IS NOT NULL AND (m.hidden_at IS NOT NULL OR m.state = 'hidden')
            UNION ALL
            SELECT f.unit, digest, 'forget', f.id::text FROM forget_request f
            CROSS JOIN LATERAL nora_forgotten_message_media(f.unit, f.targets) AS digest
            WHERE f.state = 'live';
CREATE FUNCTION nora_sync_hidden_message_media() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            IF NEW.hidden_at IS NULL AND NEW.state <> 'hidden' THEN
                IF TG_OP = 'INSERT' THEN RETURN NULL; END IF;
                IF OLD.hidden_at IS NULL AND OLD.state <> 'hidden' THEN RETURN NULL; END IF;
            END IF;
            PERFORM pg_advisory_xact_lock(190203);
            IF NEW.hidden_at IS NULL AND NEW.state <> 'hidden' THEN
                DELETE FROM graph_media_revocation
                WHERE owner_kind = 'hide' AND owner_id = NEW.id::text;
            ELSIF NEW.unit IS NOT NULL THEN
                INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
                SELECT NEW.unit, digest, 'hide', NEW.id::text
                FROM nora_attachment_digests(NEW.media_json) AS digest
                ON CONFLICT DO NOTHING;
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_media_message_hide
        AFTER INSERT OR UPDATE OF hidden_at, state, unit, media_json ON messages
        FOR EACH ROW EXECUTE FUNCTION nora_sync_hidden_message_media();
CREATE FUNCTION nora_sync_forgotten_media() RETURNS trigger
        LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            PERFORM pg_advisory_xact_lock(190203);
            IF TG_OP <> 'INSERT' THEN
                DELETE FROM graph_media_revocation
                WHERE owner_kind = 'forget' AND owner_id = OLD.id::text;
            END IF;
            IF TG_OP <> 'DELETE' AND NEW.state = 'live' THEN
                INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
                SELECT NEW.unit, digest, 'forget', NEW.id::text
                FROM nora_forgotten_message_media(NEW.unit, NEW.targets) AS digest
                ON CONFLICT DO NOTHING;
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_media_forget
        AFTER INSERT OR UPDATE OF targets, state, unit OR DELETE ON forget_request
        FOR EACH ROW EXECUTE FUNCTION nora_sync_forgotten_media();

-- Activate unit-scoped attachment reads only after live keys are prepared.
DO $$
BEGIN
    IF (SELECT EXISTS (
            SELECT unit, sha256, owner_kind, owner_id FROM graph_media_revocation_candidates
            EXCEPT SELECT unit, sha256, owner_kind, owner_id FROM graph_media_revocation
        )) THEN
        RAISE EXCEPTION 'incomplete graph preparation: media revocations';
    END IF;
END
$$;

-- Retire the participation trigger's per-room cursor table.
LOCK TABLE participation_window_state IN ACCESS EXCLUSIVE MODE;
DELETE FROM participation_window_state;
DROP TABLE participation_window_state;

-- Store exchange episodes and project their searchable transcript.
ALTER TABLE entity DROP CONSTRAINT ck_entity_pointer_kind;
ALTER TABLE entity ADD CONSTRAINT ck_entity_pointer_kind CHECK (pointer_kind IS NULL OR pointer_kind IN ('identity', 'room', 'unit', 'nora', 'source'));
CREATE TABLE graph_exchange (
	unit TEXT NOT NULL,
	graph_id TEXT NOT NULL,
	platform TEXT NOT NULL,
	conversation_id TEXT NOT NULL,
	text TEXT NOT NULL,
	first_ts BIGINT NOT NULL,
	first_id BIGINT NOT NULL,
	last_ts BIGINT NOT NULL,
	last_id BIGINT NOT NULL,
	members TEXT[] NOT NULL,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}' NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	kind TEXT DEFAULT 'aggregate' NOT NULL,
	basis TEXT DEFAULT 'computed' NOT NULL,
	state TEXT DEFAULT 'live' NOT NULL,
	exposure TEXT DEFAULT 'external' NOT NULL,
	writer TEXT DEFAULT 'SqlExchanges' NOT NULL,
	origin_room TEXT,
	replaces TEXT,
	reasoning TEXT,
	confidence TEXT,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	PRIMARY KEY (unit, graph_id),
	CONSTRAINT fk_graph_exchange_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_graph_exchange_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_graph_exchange_graph_replaces UNIQUE (replaces),
	CONSTRAINT ck_graph_exchange_graph_kind CHECK (kind = 'aggregate'),
	CONSTRAINT ck_graph_exchange_graph_basis CHECK (basis = 'computed'),
	CONSTRAINT ck_graph_exchange_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_graph_exchange_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_graph_exchange_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
	CONSTRAINT ck_graph_exchange_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL)),
	CONSTRAINT ck_graph_exchange_graph_state CHECK (state IN ('live', 'tombstoned')),
	CONSTRAINT ck_graph_exchange_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator'))
);
CREATE INDEX idx_q_graph_exchange_graph ON graph_exchange (unit, graph_id);
CREATE INDEX idx_graph_exchange_room_start ON graph_exchange (unit, platform, conversation_id, first_ts, first_id);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON graph_exchange FOR EACH ROW EXECUTE FUNCTION nora_row_history('unit', 'graph_id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON graph_exchange
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE FUNCTION nora_exchange_revoked(p_unit text, p_members jsonb)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (
                SELECT FROM jsonb_array_elements_text(p_members) member(id)
                WHERE nora_graph_revoked(p_unit, member.id)
                   OR NOT EXISTS (SELECT FROM registry r
                                  WHERE (r.unit, r.id) = (p_unit, member.id)
                                    AND r.state = 'live')
            )
        $$;
ALTER FUNCTION nora_graph_search_refresh(text, text, text)
        RENAME TO nora_graph_search_refresh_before_exchange;
CREATE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
        RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE candidate graph_search;
        BEGIN
            IF p_source IS DISTINCT FROM 'graph_exchange' THEN
                PERFORM nora_graph_search_refresh_before_exchange(p_unit, p_id, p_source);
                RETURN;
            END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            SELECT p.* INTO candidate
            FROM graph_exchange e CROSS JOIN LATERAL
                nora_graph_search_project(
                    e.unit, e.graph_id, p_source, to_jsonb(e), ARRAY['text']
                ) p
            WHERE (e.unit, e.graph_id) = (p_unit, p_id) AND e.state = 'live';
            IF candidate.text IS NULL THEN
                DELETE FROM graph_search WHERE (unit, graph_id) = (p_unit, p_id);
            ELSE
                DELETE FROM graph_search WHERE (unit, graph_id) = (p_unit, p_id)
                    AND text IS DISTINCT FROM candidate.text;
                INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, excluded_identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
                VALUES (p_unit, p_id, p_source, candidate.text, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.excluded_identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
                ON CONFLICT (graph_id, unit) DO UPDATE SET state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, excluded_identities = excluded.excluded_identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to;
            END IF;
        END
        $$;
CREATE TRIGGER graph_search_graph_exchange AFTER INSERT OR UPDATE OR DELETE
        ON graph_exchange FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id');

-- Index exchanges and computed episodes instead of lone messages.
CREATE OR REPLACE FUNCTION nora_graph_visibility_lock(p_unit text, p_id text)
        RETURNS void LANGUAGE sql VOLATILE STRICT AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(
                jsonb_build_array(p_unit, p_id)::text, 781507
            ))
            FROM (SELECT pg_advisory_xact_lock_shared(781507, 0)) AS every_item
            WHERE current_setting('nora.graph_visibility', true) IS DISTINCT FROM 'held'
        $$;
CREATE FUNCTION nora_graph_visibility_hold() RETURNS void LANGUAGE sql VOLATILE AS $$
            SELECT pg_advisory_xact_lock(781507, 0);
            SELECT set_config('nora.graph_visibility', 'held', true);
        $$;
DROP TRIGGER graph_search_sync ON messages;
DELETE FROM graph_search WHERE table_name = 'messages';
CREATE FUNCTION nora_graph_episode_image(p_source text, p_unit text, p_id text)
        RETURNS jsonb LANGUAGE sql STABLE AS $$
            SELECT CASE p_source
            WHEN 'presence_stays' THEN (
                SELECT to_jsonb(s) || jsonb_build_object(
                    'place_label', coalesce((
                        SELECT place.label FROM presence_derived_places place
                        WHERE place.id = s.place_id AND place.unit = s.unit
                          AND NOT nora_graph_revoked(s.unit, place.graph_id)
                          AND place.excluded_identities <@ s.excluded_identities
                          AND place.lineage = s.lineage
                    ), 'unlabelled place')
                )
                FROM presence_stays s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            WHEN 'presence_trips' THEN (
                SELECT to_jsonb(s) FROM presence_trips s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            WHEN 'rollup_colocation' THEN (
                SELECT to_jsonb(s) FROM rollup_colocation s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            WHEN 'rollup_outing' THEN (
                SELECT to_jsonb(s) FROM rollup_outing s
                WHERE s.unit = p_unit AND s.graph_id = p_id
                  AND s.build_id = (SELECT id FROM rollup_build WHERE status = 'current')
                LIMIT 1
            )
            END
        $$;
CREATE OR REPLACE FUNCTION nora_graph_search_refresh_before_exchange(
            p_unit text, p_id text, p_source text
        ) RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            parts text[];
            image jsonb;
            candidate graph_search;
        BEGIN
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            parts := CASE p_source WHEN 'presence_stays' THEN ARRAY['graph_id', 'subject_id', 'place_label', 'valid_from', 'valid_to']
WHEN 'presence_trips' THEN ARRAY['graph_id', 'subject_id', 'sequence', 'valid_from', 'valid_to']
WHEN 'rollup_colocation' THEN ARRAY['graph_id', 'persons', 'place_label', 'valid_from', 'valid_to']
WHEN 'rollup_outing' THEN ARRAY['graph_id', 'persons', 'place_label', 'district', 'city', 'valid_from', 'valid_to']
WHEN 'fetched_pages' THEN ARRAY['graph_id', 'url']
WHEN 'social_item' THEN ARRAY['graph_id', 'caption', 'alt_text']
WHEN 'nora_pass_output' THEN ARRAY['graph_id', 'content']
WHEN 'claim' THEN ARRAY['id', 'content']
WHEN 'intention' THEN ARRAY['id', 'done_when', 'holds_while', 'drop_when']
WHEN 'entity' THEN ARRAY['id', 'name', 'aliases'] ELSE NULL END;
            IF parts IS NOT NULL THEN
                IF p_source IN ('presence_stays', 'presence_trips', 'rollup_colocation', 'rollup_outing') THEN
                    image := nora_graph_episode_image(p_source, p_unit, p_id);
                ELSE
                    EXECUTE format(
                        'SELECT to_jsonb(s) FROM %I s WHERE s.unit = $1 AND s.%I = $2',
                        p_source, parts[1]
                    ) INTO image USING p_unit, p_id;
                END IF;
                candidate := nora_graph_search_project(p_unit, p_id, p_source,
                                                         image, parts[2:]);
            END IF;
            IF candidate.text IS NULL THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
            ELSE
                INSERT INTO graph_search (unit, graph_id, text, table_name, state, exposure, origin_room, identities, excluded_identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
                VALUES (p_unit, p_id, candidate.text, candidate.table_name, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.excluded_identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
                ON CONFLICT (graph_id, unit) DO UPDATE SET
                    text = excluded.text, table_name = excluded.table_name, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, excluded_identities = excluded.excluded_identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
                    embedding = CASE WHEN graph_search.text = excluded.text
                                     THEN graph_search.embedding END,
                    embedding_model = CASE WHEN graph_search.text = excluded.text
                                           THEN graph_search.embedding_model END,
                    embedded_at = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embedded_at END,
                    embed_attempts = CASE WHEN graph_search.text = excluded.text
                                          THEN graph_search.embed_attempts ELSE 0 END,
                    embed_error = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embed_error END,
                    embed_input = CASE WHEN graph_search.text = excluded.text
                                       THEN graph_search.embed_input END
                WHERE (graph_search.text, graph_search.table_name, graph_search.state, graph_search.exposure, graph_search.origin_room, graph_search.identities, graph_search.excluded_identities, graph_search.lineage, graph_search.occurred_at, graph_search.asserted_at, graph_search.valid_from, graph_search.valid_to) IS DISTINCT FROM
                      (excluded.text, excluded.table_name, excluded.state, excluded.exposure, excluded.origin_room, excluded.identities, excluded.excluded_identities, excluded.lineage, excluded.occurred_at, excluded.asserted_at, excluded.valid_from, excluded.valid_to);
            END IF;
        END
        $$;
CREATE FUNCTION nora_episode_search_sync() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            current_build bigint;
            target text;
            target_unit text;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            current_build := (SELECT id FROM rollup_build WHERE status = 'current');
            IF TG_OP <> 'DELETE' THEN
                IF NEW.build_id IS DISTINCT FROM current_build THEN RETURN NULL; END IF;
                target := NEW.graph_id;
                target_unit := NEW.unit;
            END IF;
            IF TG_OP <> 'INSERT' THEN
                IF OLD.build_id IS DISTINCT FROM current_build THEN RETURN NULL; END IF;
                PERFORM nora_graph_search_refresh(OLD.unit, OLD.graph_id, TG_TABLE_NAME);
            END IF;
            IF target IS NOT NULL THEN
                PERFORM nora_graph_search_refresh(target_unit, target, TG_TABLE_NAME);
            END IF;
            RETURN NULL;
        END
        $$;
CREATE FUNCTION nora_episode_search_sync_build(p_build bigint)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE
            source text;
            row record;
        BEGIN
            PERFORM nora_graph_visibility_hold();
            FOR source IN SELECT unnest(ARRAY[
                'presence_stays', 'presence_trips', 'rollup_colocation', 'rollup_outing'
            ]) LOOP
                EXECUTE format(
                    'DELETE FROM graph_search search WHERE search.table_name = %L '
                    'AND NOT EXISTS (SELECT FROM %I episode '
                    'WHERE episode.unit = search.unit '
                    'AND episode.graph_id = search.graph_id AND episode.build_id = %s)',
                    source, source, p_build
                );
                FOR row IN EXECUTE format(
                    'SELECT unit, graph_id FROM %I WHERE build_id = %s '
                    'AND unit IS NOT NULL AND graph_id IS NOT NULL ORDER BY unit, graph_id',
                    source, p_build
                ) LOOP
                    PERFORM nora_graph_search_refresh(row.unit, row.graph_id, source);
                END LOOP;
            END LOOP;
        END
        $$;
CREATE FUNCTION nora_episode_search_build_switch() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = 'current' AND OLD.status IS DISTINCT FROM NEW.status THEN
                PERFORM nora_episode_search_sync_build(NEW.id);
            END IF;
            RETURN NULL;
        END
        $$;
CREATE TRIGGER episode_search_build_switch AFTER UPDATE OF status ON rollup_build
        FOR EACH ROW EXECUTE FUNCTION nora_episode_search_build_switch();
CREATE TRIGGER episode_search_sync AFTER INSERT OR UPDATE OR DELETE ON presence_stays FOR EACH ROW EXECUTE FUNCTION nora_episode_search_sync();
CREATE TRIGGER episode_search_sync AFTER INSERT OR UPDATE OR DELETE ON presence_trips FOR EACH ROW EXECUTE FUNCTION nora_episode_search_sync();
CREATE TRIGGER episode_search_sync AFTER INSERT OR UPDATE OR DELETE ON rollup_colocation FOR EACH ROW EXECUTE FUNCTION nora_episode_search_sync();
CREATE TRIGGER episode_search_sync AFTER INSERT OR UPDATE OR DELETE ON rollup_outing FOR EACH ROW EXECUTE FUNCTION nora_episode_search_sync();
LOCK TABLE forget_request IN SHARE MODE;
SELECT nora_episode_search_sync_build(id) FROM rollup_build WHERE status = 'current';

-- Make each visual media sighting a searchable graph item.
CREATE TABLE media_item (
	message_id INTEGER NOT NULL,
	sha256 TEXT NOT NULL,
	media_type TEXT DEFAULT '' NOT NULL,
	size BIGINT DEFAULT '0' NOT NULL,
	filename TEXT,
	role TEXT DEFAULT '' NOT NULL,
	graph_id TEXT,
	unit TEXT,
	kind TEXT DEFAULT 'item' NOT NULL,
	basis TEXT DEFAULT 'observed' NOT NULL,
	state TEXT DEFAULT 'live' NOT NULL,
	exposure TEXT DEFAULT 'external' NOT NULL,
	writer TEXT DEFAULT 'SqlRecordStore' NOT NULL,
	origin_room TEXT,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}' NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	replaces TEXT,
	reasoning TEXT,
	confidence TEXT,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	CONSTRAINT pk_media_item PRIMARY KEY (message_id, sha256),
	CONSTRAINT media_item_message_id_fkey FOREIGN KEY(message_id) REFERENCES messages (id) ON DELETE CASCADE,
	CONSTRAINT fk_media_item_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_media_item_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_media_item_graph_replaces UNIQUE (replaces),
	CONSTRAINT ck_media_item_visual CHECK (split_part(media_type, '/', 1) IN ('image', 'video')),
	CONSTRAINT ck_media_item_graph_kind CHECK (kind = 'item'),
	CONSTRAINT ck_media_item_graph_basis CHECK (basis = 'observed'),
	CONSTRAINT ck_media_item_graph_state CHECK (state IN ('live', 'tombstoned')),
	CONSTRAINT ck_media_item_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
	CONSTRAINT ck_media_item_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_media_item_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_media_item_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL))
);
ALTER TABLE media_item ADD CONSTRAINT ck_media_item_graph_pair
        CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
CREATE INDEX idx_media_item_digest ON media_item (sha256);
CREATE INDEX idx_media_item_message ON media_item (message_id);
CREATE INDEX idx_q_media_item_graph ON media_item (unit, graph_id);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON media_item FOR EACH ROW EXECUTE FUNCTION nora_row_history('message_id', 'sha256');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON media_item
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
ALTER TABLE edge DROP CONSTRAINT ck_edge_type;
ALTER TABLE edge ADD CONSTRAINT ck_edge_type CHECK (type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches', 'closed_by', 'merged_into', 'grades', 'carries'));
ALTER TABLE graph_search DROP CONSTRAINT ck_graph_search_embed_input;
ALTER TABLE graph_search ADD CONSTRAINT ck_graph_search_embed_input CHECK (embed_input IS NULL OR embed_input IN ('text', 'bytes'));
ALTER FUNCTION nora_graph_search_refresh(text, text, text)
        RENAME TO nora_graph_search_refresh_before_media;
CREATE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
        RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            image jsonb;
            visible boolean;
            candidate graph_search;
        BEGIN
            IF p_source IS DISTINCT FROM 'media_item' THEN
                PERFORM nora_graph_search_refresh_before_media(p_unit, p_id, p_source);
                RETURN;
            END IF;
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            SELECT to_jsonb(mi) || jsonb_build_object(
                'title', coalesce(mo.title, ''), 'description', coalesce(mo.description, '')
            ) INTO image
            FROM media_item mi
            LEFT JOIN media_objects mo ON mo.sha256 = mi.sha256
            WHERE mi.unit = p_unit AND mi.graph_id = p_id AND mi.state = 'live';
            visible := image IS NOT NULL
                AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                            AND state = 'live')
                AND NOT nora_graph_revoked(p_unit, p_id, 'messages', image->>'message_id')
                AND NOT nora_media_revoked(p_unit, image->>'sha256');
            IF NOT visible THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
                RETURN;
            END IF;
            candidate := nora_graph_search_project(
                p_unit, p_id, p_source, image, ARRAY['title', 'description']
            );
            INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, excluded_identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
            VALUES (p_unit, p_id, p_source, coalesce(candidate.text, ''), candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.excluded_identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
            ON CONFLICT (graph_id, unit) DO UPDATE SET
                text = excluded.text, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, excluded_identities = excluded.excluded_identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
                embedding = CASE WHEN graph_search.embed_input = 'bytes'
                                 THEN graph_search.embedding END,
                embedding_model = CASE WHEN graph_search.embed_input = 'bytes'
                                       THEN graph_search.embedding_model END,
                embedded_at = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embedded_at END,
                embed_attempts = CASE WHEN graph_search.embed_input = 'bytes'
                                      THEN graph_search.embed_attempts ELSE 0 END,
                embed_error = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_error END,
                embed_input = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_input END;
        END
        $$;
CREATE TRIGGER graph_search_media_item AFTER INSERT OR UPDATE OR DELETE
        ON media_item FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id');
CREATE FUNCTION nora_media_reading_search_sync() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE row record;
        BEGIN
            IF current_setting('nora.row_history', true) = 'off' THEN RETURN NULL; END IF;
            FOR row IN SELECT unit, graph_id FROM media_item
                       WHERE sha256 = NEW.sha256 AND unit IS NOT NULL AND graph_id IS NOT NULL
            LOOP
                PERFORM nora_graph_search_refresh(row.unit, row.graph_id, 'media_item');
            END LOOP;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_search_media_reading
        AFTER INSERT OR UPDATE OF title, description ON media_objects
        FOR EACH ROW EXECUTE FUNCTION nora_media_reading_search_sync();
CREATE FUNCTION nora_media_revocation_search_sync() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE row record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                FOR row IN SELECT unit, graph_id FROM media_item
                           WHERE sha256 = OLD.sha256 AND unit = OLD.unit
                LOOP
                    PERFORM nora_graph_search_refresh(row.unit, row.graph_id, 'media_item');
                END LOOP;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                DELETE FROM graph_search search USING media_item mi
                WHERE search.unit = mi.unit AND search.graph_id = mi.graph_id
                  AND mi.unit = NEW.unit AND mi.sha256 = NEW.sha256;
            END IF;
            RETURN NULL;
        END
        $$;
        CREATE TRIGGER graph_search_media_revocation
        AFTER INSERT OR UPDATE OR DELETE ON graph_media_revocation
        FOR EACH ROW EXECUTE FUNCTION nora_media_revocation_search_sync();
SELECT nora_graph_visibility_hold();
WITH sightings AS MATERIALIZED (
        SELECT DISTINCT ON (m.id, blob.value->>'sha256')
               m.id AS message_id, m.unit, m.origin_room, m.identities, m.excluded_identities, m.exposure, m.occurred_at, m.asserted_at, m.valid_from, m.valid_to, m.rev_code, m.rev_instruction, m.rev_skill, m.rev_config, m.rev_identity, m.rev_policy,
               CASE WHEN m.lineage IN ('{}'::jsonb, '[]'::jsonb)
                    THEN jsonb_build_array(jsonb_build_array(
                        'message', NULL, m.platform || ':' || m.conversation_id))
                    ELSE m.lineage END AS lineage,
               blob.value->>'sha256' AS sha256,
               coalesce(blob.value->>'media_type', '') AS media_type,
               coalesce((blob.value->>'size')::bigint, 0) AS size,
               blob.value->>'filename' AS filename,
               coalesce(blob.value->>'role', '') AS role,
               'item:' || encode(sha256(convert_to(
                   json_build_array('media_item',
                       json_build_array(m.id, blob.value->>'sha256'))::text,
                   'UTF8')), 'hex') AS graph_id
        FROM messages m
        CROSS JOIN LATERAL nora_attachment_digests(m.media_json) digest
        JOIN LATERAL jsonb_array_elements(m.media_json::jsonb) blob
          ON blob.value->>'sha256' = digest
        WHERE m.unit IS NOT NULL AND m.graph_id IS NOT NULL
          AND m.state = 'live' AND m.hidden_at IS NULL
          AND split_part(coalesce(blob.value->>'media_type', ''), '/', 1) IN ('image', 'video')
          AND EXISTS (SELECT FROM registry r WHERE r.unit = m.unit AND r.id = m.graph_id
                      AND r.state = 'live')
          AND NOT nora_graph_revoked(m.unit, m.graph_id, 'messages', m.id::text)
          AND NOT nora_media_revoked(m.unit, blob.value->>'sha256')
        ORDER BY m.id, blob.value->>'sha256'
    )

    INSERT INTO registry (id, unit, kind, table_name, registered_at)
    SELECT s.graph_id, s.unit, 'item', 'media_item', coalesce(s.asserted_at, now())
    FROM sightings s
    WHERE NOT EXISTS (SELECT FROM registry r WHERE r.unit = s.unit AND r.id = s.graph_id)
    ON CONFLICT DO NOTHING;
WITH sightings AS MATERIALIZED (
        SELECT DISTINCT ON (m.id, blob.value->>'sha256')
               m.id AS message_id, m.unit, m.origin_room, m.identities, m.excluded_identities, m.exposure, m.occurred_at, m.asserted_at, m.valid_from, m.valid_to, m.rev_code, m.rev_instruction, m.rev_skill, m.rev_config, m.rev_identity, m.rev_policy,
               CASE WHEN m.lineage IN ('{}'::jsonb, '[]'::jsonb)
                    THEN jsonb_build_array(jsonb_build_array(
                        'message', NULL, m.platform || ':' || m.conversation_id))
                    ELSE m.lineage END AS lineage,
               blob.value->>'sha256' AS sha256,
               coalesce(blob.value->>'media_type', '') AS media_type,
               coalesce((blob.value->>'size')::bigint, 0) AS size,
               blob.value->>'filename' AS filename,
               coalesce(blob.value->>'role', '') AS role,
               'item:' || encode(sha256(convert_to(
                   json_build_array('media_item',
                       json_build_array(m.id, blob.value->>'sha256'))::text,
                   'UTF8')), 'hex') AS graph_id
        FROM messages m
        CROSS JOIN LATERAL nora_attachment_digests(m.media_json) digest
        JOIN LATERAL jsonb_array_elements(m.media_json::jsonb) blob
          ON blob.value->>'sha256' = digest
        WHERE m.unit IS NOT NULL AND m.graph_id IS NOT NULL
          AND m.state = 'live' AND m.hidden_at IS NULL
          AND split_part(coalesce(blob.value->>'media_type', ''), '/', 1) IN ('image', 'video')
          AND EXISTS (SELECT FROM registry r WHERE r.unit = m.unit AND r.id = m.graph_id
                      AND r.state = 'live')
          AND NOT nora_graph_revoked(m.unit, m.graph_id, 'messages', m.id::text)
          AND NOT nora_media_revoked(m.unit, blob.value->>'sha256')
        ORDER BY m.id, blob.value->>'sha256'
    )

    INSERT INTO media_item (
        message_id, sha256, media_type, size, filename, role, graph_id, unit,
        kind, basis, state, writer, origin_room, identities, excluded_identities, lineage, exposure, occurred_at, asserted_at, valid_from, valid_to, rev_code, rev_instruction, rev_skill, rev_config, rev_identity, rev_policy
    )
    SELECT s.message_id, s.sha256, s.media_type, s.size, s.filename, s.role, s.graph_id,
           s.unit, 'item', 'observed', 'live', 'SqlRecordStore', s.origin_room, s.identities, s.excluded_identities, s.lineage, s.exposure, s.occurred_at, s.asserted_at, s.valid_from, s.valid_to, s.rev_code, s.rev_instruction, s.rev_skill, s.rev_config, s.rev_identity, s.rev_policy
    FROM sightings s
    WHERE EXISTS (SELECT FROM registry r WHERE r.unit = s.unit AND r.id = s.graph_id
                  AND r.state = 'live')
    ON CONFLICT DO NOTHING;
WITH carried AS MATERIALIZED (
        SELECT mi.*, m.graph_id AS message_graph,
               'item-edge:' || encode(sha256(convert_to(
                   json_build_array('carries', m.graph_id, mi.graph_id)::text,
                   'UTF8')), 'hex') AS edge_id
        FROM media_item mi JOIN messages m ON m.id = mi.message_id
        WHERE mi.unit IS NOT NULL AND mi.graph_id IS NOT NULL AND mi.state = 'live'
          AND m.graph_id IS NOT NULL
    )

    INSERT INTO registry (id, unit, kind, table_name, registered_at)
    SELECT c.edge_id, c.unit, 'edge', 'edge', coalesce(c.asserted_at, now()) FROM carried c
    WHERE NOT EXISTS (SELECT FROM registry r WHERE r.unit = c.unit AND r.id = c.edge_id)
    ON CONFLICT DO NOTHING;
WITH carried AS MATERIALIZED (
        SELECT mi.*, m.graph_id AS message_graph,
               'item-edge:' || encode(sha256(convert_to(
                   json_build_array('carries', m.graph_id, mi.graph_id)::text,
                   'UTF8')), 'hex') AS edge_id
        FROM media_item mi JOIN messages m ON m.id = mi.message_id
        WHERE mi.unit IS NOT NULL AND mi.graph_id IS NOT NULL AND mi.state = 'live'
          AND m.graph_id IS NOT NULL
    )

    INSERT INTO edge (id, unit, kind, basis, state, writer, type, src_id, dst_id, origin_room, identities, excluded_identities, lineage, exposure, occurred_at, asserted_at, valid_from, valid_to, rev_code, rev_instruction, rev_skill, rev_config, rev_identity, rev_policy)
    SELECT mi.edge_id, mi.unit, 'edge', 'observed', 'live', 'SqlRecordStore', 'carries',
           mi.message_graph, mi.graph_id, mi.origin_room, mi.identities, mi.excluded_identities, mi.lineage, mi.exposure, mi.occurred_at, mi.asserted_at, mi.valid_from, mi.valid_to, mi.rev_code, mi.rev_instruction, mi.rev_skill, mi.rev_config, mi.rev_identity, mi.rev_policy
    FROM carried mi
    WHERE EXISTS (SELECT FROM registry r WHERE r.unit = mi.unit AND r.id = mi.edge_id
                  AND r.state = 'live')
    ON CONFLICT DO NOTHING;

-- Keep each unprovable replay input with its event time and origin room.
CREATE TABLE graph_replay_unknown_input (
	unit TEXT NOT NULL,
	graph_id TEXT NOT NULL,
	source TEXT NOT NULL,
	event_time TIMESTAMP WITH TIME ZONE,
	origin_room TEXT,
	CONSTRAINT pk_graph_replay_unknown_input PRIMARY KEY (unit, graph_id)
);
DELETE FROM graph_replay_ready_state;

-- Presence event items, and the collector's per-member sharing coverage they are proved on.
CREATE TABLE presence_event (
	id BIGINT GENERATED BY DEFAULT AS IDENTITY,
	subject_id TEXT NOT NULL,
	person_id TEXT NOT NULL,
	circle_id TEXT NOT NULL,
	event TEXT NOT NULL,
	episode_ts BIGINT NOT NULL,
	at_ts BIGINT NOT NULL,
	source_healthy BOOLEAN NOT NULL,
	proof_from_ts BIGINT NOT NULL,
	proof_to_ts BIGINT NOT NULL,
	graph_id TEXT,
	unit TEXT,
	kind TEXT DEFAULT 'item' NOT NULL,
	basis TEXT DEFAULT 'observed' NOT NULL,
	state TEXT DEFAULT 'live' NOT NULL,
	exposure TEXT DEFAULT 'internal' NOT NULL,
	writer TEXT DEFAULT 'SqlMobilityStore' NOT NULL,
	origin_room TEXT,
	identities TEXT[] DEFAULT '{}' NOT NULL,
	excluded_identities TEXT[] DEFAULT '{}' NOT NULL,
	lineage JSONB DEFAULT '{}' NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE,
	asserted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	replaces TEXT,
	reasoning TEXT,
	confidence TEXT,
	occasion TEXT,
	pass TEXT,
	trace TEXT,
	model TEXT,
	rev_code TEXT,
	rev_instruction TEXT,
	rev_skill TEXT,
	rev_config TEXT,
	rev_identity TEXT,
	rev_policy TEXT,
	PRIMARY KEY (id),
	CONSTRAINT fk_presence_event_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT fk_presence_event_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
	CONSTRAINT uq_presence_event_graph_replaces UNIQUE (replaces),
	CONSTRAINT ck_presence_event_kind CHECK (event IN ('stay_began', 'stay_ended', 'trip_began', 'trip_ended')),
	CONSTRAINT ck_presence_event_graph_kind CHECK (kind = 'item'),
	CONSTRAINT ck_presence_event_graph_basis CHECK (basis = 'observed'),
	CONSTRAINT ck_presence_event_graph_state CHECK (state IN ('live', 'tombstoned')),
	CONSTRAINT ck_presence_event_graph_exposure CHECK (exposure IN ('external', 'internal', 'operator')),
	CONSTRAINT ck_presence_event_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
	CONSTRAINT ck_presence_event_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
	CONSTRAINT ck_presence_event_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL))
);
ALTER TABLE presence_event ADD CONSTRAINT ck_presence_event_graph_pair
        CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID;
CREATE UNIQUE INDEX uq_presence_event_key ON presence_event (unit, subject_id, event, episode_ts) NULLS NOT DISTINCT;
CREATE INDEX idx_q_presence_event_graph ON presence_event (unit, graph_id);
CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON presence_event FOR EACH ROW EXECUTE FUNCTION nora_row_history('id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON presence_event
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
CREATE TABLE presence_member_state (
	id BIGINT GENERATED BY DEFAULT AS IDENTITY,
	circle_id TEXT NOT NULL,
	person_id TEXT NOT NULL,
	state TEXT NOT NULL,
	at_ms BIGINT NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
	PRIMARY KEY (id)
);
CREATE INDEX idx_presence_member_state_at ON presence_member_state (circle_id, person_id, at_ms);

-- One definition of a media item's reading, shared by the search trigger and the engine.
CREATE FUNCTION nora_media_reading_of(p_object jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object(
        'title', coalesce(p_object->>'title', ''),
        'description', coalesce(p_object->>'description', '')
    )
$$;
CREATE FUNCTION nora_media_reading(p_sha256 text) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT nora_media_reading_of(
        (SELECT to_jsonb(mo) FROM media_objects mo WHERE mo.sha256 = p_sha256)
    )
$$;
CREATE OR REPLACE FUNCTION nora_graph_search_refresh(
            p_unit text, p_id text, p_source text
        ) RETURNS void LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            image jsonb;
            visible boolean;
            candidate graph_search;
        BEGIN
            IF p_source IS DISTINCT FROM 'media_item' THEN
                PERFORM nora_graph_search_refresh_before_media(p_unit, p_id, p_source);
                RETURN;
            END IF;
            IF p_id IS NULL OR p_unit IS NULL THEN RETURN; END IF;
            PERFORM nora_graph_visibility_lock(p_unit, p_id);
            SELECT to_jsonb(mi) || nora_media_reading(mi.sha256) INTO image
            FROM media_item mi
            WHERE mi.unit = p_unit AND mi.graph_id = p_id AND mi.state = 'live';
            visible := image IS NOT NULL
                AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                            AND state = 'live')
                AND NOT nora_graph_revoked(p_unit, p_id, 'messages', image->>'message_id')
                AND NOT nora_media_revoked(p_unit, image->>'sha256');
            IF NOT visible THEN
                DELETE FROM graph_search WHERE unit = p_unit AND graph_id = p_id;
                RETURN;
            END IF;
            candidate := nora_graph_search_project(
                p_unit, p_id, p_source, image, ARRAY['title', 'description']
            );
            INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, excluded_identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
            VALUES (p_unit, p_id, p_source, coalesce(candidate.text, ''), candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.excluded_identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
            ON CONFLICT (graph_id, unit) DO UPDATE SET
                text = excluded.text, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, excluded_identities = excluded.excluded_identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
                embedding = CASE WHEN graph_search.embed_input = 'bytes'
                                 THEN graph_search.embedding END,
                embedding_model = CASE WHEN graph_search.embed_input = 'bytes'
                                       THEN graph_search.embedding_model END,
                embedded_at = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embedded_at END,
                embed_attempts = CASE WHEN graph_search.embed_input = 'bytes'
                                      THEN graph_search.embed_attempts ELSE 0 END,
                embed_error = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_error END,
                embed_input = CASE WHEN graph_search.embed_input = 'bytes'
                                   THEN graph_search.embed_input END;
        END
        $$;

-- Record each room's membership as seen, one row per change.
CREATE TABLE room_roster (
	id BIGINT GENERATED BY DEFAULT AS IDENTITY,
	platform TEXT NOT NULL,
	conversation_id TEXT NOT NULL,
	status TEXT NOT NULL,
	members JSONB,
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT room_roster_status_check CHECK (status IN ('ok', 'unreadable')),
	CONSTRAINT room_roster_members_check CHECK ((status = 'ok') = (members IS NOT NULL))
);
CREATE INDEX idx_room_roster_room_observed ON room_roster (platform, conversation_id, observed_at);

-- Share the bounded reading summary and keep its indexed text current.
CREATE OR REPLACE FUNCTION nora_media_reading_of(p_object jsonb) RETURNS jsonb
        LANGUAGE sql IMMUTABLE AS E'
           \x20
    SELECT jsonb_build_object(
        ''title'', coalesce(p_object->>''title'', ''''),
        ''description'', concat_ws(E''\\n'', summary, caveat),
        ''summary'', coalesce(summary, ''''),
        ''caveat'', coalesce(caveat, '''')
    )
    FROM (SELECT
        coalesce(nullif(p_object->>''description'', ''''),
            CASE WHEN length(p_object->>''content'') > 1000
                THEN left(p_object->>''content'', 1000) || ''…''
                ELSE nullif(p_object->>''content'', '''') END) AS summary,
        nullif(p_object->''provenance''->>''media_caveat'', '''') AS caveat
    ) AS reading

        ';
        CREATE OR REPLACE TRIGGER graph_search_media_reading
        AFTER INSERT OR UPDATE OF title, description, content, provenance ON media_objects
        FOR EACH ROW EXECUTE FUNCTION nora_media_reading_search_sync();
DO $$
        DECLARE changed record;
        BEGIN
            FOR changed IN
                SELECT gs.unit, gs.graph_id
                FROM graph_search gs
                JOIN media_item mi ON mi.unit = gs.unit AND mi.graph_id = gs.graph_id
                JOIN media_objects mo ON mo.sha256 = mi.sha256
                WHERE gs.table_name = 'media_item' AND gs.text IS DISTINCT FROM coalesce(
                    nora_graph_search_text(to_jsonb(mi) || nora_media_reading_of(to_jsonb(mo)),
                                           ARRAY['title', 'description']), '')
            LOOP
                PERFORM nora_graph_search_refresh(changed.unit, changed.graph_id, 'media_item');
            END LOOP;
        END
        $$;

-- Keep an intention's sentence and index its most recent endings.
ALTER TABLE intention ADD COLUMN content TEXT;
CREATE INDEX idx_intention_settled ON intention (unit, ended_at DESC, id) WHERE state = 'ended';
CREATE OR REPLACE FUNCTION nora_graph_search_project(
            p_unit text, p_id text, p_source text, p_image jsonb, p_fields text[]
        ) RETURNS graph_search LANGUAGE sql STABLE AS $$
            SELECT jsonb_populate_record(NULL::graph_search, p_image || jsonb_build_object(
                'unit', p_unit, 'graph_id', p_id, 'table_name', p_source,
                'text', CASE
                    WHEN p_image->>'hidden_at' IS NULL
                     AND EXISTS (SELECT FROM registry WHERE unit = p_unit AND id = p_id
                                  AND state = 'live')
                     AND NOT nora_graph_revoked(p_unit, p_id, p_source, p_image->>'id')
                    THEN nora_graph_search_text(p_image, CASE WHEN p_source = 'intention' AND NOT 'content' = ANY(p_fields) THEN array_prepend('content', p_fields) ELSE p_fields END)
                END
            ))
        $$;

-- Backfill wake claim subjects from their admitted person links.
WITH subjects AS (
            SELECT c.unit, c.id,
                   array_agg(DISTINCT p.pointer_ref ORDER BY p.pointer_ref) AS people
              FROM claim c
              JOIN edge e ON (e.unit, e.src_id) = (c.unit, c.id)
              JOIN entity p ON (p.unit, p.id) = (e.unit, e.dst_id)
             WHERE c.occasion IN ('wake', 'wake_history')
               AND c.state NOT IN ('hidden', 'tombstoned')
               AND e.type = 'about' AND e.state = 'live'
               AND p.pointer_kind = 'identity' AND p.state = 'admitted'
               AND NOT nora_graph_revoked(e.unit, e.id)
               AND NOT nora_graph_revoked(p.unit, p.id)
             GROUP BY c.unit, c.id
        )
        UPDATE claim c
           SET identities = ARRAY(
               SELECT DISTINCT person
                 FROM unnest(c.identities || s.people) AS person
                WHERE person IS NOT NULL ORDER BY person
           )
          FROM subjects s
         WHERE (c.unit, c.id) = (s.unit, s.id) AND NOT s.people <@ c.identities;

-- Allow location exposure and classify position-derived source rows.
ALTER TABLE presence_corridors DROP CONSTRAINT ck_presence_corridors_graph_exposure;
ALTER TABLE presence_corridors ADD CONSTRAINT ck_presence_corridors_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_derived_places DROP CONSTRAINT ck_presence_derived_places_graph_exposure;
ALTER TABLE presence_derived_places ADD CONSTRAINT ck_presence_derived_places_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_event DROP CONSTRAINT ck_presence_event_graph_exposure;
ALTER TABLE presence_event ADD CONSTRAINT ck_presence_event_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_occupancy DROP CONSTRAINT ck_presence_occupancy_graph_exposure;
ALTER TABLE presence_occupancy ADD CONSTRAINT ck_presence_occupancy_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_place_rhythm DROP CONSTRAINT ck_presence_place_rhythm_graph_exposure;
ALTER TABLE presence_place_rhythm ADD CONSTRAINT ck_presence_place_rhythm_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_places DROP CONSTRAINT ck_presence_places_graph_exposure;
ALTER TABLE presence_places ADD CONSTRAINT ck_presence_places_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_stays DROP CONSTRAINT ck_presence_stays_graph_exposure;
ALTER TABLE presence_stays ADD CONSTRAINT ck_presence_stays_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_trips DROP CONSTRAINT ck_presence_trips_graph_exposure;
ALTER TABLE presence_trips ADD CONSTRAINT ck_presence_trips_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE rollup_colocation DROP CONSTRAINT ck_rollup_colocation_graph_exposure;
ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE rollup_outing DROP CONSTRAINT ck_rollup_outing_graph_exposure;
ALTER TABLE rollup_outing ADD CONSTRAINT ck_rollup_outing_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE claim_support DROP CONSTRAINT ck_claim_support_graph_exposure;
ALTER TABLE claim_support ADD CONSTRAINT ck_claim_support_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE computer_events DROP CONSTRAINT ck_computer_events_graph_exposure;
ALTER TABLE computer_events ADD CONSTRAINT ck_computer_events_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE dispute DROP CONSTRAINT ck_dispute_graph_exposure;
ALTER TABLE dispute ADD CONSTRAINT ck_dispute_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE fetched_pages DROP CONSTRAINT ck_fetched_pages_graph_exposure;
ALTER TABLE fetched_pages ADD CONSTRAINT ck_fetched_pages_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE forget_request DROP CONSTRAINT ck_forget_request_graph_exposure;
ALTER TABLE forget_request ADD CONSTRAINT ck_forget_request_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE graph_exchange DROP CONSTRAINT ck_graph_exchange_graph_exposure;
ALTER TABLE graph_exchange ADD CONSTRAINT ck_graph_exchange_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE intention_verdict DROP CONSTRAINT ck_intention_verdict_graph_exposure;
ALTER TABLE intention_verdict ADD CONSTRAINT ck_intention_verdict_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE lesson_tally DROP CONSTRAINT ck_lesson_tally_graph_exposure;
ALTER TABLE lesson_tally ADD CONSTRAINT ck_lesson_tally_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE media_item DROP CONSTRAINT ck_media_item_graph_exposure;
ALTER TABLE media_item ADD CONSTRAINT ck_media_item_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE message_delete DROP CONSTRAINT ck_message_delete_graph_exposure;
ALTER TABLE message_delete ADD CONSTRAINT ck_message_delete_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE message_edit DROP CONSTRAINT ck_message_edit_graph_exposure;
ALTER TABLE message_edit ADD CONSTRAINT ck_message_edit_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE message_reaction DROP CONSTRAINT ck_message_reaction_graph_exposure;
ALTER TABLE message_reaction ADD CONSTRAINT ck_message_reaction_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE messages DROP CONSTRAINT ck_messages_graph_exposure;
ALTER TABLE messages ADD CONSTRAINT ck_messages_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE nora_act DROP CONSTRAINT ck_nora_act_graph_exposure;
ALTER TABLE nora_act ADD CONSTRAINT ck_nora_act_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE nora_act_outcome DROP CONSTRAINT ck_nora_act_outcome_graph_exposure;
ALTER TABLE nora_act_outcome ADD CONSTRAINT ck_nora_act_outcome_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE nora_pass_output DROP CONSTRAINT ck_nora_pass_output_graph_exposure;
ALTER TABLE nora_pass_output ADD CONSTRAINT ck_nora_pass_output_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE platform_object_state DROP CONSTRAINT ck_platform_object_state_graph_exposure;
ALTER TABLE platform_object_state ADD CONSTRAINT ck_platform_object_state_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE platform_observation DROP CONSTRAINT ck_platform_observation_graph_exposure;
ALTER TABLE platform_observation ADD CONSTRAINT ck_platform_observation_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE rollup_daybook DROP CONSTRAINT ck_rollup_daybook_graph_exposure;
ALTER TABLE rollup_daybook ADD CONSTRAINT ck_rollup_daybook_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE rollup_response DROP CONSTRAINT ck_rollup_response_graph_exposure;
ALTER TABLE rollup_response ADD CONSTRAINT ck_rollup_response_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE rollup_tie DROP CONSTRAINT ck_rollup_tie_graph_exposure;
ALTER TABLE rollup_tie ADD CONSTRAINT ck_rollup_tie_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE social_item DROP CONSTRAINT ck_social_item_graph_exposure;
ALTER TABLE social_item ADD CONSTRAINT ck_social_item_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE social_item_count DROP CONSTRAINT ck_social_item_count_graph_exposure;
ALTER TABLE social_item_count ADD CONSTRAINT ck_social_item_count_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE social_item_state DROP CONSTRAINT ck_social_item_state_graph_exposure;
ALTER TABLE social_item_state ADD CONSTRAINT ck_social_item_state_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE social_poll DROP CONSTRAINT ck_social_poll_graph_exposure;
ALTER TABLE social_poll ADD CONSTRAINT ck_social_poll_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE source_health DROP CONSTRAINT ck_source_health_graph_exposure;
ALTER TABLE source_health ADD CONSTRAINT ck_source_health_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE tool_call_log DROP CONSTRAINT ck_tool_call_log_graph_exposure;
ALTER TABLE tool_call_log ADD CONSTRAINT ck_tool_call_log_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE watch_result DROP CONSTRAINT ck_watch_result_graph_exposure;
ALTER TABLE watch_result ADD CONSTRAINT ck_watch_result_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE claim DROP CONSTRAINT ck_claim_exposure;
ALTER TABLE claim ADD CONSTRAINT ck_claim_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE edge DROP CONSTRAINT ck_edge_exposure;
ALTER TABLE edge ADD CONSTRAINT ck_edge_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE entity DROP CONSTRAINT ck_entity_exposure;
ALTER TABLE entity ADD CONSTRAINT ck_entity_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE intention DROP CONSTRAINT ck_intention_exposure;
ALTER TABLE intention ADD CONSTRAINT ck_intention_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator'));
ALTER TABLE presence_corridors ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_corridors SET exposure='location' WHERE presence_corridors.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_derived_places ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_derived_places SET exposure='location' WHERE presence_derived_places.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_event ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_event SET exposure='location' WHERE presence_event.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_occupancy ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_occupancy SET exposure='location' WHERE presence_occupancy.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_place_rhythm ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_place_rhythm SET exposure='location' WHERE presence_place_rhythm.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_places ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_places SET exposure='location' WHERE presence_places.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_stays ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_stays SET exposure='location' WHERE presence_stays.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE presence_trips ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE presence_trips SET exposure='location' WHERE presence_trips.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE rollup_colocation ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE rollup_colocation SET exposure='location' WHERE rollup_colocation.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);
ALTER TABLE rollup_outing ALTER COLUMN exposure SET DEFAULT 'location';
UPDATE rollup_outing SET exposure='location' WHERE rollup_outing.exposure = 'internal' AND (unit IS NULL) = (graph_id IS NULL);

-- Record the names a roster read listed for each member.
ALTER TABLE room_roster ADD COLUMN member_names JSONB;
ALTER TABLE room_roster ADD CONSTRAINT room_roster_member_names_check CHECK (status = 'ok' OR member_names IS NULL);

-- Mark a roster row rebuilt from messages rather than read from the platform.
ALTER TABLE room_roster ADD COLUMN rebuilt BOOLEAN DEFAULT false NOT NULL;

-- Retain unknown fulfilment on old acts whose replies could be heads-ups.
ALTER TABLE nora_act ADD COLUMN fulfils BOOLEAN;

-- Index the links registration moves when it copies a derived place or corridor per unit.
CREATE INDEX idx_presence_stays_place ON presence_stays (place_id);
CREATE INDEX idx_presence_trips_corridor ON presence_trips (corridor_id);
