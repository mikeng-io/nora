CREATE TABLE graph_deed (
    pass_id TEXT NOT NULL,
    room_key TEXT DEFAULT '' NOT NULL,
    revision INTEGER DEFAULT 1 NOT NULL,
    text TEXT NOT NULL,
    outcome TEXT NOT NULL,
    incomplete BOOLEAN DEFAULT false NOT NULL,
    needs_answer BOOLEAN DEFAULT false NOT NULL,
    started_by TEXT,
    intention_id TEXT,
    handoff_note_id TEXT,
    items TEXT[] DEFAULT '{}' NOT NULL,
    graph_id TEXT NOT NULL,
    kind TEXT DEFAULT 'aggregate' NOT NULL,
    basis TEXT DEFAULT 'computed' NOT NULL,
    reasoning TEXT,
    confidence TEXT,
    unit TEXT NOT NULL,
    origin_room TEXT,
    identities TEXT[] DEFAULT '{}' NOT NULL,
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
    CONSTRAINT pk_graph_deed PRIMARY KEY (unit, graph_id),
    CONSTRAINT ck_graph_deed_revision CHECK (revision >= 1),
    CONSTRAINT ck_graph_deed_outcome CHECK (outcome IN ('answered', 'silent', 'failed', 'cut_off')),
    CONSTRAINT ck_graph_deed_graph_kind CHECK (kind = 'aggregate'),
    CONSTRAINT ck_graph_deed_graph_basis CHECK (basis = 'computed'),
    CONSTRAINT ck_graph_deed_graph_state CHECK (state IN ('live', 'tombstoned')),
    CONSTRAINT ck_graph_deed_graph_exposure CHECK (exposure IN ('external', 'location', 'internal', 'operator')),
    CONSTRAINT ck_graph_deed_graph_reasoning CHECK (reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')),
    CONSTRAINT ck_graph_deed_graph_confidence CHECK (confidence IS NULL OR confidence IN ('low', 'medium', 'high')),
    CONSTRAINT ck_graph_deed_graph_inferred_detail CHECK ((basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)),
    CONSTRAINT fk_graph_deed_graph_registry FOREIGN KEY(graph_id, unit, kind) REFERENCES registry (id, unit, kind),
    CONSTRAINT fk_graph_deed_graph_replaces FOREIGN KEY(replaces, unit, kind) REFERENCES registry (id, unit, kind),
    CONSTRAINT uq_graph_deed_graph_replaces UNIQUE (replaces),
    CONSTRAINT ck_graph_deed_graph_pair CHECK ((unit IS NULL) = (graph_id IS NULL))
);
CREATE INDEX idx_graph_deed_room_time ON graph_deed (unit, origin_room, coalesce(occurred_at, asserted_at) DESC, graph_id);
CREATE INDEX idx_graph_deed_unit_time ON graph_deed (unit, coalesce(occurred_at, asserted_at) DESC, graph_id);
CREATE INDEX idx_q_graph_deed_graph ON graph_deed (unit, graph_id);
CREATE UNIQUE INDEX uq_graph_deed_pass_room ON graph_deed (unit, pass_id, room_key);
CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON graph_deed
    FOR EACH ROW EXECUTE FUNCTION nora_row_history('unit', 'graph_id');
CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON graph_deed
    FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate();
DROP TRIGGER IF EXISTS graph_search_sync ON nora_pass_output;
DELETE FROM graph_search WHERE table_name = 'nora_pass_output';
CREATE TRIGGER graph_search_sync AFTER INSERT OR DELETE OR UPDATE ON graph_deed
    FOR EACH ROW EXECUTE FUNCTION nora_graph_search_sync('graph_id', 'text');
