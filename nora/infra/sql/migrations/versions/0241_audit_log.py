"""Add the audit log: a run of a process, an entry for each thing that happened, and beside it what
it was done to, how many of what, and what a model used. All start empty: what happened before is
told by the tables that told it until now."""

from __future__ import annotations

from alembic import op

revision = "0241_audit_log"
down_revision = "0240_who_is_outside_a_room"
branch_labels = None
depends_on = None

_TABLES = r"""
CREATE TABLE service_instance (
    id           uuid PRIMARY KEY DEFAULT uuidv7(),
    started_at   timestamptz GENERATED ALWAYS AS (uuid_extract_timestamp(id)) VIRTUAL,
    service      text NOT NULL
        CONSTRAINT ck_service_instance_service CHECK (service ~ '^[a-z][a-z0-9_-]*$'),
    version      text NOT NULL
        CONSTRAINT ck_service_instance_version CHECK (version ~ '^[A-Za-z0-9._+-]+$'),
    last_sign_at timestamptz NOT NULL DEFAULT now(),
    ended_at     timestamptz,
    written_by   text NOT NULL DEFAULT SESSION_USER
);
CREATE INDEX service_instance_service ON service_instance (service, id DESC);

CREATE TABLE audit_log (
    id             uuid PRIMARY KEY DEFAULT uuidv7(),
    began_at       timestamptz GENERATED ALWAYS AS (uuid_extract_timestamp(id)) VIRTUAL,
    ended_at       timestamptz,
    duration_ms    bigint CONSTRAINT ck_audit_log_duration CHECK (duration_ms >= 0),
    kind           text NOT NULL
        CONSTRAINT ck_audit_log_kind CHECK (kind ~ '^[a-z_]+(\.[a-z_]+)+$'),
    status         text
        CONSTRAINT ck_audit_log_status CHECK (status IN ('success', 'failure', 'unknown')),
    status_code    text CONSTRAINT ck_audit_log_status_code CHECK (status_code ~ '^[a-z_]+$'),
    error_type     text
        CONSTRAINT ck_audit_log_error_type CHECK (error_type ~ '^[A-Za-z0-9_.]{1,120}$'),
    cause          text CONSTRAINT ck_audit_log_cause CHECK (cause ~ '^[a-z_]+$'),
    actor          text NOT NULL CONSTRAINT ck_audit_log_actor
        CHECK (actor IN ('nora', 'person', 'service', 'host', 'unknown')),
    person_id      uuid CONSTRAINT audit_log_person_fkey
        REFERENCES managed_person (id) ON DELETE SET NULL,
    service_instance_id uuid NOT NULL CONSTRAINT audit_log_service_instance_fkey
        REFERENCES service_instance (id),
    unit_id        uuid CONSTRAINT audit_log_unit_fkey REFERENCES unit (id),
    room_id        uuid CONSTRAINT audit_log_room_fkey REFERENCES room (id),
    unplaced       boolean NOT NULL DEFAULT false,
    parent_id      uuid CONSTRAINT audit_log_parent_fkey
        REFERENCES audit_log (id) ON DELETE SET NULL,
    taken_up_by_id uuid CONSTRAINT audit_log_taken_up_by_fkey
        REFERENCES audit_log (id) ON DELETE SET NULL,
    pass_id        text,
    trace_id       text CONSTRAINT ck_audit_log_trace
        CHECK (trace_id ~ '^[0-9a-f]{32}$' AND trace_id !~ '^0+$'),
    span_id        text CONSTRAINT ck_audit_log_span
        CHECK (span_id ~ '^[0-9a-f]{16}$' AND span_id !~ '^0+$'),
    written_by     text NOT NULL DEFAULT SESSION_USER,
    CONSTRAINT ck_audit_log_id CHECK (uuid_extract_version(id) = 7),
    CONSTRAINT ck_audit_log_ended CHECK ((ended_at IS NULL) = (status IS NULL)),
    CONSTRAINT ck_audit_log_order CHECK (ended_at >= uuid_extract_timestamp(id)),
    CONSTRAINT ck_audit_log_goes_on
        CHECK (status IS NOT NULL OR num_nonnulls(duration_ms, status_code) = 0),
    CONSTRAINT ck_audit_log_error
        CHECK (error_type IS NULL OR status IS NOT NULL AND status <> 'success'),
    CONSTRAINT ck_audit_log_person CHECK (person_id IS NULL OR actor = 'person'),
    CONSTRAINT ck_audit_log_room CHECK (room_id IS NULL OR unit_id IS NOT NULL),
    CONSTRAINT ck_audit_log_unplaced CHECK (NOT unplaced OR unit_id IS NULL),
    CONSTRAINT ck_audit_log_trace_span CHECK ((trace_id IS NULL) = (span_id IS NULL)),
    CONSTRAINT ck_audit_log_private CHECK (
        actor <> 'nora' OR unit_id IS NOT NULL OR unplaced OR kind = 'model.call'
        AND num_nonnulls(parent_id, taken_up_by_id, pass_id, trace_id, cause) = 0)
);
CREATE INDEX audit_log_unit   ON audit_log (unit_id, id DESC);
CREATE INDEX audit_log_kind   ON audit_log (kind, id DESC);
CREATE INDEX audit_log_person ON audit_log (person_id, id DESC) WHERE person_id IS NOT NULL;
CREATE INDEX audit_log_parent ON audit_log (parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX audit_log_taken  ON audit_log (taken_up_by_id) WHERE taken_up_by_id IS NOT NULL;
CREATE INDEX audit_log_pass   ON audit_log (pass_id) WHERE pass_id IS NOT NULL;
CREATE INDEX audit_log_status ON audit_log (status, id DESC) WHERE status <> 'success';
CREATE INDEX audit_log_open   ON audit_log (service_instance_id) WHERE status IS NULL;

CREATE TABLE audit_log_target (
    entry_id    uuid NOT NULL CONSTRAINT audit_log_target_entry_fkey
        REFERENCES audit_log (id) ON DELETE CASCADE,
    position    smallint NOT NULL CONSTRAINT ck_audit_log_target_position CHECK (position > 0),
    role        text NOT NULL DEFAULT 'target' CONSTRAINT ck_audit_log_target_role
        CHECK (role IN ('target', 'affected', 'related')),
    type        text NOT NULL CONSTRAINT ck_audit_log_target_type CHECK (type ~ '^[a-z_]+$'),
    resource_id uuid CONSTRAINT audit_log_target_resource_fkey REFERENCES resource (id),
    person_id   uuid CONSTRAINT audit_log_target_person_fkey
        REFERENCES managed_person (id) ON DELETE SET NULL,
    object_id   uuid,
    name        text CONSTRAINT ck_audit_log_target_name
        CHECK (name ~ '^[A-Za-z][A-Za-z0-9_.-]{0,99}$'),
    PRIMARY KEY (entry_id, position),
    CONSTRAINT ck_audit_log_target_one
        CHECK (num_nonnulls(resource_id, person_id, object_id, name) <= 1),
    CONSTRAINT ck_audit_log_target_resource
        CHECK (resource_id IS NULL OR type IN ('instance', 'unit', 'space', 'room')),
    CONSTRAINT ck_audit_log_target_person CHECK (person_id IS NULL OR type = 'person')
);
CREATE INDEX audit_log_target_resource ON audit_log_target (resource_id, entry_id DESC)
    WHERE resource_id IS NOT NULL;
CREATE INDEX audit_log_target_person ON audit_log_target (person_id, entry_id DESC)
    WHERE person_id IS NOT NULL;
CREATE INDEX audit_log_target_object ON audit_log_target (object_id, entry_id DESC)
    WHERE object_id IS NOT NULL;
CREATE INDEX audit_log_target_name ON audit_log_target (type, name, entry_id DESC)
    WHERE name IS NOT NULL;

CREATE TABLE audit_log_count (
    entry_id uuid NOT NULL CONSTRAINT audit_log_count_entry_fkey
        REFERENCES audit_log (id) ON DELETE CASCADE,
    part     text NOT NULL CONSTRAINT ck_audit_log_count_part
        CHECK (part IN ('woke', 'saw', 'came', 'size')),
    sort     text NOT NULL CONSTRAINT ck_audit_log_count_sort CHECK (sort ~ '^[a-z_]+$'),
    n        bigint NOT NULL CONSTRAINT ck_audit_log_count_n CHECK (n >= 0),
    PRIMARY KEY (entry_id, part, sort)
);

CREATE TABLE audit_log_usage (
    entry_id           uuid PRIMARY KEY CONSTRAINT audit_log_usage_entry_fkey
        REFERENCES audit_log (id) ON DELETE CASCADE,
    job                text NOT NULL,
    model              text NOT NULL,
    served_model       text,
    provider           text,
    input_tokens       bigint CONSTRAINT ck_audit_log_usage_input CHECK (input_tokens >= 0),
    cached_tokens      bigint CONSTRAINT ck_audit_log_usage_cached CHECK (cached_tokens >= 0),
    cache_write_tokens bigint
        CONSTRAINT ck_audit_log_usage_cache_write CHECK (cache_write_tokens >= 0),
    output_tokens      bigint CONSTRAINT ck_audit_log_usage_output CHECK (output_tokens >= 0),
    CONSTRAINT ck_audit_log_usage_of_input CHECK (
        coalesce(cached_tokens, 0) + coalesce(cache_write_tokens, 0) <= input_tokens)
);
"""

#: How each trigger begins. A session's temporary tables come last and every table is named in full:
#: left out of the path they come first, and a login's own `room` would be believed.
_TRIGGER = """RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    by_owner boolean := CURRENT_USER = (
        SELECT pg_get_userbyid(relowner) FROM pg_catalog.pg_class WHERE oid = TG_RELID);
"""

#: The unit is the one the room is in at that moment. What an entry is part of is left empty where
#: it is not there, so nothing is lost for it; nothing is part of what a private room's call is.
_FINDS_ITS_PLACE = """
CREATE FUNCTION audit_log_finds_its_place() """ + _TRIGGER + """BEGIN
    IF NOT by_owner AND EXISTS (SELECT FROM public.service_instance
                                WHERE id = NEW.service_instance_id AND written_by <> SESSION_USER)
    THEN
        RAISE EXCEPTION 'this run is of another login'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.room_id IS NOT NULL THEN
        SELECT unit_id INTO NEW.unit_id FROM public.room WHERE id = NEW.room_id;
    END IF;
    IF NEW.parent_id IS NOT NULL THEN
        NEW.parent_id := (SELECT id FROM public.audit_log WHERE id = NEW.parent_id
                          AND (actor <> 'nora' OR unit_id IS NOT NULL OR unplaced));
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER audit_log_finds_its_place BEFORE INSERT ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_finds_its_place();
"""  # noqa: S608 - no value from outside

#: What may still come is that somebody took it up, and the true end of what was unknown or was
#: closed by another. A person, a parent and what took it up are emptied when they are deleted,
#: which runs with the owner's right. A login ends only what it wrote, of runs and of entries.
_KEEPS_WHAT_HAPPENED = """
CREATE FUNCTION audit_log_keeps_what_happened() """ + _TRIGGER + """BEGIN
    IF NOT by_owner AND OLD.written_by <> SESSION_USER THEN
        RAISE EXCEPTION 'another login wrote this'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF TG_TABLE_NAME = 'service_instance' THEN
        RETURN NEW;
    END IF;
    IF (NEW.id, NEW.kind, NEW.cause, NEW.actor, NEW.service_instance_id, NEW.unit_id, NEW.room_id,
        NEW.unplaced, NEW.pass_id, NEW.trace_id, NEW.span_id, NEW.written_by)
       IS DISTINCT FROM
       (OLD.id, OLD.kind, OLD.cause, OLD.actor, OLD.service_instance_id, OLD.unit_id, OLD.room_id,
        OLD.unplaced, OLD.pass_id, OLD.trace_id, OLD.span_id, OLD.written_by)
       OR NEW.person_id IS NOT NULL AND NEW.person_id IS DISTINCT FROM OLD.person_id
       OR NEW.parent_id IS NOT NULL AND NEW.parent_id IS DISTINCT FROM OLD.parent_id
       OR NEW.taken_up_by_id IS DISTINCT FROM OLD.taken_up_by_id AND OLD.taken_up_by_id IS NOT NULL
          AND NOT (by_owner AND NEW.taken_up_by_id IS NULL)
       OR (NEW.status, NEW.status_code, NEW.error_type, NEW.ended_at, NEW.duration_ms)
          IS DISTINCT FROM
          (OLD.status, OLD.status_code, OLD.error_type, OLD.ended_at, OLD.duration_ms)
          AND OLD.status IS NOT NULL
          AND (NOT (OLD.status = 'unknown'
                    OR coalesce(OLD.status_code IN ('restart', 'lost'), false))
               OR NEW.status IS NULL
               OR coalesce(NEW.status_code IN ('restart', 'lost'), false))
    THEN
        RAISE EXCEPTION 'what happened is not written again'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER audit_log_keeps_what_happened BEFORE UPDATE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_keeps_what_happened();
CREATE TRIGGER audit_log_keeps_what_happened BEFORE UPDATE ON service_instance
    FOR EACH ROW EXECUTE FUNCTION audit_log_keeps_what_happened();
"""

#: A login adds only to what it wrote, and to a private room's call only what the model used.
_ALLOWS_A_PART = """
CREATE FUNCTION audit_log_allows_a_part() """ + _TRIGGER + """    entry public.audit_log;
BEGIN
    SELECT * INTO entry FROM public.audit_log WHERE id = NEW.entry_id;
    IF NOT by_owner AND entry.written_by <> SESSION_USER THEN
        RAISE EXCEPTION 'another login wrote this'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF TG_TABLE_NAME <> 'audit_log_usage'
       AND entry.actor = 'nora' AND entry.unit_id IS NULL AND NOT entry.unplaced THEN
        RAISE EXCEPTION 'this entry has no %', TG_TABLE_NAME
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER audit_log_allows_a_part BEFORE INSERT ON audit_log_target
    FOR EACH ROW EXECUTE FUNCTION audit_log_allows_a_part();
CREATE TRIGGER audit_log_allows_a_part BEFORE INSERT ON audit_log_count
    FOR EACH ROW EXECUTE FUNCTION audit_log_allows_a_part();
CREATE TRIGGER audit_log_allows_a_part BEFORE INSERT ON audit_log_usage
    FOR EACH ROW EXECUTE FUNCTION audit_log_allows_a_part();
"""  # noqa: S608 - no value from outside

#: Only of a run that ended or gave no sign for so long, and never of the one that asks. The last
#: sign is the last moment anything is known of. It runs with its owner's right, as a login ends
#: only what it wrote.
_CLOSE_LEFT = """
CREATE FUNCTION audit_log_close_left(no_sign_for interval, asks uuid) RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
    WITH closed AS (
        UPDATE audit_log l SET
            status      = CASE WHEN i.ended_at IS NULL THEN 'unknown' ELSE 'failure' END,
            status_code = CASE WHEN i.ended_at IS NULL THEN 'lost' ELSE 'restart' END,
            ended_at    = greatest(coalesce(i.ended_at, i.last_sign_at),
                                   uuid_extract_timestamp(l.id))
        FROM service_instance i
        WHERE i.id = l.service_instance_id AND l.status IS NULL AND i.id <> asks
          AND (i.ended_at IS NOT NULL OR i.last_sign_at < now() - no_sign_for)
        RETURNING 1)
    SELECT count(*) FROM closed
$$;
"""

#: The one way an entry is deleted for its age: the oldest first, one batch in a transaction, until
#: it answers 0. It runs with its owner's right, as no process has the right to delete.
_FORGET_OLD = """
CREATE FUNCTION audit_log_first_id(moment timestamptz) RETURNS uuid
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT rpad(lpad(to_hex(floor(extract(epoch FROM greatest(moment, 'epoch')) * 1000)::bigint),
                     12, '0'), 32, '0')::uuid
$$;
CREATE FUNCTION audit_log_forget_old(batch integer) RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
    WITH gone AS (
        DELETE FROM audit_log WHERE id IN (
            SELECT id FROM audit_log
             WHERE id < audit_log_first_id(now() - interval '13 months')
             ORDER BY id LIMIT batch)
        RETURNING 1)
    SELECT count(*) FROM gone
$$;
"""

#: What a process may do. The first two are what `nora_process` got for every new table.
_RIGHTS = """
REVOKE ALL ON service_instance, audit_log, audit_log_target, audit_log_count, audit_log_usage
    FROM nora_process;
GRANT SELECT ON service_instance, audit_log, audit_log_target, audit_log_count, audit_log_usage
    TO nora_process;
GRANT INSERT ON audit_log_target, audit_log_count, audit_log_usage TO nora_process;
GRANT INSERT (id, service, version), UPDATE (last_sign_at, ended_at)
    ON service_instance TO nora_process;
GRANT INSERT (id, ended_at, duration_ms, kind, status, status_code, error_type, cause, actor,
              person_id, service_instance_id, unit_id, room_id, unplaced, parent_id, pass_id,
              trace_id, span_id),
      UPDATE (ended_at, duration_ms, status, status_code, error_type, taken_up_by_id)
    ON audit_log TO nora_process;
REVOKE ALL ON FUNCTION audit_log_forget_old(integer), audit_log_close_left(interval, uuid)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION audit_log_forget_old(integer), audit_log_close_left(interval, uuid)
    TO nora_credential_opener;
"""


def upgrade() -> None:
    for part in (_TABLES, _FINDS_ITS_PLACE, _KEEPS_WHAT_HAPPENED, _ALLOWS_A_PART, _CLOSE_LEFT,
                 _FORGET_OLD, _RIGHTS):
        op.execute(part)


def downgrade() -> None:
    op.execute("DROP FUNCTION audit_log_forget_old(integer), audit_log_first_id(timestamptz), "
               "audit_log_close_left(interval, uuid)")
    op.execute("DROP TABLE audit_log_usage, audit_log_count, audit_log_target, audit_log, "
               "service_instance")
    op.execute("DROP FUNCTION audit_log_finds_its_place(), audit_log_keeps_what_happened(), "
               "audit_log_allows_a_part()")
