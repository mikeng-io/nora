CREATE INDEX idx_document_act_destination ON nora_act(destination)
    WHERE executor = 'document.write';

-- One immutable graph identity, even after the document leaves the active set.
CREATE FUNCTION nora_document_anchor(dest text) RETURNS nora_act_outcome
LANGUAGE sql STABLE AS $$
    SELECT o.* FROM nora_act a JOIN nora_act_outcome o ON o.act_id = a.id
    WHERE a.executor = 'document.write' AND a.destination = dest
      AND o.verdict = 'done' AND o.graph_id IS NOT NULL
    ORDER BY o.id LIMIT 1
$$;

CREATE FUNCTION nora_document_image(p_unit text, p_id text) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT to_jsonb(o) || jsonb_build_object(
        'origin_room', d.platform || ':' || d.conversation_id,
        'document', concat_ws(E'\n',
            d.id || ' revision ' || r.revision,
            r.title,
            (SELECT string_agg(node #>> '{props,title}', ' / ' ORDER BY ord)
             FROM jsonb_path_query(r.spec, 'strict $.root.** ? (@.type() == "object" && @.type == "Section")')
                  WITH ORDINALITY AS headings(node, ord)),
            left(jsonb_path_query_first(r.spec,
                'strict $.root.** ? (@.type() == "object" && @.type == "Markdown")') #>> '{props,text}', 400)
        )
    )
    FROM nora_act_outcome o JOIN nora_act a ON o.act_id = a.id
    JOIN documents d ON d.id = substring(a.destination FROM
        '^document:([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})$')::uuid
    JOIN LATERAL (SELECT * FROM document_revision WHERE document_id = d.id
                  ORDER BY revision DESC LIMIT 1) r ON true
    WHERE o.unit = p_unit AND o.graph_id = p_id AND a.executor = 'document.write'
      AND o.verdict = 'done' AND (nora_document_anchor(a.destination)).graph_id = p_id
      AND coalesce((SELECT state FROM document_state WHERE document_id = d.id
                    ORDER BY id DESC LIMIT 1), 'active') = 'active'
$$;

CREATE FUNCTION nora_document_sync() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    dest text;
    anchor nora_act_outcome;
BEGIN
    IF TG_TABLE_NAME = 'nora_act_outcome' THEN
        SELECT destination INTO dest FROM nora_act
        WHERE id = NEW.act_id AND executor = 'document.write';
        IF dest IS NULL THEN RETURN NULL; END IF;
        PERFORM FROM documents WHERE id = substring(dest FROM 10)::uuid FOR UPDATE;
    ELSE
        dest := 'document:' || NEW.document_id;
    END IF;
    anchor := nora_document_anchor(dest);
    IF anchor.graph_id IS NOT NULL THEN
        PERFORM nora_graph_search_refresh(anchor.unit, anchor.graph_id, 'nora_act_outcome');
    END IF;
    RETURN NULL;
END
$$;

-- Attach
CREATE TRIGGER document_search AFTER INSERT ON nora_act_outcome
    FOR EACH ROW WHEN (NEW.verdict = 'done' AND NEW.graph_id IS NOT NULL)
    EXECUTE FUNCTION nora_document_sync();
CREATE TRIGGER document_search AFTER INSERT ON document_revision
    FOR EACH ROW EXECUTE FUNCTION nora_document_sync();
CREATE TRIGGER document_search AFTER INSERT ON document_state
    FOR EACH ROW EXECUTE FUNCTION nora_document_sync();

SELECT nora_graph_search_refresh(o.unit, o.graph_id, 'nora_act_outcome')
FROM documents d CROSS JOIN LATERAL nora_document_anchor('document:' || d.id) o
WHERE o.graph_id IS NOT NULL;
