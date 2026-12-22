"""Publish a change notice with every write of a claim, an intention or a line, from the writer's
own transaction, by one statement trigger per table and event that no writer passes by. A notice
carries what the member rule reads of each row, ids only; rows never shown publish nothing. A
statement examines `_EXAMINED` rows, a payload stays under Postgres's 8000-byte limit and a
transaction sends `_NOTICES`; what does not fit is dropped, and is learnt on the next read.
"""

from __future__ import annotations

from alembic import op

revision = "0186_graph_notices"
down_revision = "0185_holdings_range"
branch_labels = None
depends_on = None

_NOTICES = 16
_EXAMINED = 10000
_PAYLOAD = 7900
_LINES = "('cites', 'draws_on', 'rests_on', 'serves', 'closed_by')"

_FUNCTIONS = f"""
CREATE FUNCTION nora_graph_notice_image(
    p_kind text, p_part text, p_exposure text, p_room text, p_identities text[], p_lineage jsonb
) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT jsonb_build_array(
        p_kind, p_part, p_exposure, p_room, to_jsonb(coalesce(p_identities, '{{}}')), p_lineage)
$$;

CREATE FUNCTION nora_graph_notice_shown(p_kind text, p_state text, p_exposure text)
RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT p_exposure IN ('external', 'location') AND CASE p_kind
        WHEN 'claim' THEN p_state IN ('live', 'awaiting_weighing', 'retired')
        WHEN 'intention' THEN p_state IN ('open', 'ended')
        WHEN 'edge' THEN p_state = 'live'
        ELSE false END
$$;

CREATE FUNCTION nora_graph_notice_spent() RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce(nullif(current_setting('nora.graph_notices', true), ''), '0')::integer
        >= {_NOTICES}
$$;

CREATE FUNCTION nora_graph_notify(p_kind text, p_keys jsonb) RETURNS void
LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    sent integer := coalesce(nullif(current_setting('nora.graph_notices', true), ''), '0')::integer;
    head constant text := '{{"contract":"graph","collections":["holdings","threads"],"scope":[';
    tail constant text := CASE p_kind WHEN 'access_changed'
        THEN '],"kind":"access_changed"}}' ELSE ']}}' END;
    place text;
    first text;
    body text;
    piece text;
BEGIN
    IF p_keys IS NULL THEN
        RETURN;
    END IF;
    FOR place IN SELECT DISTINCT e->>0 FROM jsonb_array_elements(p_keys) e ORDER BY 1 LOOP
        EXIT WHEN sent >= {_NOTICES};
        first := to_json(place)::text;
        body := first;
        FOR piece IN
            SELECT DISTINCT to_json(e->>1)::text FROM jsonb_array_elements(p_keys) e
             WHERE e->>0 = place ORDER BY 1
        LOOP
            EXIT WHEN octet_length(head) + octet_length(body) + octet_length(piece)
                + octet_length(tail) + 1 >= {_PAYLOAD};
            body := body || ',' || piece;
        END LOOP;
        IF body <> first THEN
            PERFORM pg_notify('nora_changes', head || body || tail);
            sent := sent + 1;
        END IF;
    END LOOP;
    PERFORM set_config('nora.graph_notices', sent::text, true);
END
$$;

-- A claim or an intention: what it was and what it is. A row that stops being shown because it
-- was hidden, erased or no longer reads the same is a loss for whoever saw it; any other change,
-- a revision included, is content.
CREATE FUNCTION nora_graph_holding_notices() RETURNS trigger LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    part constant text := CASE TG_TABLE_NAME WHEN 'claim' THEN '%s.part' ELSE 'NULL::text' END;
    image constant text := 'nora_graph_notice_image(%L, %s, %s.exposure, %s.origin_room, '
        '%s.identities, %s.lineage)';
    old_key constant text := format(image, TG_TABLE_NAME, format(part, 'o'), 'o', 'o', 'o', 'o');
    new_key constant text := format(image, TG_TABLE_NAME, format(part, 'n'), 'n', 'n', 'n', 'n');
    content jsonb;
    access jsonb;
BEGIN
    IF nora_graph_notice_spent() THEN
        RETURN NULL;
    END IF;
    IF TG_OP = 'INSERT' THEN
        EXECUTE format($q$
            SELECT jsonb_agg(DISTINCT jsonb_build_array(n.unit, jsonb_build_array(%s)::text))
              FROM (SELECT * FROM new_rows LIMIT {_EXAMINED}) n
             WHERE nora_graph_notice_shown(%L, n.state, n.exposure)
        $q$, new_key, TG_TABLE_NAME) INTO content;
    ELSIF TG_OP = 'DELETE' THEN
        EXECUTE format($q$
            SELECT jsonb_agg(DISTINCT jsonb_build_array(o.unit, jsonb_build_array(%s)::text))
              FROM (SELECT * FROM old_rows LIMIT {_EXAMINED}) o
             WHERE nora_graph_notice_shown(%L, o.state, o.exposure)
        $q$, old_key, TG_TABLE_NAME) INTO access;
    ELSE
        EXECUTE format($q$
            WITH pairs AS (
                SELECT coalesce(n.unit, o.unit) AS unit, n.state AS now_state,
                       CASE WHEN nora_graph_notice_shown(%3$L, o.state, o.exposure)
                            THEN jsonb_build_array(%1$s)::text END AS was,
                       CASE WHEN nora_graph_notice_shown(%3$L, n.state, n.exposure)
                            THEN jsonb_build_array(%2$s)::text END AS now
                  FROM (SELECT * FROM old_rows LIMIT {_EXAMINED}) o
                  FULL JOIN (SELECT * FROM new_rows LIMIT {_EXAMINED}) n USING (unit, id)
            )
            SELECT
                (SELECT jsonb_agg(DISTINCT k) FROM (
                    SELECT jsonb_build_array(unit, now) FROM pairs WHERE now IS NOT NULL
                    UNION ALL
                    SELECT jsonb_build_array(unit, was) FROM pairs
                     WHERE was IS NOT NULL AND now IS NULL AND now_state = 'superseded'
                ) c(k)),
                (SELECT jsonb_agg(DISTINCT jsonb_build_array(unit, was)) FROM pairs
                  WHERE was IS NOT NULL AND was IS DISTINCT FROM now
                    AND NOT (now IS NULL AND now_state IS NOT DISTINCT FROM 'superseded'))
        $q$, old_key, new_key, TG_TABLE_NAME) INTO content, access;
    END IF;
    PERFORM nora_graph_notify('content_changed', content);
    PERFORM nora_graph_notify('access_changed', access);
    RETURN NULL;
END
$$;

-- A line leaving a claim or an intention: shown where it and the row it leaves are both shown,
-- so its notice carries both. Reading the row it leaves is the one read beyond the transition
-- table: a primary key, no lock waited on.
CREATE FUNCTION nora_graph_line_notices() RETURNS trigger LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    rows_query constant text := CASE TG_OP
        WHEN 'INSERT' THEN 'SELECT * FROM new_rows LIMIT {_EXAMINED}'
        WHEN 'DELETE' THEN 'SELECT * FROM old_rows LIMIT {_EXAMINED}'
        ELSE '(SELECT * FROM old_rows LIMIT {_EXAMINED}) UNION ALL '
             '(SELECT * FROM new_rows LIMIT {_EXAMINED})' END;
    content jsonb;
BEGIN
    IF nora_graph_notice_spent() THEN
        RETURN NULL;
    END IF;
    EXECUTE format($q$
        SELECT jsonb_agg(DISTINCT jsonb_build_array(e.unit, jsonb_build_array(
                   nora_graph_notice_image('edge', NULL, e.exposure, e.origin_room,
                                           e.identities, e.lineage),
                   s.image)::text))
          FROM (%s) e
          JOIN LATERAL (
              SELECT nora_graph_notice_image('claim', c.part, c.exposure, c.origin_room,
                                             c.identities, c.lineage) AS image
                FROM claim c WHERE c.unit = e.unit AND c.id = e.src_id
                 AND nora_graph_notice_shown('claim', c.state, c.exposure)
              UNION ALL
              SELECT nora_graph_notice_image('intention', NULL, i.exposure, i.origin_room,
                                             i.identities, i.lineage)
                FROM intention i WHERE i.unit = e.unit AND i.id = e.src_id
                 AND nora_graph_notice_shown('intention', i.state, i.exposure)
          ) s ON true
         WHERE e.type IN {_LINES} AND nora_graph_notice_shown('edge', e.state, e.exposure)
    $q$, rows_query) INTO content;
    PERFORM nora_graph_notify('content_changed', content);
    RETURN NULL;
END
$$;

-- A forget: a claim's revisions enter or leave `graph_claim_revocation`, an intention is named by
-- a live `forget_request`. Entering is a loss for whoever saw the row; leaving is content.
CREATE FUNCTION nora_graph_forget_notices() RETURNS trigger LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    keys jsonb;
BEGIN
    IF nora_graph_notice_spent() THEN
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME = 'graph_claim_revocation' THEN
        EXECUTE format($q$
            SELECT jsonb_agg(DISTINCT jsonb_build_array(c.unit, jsonb_build_array(
                       nora_graph_notice_image('claim', c.part, c.exposure, c.origin_room,
                                               c.identities, c.lineage))::text))
              FROM (SELECT * FROM %s LIMIT {_EXAMINED}) r
              JOIN claim c ON c.unit = r.unit AND c.id = r.graph_id
             WHERE nora_graph_notice_shown('claim', c.state, c.exposure)
        $q$, CASE TG_OP WHEN 'INSERT' THEN 'new_rows' ELSE 'old_rows' END) INTO keys;
        PERFORM nora_graph_notify(
            CASE TG_OP WHEN 'INSERT' THEN 'access_changed' ELSE 'content_changed' END, keys);
        RETURN NULL;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        SELECT jsonb_agg(DISTINCT jsonb_build_array(i.unit, jsonb_build_array(
                   nora_graph_notice_image('intention', NULL, i.exposure, i.origin_room,
                                           i.identities, i.lineage))::text))
          INTO keys
          FROM (SELECT o.unit, unnest(o.targets) AS id FROM old_rows o
                 WHERE o.state = 'live' LIMIT {_EXAMINED}) t
          JOIN intention i ON i.unit = t.unit AND i.id = t.id
         WHERE nora_graph_notice_shown('intention', i.state, i.exposure);
        PERFORM nora_graph_notify('content_changed', keys);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        SELECT jsonb_agg(DISTINCT jsonb_build_array(i.unit, jsonb_build_array(
                   nora_graph_notice_image('intention', NULL, i.exposure, i.origin_room,
                                           i.identities, i.lineage))::text))
          INTO keys
          FROM (SELECT n.unit, unnest(n.targets) AS id FROM new_rows n
                 WHERE n.state = 'live' LIMIT {_EXAMINED}) t
          JOIN intention i ON i.unit = t.unit AND i.id = t.id
         WHERE nora_graph_notice_shown('intention', i.state, i.exposure);
        PERFORM nora_graph_notify('access_changed', keys);
    END IF;
    RETURN NULL;
END
$$;
"""  # noqa: S608 — every part is a constant of this module

#: Each table whose writes publish, and the function that publishes them.
TRIGGERED = {
    "claim": "nora_graph_holding_notices",
    "intention": "nora_graph_holding_notices",
    "edge": "nora_graph_line_notices",
    "graph_claim_revocation": "nora_graph_forget_notices",
    "forget_request": "nora_graph_forget_notices",
}
_EVENTS = {
    "insert": ("INSERT", "NEW TABLE AS new_rows"),
    "update": ("UPDATE", "OLD TABLE AS old_rows NEW TABLE AS new_rows"),
    "delete": ("DELETE", "OLD TABLE AS old_rows"),
}


def upgrade() -> None:
    op.execute(_FUNCTIONS)
    for table, function in TRIGGERED.items():
        for event, (verb, tables) in _EVENTS.items():
            op.execute(
                f"CREATE TRIGGER graph_notices_{event} AFTER {verb} ON {table} "
                f"REFERENCING {tables} FOR EACH STATEMENT EXECUTE FUNCTION {function}()"
            )


def downgrade() -> None:
    for table in TRIGGERED:
        for event in _EVENTS:
            op.execute(f"DROP TRIGGER graph_notices_{event} ON {table}")
    for function in (
        "nora_graph_forget_notices()", "nora_graph_line_notices()",
        "nora_graph_holding_notices()", "nora_graph_notify(text, jsonb)",
        "nora_graph_notice_spent()", "nora_graph_notice_shown(text, text, text)",
        "nora_graph_notice_image(text, text, text, text, text[], jsonb)",
    ):
        op.execute(f"DROP FUNCTION {function}")
