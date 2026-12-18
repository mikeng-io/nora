-- Copying history would give every retained reading a new recording time.
SET LOCAL nora.row_history = 'off';
LOCK TABLE source_health, registry, row_history IN ACCESS EXCLUSIVE MODE;

CREATE TEMP TABLE health_registration ON COMMIT DROP AS
    SELECT id, unit FROM registry WHERE table_name = 'source_health'
    UNION SELECT graph_id, unit FROM source_health WHERE graph_id IS NOT NULL;
CREATE UNIQUE INDEX ON health_registration (id, unit);
ANALYZE health_registration;

-- Every link to a registration must resolve before one is retired. A foreign key names its
-- own columns; a key held as text or inside a document is named here.
DO $$
DECLARE
    link record;
    found bigint;
    broken text[] := '{}';
BEGIN
    IF NOT EXISTS (SELECT FROM health_registration) THEN
        RETURN;
    END IF;
    FOR link IN
        SELECT c.table_name, c.column_name, format('t.%I', c.column_name) AS value,
               'direct' AS form
          FROM information_schema.columns c
          JOIN information_schema.tables b USING (table_schema, table_name)
         WHERE c.table_schema = 'public' AND b.table_type = 'BASE TABLE'
           AND c.data_type = 'text' AND c.column_name <> 'unit'
           AND c.table_name NOT IN ('source_health', 'registry', 'graph_restore_revocation')
           AND EXISTS (SELECT FROM information_schema.columns u
                        WHERE u.table_schema = 'public' AND u.table_name = c.table_name
                          AND u.column_name = 'unit')
        UNION ALL
        SELECT c.table_name, c.column_name, format('unnest(t.%I)', c.column_name), 'set'
          FROM information_schema.columns c
          JOIN information_schema.tables b USING (table_schema, table_name)
         WHERE c.table_schema = 'public' AND b.table_type = 'BASE TABLE' AND c.udt_name = '_text'
           AND c.column_name NOT IN ('identities', 'excluded_identities')
           -- A revocation may name a retired registration; it is carried over below.
           AND (c.table_name, c.column_name) <> ('forget_request', 'targets')
           AND EXISTS (SELECT FROM information_schema.columns u
                        WHERE u.table_schema = 'public' AND u.table_name = c.table_name
                          AND u.column_name = 'unit')
        UNION ALL
        SELECT d.name, d.field, format('jsonb_path_query(t.%I, ''strict $.**'') #>> ''{}''', d.field),
               'set'
          FROM (VALUES
              ('claim', 'content'), ('intention', 'done_when'), ('intention', 'holds_while'),
              ('intention', 'drop_when'), ('intention', 'trigger'), ('nora_pass_output', 'content'),
              ('nora_act_outcome', 'result'), ('forget_request', 'blocked'),
              ('cognition_self_wake', 'subject_rows')) d(name, field)
        UNION ALL
        SELECT 'graph_replay_receipt', 'inputs', 'jsonb_object_keys(t.inputs)', 'set'
    LOOP
        IF link.form = 'direct' THEN
            EXECUTE format('SELECT count(*) FROM %I t JOIN health_registration h '
                           'ON h.id = %s AND h.unit = t.unit', link.table_name, link.value)
               INTO found;
        ELSE
            EXECUTE format('SELECT count(*) FROM (SELECT t.unit, %s AS id FROM %I t) v '
                           'JOIN health_registration h USING (id, unit)',
                           link.value, link.table_name) INTO found;
        END IF;
        IF found > 0 THEN
            broken := broken || format('%s.%s: %s', link.table_name, link.column_name, found);
        END IF;
    END LOOP;
    -- An earlier version is read as of its time, so any text it holds may be a link.
    SELECT count(*) INTO found
      FROM row_history r
      CROSS JOIN LATERAL jsonb_path_query(
          CASE r.table_name WHEN 'forget_request' THEN r.image - 'targets' ELSE r.image END,
          'strict $.** ? (@.type() == "string")') v(value)
      JOIN health_registration h ON h.id = v.value #>> '{}' AND h.unit = r.image->>'unit'
     WHERE r.table_name NOT IN ('source_health', 'registry');
    IF found > 0 THEN
        broken := broken || format('row_history: %s', found);
    END IF;
    SELECT count(*) INTO found FROM source_health s
      LEFT JOIN registry r ON (r.id, r.unit) = (s.graph_id, s.unit)
     WHERE s.state <> 'live' OR s.detail IS NULL OR s.replaces IS NOT NULL
        OR (s.unit IS NULL) <> (s.graph_id IS NULL) OR (s.unit IS NOT NULL AND r.state <> 'live');
    IF found > 0 THEN
        broken := broken || format('source_health rows that are not live readings: %s', found);
    END IF;
    IF cardinality(broken) > 0 THEN
        RAISE EXCEPTION 'unresolved links to source readings: %', array_to_string(broken, ', ');
    END IF;
END
$$;

-- A revocation names one unit's registration. Carry it into the reading's admitted units.
CREATE TEMP TABLE health_denied ON COMMIT DROP AS
    SELECT s.id FROM forget_request f CROSS JOIN LATERAL unnest(f.targets) target(id)
      JOIN source_health s ON (s.unit, s.graph_id) = (f.unit, target.id)
     WHERE f.state = 'live'
    UNION
    SELECT s.id FROM graph_restore_revocation o
      JOIN source_health s ON (s.unit, s.graph_id) = (o.unit, o.key_value)
     WHERE o.key_kind = 'graph'
    UNION
    SELECT s.id FROM graph_restore_revocation o JOIN source_health s ON s.id::text = o.key_value
     WHERE o.key_kind = 'source_health' AND (o.unit IN ('', s.unit) OR s.unit IS NULL);

CREATE TEMP TABLE health_copy ON COMMIT DROP AS
    SELECT s.id, s.source, s.scope, s.event, s.outcome, s.detail, s.at_ms, s.recorded_at,
           s.unit, s.graph_id, r.registered_at, d.id IS NULL AS admitted
      FROM source_health s
      LEFT JOIN registry r ON (r.id, r.unit) = (s.graph_id, s.unit)
      LEFT JOIN health_denied d ON d.id = s.id;
ANALYZE health_copy;

-- One registration transaction copied one reading to each admitted unit. Rows are one reading
-- only if every native value and that transaction agree and no unit appears twice. Two
-- readings of one scope at one instant stay apart, because their ids order them per unit.
CREATE TEMP TABLE health_reading ON COMMIT DROP AS
    WITH shared AS (
        SELECT c.*, count(*) OVER same AS copies, dense_rank() OVER (same ORDER BY unit)
                    + dense_rank() OVER (same ORDER BY unit DESC) - 1 AS units
          FROM health_copy c WHERE unit IS NOT NULL
        WINDOW same AS (PARTITION BY source, scope, event, outcome, detail, at_ms, recorded_at,
                                     registered_at)
    ), crowded AS (
        SELECT source, scope, at_ms FROM health_copy GROUP BY source, scope, at_ms
        HAVING count(DISTINCT (event, outcome, detail, recorded_at, registered_at)) > 1
    ), keyed AS (
        SELECT s.*, CASE WHEN s.copies = s.units AND c.at_ms IS NULL THEN NULL ELSE s.id END AS own
          FROM shared s LEFT JOIN crowded c USING (source, scope, at_ms)
    )
    SELECT (array_agg(id ORDER BY unit))[1] AS id, source, scope, event, outcome, detail, at_ms,
           recorded_at,
           coalesce(array_agg(unit ORDER BY unit) FILTER (WHERE admitted), '{}') AS units,
           NOT bool_or(admitted) AS revoked, jsonb_object_agg(unit, graph_id) AS registrations
      FROM keyed
     GROUP BY source, scope, event, outcome, detail, at_ms, recorded_at, registered_at, own
    UNION ALL
    SELECT id, source, scope, event, outcome, detail, at_ms, recorded_at,
           NULL, NOT admitted, NULL
      FROM health_copy WHERE unit IS NULL;

DROP TRIGGER nora_row_history ON source_health;
DROP TRIGGER IF EXISTS nora_row_history_truncate ON source_health;
TRUNCATE source_health;
DROP INDEX idx_source_health_source_at;
ALTER TABLE source_health
    DROP CONSTRAINT ck_source_health_tombstone_content,
    DROP CONSTRAINT ck_source_health_graph_pair,
    DROP CONSTRAINT ck_source_health_graph_inferred_detail,
    DROP COLUMN graph_id, DROP COLUMN kind, DROP COLUMN basis, DROP COLUMN reasoning,
    DROP COLUMN confidence, DROP COLUMN unit, DROP COLUMN origin_room, DROP COLUMN identities,
    DROP COLUMN lineage, DROP COLUMN exposure, DROP COLUMN writer, DROP COLUMN occasion,
    DROP COLUMN pass, DROP COLUMN trace, DROP COLUMN model, DROP COLUMN rev_code,
    DROP COLUMN rev_instruction, DROP COLUMN rev_skill, DROP COLUMN rev_config,
    DROP COLUMN rev_identity, DROP COLUMN rev_policy, DROP COLUMN occurred_at,
    DROP COLUMN asserted_at, DROP COLUMN valid_from, DROP COLUMN valid_to, DROP COLUMN replaces,
    DROP COLUMN state,
    ALTER COLUMN detail SET NOT NULL,
    ADD COLUMN units TEXT[],
    ADD COLUMN revoked BOOLEAN DEFAULT false NOT NULL,
    -- A revocation held elsewhere still names the registration each unit's copy had.
    ADD COLUMN registrations JSONB;
INSERT INTO source_health
    (id, source, scope, event, outcome, detail, at_ms, recorded_at, units, revoked, registrations)
    SELECT id, source, scope, event, outcome, detail, at_ms, recorded_at, units, revoked,
           registrations
      FROM health_reading ORDER BY id;
CREATE INDEX idx_source_health_scope_at ON source_health (source, scope, at_ms, id);

-- Each unit, and the collector, must hold exactly the readings it held before.
DO $$
BEGIN
    IF EXISTS (
        (SELECT unit, source, scope, event, outcome, detail, at_ms, recorded_at
           FROM health_copy WHERE admitted AND unit IS NOT NULL
         EXCEPT ALL
         SELECT u.unit, source, scope, event, outcome, detail, at_ms, recorded_at
           FROM source_health CROSS JOIN LATERAL unnest(units) u(unit))
        UNION ALL
        (SELECT u.unit, source, scope, event, outcome, detail, at_ms, recorded_at
           FROM source_health CROSS JOIN LATERAL unnest(units) u(unit)
         EXCEPT ALL
         SELECT unit, source, scope, event, outcome, detail, at_ms, recorded_at
           FROM health_copy WHERE admitted AND unit IS NOT NULL)
    ) THEN
        RAISE EXCEPTION 'source readings differ for a unit after conversion';
    END IF;
    IF EXISTS (
        (SELECT source, scope, event, outcome, detail, at_ms, recorded_at
           FROM health_copy WHERE admitted
         EXCEPT
         SELECT source, scope, event, outcome, detail, at_ms, recorded_at
           FROM source_health WHERE NOT revoked)
        UNION ALL
        (SELECT source, scope, event, outcome, detail, at_ms, recorded_at
           FROM source_health WHERE NOT revoked
         EXCEPT
         SELECT source, scope, event, outcome, detail, at_ms, recorded_at
           FROM health_copy WHERE admitted)
    ) THEN
        RAISE EXCEPTION 'collector readings differ after conversion';
    END IF;
END
$$;

-- Deleting under the foreign keys would check every table once per registration. Attaching
-- them again checks each table once, and proves that nothing names a retired registration.
CREATE TEMP TABLE registry_key ON COMMIT DROP AS
    SELECT conrelid::regclass::text AS child, conname, pg_get_constraintdef(oid) AS definition
      FROM pg_constraint
     WHERE confrelid = 'registry'::regclass AND contype = 'f'
       AND EXISTS (SELECT FROM health_registration);
DO $$
DECLARE
    link record;
BEGIN
    FOR link IN SELECT * FROM registry_key ORDER BY child, conname LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', link.child, link.conname);
    END LOOP;
    DELETE FROM registry r USING health_registration h WHERE (r.id, r.unit) = (h.id, h.unit);
    FOR link IN SELECT * FROM registry_key ORDER BY child, conname LOOP
        EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s',
                       link.child, link.conname, link.definition);
    END LOOP;
END
$$;

-- A restore would otherwise bring the retired copies back beside the reading. A denied copy
-- keeps its versions: they alone name the stored row an older database must deny.
CREATE TEMP TABLE health_target ON COMMIT DROP AS
    SELECT DISTINCT f.unit, target.id
      FROM forget_request f CROSS JOIN LATERAL unnest(f.targets) target(id)
     WHERE f.state = 'live';
DELETE FROM row_history r WHERE r.table_name = 'source_health'
   AND NOT EXISTS (SELECT FROM health_target t
                    WHERE (t.unit, t.id) = (r.image->>'unit', r.image->>'graph_id'));
DELETE FROM row_history
 WHERE table_name = 'registry' AND image->>'table_name' = 'source_health';
DELETE FROM row_history r USING health_registration h
 WHERE r.table_name = 'registry' AND r.row_key = jsonb_build_object('id', h.id, 'unit', h.unit);
