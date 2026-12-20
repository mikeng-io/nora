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
-- A deed is withheld when what started it, the intention it served, what that rests on or a
-- folded row is forgotten. Retention alone never withholds it: what Nora did stays on record.
CREATE FUNCTION nora_deed_revoked(p_unit text, p_started text, p_intention text, p_items jsonb)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT nora_graph_revoked(p_unit, p_started) OR nora_graph_revoked(p_unit, p_intention)
                OR EXISTS (SELECT FROM edge e
                           WHERE e.unit = p_unit AND e.src_id = p_intention AND e.state = 'live'
                             AND e.type IN ('rests_on', 'cites')
                             AND nora_graph_revoked(p_unit, e.dst_id))
                OR EXISTS (SELECT FROM jsonb_array_elements_text(p_items) item(id)
                           WHERE nora_graph_revoked(p_unit, item.id))
        $$;
-- A handoff note is short-lived, so an expired trigger or dependency withholds it as well.
CREATE FUNCTION nora_handoff_note_revoked(p_unit text, p_started text, p_intention text)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT nora_deed_revoked(p_unit, p_started, p_intention, '[]'::jsonb)
                OR EXISTS (SELECT FROM registry r
                           WHERE r.unit = p_unit AND r.state = 'tombstoned'
                             AND (r.id IN (p_started, p_intention) OR r.id IN (
                                 SELECT e.dst_id FROM edge e
                                 WHERE e.unit = p_unit AND e.src_id = p_intention
                                   AND e.type IN ('rests_on', 'cites') AND e.state = 'live')))
        $$;
