CREATE OR REPLACE FUNCTION nora_graph_episode_image(p_source text, p_unit text, p_id text)
 RETURNS jsonb
 LANGUAGE sql
 STABLE
AS $function$
            SELECT CASE p_source
            WHEN 'presence_stays' THEN (
                SELECT to_jsonb(s) || jsonb_build_object(
                    'place_label', coalesce((
                        SELECT place.label FROM presence_derived_places place
                        WHERE place.id = s.place_id AND place.unit = s.unit
                          AND NOT nora_graph_revoked(s.unit, place.graph_id)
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
        $function$;

CREATE OR REPLACE FUNCTION nora_graph_search_refresh_before_exchange(p_unit text, p_id text, p_source text)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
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
                INSERT INTO graph_search (unit, graph_id, text, table_name, state, exposure, origin_room, identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
                VALUES (p_unit, p_id, candidate.text, candidate.table_name, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
                ON CONFLICT (graph_id, unit) DO UPDATE SET
                    text = excluded.text, table_name = excluded.table_name, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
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
                WHERE (graph_search.text, graph_search.table_name, graph_search.state, graph_search.exposure, graph_search.origin_room, graph_search.identities, graph_search.lineage, graph_search.occurred_at, graph_search.asserted_at, graph_search.valid_from, graph_search.valid_to) IS DISTINCT FROM
                      (excluded.text, excluded.table_name, excluded.state, excluded.exposure, excluded.origin_room, excluded.identities, excluded.lineage, excluded.occurred_at, excluded.asserted_at, excluded.valid_from, excluded.valid_to);
            END IF;
        END
        $function$;

CREATE OR REPLACE FUNCTION nora_graph_search_refresh_before_media(p_unit text, p_id text, p_source text)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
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
                INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
                VALUES (p_unit, p_id, p_source, candidate.text, candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
                ON CONFLICT (graph_id, unit) DO UPDATE SET state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to;
            END IF;
        END
        $function$;

CREATE OR REPLACE FUNCTION nora_graph_search_refresh(p_unit text, p_id text, p_source text)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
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
            INSERT INTO graph_search (unit, graph_id, table_name, text, state, exposure, origin_room, identities, lineage, occurred_at, asserted_at, valid_from, valid_to)
            VALUES (p_unit, p_id, p_source, coalesce(candidate.text, ''), candidate.state, candidate.exposure, candidate.origin_room, candidate.identities, candidate.lineage, candidate.occurred_at, candidate.asserted_at, candidate.valid_from, candidate.valid_to)
            ON CONFLICT (graph_id, unit) DO UPDATE SET
                text = excluded.text, state = excluded.state, exposure = excluded.exposure, origin_room = excluded.origin_room, identities = excluded.identities, lineage = excluded.lineage, occurred_at = excluded.occurred_at, asserted_at = excluded.asserted_at, valid_from = excluded.valid_from, valid_to = excluded.valid_to,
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
        $function$;
