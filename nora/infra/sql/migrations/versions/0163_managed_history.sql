-- Schema and seeded rows of migrations 0001 to 0163, from pg_dump of a database
-- the former chain built to 0163_managed_history (--no-owner --no-privileges
-- --column-inserts, alembic_version excluded). Read by 0163_managed_history.py.
--
-- PostgreSQL database dump
--

--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement and index searching based on trigrams';

--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';

--
-- Name: computer_events_refuse_change(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.computer_events_refuse_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
        RETURN NULL;
    END IF;
    RAISE EXCEPTION USING
        MESSAGE = 'computer_events is append-only: ' || TG_OP || ' refused',
        ERRCODE = 'insufficient_privilege';
END
$$;

--
-- Name: computer_exports_refuse_change(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.computer_exports_refuse_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' AND current_setting('nora.row_history', true) = 'off' THEN
        RETURN NULL;
    END IF;
    RAISE EXCEPTION USING
        MESSAGE = 'computer_exports is append-only: ' || TG_OP || ' refused',
        ERRCODE = 'insufficient_privilege';
END
$$;

--
-- Name: extraction_retire(integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.extraction_retire(source integer) RETURNS void
    LANGUAGE plpgsql
    AS $$
        DECLARE retired bigint[];
        BEGIN
            WITH changed AS (
                UPDATE extraction SET state = 'retired', retired_at = now()
                WHERE state <> 'retired'
                  AND (source = ANY(source_ids) OR source = ANY(context_ids))
                RETURNING id
            ) SELECT array_agg(id) INTO retired FROM changed;
            UPDATE extraction_claim SET retired_at = now()
              WHERE extraction_id = ANY(retired) AND retired_at IS NULL;
            UPDATE extraction_queue SET extraction_id = NULL
              WHERE extraction_id = ANY(retired);
        END $$;

--
-- Name: extraction_source_changed(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.extraction_source_changed() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF TG_TABLE_NAME = 'messages' THEN
                IF TG_OP = 'DELETE' THEN
                    PERFORM extraction_retire(OLD.id);
                    RETURN OLD;
                END IF;
                IF NEW.hidden_at IS DISTINCT FROM OLD.hidden_at
                   OR NEW.body IS DISTINCT FROM OLD.body
                   OR NEW.person_id IS DISTINCT FROM OLD.person_id
                   OR NEW.ts IS DISTINCT FROM OLD.ts
                   OR NEW.mention_persons_json IS DISTINCT FROM OLD.mention_persons_json THEN
                    PERFORM extraction_retire(NEW.id);
                END IF;
            ELSE
                PERFORM id FROM messages WHERE id = NEW.message_id FOR UPDATE;
                PERFORM extraction_retire(NEW.message_id);
            END IF;
            RETURN NEW;
        END $$;

--
-- Name: nora_media_keys(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.nora_media_keys(ref text) RETURNS text[]
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    AS $_$
            SELECT ARRAY(
                SELECT DISTINCT substr(ref, pos, 64)
                FROM generate_series(1, length(ref) - 63) AS pos
                WHERE substr(ref, pos, 64) ~ '^[0-9a-f]{64}$'
            )
        $_$;

--
-- Name: nora_row_history(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.nora_row_history() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    at timestamptz := clock_timestamp();
    new_image jsonb;
    old_image jsonb;
    new_key jsonb := '{}'::jsonb;
    old_key jsonb := '{}'::jsonb;
    col text;
    version_id bigint;
BEGIN
    -- The one bypass: `nora snapshot` seeds a sandbox's heads from a source's
    -- history and copies that history across itself; recording the seeding
    -- as new writes would date every restored row at the moment of the copy.
    IF current_setting('nora.row_history', true) = 'off' THEN
        RETURN NULL;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        new_image := to_jsonb(NEW);
    END IF;
    IF TG_OP <> 'INSERT' THEN
        old_image := to_jsonb(OLD);
    END IF;
    -- An UPDATE that changed nothing (an upsert writing the values already
    -- there) is not a new version.
    IF TG_OP = 'UPDATE' AND new_image = old_image THEN
        RETURN NULL;
    END IF;
    FOREACH col IN ARRAY TG_ARGV LOOP
        IF new_image IS NOT NULL THEN
            new_key := new_key || jsonb_build_object(col, new_image -> col);
        END IF;
        IF old_image IS NOT NULL THEN
            old_key := old_key || jsonb_build_object(col, old_image -> col);
        END IF;
    END LOOP;
    -- A delete, or an update that moved the key: the old key's row is gone.
    IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND new_key <> old_key) THEN
        version_id := nextval('row_history_id_seq');
        UPDATE row_history SET superseded_at = at, superseded_by = version_id
         WHERE table_name = TG_TABLE_NAME AND row_key = old_key
           AND superseded_at IS NULL;
        INSERT INTO row_history (id, table_name, row_key, op, image, recorded_at)
        VALUES (version_id, TG_TABLE_NAME, old_key, 'delete', old_image, at);
        IF TG_OP = 'DELETE' THEN
            RETURN NULL;
        END IF;
    END IF;
    version_id := nextval('row_history_id_seq');
    UPDATE row_history SET superseded_at = at, superseded_by = version_id
     WHERE table_name = TG_TABLE_NAME AND row_key = new_key
       AND superseded_at IS NULL;
    INSERT INTO row_history (id, table_name, row_key, op, image, recorded_at)
    VALUES (version_id, TG_TABLE_NAME, new_key, lower(TG_OP), new_image, at);
    RETURN NULL;
END
$$;

--
-- Name: nora_row_history_refuse_truncate(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.nora_row_history_refuse_truncate() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    IF current_setting('nora.row_history', true) = 'off' THEN
        RETURN NULL;
    END IF;
    RAISE EXCEPTION USING MESSAGE = 'TRUNCATE ' || TG_TABLE_NAME
        || ' would bypass row_history; delete the rows (they are kept as history) '
        || 'or SET LOCAL nora.row_history = ''off'' deliberately';
END
$$;

--
-- Name: analytics_watermark; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.analytics_watermark (
    deriver_name text NOT NULL,
    subject_id text NOT NULL,
    last_fix_id integer DEFAULT 0 NOT NULL,
    last_cluster_id integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.artifacts (
    id text NOT NULL,
    slug text NOT NULL,
    title text NOT NULL,
    media_type text NOT NULL,
    size_bytes bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at bigint
);

--
-- Name: assess_report; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assess_report (
    id bigint NOT NULL,
    kind text NOT NULL,
    run_at_ms bigint NOT NULL,
    results jsonb DEFAULT '[]'::jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_assess_report_kind CHECK ((kind = 'nightly_dq'::text)),
    CONSTRAINT ck_assess_report_results_shape CHECK ((jsonb_typeof(results) = 'array'::text))
);

--
-- Name: assess_report_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.assess_report ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.assess_report_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: blob_tombstone; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.blob_tombstone (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    sha256 text NOT NULL,
    kind text NOT NULL,
    reason text NOT NULL,
    deleted_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_blob_tombstone_kind CHECK ((kind = 'story_frame'::text)),
    CONSTRAINT ck_blob_tombstone_reason CHECK ((reason = ANY (ARRAY['embedded'::text, 'hard_limit'::text]))),
    CONSTRAINT ck_blob_tombstone_sha256 CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))
);

--
-- Name: bridge_action; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bridge_action (
    action_id text NOT NULL,
    platform text NOT NULL,
    account_key text NOT NULL,
    owner_kind text NOT NULL,
    owner_id text NOT NULL,
    owner_generation integer,
    op text NOT NULL,
    request jsonb NOT NULL,
    request_hash text NOT NULL,
    state text DEFAULT 'prepared'::text NOT NULL,
    platform_ref text,
    platform_ms bigint,
    error jsonb,
    message_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    platform_refs jsonb,
    CONSTRAINT ck_bridge_action_owner CHECK ((owner_kind = ANY (ARRAY['work'::text, 'event_receipt'::text, 'otp_challenge'::text, 'live_invocation'::text]))),
    CONSTRAINT ck_bridge_action_state CHECK ((state = ANY (ARRAY['prepared'::text, 'started'::text, 'confirmed'::text, 'rejected'::text, 'uncertain'::text])))
);

--
-- Name: bridge_event; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bridge_event (
    id text NOT NULL,
    platform text NOT NULL,
    account_key text NOT NULL,
    source_key text NOT NULL,
    source_digest text NOT NULL,
    kind text NOT NULL,
    stream text NOT NULL,
    stream_id text NOT NULL,
    seq bigint NOT NULL,
    conversation_id text NOT NULL,
    conversation_type text NOT NULL,
    sender_id text NOT NULL,
    received_ms bigint NOT NULL,
    queued_ms bigint NOT NULL,
    time_quality text NOT NULL,
    payload jsonb NOT NULL,
    admission_rev bigint,
    admission jsonb,
    tag_id text,
    state text DEFAULT 'open'::text NOT NULL,
    outcome_reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_bridge_event_state CHECK ((state = ANY (ARRAY['open'::text, 'done'::text, 'intentional_skip'::text, 'failed_retained'::text, 'uncertain'::text])))
);

--
-- Name: bridge_event_alias; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bridge_event_alias (
    event_id text NOT NULL,
    event_ref text NOT NULL
);

--
-- Name: bridge_event_seq_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.bridge_event ALTER COLUMN seq ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.bridge_event_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: bridge_work; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bridge_work (
    id bigint NOT NULL,
    event_id text,
    kind text NOT NULL,
    ordinal integer NOT NULL,
    platform text NOT NULL,
    account_key text NOT NULL,
    conversation_id text NOT NULL,
    due_at timestamp with time zone DEFAULT now() NOT NULL,
    state text DEFAULT 'pending'::text NOT NULL,
    generation integer DEFAULT 0 NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    payload jsonb NOT NULL,
    result jsonb,
    lease_owner text,
    leased_until timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT ck_bridge_work_state CHECK ((state = ANY (ARRAY['pending'::text, 'running'::text, 'done'::text, 'intentional_skip'::text, 'retryable_failure'::text, 'failed_retained'::text, 'uncertain'::text, 'cancelled'::text])))
);

--
-- Name: bridge_work_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.bridge_work ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.bridge_work_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: browser_tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.browser_tasks (
    id uuid NOT NULL,
    scope text NOT NULL,
    task_id uuid NOT NULL,
    instance text NOT NULL,
    target_id text NOT NULL,
    status text NOT NULL,
    via text DEFAULT 'task'::text NOT NULL,
    last_url text DEFAULT ''::text NOT NULL,
    last_title text DEFAULT ''::text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL,
    last_activity_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_browser_tasks_status CHECK ((status = ANY (ARRAY['closed'::text, 'expired'::text, 'open'::text])))
);

--
-- Name: cognition_carry; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognition_carry (
    id bigint NOT NULL,
    unit text NOT NULL,
    stimulus_id bigint NOT NULL,
    strike integer NOT NULL,
    state text NOT NULL,
    waits integer DEFAULT 0 NOT NULL,
    wake_id bigint NOT NULL,
    session_id bigint,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_cognition_carry_state CHECK ((state = ANY (ARRAY['carried'::text, 'released'::text, 'struck'::text])))
);

--
-- Name: cognition_carry_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.cognition_carry ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.cognition_carry_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: cognition_self_wake; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognition_self_wake (
    id bigint NOT NULL,
    session_id bigint,
    unit text NOT NULL,
    verb text NOT NULL,
    wake_ref text,
    transition text NOT NULL,
    subject_rows jsonb NOT NULL,
    why text NOT NULL,
    at_ms bigint,
    outcome text NOT NULL,
    refusal_reason text,
    refusal_detail text,
    stimulus_id bigint,
    supersedes text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_cognition_self_wake_outcome CHECK ((outcome = ANY (ARRAY['recorded'::text, 'refused'::text]))),
    CONSTRAINT ck_cognition_self_wake_outcome_shape CHECK (((outcome = 'recorded'::text) OR (refusal_reason IS NOT NULL))),
    CONSTRAINT ck_cognition_self_wake_transition CHECK ((transition = ANY (ARRAY['created'::text, 'moved'::text, 'cancelled'::text, 'fired'::text]))),
    CONSTRAINT ck_cognition_self_wake_verb CHECK ((verb = ANY (ARRAY['wake_at'::text, 'wake_move'::text, 'wake_cancel'::text, 'wake_fire'::text])))
);

--
-- Name: cognition_self_wake_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.cognition_self_wake ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.cognition_self_wake_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: cognition_session; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognition_session (
    id bigint NOT NULL,
    unit text NOT NULL,
    mode text NOT NULL,
    wake_id bigint,
    started_at_ms bigint NOT NULL,
    from_stimulus_id bigint NOT NULL,
    through_stimulus_id bigint NOT NULL,
    situation jsonb NOT NULL,
    agenda jsonb NOT NULL,
    doctrine_sha256 text,
    skill_versions jsonb DEFAULT '{}'::jsonb NOT NULL,
    config_revision_id bigint,
    model_id text,
    model_route text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_cognition_session_mode CHECK ((mode = 'live'::text))
);

--
-- Name: cognition_session_close; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognition_session_close (
    id bigint NOT NULL,
    session_id bigint,
    item_index integer NOT NULL,
    kind text NOT NULL,
    reason text NOT NULL,
    strike integer DEFAULT 0 NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_cognition_session_close_reason CHECK ((reason = ANY (ARRAY['written'::text, 'no_change'::text, 'waiting'::text, 'covered'::text, 'struck'::text])))
);

--
-- Name: cognition_session_close_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.cognition_session_close ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.cognition_session_close_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: cognition_session_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.cognition_session ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.cognition_session_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: cognition_wake; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognition_wake (
    id bigint NOT NULL,
    unit text NOT NULL,
    mode text NOT NULL,
    reason text NOT NULL,
    from_stimulus_id bigint CONSTRAINT cognition_wake_from_signal_id_not_null NOT NULL,
    through_stimulus_id bigint CONSTRAINT cognition_wake_through_signal_id_not_null NOT NULL,
    stimulus_count integer CONSTRAINT cognition_wake_signal_count_not_null NOT NULL,
    eligible_count integer NOT NULL,
    oldest_pending_ms bigint,
    cut_cooldown integer DEFAULT 0 NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    at_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    tracked integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_cognition_wake_mode CHECK ((mode = 'live'::text)),
    CONSTRAINT ck_cognition_wake_reason CHECK ((reason = ANY (ARRAY['settled'::text, 'strong_cue'::text, 'rollup'::text, 'batch'::text, 'max_age'::text, 'time'::text, 'self'::text])))
);

--
-- Name: cognition_wake_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.cognition_wake ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.cognition_wake_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: cognition_wake_outcome; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognition_wake_outcome (
    id bigint NOT NULL,
    wake_id bigint NOT NULL,
    unit text NOT NULL,
    session_id bigint,
    outcome text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    at_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    cause text DEFAULT 'infra'::text NOT NULL,
    CONSTRAINT ck_cognition_wake_outcome_cause CHECK ((cause = ANY (ARRAY['infra'::text, 'agenda'::text, 'none'::text]))),
    CONSTRAINT ck_cognition_wake_outcome_outcome CHECK ((outcome = ANY (ARRAY['closed'::text, 'failed'::text, 'timeout'::text, 'cancelled'::text])))
);

--
-- Name: cognition_wake_outcome_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.cognition_wake_outcome ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.cognition_wake_outcome_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: comprehend_result; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.comprehend_result (
    id bigint NOT NULL,
    work_id text NOT NULL,
    input_hash text NOT NULL,
    session_id bigint NOT NULL,
    part text NOT NULL,
    payload jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: comprehend_result_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.comprehend_result ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.comprehend_result_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: comprehend_web_page; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.comprehend_web_page (
    id text NOT NULL,
    unit text NOT NULL,
    session_id bigint NOT NULL,
    url text NOT NULL,
    fetched_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    content_hash text NOT NULL,
    text text NOT NULL,
    tool_call jsonb NOT NULL
);

--
-- Name: compute_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.compute_jobs (
    id uuid NOT NULL,
    backend_job_id text NOT NULL,
    task text NOT NULL,
    artifact_id text,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    conversation_type text NOT NULL,
    requester_person_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    state text DEFAULT 'pending'::text NOT NULL,
    completed_at timestamp with time zone,
    result_url text,
    result_summary text,
    error text,
    task_sha256 text DEFAULT ''::text NOT NULL,
    context_sha256 text DEFAULT ''::text NOT NULL,
    kind text NOT NULL,
    payload jsonb NOT NULL,
    result_report text,
    result_document_ids jsonb,
    trace_id text,
    tag_id text,
    failure_reason text,
    checkpoint jsonb,
    checkpoint_at timestamp with time zone,
    CONSTRAINT ck_compute_jobs_state CHECK ((state = ANY (ARRAY['pending'::text, 'firing'::text, 'done'::text, 'failed'::text, 'cancelled'::text])))
);

--
-- Name: computer_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.computer_events (
    id uuid NOT NULL,
    operation_id uuid NOT NULL,
    phase text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone,
    actor text NOT NULL,
    requester_person_id text,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    conversation_type text NOT NULL,
    tag_id text NOT NULL,
    scope text NOT NULL,
    tool text NOT NULL,
    path text NOT NULL,
    trace_id text NOT NULL,
    span_id text NOT NULL,
    status text NOT NULL,
    request jsonb DEFAULT '{}'::jsonb NOT NULL,
    result jsonb DEFAULT '{}'::jsonb NOT NULL,
    output_ref jsonb DEFAULT '{}'::jsonb NOT NULL,
    session_id uuid,
    CONSTRAINT ck_computer_events_actor CHECK (((actor = ANY (ARRAY['cognition'::text, 'fire'::text, 'operator'::text, 'subagent'::text, 'sweeper'::text, 'tag'::text])) OR (starts_with(actor, 'dreamer:'::text) AND (length(actor) > 8)))),
    CONSTRAINT ck_computer_events_path CHECK ((path = ANY (ARRAY['direct'::text, 'subagent'::text]))),
    CONSTRAINT ck_computer_events_phase CHECK ((phase = ANY (ARRAY['finished'::text, 'started'::text]))),
    CONSTRAINT ck_computer_events_phase_times CHECK ((((phase = 'started'::text) AND (finished_at IS NULL)) OR ((phase = 'finished'::text) AND (finished_at IS NOT NULL) AND (finished_at >= started_at))))
);

--
-- Name: computer_exports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.computer_exports (
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    scope text NOT NULL,
    path text NOT NULL,
    destination text NOT NULL,
    sha256 text NOT NULL,
    size_bytes bigint NOT NULL,
    media_type text NOT NULL,
    title text NOT NULL,
    tag_id text NOT NULL,
    operation_id uuid NOT NULL,
    artifact_id text,
    url text,
    revised boolean DEFAULT false NOT NULL,
    blob_key text,
    session_id uuid,
    CONSTRAINT ck_computer_exports_destination CHECK ((destination = ANY (ARRAY['chat'::text, 'keep'::text, 'link'::text]))),
    CONSTRAINT ck_computer_exports_target CHECK ((((destination = 'link'::text) AND (artifact_id IS NOT NULL) AND (url IS NOT NULL)) OR ((destination <> 'link'::text) AND (artifact_id IS NULL) AND (NOT revised) AND (blob_key IS NOT NULL))))
);

--
-- Name: computer_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.computer_sessions (
    id uuid NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    scope text NOT NULL,
    objective text NOT NULL,
    status text NOT NULL,
    stopped_at_detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    last_activity_at timestamp with time zone NOT NULL,
    expired_at timestamp with time zone,
    expired_reason text,
    actor text NOT NULL,
    created_by_tag text NOT NULL,
    CONSTRAINT ck_computer_sessions_actor CHECK (((actor = ANY (ARRAY['cognition'::text, 'fire'::text, 'operator'::text, 'subagent'::text, 'sweeper'::text, 'tag'::text])) OR (starts_with(actor, 'dreamer:'::text) AND (length(actor) > 8)))),
    CONSTRAINT ck_computer_sessions_expired_reason CHECK (((expired_reason IS NULL) OR (expired_reason = ANY (ARRAY['idle'::text, 'jobs_ended'::text, 'running_past_limit'::text])))),
    CONSTRAINT ck_computer_sessions_expiry CHECK ((((status = 'open'::text) AND (expired_at IS NULL) AND (expired_reason IS NULL)) OR ((status = 'expired'::text) AND (expired_at IS NOT NULL) AND (expired_reason IS NOT NULL)))),
    CONSTRAINT ck_computer_sessions_status CHECK ((status = ANY (ARRAY['expired'::text, 'open'::text])))
);

--
-- Name: computer_tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.computer_tasks (
    id uuid NOT NULL,
    scope text NOT NULL,
    kind text NOT NULL,
    status text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    origin jsonb DEFAULT '{}'::jsonb NOT NULL,
    result jsonb DEFAULT '{}'::jsonb NOT NULL,
    parent uuid,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    deadline_at timestamp with time zone,
    cancel_requested_at timestamp with time zone,
    delivered_at timestamp with time zone,
    CONSTRAINT ck_computer_tasks_kind CHECK ((kind = ANY (ARRAY['browse'::text, 'capture'::text, 'maintenance'::text, 'native'::text, 'worker'::text]))),
    CONSTRAINT ck_computer_tasks_status CHECK ((status = ANY (ARRAY['cancelled'::text, 'done'::text, 'failed'::text, 'interrupted'::text, 'queued'::text, 'running'::text, 'unavailable'::text])))
);

--
-- Name: config_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.config_revision (
    id bigint NOT NULL,
    file text NOT NULL,
    path text NOT NULL,
    content_sha256 text NOT NULL,
    loaded_at timestamp with time zone NOT NULL,
    hostname text DEFAULT ''::text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT config_revision_file_check CHECK ((file = ANY (ARRAY['config.toml'::text, 'policy.toml'::text, 'identity.toml'::text])))
);

--
-- Name: config_revision_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.config_revision ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.config_revision_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: consolidation_watermark; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consolidation_watermark (
    consolidator_name text NOT NULL,
    scope_id text NOT NULL,
    last_message_id bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    source_revision text,
    source_read_revision text
);

--
-- Name: culture; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.culture (
    key text NOT NULL,
    head_revision_id uuid NOT NULL,
    updated_at bigint NOT NULL,
    CONSTRAINT culture_has_a_key_check CHECK ((length(btrim(key)) > 0))
);

--
-- Name: culture_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.culture_revision (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    culture_key text NOT NULL,
    body text NOT NULL,
    parent_revision_id uuid,
    written_at bigint NOT NULL,
    established_by text NOT NULL,
    instruction_sha256 text,
    model text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    citations text[] DEFAULT '{}'::text[] NOT NULL,
    CONSTRAINT culture_revision_body_fits_the_ceiling_check CHECK ((length(body) <= 32000)),
    CONSTRAINT culture_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT culture_revision_has_a_body_check CHECK ((length(btrim(body)) > 0)),
    CONSTRAINT culture_revision_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT culture_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'object'::text)),
    CONSTRAINT culture_revision_model_is_named_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
    CONSTRAINT culture_revision_names_its_writer_check CHECK ((length(btrim(established_by)) > 0)),
    CONSTRAINT culture_revision_parent_is_not_self_check CHECK (((parent_revision_id IS NULL) OR (parent_revision_id <> id))),
    CONSTRAINT culture_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text]))))
);

--
-- Name: decision_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.decision_log (
    id text NOT NULL,
    writer text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    unit text DEFAULT ''::text NOT NULL,
    note_id text,
    verdict text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    ts bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT decision_log_reason_fits_the_block_check CHECK ((length(reason) <= 80)),
    CONSTRAINT decision_log_verdict_is_known_check CHECK ((verdict = ANY (ARRAY['spoke'::text, 'silent'::text, 'remind'::text, 'decline'::text, 'replied'::text, 'failed'::text]))),
    CONSTRAINT decision_log_writer_is_known_check CHECK ((writer = ANY (ARRAY['participation'::text, 'proactive_decide'::text, 'proactive_act'::text, 'tag'::text])))
);

--
-- Name: deploy_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.deploy_revision (
    id bigint NOT NULL,
    started_at timestamp with time zone NOT NULL,
    manifest_status text NOT NULL,
    version text,
    git_sha text,
    built_at text,
    image_id text,
    hostname text DEFAULT ''::text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT deploy_revision_manifest_status_check CHECK ((manifest_status = ANY (ARRAY['ok'::text, 'absent'::text, 'unreadable'::text])))
);

--
-- Name: deploy_revision_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.deploy_revision ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.deploy_revision_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: doctrine_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.doctrine_revision (
    id bigint NOT NULL,
    corpus text NOT NULL,
    content_sha256 text NOT NULL,
    assembled_sha256 text,
    files jsonb NOT NULL,
    loaded_at timestamp with time zone NOT NULL,
    hostname text DEFAULT ''::text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT doctrine_revision_corpus_check CHECK ((corpus = ANY (ARRAY['doctrine'::text, 'dreamer'::text])))
);

--
-- Name: doctrine_revision_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.doctrine_revision ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.doctrine_revision_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: document_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_revision (
    document_id uuid NOT NULL,
    revision integer NOT NULL,
    title text NOT NULL,
    spec jsonb NOT NULL,
    text text NOT NULL,
    sha256 text NOT NULL,
    media text[] DEFAULT '{}'::text[] NOT NULL,
    written_by text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_document_revision_media CHECK ((array_to_string(media, ','::text) ~ '^([0-9a-f]{64}(,[0-9a-f]{64})*)?$'::text)),
    CONSTRAINT ck_document_revision_positive CHECK ((revision >= 1)),
    CONSTRAINT ck_document_revision_sha256 CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_document_revision_spec_size CHECK ((octet_length((spec)::text) <= 1048576))
);

--
-- Name: document_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_state (
    id integer NOT NULL,
    document_id uuid NOT NULL,
    state text NOT NULL,
    set_by text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_document_state_set_by CHECK ((length(set_by) > 0)),
    CONSTRAINT ck_document_state_state CHECK ((state = ANY (ARRAY['active'::text, 'archived'::text, 'deleted'::text])))
);

--
-- Name: document_state_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.document_state ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.document_state_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    id uuid NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    created_by text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: dream_schedule_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dream_schedule_state (
    adaptor_name text NOT NULL,
    scope_id text NOT NULL,
    last_fired_at bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: entity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity (
    id text NOT NULL,
    kind text NOT NULL,
    unit text NOT NULL,
    name text NOT NULL,
    aliases text[] DEFAULT '{}'::text[] NOT NULL,
    attributes jsonb DEFAULT '{}'::jsonb NOT NULL,
    state text DEFAULT 'live'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    merged_into text
);

--
-- Name: event_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.event_revision (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    event_id uuid NOT NULL,
    parent_revision_id uuid,
    status text NOT NULL,
    title text NOT NULL,
    "when" timestamp with time zone,
    "end" timestamp with time zone,
    venue_text text,
    venue_place_id text,
    venue_name text,
    venue_address text,
    venue_rating double precision,
    venue_price_level text DEFAULT ''::text NOT NULL,
    venue_maps_url text,
    people text[] DEFAULT '{}'::text[] NOT NULL,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
    as_of bigint,
    body text,
    written_by text DEFAULT 'tag'::text NOT NULL,
    written_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    field_meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    venue_district text,
    venue_city text,
    citations jsonb,
    CONSTRAINT ck_event_revision_citations_shape CHECK (((citations IS NULL) OR (jsonb_typeof(citations) = 'object'::text))),
    CONSTRAINT ck_event_revision_confidence_is_a_level CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT ck_event_revision_field_meta_shape CHECK ((jsonb_typeof(field_meta) = 'object'::text)),
    CONSTRAINT ck_event_revision_lineage_shape CHECK ((jsonb_typeof(lineage) = 'object'::text)),
    CONSTRAINT ck_event_revision_reasoning_is_a_mode CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'abduced'::text])))),
    CONSTRAINT ck_event_revision_status CHECK ((status = ANY (ARRAY['staged'::text, 'proposed'::text, 'confirmed'::text, 'happened'::text, 'cancelled'::text, 'lapsed'::text, 'evicted'::text])))
);

--
-- Name: event_rsvps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.event_rsvps (
    event_id uuid NOT NULL,
    person_id text NOT NULL,
    response text NOT NULL,
    responded_at timestamp with time zone NOT NULL,
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_event_rsvps_response CHECK ((response = ANY (ARRAY['yes'::text, 'no'::text, 'maybe'::text])))
);

--
-- Name: events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.events (
    id uuid NOT NULL,
    conversation_id text NOT NULL,
    title text NOT NULL,
    created_by text NOT NULL,
    "when" timestamp with time zone,
    venue_text text,
    venue_place_id text,
    venue_name text,
    venue_address text,
    venue_rating double precision,
    venue_price_level text DEFAULT ''::text NOT NULL,
    venue_maps_url text,
    venue_resolved_at timestamp with time zone,
    status text NOT NULL,
    reminder_id uuid,
    created_at timestamp with time zone NOT NULL,
    unit_id text DEFAULT ''::text NOT NULL,
    "end" timestamp with time zone,
    people text[] DEFAULT '{}'::text[] NOT NULL,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
    as_of bigint,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    head_revision_id uuid,
    field_meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    venue_district text,
    venue_city text,
    platform text DEFAULT ''::text NOT NULL,
    CONSTRAINT ck_events_confidence_is_a_level CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT ck_events_field_meta_shape CHECK ((jsonb_typeof(field_meta) = 'object'::text)),
    CONSTRAINT ck_events_lineage_shape CHECK ((jsonb_typeof(lineage) = 'object'::text)),
    CONSTRAINT ck_events_reasoning_is_a_mode CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['told'::text, 'deduced'::text, 'abduced'::text])))),
    CONSTRAINT ck_events_status CHECK ((status = ANY (ARRAY['staged'::text, 'proposed'::text, 'confirmed'::text, 'happened'::text, 'cancelled'::text, 'lapsed'::text, 'evicted'::text])))
);

--
-- Name: exchange_observation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.exchange_observation (
    id integer NOT NULL,
    scope_id text NOT NULL,
    conversation_id text NOT NULL,
    act text NOT NULL,
    message_ids integer[] NOT NULL,
    participants text[] NOT NULL,
    observed_at bigint NOT NULL,
    extractor_confidence double precision NOT NULL,
    instruction_sha256 text,
    model text,
    CONSTRAINT exchange_observation_act_check CHECK ((act = ANY (ARRAY['insult_trade'::text, 'banter'::text, 'tease'::text, 'callback_joke'::text, 'agreement_ritual'::text, 'disagreement_ritual'::text, 'compliment_exchange'::text]))),
    CONSTRAINT exchange_observation_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT exchange_observation_message_ids_check CHECK ((array_length(message_ids, 1) >= 2)),
    CONSTRAINT exchange_observation_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
    CONSTRAINT exchange_observation_participants_check CHECK ((array_length(participants, 1) >= 2))
);

--
-- Name: exchange_observation_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.exchange_observation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.exchange_observation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: extraction; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.extraction (
    id bigint NOT NULL,
    unit text NOT NULL,
    platform text NOT NULL,
    origin_room text NOT NULL,
    source_ids integer[] NOT NULL,
    context_ids integer[] NOT NULL,
    snapshot jsonb NOT NULL,
    version integer NOT NULL,
    model text NOT NULL,
    state text DEFAULT 'pending'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    due_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    built_at timestamp with time zone,
    retired_at timestamp with time zone,
    CONSTRAINT ck_extraction_state CHECK ((state = ANY (ARRAY['pending'::text, 'done'::text, 'retired'::text, 'failed'::text])))
);

--
-- Name: extraction_attempt; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.extraction_attempt (
    id bigint NOT NULL,
    extraction_id bigint NOT NULL,
    attempt integer NOT NULL,
    model text NOT NULL,
    provider_model text,
    trace_id text,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    input_tokens bigint,
    output_tokens bigint,
    outcome text DEFAULT 'started'::text NOT NULL,
    failure_stage text,
    dropped_claims jsonb DEFAULT '{}'::jsonb NOT NULL
);

--
-- Name: extraction_attempt_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.extraction_attempt ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.extraction_attempt_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: extraction_claim; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.extraction_claim (
    id bigint NOT NULL,
    extraction_id bigint NOT NULL,
    ordinal integer NOT NULL,
    unit text NOT NULL,
    platform text NOT NULL,
    origin_room text NOT NULL,
    source_ids integer[] NOT NULL,
    content jsonb NOT NULL,
    built_at timestamp with time zone DEFAULT now() NOT NULL,
    retired_at timestamp with time zone
);

--
-- Name: extraction_claim_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.extraction_claim ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.extraction_claim_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: extraction_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.extraction ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.extraction_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: extraction_queue; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.extraction_queue (
    id bigint NOT NULL,
    message_id integer,
    unit text NOT NULL,
    platform text NOT NULL,
    origin_room text NOT NULL,
    source_key text NOT NULL,
    is_source boolean DEFAULT true NOT NULL,
    extraction_id bigint,
    queued_at timestamp with time zone DEFAULT now() NOT NULL,
    historical boolean DEFAULT false NOT NULL
);

--
-- Name: extraction_queue_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.extraction_queue ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.extraction_queue_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: fact; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fact (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    subject_id text NOT NULL,
    predicate text NOT NULL,
    object_entity_id uuid,
    object_literal text NOT NULL,
    warrant_kind text DEFAULT 'source'::text NOT NULL,
    source_url text,
    source_excerpt text,
    valid_from bigint NOT NULL,
    valid_to bigint,
    created_at bigint NOT NULL,
    superseded_at bigint,
    superseded_by uuid,
    supersede_reason text,
    supersede_source text,
    instruction_sha256 text NOT NULL,
    model text NOT NULL,
    established_by text NOT NULL,
    fidelity text DEFAULT 'tentative'::text NOT NULL,
    disputed_at bigint,
    disputed_by text,
    disputed_reason text,
    disputed_tag_id text,
    asserted_by text,
    asserted_at bigint,
    CONSTRAINT fact_fidelity_check CHECK ((fidelity = ANY (ARRAY['tentative'::text, 'proven'::text, 'deprecated'::text]))),
    CONSTRAINT fact_instruction_sha256_check CHECK ((instruction_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT fact_model_is_named_check CHECK ((length(btrim(model)) > 0)),
    CONSTRAINT fact_predicate_fits_the_ceiling_check CHECK ((length(predicate) <= 200)),
    CONSTRAINT fact_source_excerpt_warrant_check CHECK (((source_excerpt IS NOT NULL) = (warrant_kind = 'source'::text))),
    CONSTRAINT fact_source_url_warrant_check CHECK (((source_url IS NOT NULL) = (warrant_kind = 'source'::text))),
    CONSTRAINT fact_supersede_reason_check CHECK (((supersede_reason IS NULL) OR (supersede_reason = ANY (ARRAY['stale'::text, 'wrong'::text, 'merged'::text])))),
    CONSTRAINT fact_supersede_reason_is_timed_check CHECK (((supersede_reason IS NULL) = (superseded_at IS NULL))),
    CONSTRAINT fact_supersede_source_is_timed_check CHECK (((supersede_source IS NULL) OR (superseded_at IS NOT NULL))),
    CONSTRAINT fact_supersession_is_timed_check CHECK (((superseded_by IS NULL) = (superseded_at IS NULL))),
    CONSTRAINT fact_term_fits_the_ceiling_check CHECK (((length(subject_id) <= 800) AND (length(object_literal) <= 800))),
    CONSTRAINT fact_warrant_kind_check CHECK ((warrant_kind = ANY (ARRAY['source'::text, 'premises'::text, 'observation'::text, 'stated'::text])))
);

--
-- Name: fact_asserter; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fact_asserter (
    fact_id uuid NOT NULL,
    person_id text NOT NULL,
    message_id integer NOT NULL,
    asserted_at bigint NOT NULL,
    CONSTRAINT fact_asserter_person_is_named_check CHECK ((length(btrim(person_id)) > 0))
);

--
-- Name: fact_candidate; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fact_candidate (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    subject_id text NOT NULL,
    predicate text NOT NULL,
    object text NOT NULL,
    first_seen_at bigint NOT NULL,
    last_seen_at bigint NOT NULL,
    occurrence_count integer DEFAULT 1 NOT NULL,
    observed_in text[] DEFAULT '{}'::text[] NOT NULL,
    status text NOT NULL,
    last_adjudicated_at bigint,
    attempts integer DEFAULT 0 NOT NULL,
    established_by text NOT NULL,
    instruction_sha256 text NOT NULL,
    model text NOT NULL,
    asserted_by text,
    asserted_at bigint,
    CONSTRAINT fact_candidate_instruction_sha256_check CHECK ((instruction_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT fact_candidate_model_is_named_check CHECK ((length(btrim(model)) > 0)),
    CONSTRAINT fact_candidate_predicate_fits_the_ceiling_check CHECK ((length(predicate) <= 200)),
    CONSTRAINT fact_candidate_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'adjudicated'::text, 'not_covered'::text]))),
    CONSTRAINT fact_candidate_term_fits_the_ceiling_check CHECK (((length(subject_id) <= 800) AND (length(object) <= 800)))
);

--
-- Name: fact_entity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fact_entity (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    canonical_name text NOT NULL,
    aliases text[] DEFAULT '{}'::text[] NOT NULL,
    created_at bigint NOT NULL
);

--
-- Name: fact_premise; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fact_premise (
    fact_id uuid NOT NULL,
    premise_fact_id uuid NOT NULL,
    CONSTRAINT fact_premise_no_self_reference_check CHECK ((fact_id <> premise_fact_id))
);

--
-- Name: fetched_pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fetched_pages (
    conversation_id text NOT NULL,
    url text NOT NULL,
    blob_key text NOT NULL,
    fetched_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    provenance jsonb DEFAULT '{}'::jsonb NOT NULL
);

--
-- Name: geocode_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geocode_cache (
    lat_rounded double precision NOT NULL,
    lng_rounded double precision NOT NULL,
    address text NOT NULL,
    resolved_at timestamp with time zone DEFAULT now() NOT NULL,
    district text,
    city text
);

--
-- Name: graph_arrival; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.graph_arrival (
    unit text NOT NULL,
    message_id bigint NOT NULL,
    revision text NOT NULL,
    room text NOT NULL,
    queued_at timestamp with time zone DEFAULT now() NOT NULL,
    batched boolean DEFAULT false NOT NULL
);

--
-- Name: graph_refusal; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.graph_refusal (
    id bigint NOT NULL,
    kind text NOT NULL,
    part_id text NOT NULL,
    reason text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: graph_refusal_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.graph_refusal ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.graph_refusal_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: instagram_summons; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_summons (
    id uuid NOT NULL,
    comment_id text,
    media_id text NOT NULL,
    shortcode text NOT NULL,
    author_igid text NOT NULL,
    person_id text,
    mention_at timestamp with time zone,
    seen_at timestamp with time zone DEFAULT now() NOT NULL,
    state text NOT NULL,
    mode text NOT NULL,
    reply_text text,
    reply_comment_id text,
    bridge_code text,
    trace_id text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    message_id text NOT NULL,
    CONSTRAINT ck_instagram_summons_mode CHECK ((mode = ANY (ARRAY['dry_run'::text, 'live'::text]))),
    CONSTRAINT ck_instagram_summons_state CHECK ((state = ANY (ARRAY['claimed'::text, 'unresolved'::text, 'ignored_summoner'::text, 'stale'::text, 'unreadable'::text, 'silent'::text, 'staged'::text, 'flushing'::text, 'published'::text, 'refused'::text, 'capped'::text, 'duplicate'::text, 'ambiguous'::text, 'failed'::text])))
);

--
-- Name: language_observation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.language_observation (
    id integer NOT NULL,
    scope_id text NOT NULL,
    conversation_id text NOT NULL,
    message_id integer NOT NULL,
    person_id text,
    surface_form text NOT NULL,
    canonical_form text NOT NULL,
    sense text NOT NULL,
    part_of_speech text,
    context text NOT NULL,
    observed_at bigint NOT NULL,
    extractor_confidence double precision NOT NULL,
    instruction_sha256 text,
    model text,
    CONSTRAINT language_observation_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT language_observation_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0)))
);

--
-- Name: language_observation_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.language_observation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.language_observation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: lesson; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lesson (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    created_at bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_lesson_has_a_unit CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: lesson_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lesson_revision (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    lesson_id uuid NOT NULL,
    seq integer NOT NULL,
    body text NOT NULL,
    citations text[] NOT NULL,
    state text NOT NULL,
    retired_by text,
    relearn_after bigint,
    note text,
    written_at bigint NOT NULL,
    established_by text NOT NULL,
    instruction_sha256 text,
    model text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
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
);

--
-- Name: managed_account; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_account (
    account_id uuid NOT NULL,
    person_id text NOT NULL,
    platform text NOT NULL,
    label text,
    state text DEFAULT 'bound'::text NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_managed_account_state CHECK ((state = ANY (ARRAY['bound'::text, 'revoked'::text])))
);

--
-- Name: managed_alias; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_alias (
    former_person_id text NOT NULL,
    person_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: managed_authority_block; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_authority_block (
    person_id text NOT NULL,
    scope_kind text NOT NULL,
    scope_id text NOT NULL,
    reason text NOT NULL,
    operation_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: managed_identifier; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_identifier (
    platform text NOT NULL,
    kind text NOT NULL,
    value text NOT NULL,
    account_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: managed_identity_hold; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_identity_hold (
    person_id text NOT NULL,
    operation_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: managed_link_decision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_link_decision (
    operation_id text NOT NULL,
    request_id text NOT NULL,
    effect_id text NOT NULL,
    evidence jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: managed_link_delivery; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_link_delivery (
    request_id text NOT NULL,
    side text NOT NULL,
    nonce text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_managed_link_delivery_side CHECK ((side = ANY (ARRAY['initiating'::text, 'receiving'::text])))
);

--
-- Name: managed_link_request; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_link_request (
    request_id text NOT NULL,
    snapshot jsonb NOT NULL
);

--
-- Name: managed_membership; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_membership (
    person_id text NOT NULL,
    scope_kind text NOT NULL,
    scope_id text NOT NULL,
    state text NOT NULL,
    source text NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_managed_membership_scope_kind CHECK ((scope_kind = ANY (ARRAY['workspace'::text, 'unit'::text, 'room'::text]))),
    CONSTRAINT ck_managed_membership_state CHECK ((state = ANY (ARRAY['member'::text, 'left'::text])))
);

--
-- Name: managed_membership_support; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_membership_support (
    person_id text NOT NULL,
    scope_kind text NOT NULL,
    scope_id text NOT NULL,
    source text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: managed_observation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_observation (
    service text NOT NULL,
    collection text NOT NULL,
    scope_kind text NOT NULL,
    scope_id text NOT NULL,
    observed_ms bigint NOT NULL,
    operation_id text NOT NULL,
    effect text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_managed_observation_scope_kind CHECK ((scope_kind = ANY (ARRAY['workspace'::text, 'unit'::text, 'room'::text])))
);

--
-- Name: managed_operation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_operation (
    operation_id text NOT NULL,
    kind text NOT NULL,
    state text NOT NULL,
    steps jsonb DEFAULT '{}'::jsonb NOT NULL,
    snapshot jsonb DEFAULT '{}'::jsonb NOT NULL,
    outcome text DEFAULT ''::text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_managed_operation_state CHECK ((state = ANY (ARRAY['pending'::text, 'incomplete'::text, 'complete'::text, 'blocked'::text])))
);

--
-- Name: managed_person; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_person (
    person_id text NOT NULL,
    lifecycle text DEFAULT 'active'::text NOT NULL,
    kratos_identity_id text,
    display_name text DEFAULT ''::text NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_managed_person_lifecycle CHECK ((lifecycle = ANY (ARRAY['active'::text, 'suspended'::text])))
);

--
-- Name: managed_scoped_name; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_scoped_name (
    person_id text NOT NULL,
    scope_kind text NOT NULL,
    scope_id text NOT NULL,
    nickname text NOT NULL,
    operation_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_managed_scoped_name_scope_kind CHECK ((scope_kind = ANY (ARRAY['workspace'::text, 'unit'::text, 'room'::text])))
);

--
-- Name: media_objects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.media_objects (
    sha256 text NOT NULL,
    media_type text DEFAULT ''::text NOT NULL,
    size bigint DEFAULT '0'::bigint NOT NULL,
    source text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    describe_model text,
    provenance jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at_ms bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    content text DEFAULT ''::text NOT NULL
);

--
-- Name: memo; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memo (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    created_at bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_memo_has_a_unit CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: memo_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memo_revision (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    memo_id uuid NOT NULL,
    seq integer NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    citations text[] NOT NULL,
    mode text NOT NULL,
    state text NOT NULL,
    written_at bigint NOT NULL,
    established_by text NOT NULL,
    model text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_memo_revision_body_ceiling CHECK ((length(body) <= 4000)),
    CONSTRAINT ck_memo_revision_cites_something CHECK ((cardinality(citations) >= 1)),
    CONSTRAINT ck_memo_revision_has_a_body CHECK ((length(btrim(body)) > 0)),
    CONSTRAINT ck_memo_revision_has_a_title CHECK ((length(btrim(title)) > 0)),
    CONSTRAINT ck_memo_revision_mode CHECK ((mode = ANY (ARRAY['told'::text, 'deduced'::text, 'abduced'::text]))),
    CONSTRAINT ck_memo_revision_names_its_writer CHECK ((length(btrim(established_by)) > 0)),
    CONSTRAINT ck_memo_revision_seq CHECK ((seq >= 1)),
    CONSTRAINT ck_memo_revision_state CHECK ((state = ANY (ARRAY['kept'::text, 'withdrawn'::text]))),
    CONSTRAINT ck_memo_revision_title_ceiling CHECK ((length(title) <= 200))
);

--
-- Name: memory_edge; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memory_edge (
    src_kind text NOT NULL,
    src_id text NOT NULL,
    rel text NOT NULL,
    dst_kind text NOT NULL,
    dst_id text NOT NULL,
    provenance text NOT NULL,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_memory_edge_rel CHECK ((rel = ANY (ARRAY['authored_by'::text, 'in_room'::text, 'shared_by'::text, 'attached_to'::text, 'during'::text, 'about'::text, 'cites'::text, 'supersedes'::text, 'tracks'::text, 'closes_into'::text, 'leaves_behind'::text, 'draws_on'::text, 'informed_by'::text, 'disputes'::text, 'feedback_on'::text, 'depicts'::text, 'mentions'::text, 'located_in'::text, 'outcome_of'::text])))
);

--
-- Name: memory_index_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memory_index_state (
    id boolean DEFAULT true NOT NULL,
    status text NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    unprojected integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_memory_index_state_one_row CHECK (id),
    CONSTRAINT ck_memory_index_state_status CHECK ((status = ANY (ARRAY['never'::text, 'building'::text, 'complete'::text])))
);

--
-- Name: memory_node; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memory_node (
    id bigint NOT NULL,
    kind text NOT NULL,
    source_id text NOT NULL,
    unit text,
    origin_room text,
    persons text[] DEFAULT '{}'::text[] NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    sha256 text,
    text text DEFAULT ''::text NOT NULL,
    at_ms bigint,
    state text DEFAULT 'live'::text NOT NULL,
    projected_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    embedding public.halfvec(2048),
    embedding_model text,
    embedded_at bigint,
    embed_attempts integer DEFAULT 0 NOT NULL,
    embed_error text,
    embed_input text,
    owed_since timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_memory_node_embed_input CHECK (((embed_input IS NULL) OR (embed_input = ANY (ARRAY['text'::text, 'bytes'::text])))),
    CONSTRAINT ck_memory_node_has_a_scope CHECK (((kind = ANY (ARRAY['person'::text, 'room'::text, 'unit'::text, 'nora'::text, 'place'::text])) OR (unit IS NOT NULL) OR (origin_room IS NOT NULL) OR (cardinality(persons) > 0))),
    CONSTRAINT ck_memory_node_kind CHECK ((kind = ANY (ARRAY['message'::text, 'media'::text, 'note'::text, 'memo'::text, 'event'::text, 'lesson'::text, 'character'::text, 'outing'::text, 'stay'::text, 'trip'::text, 'person'::text, 'room'::text, 'unit'::text, 'nora'::text, 'place'::text, 'social'::text, 'social_media'::text, 'social_location'::text, 'profile_line'::text]))),
    CONSTRAINT ck_memory_node_state CHECK ((state = ANY (ARRAY['live'::text, 'retired'::text, 'superseded'::text])))
);

--
-- Name: memory_node_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.memory_node ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.memory_node_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: memory_projection_queue; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memory_projection_queue (
    kind text NOT NULL,
    source_id text NOT NULL,
    first_failed_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    attempts integer DEFAULT 1 NOT NULL,
    last_error text NOT NULL
);

--
-- Name: memory_work_item; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memory_work_item (
    id text NOT NULL,
    source_kind text NOT NULL,
    source_id text NOT NULL,
    unit text NOT NULL,
    input_hash text NOT NULL,
    state text DEFAULT 'pending'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    historical boolean DEFAULT false NOT NULL,
    as_of timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    due_at timestamp with time zone DEFAULT now() NOT NULL,
    settled_at timestamp with time zone,
    CONSTRAINT memory_work_item_attempts_check CHECK (((attempts >= 0) AND (attempts <= 5))),
    CONSTRAINT memory_work_item_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'running'::text, 'settled'::text, 'failed'::text])))
);

--
-- Name: message_delete; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.message_delete (
    id integer NOT NULL,
    message_id integer NOT NULL,
    sender_id text NOT NULL,
    person_id text,
    ts bigint NOT NULL,
    raw_json text,
    created_at text DEFAULT (now())::text NOT NULL
);

--
-- Name: message_delete_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.message_delete ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.message_delete_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: message_edit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.message_edit (
    id integer NOT NULL,
    message_id integer NOT NULL,
    ts bigint NOT NULL,
    body text,
    raw_json text,
    mentions_json text,
    created_at text DEFAULT (now())::text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    mention_persons_json text
);

--
-- Name: message_edit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.message_edit ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.message_edit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: message_reaction; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.message_reaction (
    id integer NOT NULL,
    message_id integer NOT NULL,
    sender_id text NOT NULL,
    person_id text,
    emoji text NOT NULL,
    removed integer DEFAULT 0 NOT NULL,
    ts bigint NOT NULL,
    raw_json text,
    created_at text DEFAULT (now())::text NOT NULL
);

--
-- Name: message_reaction_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.message_reaction ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.message_reaction_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.messages (
    id integer NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    conversation_type text NOT NULL,
    sender_id text NOT NULL,
    sender_name text,
    ts bigint NOT NULL,
    body text,
    is_nora integer DEFAULT 0 NOT NULL,
    delivery_status text DEFAULT 'pending'::text NOT NULL,
    raw_json text,
    created_at text DEFAULT (now())::text NOT NULL,
    person_id text,
    quoted_ts bigint,
    media_json text,
    platform_message_id text,
    mentions_json text,
    hidden_at bigint,
    external_files_json text,
    mention_persons_json text,
    platform_message_ids_json jsonb,
    CONSTRAINT ck_messages_delivery_status CHECK ((delivery_status = ANY (ARRAY['pending'::text, 'sent'::text, 'failed'::text, 'uncertain'::text]))),
    CONSTRAINT messages_conversation_type_check CHECK ((conversation_type = ANY (ARRAY['group'::text, 'dm'::text])))
);

--
-- Name: messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.messages ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: music_queue; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_queue (
    id uuid NOT NULL,
    guild_id text NOT NULL,
    "position" integer NOT NULL,
    source text NOT NULL,
    url text NOT NULL,
    title text NOT NULL,
    added_by_person_id text NOT NULL,
    added_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_music_queue_position_non_negative CHECK (("position" >= 0))
);

--
-- Name: music_session; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_session (
    guild_id text NOT NULL,
    voice_channel_id text NOT NULL,
    notify_channel_id text NOT NULL,
    now_playing_source text,
    now_playing_locator text,
    now_playing_title text,
    paused boolean NOT NULL,
    volume double precision NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    last_played_source text,
    last_played_locator text,
    last_played_title text,
    CONSTRAINT ck_music_session_volume_range CHECK (((volume >= (0.0)::double precision) AND (volume <= (2.0)::double precision)))
);

--
-- Name: note; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.note (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    title text NOT NULL,
    description text NOT NULL,
    uncertainty text NOT NULL,
    closing_condition text NOT NULL,
    anchor_date integer,
    anchor_entity_ids text[] DEFAULT '{}'::text[] NOT NULL,
    established_in text NOT NULL,
    created_at bigint NOT NULL,
    head_revision_id uuid NOT NULL,
    retired_at bigint,
    replaced_by uuid,
    retire_reason text,
    revisit_at bigint,
    strikes integer DEFAULT 0 NOT NULL,
    last_wake_revision_id uuid,
    event_id uuid,
    reminder_id uuid,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    object_refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT note_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT note_description_fits_the_index_check CHECK (((length(btrim(description)) > 0) AND (length(description) <= 200))),
    CONSTRAINT note_has_a_closing_condition_check CHECK ((length(btrim(closing_condition)) > 0)),
    CONSTRAINT note_has_an_anchor_check CHECK (((anchor_date IS NOT NULL) OR (cardinality(anchor_entity_ids) > 0))),
    CONSTRAINT note_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT note_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT note_replacement_implies_retirement_check CHECK (((replaced_by IS NULL) OR (retired_at IS NOT NULL))),
    CONSTRAINT note_strikes_are_not_negative_check CHECK ((strikes >= 0)),
    CONSTRAINT note_title_fits_the_index_check CHECK (((length(btrim(title)) > 0) AND (length(title) <= 60)))
);

--
-- Name: note_candidate; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.note_candidate (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    probe text,
    first_seen_at bigint,
    last_seen_at bigint,
    occurrence_count integer DEFAULT 1 NOT NULL,
    observed_in text[] DEFAULT '{}'::text[] NOT NULL,
    kind text DEFAULT 'miss'::text NOT NULL,
    title text,
    description text,
    body text,
    closing_condition text,
    anchor_date integer,
    anchor_entity_ids text[] DEFAULT '{}'::text[] NOT NULL,
    message_ids integer[] DEFAULT '{}'::integer[] NOT NULL,
    status text,
    attempts integer DEFAULT 0 NOT NULL,
    CONSTRAINT note_candidate_body_fits_the_ceiling_check CHECK (((body IS NULL) OR (length(body) <= 32000))),
    CONSTRAINT note_candidate_body_has_content_check CHECK (((body IS NULL) OR (length(btrim(body)) > 0))),
    CONSTRAINT note_candidate_closing_condition_check CHECK (((closing_condition IS NULL) OR (length(btrim(closing_condition)) > 0))),
    CONSTRAINT note_candidate_create_fields_check CHECK (((kind <> 'create'::text) OR ((title IS NOT NULL) AND (description IS NOT NULL) AND (body IS NOT NULL) AND (closing_condition IS NOT NULL) AND (anchor_date IS NOT NULL) AND (status IS NOT NULL)))),
    CONSTRAINT note_candidate_description_fits_the_index_check CHECK (((description IS NULL) OR ((length(btrim(description)) > 0) AND (length(description) <= 200)))),
    CONSTRAINT note_candidate_kind_check CHECK ((kind = ANY (ARRAY['miss'::text, 'create'::text]))),
    CONSTRAINT note_candidate_miss_fields_check CHECK (((kind <> 'miss'::text) OR ((probe IS NOT NULL) AND (first_seen_at IS NOT NULL) AND (last_seen_at IS NOT NULL)))),
    CONSTRAINT note_candidate_status_check CHECK (((status IS NULL) OR (status = ANY (ARRAY['pending'::text, 'created'::text, 'refused'::text])))),
    CONSTRAINT note_candidate_title_fits_the_index_check CHECK (((title IS NULL) OR ((length(btrim(title)) > 0) AND (length(title) <= 60))))
);

--
-- Name: note_entity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.note_entity (
    note_id uuid NOT NULL,
    entity_id uuid NOT NULL
);

--
-- Name: note_merge_decision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.note_merge_decision (
    id uuid NOT NULL,
    unit text NOT NULL,
    mode text NOT NULL,
    outcome text NOT NULL,
    survivor_id uuid NOT NULL,
    duplicate_id uuid NOT NULL,
    survivor_title text NOT NULL,
    duplicate_title text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    established_by text NOT NULL,
    ts bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT note_merge_decision_mode_is_known_check CHECK ((mode = ANY (ARRAY['shadow'::text, 'on'::text]))),
    CONSTRAINT note_merge_decision_outcome_is_known_check CHECK ((outcome = ANY (ARRAY['would_merge'::text, 'merged'::text, 'stale'::text, 'too_long'::text, 'not_open'::text, 'overlap'::text, 'cross_room'::text, 'not_changed'::text]))),
    CONSTRAINT note_merge_decision_reason_is_a_sentence_check CHECK ((length(reason) <= 500))
);

--
-- Name: note_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.note_revision (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    note_id uuid NOT NULL,
    body text NOT NULL,
    parent_revision_id uuid,
    written_at bigint NOT NULL,
    established_by text NOT NULL,
    instruction_sha256 text,
    model text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    citations text[] NOT NULL,
    CONSTRAINT note_revision_body_fits_the_ceiling_check CHECK ((length(body) <= 32000)),
    CONSTRAINT note_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT note_revision_has_a_body_check CHECK ((length(btrim(body)) > 0)),
    CONSTRAINT note_revision_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT note_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT note_revision_model_is_named_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
    CONSTRAINT note_revision_names_its_writer_check CHECK ((length(btrim(established_by)) > 0)),
    CONSTRAINT note_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text]))))
);

--
-- Name: notebook_entry; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notebook_entry (
    id text NOT NULL,
    kind text NOT NULL,
    unit text NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    retired boolean DEFAULT false NOT NULL,
    subject text DEFAULT ''::text NOT NULL,
    CONSTRAINT ck_entry_kind CHECK ((kind = 'topic'::text)),
    CONSTRAINT ck_entry_unit CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: notebook_entry_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notebook_entry_revision (
    id text NOT NULL,
    entry_id text NOT NULL,
    base_revision_id text,
    seq integer NOT NULL,
    content jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_entry_revision_base CHECK (((seq = 1) = (base_revision_id IS NULL))),
    CONSTRAINT ck_entry_revision_seq CHECK ((seq >= 1))
);

--
-- Name: otp_attempt; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.otp_attempt (
    id integer NOT NULL,
    challenge_id uuid NOT NULL,
    ok boolean NOT NULL,
    attempted_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: otp_attempt_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.otp_attempt ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.otp_attempt_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: otp_challenge; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.otp_challenge (
    challenge_id uuid NOT NULL,
    person_id text NOT NULL,
    purpose text NOT NULL,
    platform text NOT NULL,
    code_hash text NOT NULL,
    issued_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    account_proof jsonb,
    CONSTRAINT ck_otp_challenge_code_hash CHECK ((code_hash ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_otp_challenge_expiry CHECK ((expires_at > issued_at)),
    CONSTRAINT ck_otp_challenge_platform CHECK ((platform = ANY (ARRAY['signal'::text, 'whatsapp'::text]))),
    CONSTRAINT ck_otp_challenge_purpose CHECK ((purpose = ANY (ARRAY['sign_in'::text, 'adopt'::text])))
);

--
-- Name: participation_window_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.participation_window_state (
    platform text NOT NULL,
    conversation_id text NOT NULL,
    last_window_end_at bigint NOT NULL,
    last_send_at bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: platform_object_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_object_state (
    id bigint NOT NULL,
    platform text NOT NULL,
    account_key text NOT NULL,
    conversation_id text NOT NULL,
    thread text DEFAULT ''::text NOT NULL,
    kind text NOT NULL,
    object_ref text NOT NULL,
    state jsonb NOT NULL,
    applied integer DEFAULT 0 NOT NULL,
    head_observation_id bigint,
    source_position bigint,
    revision_scope text,
    observed_ms bigint,
    ordering text DEFAULT 'arrival'::text NOT NULL,
    coverage jsonb DEFAULT '{}'::jsonb NOT NULL,
    projection_rev integer DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_platform_object_state_ordering CHECK ((ordering = ANY (ARRAY['ordered'::text, 'arrival'::text, 'gap'::text])))
);

--
-- Name: platform_object_state_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.platform_object_state ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.platform_object_state_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: platform_observation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_observation (
    id bigint NOT NULL,
    contract integer NOT NULL,
    kind text NOT NULL,
    event_id text NOT NULL,
    source_digest text NOT NULL,
    platform text NOT NULL,
    account_key text NOT NULL,
    conversation_id text NOT NULL,
    thread text DEFAULT ''::text NOT NULL,
    object_ref text NOT NULL,
    operation text NOT NULL,
    target_key text,
    target_author_id text,
    target_message_id bigint,
    delivered_message_id bigint,
    actor_id text,
    actor_status text NOT NULL,
    subject_ref text,
    occurred_ms bigint,
    received_ms bigint NOT NULL,
    time_quality text NOT NULL,
    source_revision text,
    source_position bigint,
    revision_scope text,
    payload jsonb NOT NULL,
    coverage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_platform_observation_actor CHECK ((actor_status = ANY (ARRAY['known'::text, 'anonymous'::text, 'not_supplied'::text, 'not_applicable'::text]))),
    CONSTRAINT ck_platform_observation_kind CHECK ((kind = ANY (ARRAY['reaction'::text, 'message_metadata'::text, 'poll'::text, 'room'::text, 'membership'::text, 'pin'::text, 'artifact'::text]))),
    CONSTRAINT ck_platform_observation_op CHECK ((operation = ANY (ARRAY['create'::text, 'revise'::text, 'withdraw'::text, 'add'::text, 'remove'::text, 'clear'::text, 'snapshot'::text]))),
    CONSTRAINT ck_platform_observation_timeq CHECK ((time_quality = ANY (ARRAY['upstream'::text, 'bridge_local'::text, 'unknown'::text])))
);

--
-- Name: platform_observation_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.platform_observation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.platform_observation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: presence_corridor_speed; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_corridor_speed (
    subject_id text NOT NULL,
    corridor_id integer NOT NULL,
    hour_of_week integer NOT NULL,
    p50_kmh double precision NOT NULL,
    p90_kmh double precision NOT NULL,
    sample_count integer NOT NULL,
    updated_ts bigint NOT NULL,
    CONSTRAINT ck_corridor_speed_how CHECK (((hour_of_week >= 0) AND (hour_of_week < 168)))
);

--
-- Name: presence_corridors; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_corridors (
    id integer NOT NULL,
    subject_id text NOT NULL,
    sequence jsonb NOT NULL,
    sample_count integer DEFAULT 0 NOT NULL,
    first_seen_ts bigint NOT NULL,
    last_seen_ts bigint NOT NULL,
    build_id bigint NOT NULL,
    lineage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: presence_corridors_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.presence_corridors ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.presence_corridors_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: presence_derived_places; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_derived_places (
    id integer NOT NULL,
    subject_id text NOT NULL,
    circle_id text NOT NULL,
    lat double precision NOT NULL,
    lng double precision NOT NULL,
    radius_m double precision NOT NULL,
    kind text NOT NULL,
    confidence double precision NOT NULL,
    label text,
    saved_place_id text,
    first_seen_ts bigint NOT NULL,
    last_seen_ts bigint NOT NULL,
    build_id bigint NOT NULL,
    lineage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_derived_places_kind CHECK ((kind = ANY (ARRAY['home'::text, 'work'::text, 'unlabeled'::text])))
);

--
-- Name: presence_derived_places_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.presence_derived_places ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.presence_derived_places_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: presence_fixes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_fixes (
    id integer NOT NULL,
    circle_id text NOT NULL,
    person_id text NOT NULL,
    ts bigint NOT NULL,
    lat double precision NOT NULL,
    lng double precision NOT NULL,
    accuracy_m double precision,
    is_driving integer,
    battery double precision,
    address text,
    wire_state text NOT NULL,
    recorded_at bigint NOT NULL,
    speed_kmh double precision
);

--
-- Name: presence_fixes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.presence_fixes ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.presence_fixes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: presence_occupancy; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_occupancy (
    id integer NOT NULL,
    subject_id text NOT NULL,
    place_id integer NOT NULL,
    hour_of_week integer NOT NULL,
    dwell_ms bigint DEFAULT 0 NOT NULL,
    updated_ts bigint NOT NULL,
    build_id bigint NOT NULL,
    lineage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_occupancy_how CHECK (((hour_of_week >= 0) AND (hour_of_week < 168)))
);

--
-- Name: presence_occupancy_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.presence_occupancy ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.presence_occupancy_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: presence_place_rhythm; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_place_rhythm (
    subject_id text NOT NULL,
    place_id integer NOT NULL,
    mean_arrival_minute double precision,
    mean_departure_minute double precision,
    duration_median_ms bigint,
    duration_mad_ms bigint,
    sample_count integer DEFAULT 0 NOT NULL,
    updated_ts bigint NOT NULL,
    build_id bigint NOT NULL,
    lineage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: presence_places; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_places (
    circle_id text NOT NULL,
    place_id text NOT NULL,
    name text NOT NULL,
    lat double precision NOT NULL,
    lng double precision NOT NULL,
    radius_m double precision,
    updated_ms bigint NOT NULL,
    address text
);

--
-- Name: presence_stays; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_stays (
    id integer NOT NULL,
    subject_id text NOT NULL,
    person_id text NOT NULL,
    circle_id text NOT NULL,
    started_ts bigint NOT NULL,
    ended_ts bigint NOT NULL,
    lat double precision NOT NULL,
    lng double precision NOT NULL,
    radius_m double precision NOT NULL,
    fix_count integer NOT NULL,
    place_id integer,
    build_id bigint NOT NULL,
    lineage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    address text
);

--
-- Name: presence_stays_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.presence_stays ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.presence_stays_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: presence_trips; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_trips (
    id integer NOT NULL,
    subject_id text NOT NULL,
    person_id text NOT NULL,
    circle_id text NOT NULL,
    started_ts bigint NOT NULL,
    ended_ts bigint NOT NULL,
    distance_m double precision NOT NULL,
    avg_speed_kmh double precision NOT NULL,
    fix_count integer NOT NULL,
    corridor_id integer,
    sequence jsonb,
    build_id bigint NOT NULL,
    lineage jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: presence_trips_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.presence_trips ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.presence_trips_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: profile; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.profile (
    key text NOT NULL,
    entity_kind text NOT NULL,
    unit text NOT NULL,
    revision integer DEFAULT 0 NOT NULL,
    updated_at bigint NOT NULL,
    settled_at bigint,
    CONSTRAINT ck_profile_entity_kind CHECK ((entity_kind = ANY (ARRAY['human'::text, 'nora'::text, 'agent'::text, 'room'::text, 'unit'::text]))),
    CONSTRAINT ck_profile_has_a_key CHECK ((length(btrim(key)) > 0)),
    CONSTRAINT ck_profile_has_a_unit CHECK ((length(btrim(unit)) > 0)),
    CONSTRAINT ck_profile_revision CHECK ((revision >= 0))
);

--
-- Name: profile_dispute; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.profile_dispute (
    id uuid NOT NULL,
    profile_key text NOT NULL,
    line_id uuid,
    disputed_by text NOT NULL,
    kind text NOT NULL,
    claim text NOT NULL,
    message_id bigint NOT NULL,
    unit text NOT NULL,
    written_at bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_profile_dispute_claim CHECK (((length(btrim(claim)) > 0) AND (length(claim) <= 300))),
    CONSTRAINT ck_profile_dispute_has_a_key CHECK ((length(btrim(profile_key)) > 0)),
    CONSTRAINT ck_profile_dispute_has_a_unit CHECK ((length(btrim(unit)) > 0)),
    CONSTRAINT ck_profile_dispute_kind CHECK ((kind = ANY (ARRAY['dispute'::text, 'forget'::text]))),
    CONSTRAINT ck_profile_dispute_who CHECK ((length(btrim(disputed_by)) > 0))
);

--
-- Name: profile_line; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.profile_line (
    id uuid NOT NULL,
    profile_key text NOT NULL,
    part text NOT NULL,
    kind text NOT NULL,
    text text NOT NULL,
    mode text NOT NULL,
    citations text[] NOT NULL,
    draws_on uuid[] DEFAULT '{}'::uuid[] NOT NULL,
    told_by text,
    prediction text,
    prediction_observable text,
    prediction_window_end bigint,
    state text NOT NULL,
    verdict text,
    verdict_by text,
    verdict_at bigint,
    supersedes uuid,
    support_count integer NOT NULL,
    last_supported_at bigint,
    unit text NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    written_at bigint NOT NULL,
    written_by_session text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    fact_key text,
    fact_value jsonb,
    valid_from bigint,
    valid_until bigint,
    content jsonb DEFAULT '{}'::jsonb NOT NULL,
    location boolean DEFAULT false NOT NULL,
    source_medium text[] DEFAULT '{}'::text[] NOT NULL,
    strength jsonb DEFAULT '{}'::jsonb NOT NULL,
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
CASE
    WHEN (mode = 'abduced'::text) THEN ((prediction IS NOT NULL) AND (prediction_observable IS NOT NULL) AND (prediction_window_end IS NOT NULL))
    ELSE ((prediction IS NULL) AND (prediction_observable IS NULL) AND (prediction_window_end IS NULL))
END),
    CONSTRAINT ck_profile_line_state CHECK ((state = ANY (ARRAY['current'::text, 'disputed'::text, 'outranked'::text, 'hidden'::text, 'superseded'::text, 'retired'::text, 'refuted'::text]))),
    CONSTRAINT ck_profile_line_support_count CHECK ((support_count >= 1)),
    CONSTRAINT ck_profile_line_text CHECK (((length(btrim(text)) > 0) AND (length(text) <= 300))),
    CONSTRAINT ck_profile_line_told_by CHECK (((mode = 'told'::text) = (told_by IS NOT NULL))),
    CONSTRAINT ck_profile_line_verdict CHECK (((verdict IS NULL) OR (verdict = ANY (ARRAY['open'::text, 'confirmed'::text, 'refuted'::text, 'expired'::text, 'unknown'::text])))),
    CONSTRAINT ck_profile_line_verdict_by CHECK (((verdict_by IS NULL) = (verdict_at IS NULL))),
    CONSTRAINT ck_profile_line_verdict_part CHECK (((part = 'guesses'::text) = (verdict IS NOT NULL)))
);

--
-- Name: reasoning_strip_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reasoning_strip_log (
    id uuid NOT NULL,
    path text NOT NULL,
    model text NOT NULL,
    reasoning_effort text NOT NULL,
    tag_id text,
    model_calls integer NOT NULL,
    continuation_calls integer NOT NULL,
    strip_calls integer NOT NULL,
    stripped_blocks integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_reasoning_strip_log_counts CHECK (((continuation_calls >= 1) AND (continuation_calls <= model_calls) AND (strip_calls >= 0) AND (strip_calls <= continuation_calls) AND (stripped_blocks >= 0) AND ((strip_calls = 0) = (stripped_blocks = 0)))),
    CONSTRAINT ck_reasoning_strip_log_tag_id_not_empty CHECK (((tag_id IS NULL) OR (tag_id <> ''::text)))
);

--
-- Name: relation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.relation (
    id text NOT NULL,
    src_kind text NOT NULL,
    src_id text NOT NULL,
    rel text NOT NULL,
    dst_kind text NOT NULL,
    dst_id text NOT NULL,
    layer text NOT NULL,
    valid_from timestamp with time zone,
    valid_to timestamp with time zone,
    asserted_at timestamp with time zone NOT NULL,
    status text DEFAULT 'current'::text NOT NULL,
    written_by text NOT NULL,
    superseded_by text,
    unit text NOT NULL,
    persons text[] DEFAULT '{}'::text[] NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT relation_layer_check CHECK ((layer = ANY (ARRAY['record'::text, 'rollup'::text, 'notebook'::text]))),
    CONSTRAINT relation_status_check CHECK ((status = ANY (ARRAY['current'::text, 'superseded'::text, 'disputed'::text, 'retired'::text])))
);

--
-- Name: relation_evidence; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.relation_evidence (
    id bigint NOT NULL,
    relation_id text,
    entity_id text,
    attribute text,
    source_kind text NOT NULL,
    source_id text NOT NULL,
    role text NOT NULL,
    span text,
    CONSTRAINT relation_evidence_role_check CHECK ((role = ANY (ARRAY['supports'::text, 'contradicts'::text]))),
    CONSTRAINT relation_evidence_target_check CHECK ((((relation_id IS NOT NULL) AND (entity_id IS NULL) AND (attribute IS NULL)) OR ((relation_id IS NULL) AND (entity_id IS NOT NULL) AND (attribute IS NOT NULL))))
);

--
-- Name: relation_evidence_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.relation_evidence_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: relation_evidence_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.relation_evidence_id_seq OWNED BY public.relation_evidence.id;

--
-- Name: reminders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reminders (
    id uuid NOT NULL,
    requester_person_id text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    conversation_type text NOT NULL,
    text text NOT NULL,
    created_at timestamp with time zone NOT NULL,
    due_at timestamp with time zone NOT NULL,
    state text NOT NULL,
    fired_at timestamp with time zone,
    outcome text,
    recurrence text DEFAULT 'none'::text NOT NULL,
    recurrence_tz text,
    recurrence_count integer,
    recurrence_until timestamp with time zone,
    series_id uuid,
    series_anchor_at timestamp with time zone,
    occurrence integer DEFAULT 0 NOT NULL,
    kind text DEFAULT 'reminder'::text NOT NULL,
    payload jsonb,
    recurrence_interval integer DEFAULT 1 NOT NULL,
    due_tick bigint NOT NULL,
    CONSTRAINT ck_reminders_due_tick CHECK ((NOT (due_tick IS DISTINCT FROM (ceil(((EXTRACT(epoch FROM (due_at - '1970-01-01 00:00:00+00'::timestamp with time zone)) * (1000)::numeric) / (60000)::numeric)))::bigint))),
    CONSTRAINT ck_reminders_recurrence CHECK ((((recurrence = 'none'::text) AND (recurrence_tz IS NULL) AND (recurrence_count IS NULL) AND (recurrence_until IS NULL) AND (series_id IS NULL) AND (series_anchor_at IS NULL) AND (occurrence = 0)) OR ((recurrence <> 'none'::text) AND (recurrence_tz IS NOT NULL) AND (recurrence_count >= 1) AND (series_id IS NOT NULL) AND (series_anchor_at IS NOT NULL) AND (occurrence >= 0) AND (occurrence < recurrence_count)))),
    CONSTRAINT ck_reminders_recurrence_interval CHECK ((recurrence_interval >= 1)),
    CONSTRAINT ck_reminders_recurrence_kind CHECK ((recurrence = ANY (ARRAY['none'::text, 'minutely'::text, 'hourly'::text, 'daily'::text, 'weekly'::text, 'monthly'::text, 'yearly'::text]))),
    CONSTRAINT ck_reminders_state CHECK ((state = ANY (ARRAY['pending'::text, 'firing'::text, 'done'::text, 'cancelled'::text, 'failed'::text])))
);

--
-- Name: rendered_claim; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rendered_claim (
    conversation_id text NOT NULL,
    kind text NOT NULL,
    row_key text NOT NULL,
    surface text NOT NULL,
    unit text,
    last_tag_id text NOT NULL,
    last_rendered_at bigint NOT NULL,
    CONSTRAINT rendered_claim_kind_check CHECK ((kind = ANY (ARRAY['fact'::text, 'lexeme'::text]))),
    CONSTRAINT rendered_claim_surface_is_named_check CHECK ((length(btrim(surface)) > 0))
);

--
-- Name: revision_blob; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.revision_blob (
    sha256 text NOT NULL,
    content text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT revision_blob_sha256_check CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))
);

--
-- Name: rollup_build; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_build (
    id bigint NOT NULL,
    code_version text NOT NULL,
    params_sha256 text NOT NULL,
    status text NOT NULL,
    through_ms bigint DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    switched_at timestamp with time zone,
    superseded_at timestamp with time zone,
    superseded_by bigint,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_rollup_build_status CHECK ((status = ANY (ARRAY['building'::text, 'current'::text, 'superseded'::text, 'abandoned'::text])))
);

--
-- Name: rollup_build_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rollup_build ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rollup_build_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: rollup_colocation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_colocation (
    id bigint NOT NULL,
    build_id bigint NOT NULL,
    unit text NOT NULL,
    lineage jsonb NOT NULL,
    valid_from_ms bigint NOT NULL,
    valid_to_ms bigint NOT NULL,
    as_of_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    persons text[] NOT NULL,
    lat double precision NOT NULL,
    lng double precision NOT NULL,
    radius_m double precision NOT NULL,
    place_label text,
    saved_place_id text,
    at_home_of text[] DEFAULT '{}'::text[] NOT NULL,
    homes_unknown text[] DEFAULT '{}'::text[] NOT NULL,
    stay_count integer NOT NULL,
    open integer DEFAULT 0 NOT NULL
);

--
-- Name: rollup_colocation_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rollup_colocation ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rollup_colocation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: rollup_daybook; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_daybook (
    id bigint NOT NULL,
    build_id bigint NOT NULL,
    unit text NOT NULL,
    lineage jsonb NOT NULL,
    valid_from_ms bigint NOT NULL,
    valid_to_ms bigint NOT NULL,
    as_of_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    person_id text NOT NULL,
    local_date text NOT NULL,
    stays jsonb NOT NULL,
    stay_ms bigint NOT NULL,
    home_ms bigint NOT NULL,
    colocation_ms bigint NOT NULL,
    with_persons text[] DEFAULT '{}'::text[] NOT NULL,
    outings integer NOT NULL,
    rooms jsonb NOT NULL,
    messages integer NOT NULL,
    reactions integer NOT NULL,
    items_posted integer
);

--
-- Name: rollup_daybook_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rollup_daybook ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rollup_daybook_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: rollup_fold_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_fold_state (
    build_id bigint NOT NULL,
    subject_id text NOT NULL,
    pos_recorded_ms bigint NOT NULL,
    pos_rank integer NOT NULL,
    pos_id bigint NOT NULL,
    logical_now_ms bigint NOT NULL,
    frontier_ts bigint NOT NULL,
    window_fix_ids integer[] DEFAULT '{}'::integer[] NOT NULL,
    tags_sha256 text,
    open_stay jsonb,
    late_fixes integer DEFAULT 0 NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: rollup_outing; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_outing (
    id bigint NOT NULL,
    build_id bigint NOT NULL,
    unit text NOT NULL,
    lineage jsonb NOT NULL,
    valid_from_ms bigint NOT NULL,
    valid_to_ms bigint NOT NULL,
    as_of_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    persons text[] NOT NULL,
    lat double precision NOT NULL,
    lng double precision NOT NULL,
    place_label text,
    saved_place_id text,
    open integer DEFAULT 0 NOT NULL,
    district text,
    city text
);

--
-- Name: rollup_outing_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rollup_outing ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rollup_outing_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: rollup_response; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_response (
    id bigint NOT NULL,
    build_id bigint NOT NULL,
    unit text NOT NULL,
    lineage jsonb NOT NULL,
    valid_from_ms bigint NOT NULL,
    valid_to_ms bigint NOT NULL,
    as_of_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    message_id integer NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    sent_ts bigint NOT NULL,
    replies integer NOT NULL,
    reactions integer NOT NULL,
    edits integer NOT NULL,
    responders text[] DEFAULT '{}'::text[] NOT NULL,
    named_persons text[] DEFAULT '{}'::text[] NOT NULL,
    intent text,
    outcome text NOT NULL,
    follows integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_rollup_response_outcome CHECK ((outcome = ANY (ARRAY['open'::text, 'responded'::text, 'silent'::text, 'unanswered'::text, 'unknown'::text])))
);

--
-- Name: rollup_response_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rollup_response ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rollup_response_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: rollup_tie; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rollup_tie (
    id bigint NOT NULL,
    build_id bigint NOT NULL,
    unit text NOT NULL,
    lineage jsonb NOT NULL,
    valid_from_ms bigint NOT NULL,
    valid_to_ms bigint NOT NULL,
    as_of_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    person_a text NOT NULL,
    person_b text NOT NULL,
    iso_week text NOT NULL,
    replies_ab integer NOT NULL,
    replies_ba integer NOT NULL,
    mentions_ab integer NOT NULL,
    mentions_ba integer NOT NULL,
    reactions_ab integer NOT NULL,
    reactions_ba integer NOT NULL,
    colocation_ms bigint NOT NULL,
    CONSTRAINT ck_rollup_tie_pair_order CHECK ((person_a < person_b))
);

--
-- Name: rollup_tie_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rollup_tie ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rollup_tie_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: room_exchange; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.room_exchange (
    scope_id text NOT NULL,
    act text NOT NULL,
    participants text[] NOT NULL,
    first_seen_at bigint NOT NULL,
    last_seen_at bigint NOT NULL,
    occurrence_count integer DEFAULT 0 NOT NULL,
    recognition_score double precision DEFAULT 0 NOT NULL,
    state text DEFAULT 'live'::text NOT NULL,
    examples jsonb DEFAULT '[]'::jsonb NOT NULL,
    instruction_sha256 text,
    model text,
    CONSTRAINT room_exchange_act_check CHECK ((act = ANY (ARRAY['insult_trade'::text, 'banter'::text, 'tease'::text, 'callback_joke'::text, 'agreement_ritual'::text, 'disagreement_ritual'::text, 'compliment_exchange'::text]))),
    CONSTRAINT room_exchange_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT room_exchange_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
    CONSTRAINT room_exchange_participants_check CHECK ((array_length(participants, 1) >= 2)),
    CONSTRAINT room_exchange_state_check CHECK ((state = ANY (ARRAY['live'::text, 'fading'::text, 'stale'::text])))
);

--
-- Name: room_lexeme; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.room_lexeme (
    scope_id text NOT NULL,
    canonical_form text NOT NULL,
    sense text NOT NULL,
    first_seen_at bigint NOT NULL,
    last_seen_at bigint NOT NULL,
    occurrence_count integer DEFAULT 0 NOT NULL,
    distinct_speakers integer DEFAULT 0 NOT NULL,
    recognition_score double precision DEFAULT 0 NOT NULL,
    state text DEFAULT 'live'::text NOT NULL,
    examples jsonb DEFAULT '[]'::jsonb NOT NULL,
    instruction_sha256 text,
    model text,
    disputed_at bigint,
    disputed_by text,
    disputed_reason text,
    disputed_tag_id text,
    CONSTRAINT room_lexeme_instruction_sha256_check CHECK (((instruction_sha256 IS NULL) OR (instruction_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT room_lexeme_model_check CHECK (((model IS NULL) OR (length(btrim(model)) > 0))),
    CONSTRAINT room_lexeme_state_check CHECK ((state = ANY (ARRAY['live'::text, 'fading'::text, 'stale'::text])))
);

--
-- Name: room_portrait; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.room_portrait (
    scope_id text NOT NULL,
    narrative text NOT NULL,
    lexeme_basis text[] DEFAULT '{}'::text[] NOT NULL,
    exchange_basis text[] DEFAULT '{}'::text[] NOT NULL,
    synthesized_at bigint NOT NULL
);

--
-- Name: row_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.row_history (
    id bigint NOT NULL,
    table_name text NOT NULL,
    row_key jsonb NOT NULL,
    op text NOT NULL,
    image jsonb NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    superseded_at timestamp with time zone,
    superseded_by bigint,
    CONSTRAINT row_history_op_is_known_check CHECK ((op = ANY (ARRAY['backfill'::text, 'insert'::text, 'update'::text, 'delete'::text]))),
    CONSTRAINT row_history_supersession_is_whole_check CHECK (((superseded_at IS NULL) = (superseded_by IS NULL)))
);

--
-- Name: row_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.row_history ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.row_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: self_tension; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.self_tension (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    unit text NOT NULL,
    source text NOT NULL,
    doctrine_file text NOT NULL,
    doctrine_line integer NOT NULL,
    doctrine_text text NOT NULL,
    would_have_said text NOT NULL,
    citations text[] NOT NULL,
    why text NOT NULL,
    written_at bigint NOT NULL,
    established_by text NOT NULL,
    instruction_sha256 text,
    model text,
    check_model text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_self_tension_has_a_unit CHECK ((length(btrim(unit)) > 0)),
    CONSTRAINT ck_self_tension_names_its_writer CHECK ((length(btrim(established_by)) > 0)),
    CONSTRAINT ck_self_tension_quotes_the_law CHECK ((length(btrim(doctrine_text)) > 0)),
    CONSTRAINT ck_self_tension_says_what_it_would CHECK ((length(btrim(would_have_said)) > 0)),
    CONSTRAINT ck_self_tension_source CHECK ((source = 'lesson'::text))
);

--
-- Name: social_item; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_item (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    network text NOT NULL,
    item_id text NOT NULL,
    person text NOT NULL,
    account text NOT NULL,
    kind text NOT NULL,
    taken_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone,
    caption text,
    alt_text text,
    location text,
    tagged text[] DEFAULT '{}'::text[] NOT NULL,
    mentioned text[] DEFAULT '{}'::text[] NOT NULL,
    media_ref text,
    seen_at timestamp with time zone NOT NULL,
    origin text NOT NULL,
    collab boolean DEFAULT false NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    read_id uuid,
    CONSTRAINT ck_social_item_has_an_id CHECK ((length(btrim(item_id)) > 0)),
    CONSTRAINT ck_social_item_kind CHECK ((kind = ANY (ARRAY['story_frame'::text, 'post'::text, 'reel'::text, 'thread_post'::text]))),
    CONSTRAINT ck_social_item_origin CHECK ((origin = ANY (ARRAY['poll'::text, 'backfill'::text]))),
    CONSTRAINT ck_social_item_story_frame_expires CHECK (((kind <> 'story_frame'::text) OR (expires_at IS NOT NULL)))
);

--
-- Name: social_item_count; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_item_count (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    network text NOT NULL,
    item_id text NOT NULL,
    likes bigint,
    comments bigint,
    reposts bigint,
    likes_hidden boolean NOT NULL,
    read_id uuid,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_social_item_count_hidden CHECK (((likes IS NULL) OR (NOT likes_hidden)))
);

--
-- Name: social_item_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_item_state (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    network text NOT NULL,
    item_id text NOT NULL,
    state text NOT NULL,
    reason text,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    place text,
    CONSTRAINT ck_social_item_state_place CHECK (((place IS NULL) OR (state = 'place'::text))),
    CONSTRAINT ck_social_item_state_state CHECK ((state = ANY (ARRAY['gone'::text, 'hidden'::text, 'place'::text])))
);

--
-- Name: social_perception; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_perception (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    network text NOT NULL,
    item_id text NOT NULL,
    person text NOT NULL,
    units text[] DEFAULT '{}'::text[] NOT NULL,
    origin text NOT NULL,
    outcome text NOT NULL,
    calls integer DEFAULT 0 NOT NULL,
    reason text,
    at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_social_perception_calls CHECK ((calls >= 0)),
    CONSTRAINT ck_social_perception_origin CHECK ((origin = ANY (ARRAY['poll'::text, 'backfill'::text]))),
    CONSTRAINT ck_social_perception_outcome CHECK ((outcome = ANY (ARRAY['ok'::text, 'nothing_found'::text, 'unavailable'::text, 'failed'::text, 'capped'::text])))
);

--
-- Name: social_poll; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_poll (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    network text NOT NULL,
    person text NOT NULL,
    stage text NOT NULL,
    outcome text NOT NULL,
    latest_reel_media bigint,
    media_count integer,
    total_clips_count integer,
    advanced_marker boolean DEFAULT false NOT NULL,
    advanced_counts boolean DEFAULT false NOT NULL,
    latency_ms integer,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    cursor text,
    end_reason text,
    CONSTRAINT ck_social_poll_outcome CHECK ((outcome = ANY (ARRAY['unchanged'::text, 'story_due'::text, 'items_due'::text, 'partial'::text, 'count_fell'::text, 'read_ok'::text, 'halted'::text, 'backed_off'::text, 'error'::text, 'abandoned'::text, 'unavailable'::text]))),
    CONSTRAINT ck_social_poll_stage CHECK ((stage = ANY (ARRAY['probe'::text, 'story'::text, 'items'::text, 'item'::text, 'backfill'::text, 'relist'::text, 'recount'::text])))
);

--
-- Name: source_health; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.source_health (
    id bigint NOT NULL,
    source text NOT NULL,
    scope text DEFAULT ''::text NOT NULL,
    event text NOT NULL,
    outcome text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    at_ms bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT ck_source_health_event CHECK ((event = ANY (ARRAY['poll'::text, 'transition'::text])))
);

--
-- Name: source_health_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.source_health ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.source_health_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: standing; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing (
    platform text NOT NULL,
    conversation_id text NOT NULL,
    body text NOT NULL,
    fold_count integer DEFAULT 0 NOT NULL,
    updated_at bigint NOT NULL,
    consumed_verdict_tag text,
    last_folded_row_id bigint,
    working_set jsonb DEFAULT '[]'::jsonb NOT NULL,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    hold_open text,
    i_owe text,
    CONSTRAINT standing_body_fits_the_ceiling_check CHECK (((length(btrim(body)) > 0) AND (length(body) <= 4000))),
    CONSTRAINT standing_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_fold_count_is_not_negative_check CHECK ((fold_count >= 0)),
    CONSTRAINT standing_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'object'::text)),
    CONSTRAINT standing_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_sections_are_not_blank_when_given_check CHECK ((((hold_open IS NULL) OR (length(btrim(hold_open)) > 0)) AND ((i_owe IS NULL) OR (length(btrim(i_owe)) > 0)))),
    CONSTRAINT standing_working_set_fits_the_ceiling_check CHECK (((jsonb_array_length(working_set) <= 20) AND (octet_length((working_set)::text) <= 2400)))
);

--
-- Name: standing_commitment; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_commitment (
    id text NOT NULL,
    revision integer NOT NULL,
    parent_revision integer,
    unit text NOT NULL,
    scope text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    status text NOT NULL,
    subject text NOT NULL,
    made_at bigint NOT NULL,
    last_revised_at bigint NOT NULL,
    closed_at bigint,
    body text NOT NULL,
    owed_to text[] NOT NULL,
    due_at bigint,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    CONSTRAINT standing_commitment_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_commitment_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT standing_commitment_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
    CONSTRAINT standing_commitment_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_commitment_revision_check CHECK ((revision > 0)),
    CONSTRAINT standing_commitment_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
    CONSTRAINT standing_commitment_status_check CHECK ((status = ANY (ARRAY['open'::text, 'done'::text, 'released'::text]))),
    CONSTRAINT standing_commitment_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
    CONSTRAINT standing_commitment_unit_check CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: standing_commitment_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_commitment_revision (
    id text NOT NULL,
    revision integer NOT NULL,
    parent_revision integer,
    unit text NOT NULL,
    scope text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    status text NOT NULL,
    subject text NOT NULL,
    made_at bigint NOT NULL,
    last_revised_at bigint NOT NULL,
    closed_at bigint,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    body text NOT NULL,
    owed_to text[] NOT NULL,
    due_at bigint,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    CONSTRAINT standing_commitment_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_commitment_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT standing_commitment_revision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
    CONSTRAINT standing_commitment_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_commitment_revision_revision_check CHECK ((revision > 0)),
    CONSTRAINT standing_commitment_revision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
    CONSTRAINT standing_commitment_revision_status_check CHECK ((status = ANY (ARRAY['open'::text, 'done'::text, 'released'::text]))),
    CONSTRAINT standing_commitment_revision_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
    CONSTRAINT standing_commitment_revision_unit_check CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: standing_decision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_decision (
    id text NOT NULL,
    revision integer NOT NULL,
    parent_revision integer,
    unit text NOT NULL,
    scope text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    status text NOT NULL,
    subject text NOT NULL,
    opened_at bigint NOT NULL,
    last_revised_at bigint NOT NULL,
    closed_at bigint,
    body text NOT NULL,
    note_id text,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    CONSTRAINT standing_decision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_decision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT standing_decision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
    CONSTRAINT standing_decision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_decision_revision_check CHECK ((revision > 0)),
    CONSTRAINT standing_decision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
    CONSTRAINT standing_decision_status_check CHECK ((status = ANY (ARRAY['open'::text, 'closed'::text, 'dropped'::text]))),
    CONSTRAINT standing_decision_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
    CONSTRAINT standing_decision_unit_check CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: standing_decision_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_decision_revision (
    id text NOT NULL,
    revision integer NOT NULL,
    parent_revision integer,
    unit text NOT NULL,
    scope text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    status text NOT NULL,
    subject text NOT NULL,
    opened_at bigint NOT NULL,
    last_revised_at bigint NOT NULL,
    closed_at bigint,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    body text NOT NULL,
    note_id text,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    CONSTRAINT standing_decision_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_decision_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT standing_decision_revision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
    CONSTRAINT standing_decision_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_decision_revision_revision_check CHECK ((revision > 0)),
    CONSTRAINT standing_decision_revision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
    CONSTRAINT standing_decision_revision_status_check CHECK ((status = ANY (ARRAY['open'::text, 'closed'::text, 'dropped'::text]))),
    CONSTRAINT standing_decision_revision_subject_check CHECK (((length(btrim(subject)) > 0) AND (POSITION((chr(10)) IN (subject)) = 0))),
    CONSTRAINT standing_decision_revision_unit_check CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: standing_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_revision (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    body text NOT NULL,
    fold_count integer NOT NULL,
    updated_at bigint NOT NULL,
    consumed_verdict_tag text,
    last_folded_row_id bigint,
    source text DEFAULT 'fold'::text NOT NULL,
    working_set jsonb DEFAULT '[]'::jsonb NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '{}'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    hold_open text,
    i_owe text,
    CONSTRAINT standing_revision_body_fits_the_ceiling_check CHECK (((length(btrim(body)) > 0) AND (length(body) <= 4000))),
    CONSTRAINT standing_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_revision_fold_count_is_not_negative_check CHECK ((fold_count >= 0)),
    CONSTRAINT standing_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'object'::text)),
    CONSTRAINT standing_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_revision_sections_are_not_blank_when_given_check CHECK ((((hold_open IS NULL) OR (length(btrim(hold_open)) > 0)) AND ((i_owe IS NULL) OR (length(btrim(i_owe)) > 0)))),
    CONSTRAINT standing_revision_source_check CHECK ((source = ANY (ARRAY['fold'::text, 'operator'::text, 'cognition'::text]))),
    CONSTRAINT standing_revision_working_set_fits_the_ceiling_check CHECK (((jsonb_array_length(working_set) <= 20) AND (octet_length((working_set)::text) <= 2400)))
);

--
-- Name: standing_thread; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_thread (
    id text NOT NULL,
    revision integer NOT NULL,
    parent_revision integer,
    unit text NOT NULL,
    scope text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    status text NOT NULL,
    topic text NOT NULL,
    opened_at bigint NOT NULL,
    last_revised_at bigint NOT NULL,
    closed_at bigint,
    note_ids text[] NOT NULL,
    decision_ids text[] NOT NULL,
    message_ids integer[] NOT NULL,
    spans jsonb NOT NULL,
    last_moved_at bigint,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    CONSTRAINT standing_thread_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_thread_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT standing_thread_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
    CONSTRAINT standing_thread_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_thread_revision_check CHECK ((revision > 0)),
    CONSTRAINT standing_thread_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
    CONSTRAINT standing_thread_status_check CHECK ((status = 'open'::text)),
    CONSTRAINT standing_thread_subject_check CHECK (((length(btrim(topic)) > 0) AND (POSITION((chr(10)) IN (topic)) = 0))),
    CONSTRAINT standing_thread_unit_check CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: standing_thread_revision; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.standing_thread_revision (
    id text NOT NULL,
    revision integer NOT NULL,
    parent_revision integer,
    unit text NOT NULL,
    scope text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    status text NOT NULL,
    topic text NOT NULL,
    opened_at bigint NOT NULL,
    last_revised_at bigint NOT NULL,
    closed_at bigint,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    note_ids text[] NOT NULL,
    decision_ids text[] NOT NULL,
    message_ids integer[] NOT NULL,
    spans jsonb NOT NULL,
    last_moved_at bigint,
    reasoning text,
    confidence text,
    lineage jsonb DEFAULT '[]'::jsonb NOT NULL,
    exclude_persons text[] DEFAULT '{}'::text[] NOT NULL,
    as_of bigint,
    CONSTRAINT standing_thread_revision_confidence_is_a_level_check CHECK (((confidence IS NULL) OR (confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))),
    CONSTRAINT standing_thread_revision_lineage_shape_check CHECK ((jsonb_typeof(lineage) = 'array'::text)),
    CONSTRAINT standing_thread_revision_parent_check CHECK ((((revision = 1) AND (parent_revision IS NULL)) OR ((revision > 1) AND (parent_revision = (revision - 1))))),
    CONSTRAINT standing_thread_revision_reasoning_is_a_mode_check CHECK (((reasoning IS NULL) OR (reasoning = ANY (ARRAY['computed'::text, 'told'::text, 'deduced'::text, 'induced'::text, 'abduced'::text, 'said'::text])))),
    CONSTRAINT standing_thread_revision_revision_check CHECK ((revision > 0)),
    CONSTRAINT standing_thread_revision_scope_check CHECK ((scope = ANY (ARRAY['room'::text, 'unit'::text]))),
    CONSTRAINT standing_thread_revision_status_check CHECK ((status = 'open'::text)),
    CONSTRAINT standing_thread_revision_subject_check CHECK (((length(btrim(topic)) > 0) AND (POSITION((chr(10)) IN (topic)) = 0))),
    CONSTRAINT standing_thread_revision_unit_check CHECK ((length(btrim(unit)) > 0))
);

--
-- Name: sticker_index; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sticker_index (
    platform text NOT NULL,
    fetch_token text NOT NULL,
    sha256 text NOT NULL,
    media_type text DEFAULT ''::text NOT NULL,
    size integer DEFAULT 0 NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    hits integer DEFAULT 0 NOT NULL
);

--
-- Name: stimulus; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stimulus (
    id bigint CONSTRAINT signal_id_not_null NOT NULL,
    unit text CONSTRAINT signal_unit_not_null NOT NULL,
    kind text CONSTRAINT signal_kind_not_null NOT NULL,
    item text CONSTRAINT signal_item_not_null NOT NULL,
    ref text CONSTRAINT signal_ref_not_null NOT NULL,
    platform text,
    conversation_id text,
    person_id text,
    cues text[] DEFAULT '{}'::text[] CONSTRAINT signal_cues_not_null NOT NULL,
    waits integer DEFAULT 0 CONSTRAINT signal_waits_not_null NOT NULL,
    at_ms bigint CONSTRAINT signal_at_ms_not_null NOT NULL,
    due_ms bigint,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() CONSTRAINT signal_recorded_at_not_null NOT NULL,
    due_tick bigint,
    CONSTRAINT ck_stimulus_due_tick CHECK ((NOT (due_tick IS DISTINCT FROM
CASE
    WHEN (due_ms IS NULL) THEN NULL::bigint
    ELSE ((due_ms / 60000) +
    CASE
        WHEN (mod(due_ms, (60000)::bigint) > 0) THEN 1
        ELSE 0
    END)
END))),
    CONSTRAINT ck_stimulus_kind CHECK ((kind = ANY (ARRAY['message'::text, 'social'::text, 'play'::text, 'rollup'::text, 'time'::text, 'self'::text, 'observation'::text])))
);

--
-- Name: stimulus_claim; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stimulus_claim (
    id bigint NOT NULL,
    unit text NOT NULL,
    stimulus_id bigint NOT NULL,
    wake_id bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: stimulus_claim_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.stimulus_claim ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.stimulus_claim_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: stimulus_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.stimulus ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.stimulus_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: stimulus_pending; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stimulus_pending (
    id bigint NOT NULL,
    unit text NOT NULL,
    mode text NOT NULL,
    stimulus_id bigint NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: stimulus_pending_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.stimulus_pending ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.stimulus_pending_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: stimulus_retraction; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stimulus_retraction (
    id bigint NOT NULL,
    unit text NOT NULL,
    stimulus_id bigint NOT NULL,
    reason text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);

--
-- Name: stimulus_retraction_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.stimulus_retraction ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.stimulus_retraction_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: tag_debounce_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tag_debounce_state (
    platform text NOT NULL,
    conversation_id text NOT NULL,
    last_allowed_at bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: tag_trace; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tag_trace (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    tag_id text NOT NULL,
    conversation_id text NOT NULL,
    messages jsonb NOT NULL,
    transcript jsonb NOT NULL,
    outcome text NOT NULL,
    created_at bigint NOT NULL,
    turn_id bigint NOT NULL,
    started_at bigint,
    occasion text DEFAULT 'tag'::text NOT NULL,
    platform text DEFAULT ''::text NOT NULL,
    unit text,
    bound_rooms jsonb DEFAULT '[]'::jsonb NOT NULL,
    requirements jsonb DEFAULT '{}'::jsonb NOT NULL,
    sent_message_ids jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT tag_trace_outcome_check CHECK ((outcome = ANY (ARRAY['send_reply'::text, 'recovered'::text, 'silent'::text, 'vetoed'::text, 'timeout'::text, 'llm_error'::text])))
);

--
-- Name: tag_trace_turn_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.tag_trace ALTER COLUMN turn_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.tag_trace_turn_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

--
-- Name: tool_call_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tool_call_log (
    id uuid NOT NULL,
    conversation_id text NOT NULL,
    conversation_type text NOT NULL,
    tag_id text NOT NULL,
    tool_name text NOT NULL,
    tool_input jsonb NOT NULL,
    tool_result jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: turn_verdict; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.turn_verdict (
    tag_id text NOT NULL,
    conversation_id text NOT NULL,
    grounded boolean NOT NULL,
    unsupported text[] DEFAULT '{}'::text[] NOT NULL,
    created_at bigint NOT NULL,
    CONSTRAINT turn_verdict_grounded_has_no_unsupported_check CHECK ((NOT (grounded AND (cardinality(unsupported) > 0)))),
    CONSTRAINT turn_verdict_unsupported_fits_the_list_check CHECK ((cardinality(unsupported) <= 10))
);

--
-- Name: version_announcements; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.version_announcements (
    version text NOT NULL,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    announced_at timestamp with time zone NOT NULL,
    state text NOT NULL,
    outcome text,
    CONSTRAINT ck_version_announcements_state CHECK ((state = ANY (ARRAY['announcing'::text, 'done'::text, 'failed'::text])))
);

--
-- Name: video_readings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.video_readings (
    sha256 text NOT NULL,
    provider text NOT NULL,
    model text NOT NULL,
    chunk_seconds integer NOT NULL,
    chunk_max integer NOT NULL,
    reading_digest text NOT NULL,
    reading text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: relation_evidence id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relation_evidence ALTER COLUMN id SET DEFAULT nextval('public.relation_evidence_id_seq'::regclass);

--
-- Data for Name: analytics_watermark; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: artifacts; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: assess_report; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: blob_tombstone; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: bridge_action; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: bridge_event; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: bridge_event_alias; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: bridge_work; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: browser_tasks; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: cognition_carry; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: cognition_self_wake; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: cognition_session; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: cognition_session_close; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: cognition_wake; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: cognition_wake_outcome; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: comprehend_result; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: comprehend_web_page; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: compute_jobs; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: computer_events; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: computer_exports; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: computer_sessions; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: computer_tasks; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: config_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: consolidation_watermark; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: culture; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: culture_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: decision_log; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: deploy_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: doctrine_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: document_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: document_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: documents; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: dream_schedule_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: entity; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: event_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: event_rsvps; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: events; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: exchange_observation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: extraction; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: extraction_attempt; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: extraction_claim; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: extraction_queue; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: fact; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: fact_asserter; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: fact_candidate; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: fact_entity; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: fact_premise; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: fetched_pages; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: geocode_cache; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: graph_arrival; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: graph_refusal; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: instagram_summons; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: language_observation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: lesson; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: lesson_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_account; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_alias; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_authority_block; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_identifier; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_identity_hold; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_link_decision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_link_delivery; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_link_request; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_membership; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_membership_support; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_observation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_operation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_person; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: managed_scoped_name; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: media_objects; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: memo; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: memo_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: memory_edge; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: memory_index_state; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.memory_index_state (id, status, started_at, finished_at, unprojected) VALUES (true, 'never', NULL, NULL, 0);

--
-- Data for Name: memory_node; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: memory_projection_queue; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: memory_work_item; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: message_delete; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: message_edit; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: message_reaction; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: messages; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: music_queue; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: music_session; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: note; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: note_candidate; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: note_entity; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: note_merge_decision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: note_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: notebook_entry; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: notebook_entry_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: otp_attempt; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: otp_challenge; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: participation_window_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: platform_object_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: platform_observation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_corridor_speed; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_corridors; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_derived_places; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_fixes; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_occupancy; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_place_rhythm; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_places; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_stays; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: presence_trips; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: profile; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: profile_dispute; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: profile_line; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: reasoning_strip_log; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: relation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: relation_evidence; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: reminders; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rendered_claim; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: revision_blob; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_build; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_colocation; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_daybook; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_fold_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_outing; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_response; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: rollup_tie; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: room_exchange; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: room_lexeme; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: room_portrait; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: row_history; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: self_tension; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: social_item; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: social_item_count; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: social_item_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: social_perception; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: social_poll; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: source_health; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_commitment; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_commitment_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_decision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_decision_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_thread; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: standing_thread_revision; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: sticker_index; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: stimulus; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: stimulus_claim; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: stimulus_pending; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: stimulus_retraction; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: tag_debounce_state; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: tag_trace; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: tool_call_log; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: turn_verdict; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: version_announcements; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Data for Name: video_readings; Type: TABLE DATA; Schema: public; Owner: -
--

--
-- Name: assess_report_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.assess_report_id_seq', 1, false);

--
-- Name: bridge_event_seq_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.bridge_event_seq_seq', 1, false);

--
-- Name: bridge_work_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.bridge_work_id_seq', 1, false);

--
-- Name: cognition_carry_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.cognition_carry_id_seq', 1, false);

--
-- Name: cognition_self_wake_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.cognition_self_wake_id_seq', 1, false);

--
-- Name: cognition_session_close_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.cognition_session_close_id_seq', 1, false);

--
-- Name: cognition_session_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.cognition_session_id_seq', 1, false);

--
-- Name: cognition_wake_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.cognition_wake_id_seq', 1, false);

--
-- Name: cognition_wake_outcome_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.cognition_wake_outcome_id_seq', 1, false);

--
-- Name: comprehend_result_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.comprehend_result_id_seq', 1, false);

--
-- Name: config_revision_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.config_revision_id_seq', 1, false);

--
-- Name: deploy_revision_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.deploy_revision_id_seq', 1, false);

--
-- Name: doctrine_revision_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.doctrine_revision_id_seq', 1, false);

--
-- Name: document_state_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.document_state_id_seq', 1, false);

--
-- Name: exchange_observation_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.exchange_observation_id_seq', 1, false);

--
-- Name: extraction_attempt_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.extraction_attempt_id_seq', 1, false);

--
-- Name: extraction_claim_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.extraction_claim_id_seq', 1, false);

--
-- Name: extraction_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.extraction_id_seq', 1, false);

--
-- Name: extraction_queue_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.extraction_queue_id_seq', 1, false);

--
-- Name: graph_refusal_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.graph_refusal_id_seq', 1, false);

--
-- Name: language_observation_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.language_observation_id_seq', 1, false);

--
-- Name: memory_node_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.memory_node_id_seq', 1, false);

--
-- Name: message_delete_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.message_delete_id_seq', 1, false);

--
-- Name: message_edit_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.message_edit_id_seq', 1, false);

--
-- Name: message_reaction_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.message_reaction_id_seq', 1, false);

--
-- Name: messages_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.messages_id_seq', 1, false);

--
-- Name: otp_attempt_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.otp_attempt_id_seq', 1, false);

--
-- Name: platform_object_state_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.platform_object_state_id_seq', 1, false);

--
-- Name: platform_observation_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.platform_observation_id_seq', 1, false);

--
-- Name: presence_corridors_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.presence_corridors_id_seq', 1, false);

--
-- Name: presence_derived_places_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.presence_derived_places_id_seq', 1, false);

--
-- Name: presence_fixes_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.presence_fixes_id_seq', 1, false);

--
-- Name: presence_occupancy_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.presence_occupancy_id_seq', 1, false);

--
-- Name: presence_stays_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.presence_stays_id_seq', 1, false);

--
-- Name: presence_trips_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.presence_trips_id_seq', 1, false);

--
-- Name: relation_evidence_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.relation_evidence_id_seq', 1, false);

--
-- Name: rollup_build_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rollup_build_id_seq', 1, false);

--
-- Name: rollup_colocation_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rollup_colocation_id_seq', 1, false);

--
-- Name: rollup_daybook_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rollup_daybook_id_seq', 1, false);

--
-- Name: rollup_outing_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rollup_outing_id_seq', 1, false);

--
-- Name: rollup_response_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rollup_response_id_seq', 1, false);

--
-- Name: rollup_tie_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rollup_tie_id_seq', 1, false);

--
-- Name: row_history_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.row_history_id_seq', 1, false);

--
-- Name: source_health_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.source_health_id_seq', 1, false);

--
-- Name: stimulus_claim_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.stimulus_claim_id_seq', 1, false);

--
-- Name: stimulus_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.stimulus_id_seq', 1, false);

--
-- Name: stimulus_pending_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.stimulus_pending_id_seq', 1, false);

--
-- Name: stimulus_retraction_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.stimulus_retraction_id_seq', 1, false);

--
-- Name: tag_trace_turn_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.tag_trace_turn_id_seq', 1, false);

--
-- Name: analytics_watermark analytics_watermark_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analytics_watermark
    ADD CONSTRAINT analytics_watermark_pkey PRIMARY KEY (deriver_name, subject_id);

--
-- Name: artifacts artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT artifacts_pkey PRIMARY KEY (id);

--
-- Name: artifacts artifacts_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT artifacts_slug_key UNIQUE (slug);

--
-- Name: assess_report assess_report_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assess_report
    ADD CONSTRAINT assess_report_pkey PRIMARY KEY (id);

--
-- Name: blob_tombstone blob_tombstone_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.blob_tombstone
    ADD CONSTRAINT blob_tombstone_pkey PRIMARY KEY (id);

--
-- Name: bridge_action bridge_action_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_action
    ADD CONSTRAINT bridge_action_pkey PRIMARY KEY (action_id);

--
-- Name: bridge_event_alias bridge_event_alias_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_event_alias
    ADD CONSTRAINT bridge_event_alias_pkey PRIMARY KEY (event_id);

--
-- Name: bridge_event bridge_event_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_event
    ADD CONSTRAINT bridge_event_pkey PRIMARY KEY (id);

--
-- Name: bridge_work bridge_work_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_work
    ADD CONSTRAINT bridge_work_pkey PRIMARY KEY (id);

--
-- Name: browser_tasks browser_tasks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.browser_tasks
    ADD CONSTRAINT browser_tasks_pkey PRIMARY KEY (id);

--
-- Name: cognition_carry cognition_carry_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_carry
    ADD CONSTRAINT cognition_carry_pkey PRIMARY KEY (id);

--
-- Name: cognition_self_wake cognition_self_wake_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_self_wake
    ADD CONSTRAINT cognition_self_wake_pkey PRIMARY KEY (id);

--
-- Name: cognition_session_close cognition_session_close_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_session_close
    ADD CONSTRAINT cognition_session_close_pkey PRIMARY KEY (id);

--
-- Name: cognition_session cognition_session_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_session
    ADD CONSTRAINT cognition_session_pkey PRIMARY KEY (id);

--
-- Name: cognition_wake_outcome cognition_wake_outcome_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_wake_outcome
    ADD CONSTRAINT cognition_wake_outcome_pkey PRIMARY KEY (id);

--
-- Name: cognition_wake cognition_wake_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_wake
    ADD CONSTRAINT cognition_wake_pkey PRIMARY KEY (id);

--
-- Name: comprehend_result comprehend_result_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.comprehend_result
    ADD CONSTRAINT comprehend_result_pkey PRIMARY KEY (id);

--
-- Name: comprehend_web_page comprehend_web_page_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.comprehend_web_page
    ADD CONSTRAINT comprehend_web_page_pkey PRIMARY KEY (id);

--
-- Name: compute_jobs compute_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.compute_jobs
    ADD CONSTRAINT compute_jobs_pkey PRIMARY KEY (id);

--
-- Name: computer_events computer_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.computer_events
    ADD CONSTRAINT computer_events_pkey PRIMARY KEY (id);

--
-- Name: computer_exports computer_exports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.computer_exports
    ADD CONSTRAINT computer_exports_pkey PRIMARY KEY (id);

--
-- Name: computer_sessions computer_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.computer_sessions
    ADD CONSTRAINT computer_sessions_pkey PRIMARY KEY (id);

--
-- Name: computer_tasks computer_tasks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.computer_tasks
    ADD CONSTRAINT computer_tasks_pkey PRIMARY KEY (id);

--
-- Name: config_revision config_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.config_revision
    ADD CONSTRAINT config_revision_pkey PRIMARY KEY (id);

--
-- Name: consolidation_watermark consolidation_watermark_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consolidation_watermark
    ADD CONSTRAINT consolidation_watermark_pkey PRIMARY KEY (consolidator_name, scope_id);

--
-- Name: culture culture_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.culture
    ADD CONSTRAINT culture_pkey PRIMARY KEY (key);

--
-- Name: culture_revision culture_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.culture_revision
    ADD CONSTRAINT culture_revision_pkey PRIMARY KEY (id);

--
-- Name: decision_log decision_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.decision_log
    ADD CONSTRAINT decision_log_pkey PRIMARY KEY (id);

--
-- Name: deploy_revision deploy_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deploy_revision
    ADD CONSTRAINT deploy_revision_pkey PRIMARY KEY (id);

--
-- Name: doctrine_revision doctrine_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.doctrine_revision
    ADD CONSTRAINT doctrine_revision_pkey PRIMARY KEY (id);

--
-- Name: document_state document_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_state
    ADD CONSTRAINT document_state_pkey PRIMARY KEY (id);

--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);

--
-- Name: dream_schedule_state dream_schedule_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dream_schedule_state
    ADD CONSTRAINT dream_schedule_state_pkey PRIMARY KEY (adaptor_name, scope_id);

--
-- Name: entity entity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity
    ADD CONSTRAINT entity_pkey PRIMARY KEY (id);

--
-- Name: event_revision event_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_revision
    ADD CONSTRAINT event_revision_pkey PRIMARY KEY (id);

--
-- Name: event_rsvps event_rsvps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_rsvps
    ADD CONSTRAINT event_rsvps_pkey PRIMARY KEY (id);

--
-- Name: events events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.events
    ADD CONSTRAINT events_pkey PRIMARY KEY (id);

--
-- Name: exchange_observation exchange_observation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exchange_observation
    ADD CONSTRAINT exchange_observation_pkey PRIMARY KEY (id);

--
-- Name: exchange_observation exchange_observation_scope_id_act_message_ids_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exchange_observation
    ADD CONSTRAINT exchange_observation_scope_id_act_message_ids_key UNIQUE (scope_id, act, message_ids);

--
-- Name: extraction_attempt extraction_attempt_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_attempt
    ADD CONSTRAINT extraction_attempt_pkey PRIMARY KEY (id);

--
-- Name: extraction_claim extraction_claim_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_claim
    ADD CONSTRAINT extraction_claim_pkey PRIMARY KEY (id);

--
-- Name: extraction extraction_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction
    ADD CONSTRAINT extraction_pkey PRIMARY KEY (id);

--
-- Name: extraction_queue extraction_queue_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_queue
    ADD CONSTRAINT extraction_queue_pkey PRIMARY KEY (id);

--
-- Name: fact_asserter fact_asserter_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_asserter
    ADD CONSTRAINT fact_asserter_pkey PRIMARY KEY (fact_id, person_id, message_id);

--
-- Name: fact_candidate fact_candidate_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_candidate
    ADD CONSTRAINT fact_candidate_pkey PRIMARY KEY (id);

--
-- Name: fact_candidate fact_candidate_triple_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_candidate
    ADD CONSTRAINT fact_candidate_triple_key UNIQUE (unit, subject_id, predicate, object);

--
-- Name: fact_entity fact_entity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_entity
    ADD CONSTRAINT fact_entity_pkey PRIMARY KEY (id);

--
-- Name: fact_entity fact_entity_unit_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_entity
    ADD CONSTRAINT fact_entity_unit_name_key UNIQUE (unit, canonical_name);

--
-- Name: fact fact_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact
    ADD CONSTRAINT fact_pkey PRIMARY KEY (id);

--
-- Name: fact_premise fact_premise_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_premise
    ADD CONSTRAINT fact_premise_pkey PRIMARY KEY (fact_id, premise_fact_id);

--
-- Name: fetched_pages fetched_pages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fetched_pages
    ADD CONSTRAINT fetched_pages_pkey PRIMARY KEY (conversation_id, url);

--
-- Name: geocode_cache geocode_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geocode_cache
    ADD CONSTRAINT geocode_cache_pkey PRIMARY KEY (lat_rounded, lng_rounded);

--
-- Name: graph_arrival graph_arrival_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_arrival
    ADD CONSTRAINT graph_arrival_pkey PRIMARY KEY (unit, message_id, revision);

--
-- Name: graph_refusal graph_refusal_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_refusal
    ADD CONSTRAINT graph_refusal_pkey PRIMARY KEY (id);

--
-- Name: instagram_summons instagram_summons_comment_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_summons
    ADD CONSTRAINT instagram_summons_comment_id_key UNIQUE (comment_id);

--
-- Name: instagram_summons instagram_summons_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_summons
    ADD CONSTRAINT instagram_summons_message_id_key UNIQUE (message_id);

--
-- Name: instagram_summons instagram_summons_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_summons
    ADD CONSTRAINT instagram_summons_pkey PRIMARY KEY (id);

--
-- Name: language_observation language_observation_message_id_canonical_form_sense_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.language_observation
    ADD CONSTRAINT language_observation_message_id_canonical_form_sense_key UNIQUE (message_id, canonical_form, sense);

--
-- Name: language_observation language_observation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.language_observation
    ADD CONSTRAINT language_observation_pkey PRIMARY KEY (id);

--
-- Name: lesson lesson_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson
    ADD CONSTRAINT lesson_pkey PRIMARY KEY (id);

--
-- Name: lesson_revision lesson_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson_revision
    ADD CONSTRAINT lesson_revision_pkey PRIMARY KEY (id);

--
-- Name: managed_account managed_account_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_account
    ADD CONSTRAINT managed_account_pkey PRIMARY KEY (account_id);

--
-- Name: managed_alias managed_alias_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_alias
    ADD CONSTRAINT managed_alias_pkey PRIMARY KEY (former_person_id);

--
-- Name: managed_identity_hold managed_identity_hold_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_identity_hold
    ADD CONSTRAINT managed_identity_hold_pkey PRIMARY KEY (person_id, operation_id);

--
-- Name: managed_link_decision managed_link_decision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_link_decision
    ADD CONSTRAINT managed_link_decision_pkey PRIMARY KEY (operation_id);

--
-- Name: managed_link_request managed_link_request_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_link_request
    ADD CONSTRAINT managed_link_request_pkey PRIMARY KEY (request_id);

--
-- Name: managed_membership_support managed_membership_support_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_membership_support
    ADD CONSTRAINT managed_membership_support_pkey PRIMARY KEY (person_id, scope_kind, scope_id, source);

--
-- Name: managed_observation managed_observation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_observation
    ADD CONSTRAINT managed_observation_pkey PRIMARY KEY (service, collection, scope_kind, scope_id);

--
-- Name: managed_operation managed_operation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_operation
    ADD CONSTRAINT managed_operation_pkey PRIMARY KEY (operation_id);

--
-- Name: managed_person managed_person_kratos_identity_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_person
    ADD CONSTRAINT managed_person_kratos_identity_id_key UNIQUE (kratos_identity_id);

--
-- Name: managed_person managed_person_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_person
    ADD CONSTRAINT managed_person_pkey PRIMARY KEY (person_id);

--
-- Name: media_objects media_objects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.media_objects
    ADD CONSTRAINT media_objects_pkey PRIMARY KEY (sha256);

--
-- Name: memo memo_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memo
    ADD CONSTRAINT memo_pkey PRIMARY KEY (id);

--
-- Name: memo_revision memo_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memo_revision
    ADD CONSTRAINT memo_revision_pkey PRIMARY KEY (id);

--
-- Name: memory_edge memory_edge_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_edge
    ADD CONSTRAINT memory_edge_pkey PRIMARY KEY (src_kind, src_id, rel, dst_kind, dst_id);

--
-- Name: memory_index_state memory_index_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_index_state
    ADD CONSTRAINT memory_index_state_pkey PRIMARY KEY (id);

--
-- Name: memory_node memory_node_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_node
    ADD CONSTRAINT memory_node_pkey PRIMARY KEY (id);

--
-- Name: memory_projection_queue memory_projection_queue_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_projection_queue
    ADD CONSTRAINT memory_projection_queue_pkey PRIMARY KEY (kind, source_id);

--
-- Name: memory_work_item memory_work_item_input_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_work_item
    ADD CONSTRAINT memory_work_item_input_key UNIQUE (source_kind, source_id, unit, input_hash);

--
-- Name: memory_work_item memory_work_item_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_work_item
    ADD CONSTRAINT memory_work_item_pkey PRIMARY KEY (id);

--
-- Name: message_delete message_delete_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_delete
    ADD CONSTRAINT message_delete_pkey PRIMARY KEY (id);

--
-- Name: message_edit message_edit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_edit
    ADD CONSTRAINT message_edit_pkey PRIMARY KEY (id);

--
-- Name: message_reaction message_reaction_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_reaction
    ADD CONSTRAINT message_reaction_pkey PRIMARY KEY (id);

--
-- Name: messages messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.messages
    ADD CONSTRAINT messages_pkey PRIMARY KEY (id);

--
-- Name: music_queue music_queue_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_queue
    ADD CONSTRAINT music_queue_pkey PRIMARY KEY (id);

--
-- Name: music_session music_session_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_session
    ADD CONSTRAINT music_session_pkey PRIMARY KEY (guild_id);

--
-- Name: note_candidate note_candidate_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_candidate
    ADD CONSTRAINT note_candidate_pkey PRIMARY KEY (id);

--
-- Name: note_candidate note_candidate_probe_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_candidate
    ADD CONSTRAINT note_candidate_probe_key UNIQUE (unit, probe);

--
-- Name: note_entity note_entity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_entity
    ADD CONSTRAINT note_entity_pkey PRIMARY KEY (note_id, entity_id);

--
-- Name: note_merge_decision note_merge_decision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_merge_decision
    ADD CONSTRAINT note_merge_decision_pkey PRIMARY KEY (id);

--
-- Name: note note_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note
    ADD CONSTRAINT note_pkey PRIMARY KEY (id);

--
-- Name: note_revision note_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_revision
    ADD CONSTRAINT note_revision_pkey PRIMARY KEY (id);

--
-- Name: notebook_entry notebook_entry_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notebook_entry
    ADD CONSTRAINT notebook_entry_pkey PRIMARY KEY (id);

--
-- Name: notebook_entry_revision notebook_entry_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notebook_entry_revision
    ADD CONSTRAINT notebook_entry_revision_pkey PRIMARY KEY (id);

--
-- Name: otp_attempt otp_attempt_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.otp_attempt
    ADD CONSTRAINT otp_attempt_pkey PRIMARY KEY (id);

--
-- Name: otp_challenge otp_challenge_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.otp_challenge
    ADD CONSTRAINT otp_challenge_pkey PRIMARY KEY (challenge_id);

--
-- Name: participation_window_state participation_window_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.participation_window_state
    ADD CONSTRAINT participation_window_state_pkey PRIMARY KEY (platform, conversation_id);

--
-- Name: document_revision pk_document_revision; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_revision
    ADD CONSTRAINT pk_document_revision PRIMARY KEY (document_id, revision);

--
-- Name: managed_authority_block pk_managed_authority_block; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_authority_block
    ADD CONSTRAINT pk_managed_authority_block PRIMARY KEY (person_id, scope_kind, scope_id);

--
-- Name: managed_identifier pk_managed_identifier; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_identifier
    ADD CONSTRAINT pk_managed_identifier PRIMARY KEY (platform, kind, value);

--
-- Name: managed_link_delivery pk_managed_link_delivery; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_link_delivery
    ADD CONSTRAINT pk_managed_link_delivery PRIMARY KEY (request_id, side);

--
-- Name: managed_membership pk_managed_membership; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_membership
    ADD CONSTRAINT pk_managed_membership PRIMARY KEY (person_id, scope_kind, scope_id);

--
-- Name: managed_scoped_name pk_managed_scoped_name; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_scoped_name
    ADD CONSTRAINT pk_managed_scoped_name PRIMARY KEY (person_id, scope_kind, scope_id);

--
-- Name: platform_object_state platform_object_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_object_state
    ADD CONSTRAINT platform_object_state_pkey PRIMARY KEY (id);

--
-- Name: platform_observation platform_observation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_observation
    ADD CONSTRAINT platform_observation_pkey PRIMARY KEY (id);

--
-- Name: presence_corridor_speed presence_corridor_speed_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_corridor_speed
    ADD CONSTRAINT presence_corridor_speed_pkey PRIMARY KEY (subject_id, corridor_id, hour_of_week);

--
-- Name: presence_corridors presence_corridors_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_corridors
    ADD CONSTRAINT presence_corridors_pkey PRIMARY KEY (id);

--
-- Name: presence_derived_places presence_derived_places_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_derived_places
    ADD CONSTRAINT presence_derived_places_pkey PRIMARY KEY (id);

--
-- Name: presence_fixes presence_fixes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_fixes
    ADD CONSTRAINT presence_fixes_pkey PRIMARY KEY (id);

--
-- Name: presence_occupancy presence_occupancy_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_occupancy
    ADD CONSTRAINT presence_occupancy_pkey PRIMARY KEY (id);

--
-- Name: presence_place_rhythm presence_place_rhythm_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_place_rhythm
    ADD CONSTRAINT presence_place_rhythm_pkey PRIMARY KEY (subject_id, place_id);

--
-- Name: presence_places presence_places_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_places
    ADD CONSTRAINT presence_places_pkey PRIMARY KEY (circle_id, place_id);

--
-- Name: presence_stays presence_stays_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_stays
    ADD CONSTRAINT presence_stays_pkey PRIMARY KEY (id);

--
-- Name: presence_trips presence_trips_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_trips
    ADD CONSTRAINT presence_trips_pkey PRIMARY KEY (id);

--
-- Name: profile_dispute profile_dispute_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_dispute
    ADD CONSTRAINT profile_dispute_pkey PRIMARY KEY (id);

--
-- Name: profile_line profile_line_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_line
    ADD CONSTRAINT profile_line_pkey PRIMARY KEY (id);

--
-- Name: profile profile_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile
    ADD CONSTRAINT profile_pkey PRIMARY KEY (key);

--
-- Name: reasoning_strip_log reasoning_strip_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reasoning_strip_log
    ADD CONSTRAINT reasoning_strip_log_pkey PRIMARY KEY (id);

--
-- Name: relation_evidence relation_evidence_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relation_evidence
    ADD CONSTRAINT relation_evidence_pkey PRIMARY KEY (id);

--
-- Name: relation relation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relation
    ADD CONSTRAINT relation_pkey PRIMARY KEY (id);

--
-- Name: reminders reminders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reminders
    ADD CONSTRAINT reminders_pkey PRIMARY KEY (id);

--
-- Name: rendered_claim rendered_claim_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rendered_claim
    ADD CONSTRAINT rendered_claim_pkey PRIMARY KEY (conversation_id, kind, row_key);

--
-- Name: revision_blob revision_blob_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.revision_blob
    ADD CONSTRAINT revision_blob_pkey PRIMARY KEY (sha256);

--
-- Name: rollup_build rollup_build_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_build
    ADD CONSTRAINT rollup_build_pkey PRIMARY KEY (id);

--
-- Name: rollup_colocation rollup_colocation_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_colocation
    ADD CONSTRAINT rollup_colocation_pkey PRIMARY KEY (id);

--
-- Name: rollup_daybook rollup_daybook_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_daybook
    ADD CONSTRAINT rollup_daybook_pkey PRIMARY KEY (id);

--
-- Name: rollup_fold_state rollup_fold_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_fold_state
    ADD CONSTRAINT rollup_fold_state_pkey PRIMARY KEY (build_id, subject_id);

--
-- Name: rollup_outing rollup_outing_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_outing
    ADD CONSTRAINT rollup_outing_pkey PRIMARY KEY (id);

--
-- Name: rollup_response rollup_response_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_response
    ADD CONSTRAINT rollup_response_pkey PRIMARY KEY (id);

--
-- Name: rollup_tie rollup_tie_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rollup_tie
    ADD CONSTRAINT rollup_tie_pkey PRIMARY KEY (id);

--
-- Name: room_exchange room_exchange_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.room_exchange
    ADD CONSTRAINT room_exchange_pkey PRIMARY KEY (scope_id, act, participants);

--
-- Name: room_lexeme room_lexeme_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.room_lexeme
    ADD CONSTRAINT room_lexeme_pkey PRIMARY KEY (scope_id, canonical_form, sense);

--
-- Name: room_portrait room_portrait_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.room_portrait
    ADD CONSTRAINT room_portrait_pkey PRIMARY KEY (scope_id);

--
-- Name: row_history row_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.row_history
    ADD CONSTRAINT row_history_pkey PRIMARY KEY (id);

--
-- Name: self_tension self_tension_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_tension
    ADD CONSTRAINT self_tension_pkey PRIMARY KEY (id);

--
-- Name: social_item_count social_item_count_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_item_count
    ADD CONSTRAINT social_item_count_pkey PRIMARY KEY (id);

--
-- Name: social_item social_item_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_item
    ADD CONSTRAINT social_item_pkey PRIMARY KEY (id);

--
-- Name: social_item_state social_item_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_item_state
    ADD CONSTRAINT social_item_state_pkey PRIMARY KEY (id);

--
-- Name: social_perception social_perception_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_perception
    ADD CONSTRAINT social_perception_pkey PRIMARY KEY (id);

--
-- Name: social_poll social_poll_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_poll
    ADD CONSTRAINT social_poll_pkey PRIMARY KEY (id);

--
-- Name: source_health source_health_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_health
    ADD CONSTRAINT source_health_pkey PRIMARY KEY (id);

--
-- Name: standing_commitment standing_commitment_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_commitment
    ADD CONSTRAINT standing_commitment_pkey PRIMARY KEY (id);

--
-- Name: standing_commitment_revision standing_commitment_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_commitment_revision
    ADD CONSTRAINT standing_commitment_revision_pkey PRIMARY KEY (id, revision);

--
-- Name: standing_decision standing_decision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_decision
    ADD CONSTRAINT standing_decision_pkey PRIMARY KEY (id);

--
-- Name: standing_decision_revision standing_decision_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_decision_revision
    ADD CONSTRAINT standing_decision_revision_pkey PRIMARY KEY (id, revision);

--
-- Name: standing standing_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing
    ADD CONSTRAINT standing_pkey PRIMARY KEY (platform, conversation_id);

--
-- Name: standing_revision standing_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_revision
    ADD CONSTRAINT standing_revision_pkey PRIMARY KEY (id);

--
-- Name: standing_thread standing_thread_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_thread
    ADD CONSTRAINT standing_thread_pkey PRIMARY KEY (id);

--
-- Name: standing_thread_revision standing_thread_revision_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.standing_thread_revision
    ADD CONSTRAINT standing_thread_revision_pkey PRIMARY KEY (id, revision);

--
-- Name: sticker_index sticker_index_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sticker_index
    ADD CONSTRAINT sticker_index_pkey PRIMARY KEY (platform, fetch_token);

--
-- Name: stimulus_claim stimulus_claim_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stimulus_claim
    ADD CONSTRAINT stimulus_claim_pkey PRIMARY KEY (id);

--
-- Name: stimulus_pending stimulus_pending_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stimulus_pending
    ADD CONSTRAINT stimulus_pending_pkey PRIMARY KEY (id);

--
-- Name: stimulus stimulus_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stimulus
    ADD CONSTRAINT stimulus_pkey PRIMARY KEY (id);

--
-- Name: stimulus_retraction stimulus_retraction_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stimulus_retraction
    ADD CONSTRAINT stimulus_retraction_pkey PRIMARY KEY (id);

--
-- Name: tag_debounce_state tag_debounce_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tag_debounce_state
    ADD CONSTRAINT tag_debounce_state_pkey PRIMARY KEY (platform, conversation_id);

--
-- Name: tag_trace tag_trace_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tag_trace
    ADD CONSTRAINT tag_trace_pkey PRIMARY KEY (id);

--
-- Name: tool_call_log tool_call_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tool_call_log
    ADD CONSTRAINT tool_call_log_pkey PRIMARY KEY (id);

--
-- Name: turn_verdict turn_verdict_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.turn_verdict
    ADD CONSTRAINT turn_verdict_pkey PRIMARY KEY (tag_id);

--
-- Name: bridge_event uq_bridge_event_source; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_event
    ADD CONSTRAINT uq_bridge_event_source UNIQUE (platform, account_key, source_digest);

--
-- Name: bridge_work uq_bridge_work_obligation; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_work
    ADD CONSTRAINT uq_bridge_work_obligation UNIQUE (event_id, kind, ordinal);

--
-- Name: browser_tasks uq_browser_tasks_target; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.browser_tasks
    ADD CONSTRAINT uq_browser_tasks_target UNIQUE (scope, instance, target_id);

--
-- Name: computer_events uq_computer_events_operation_phase; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.computer_events
    ADD CONSTRAINT uq_computer_events_operation_phase UNIQUE (operation_id, phase);

--
-- Name: extraction_queue uq_extraction_arrival; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_queue
    ADD CONSTRAINT uq_extraction_arrival UNIQUE (platform, origin_room, source_key);

--
-- Name: extraction_attempt uq_extraction_attempt; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_attempt
    ADD CONSTRAINT uq_extraction_attempt UNIQUE (extraction_id, attempt);

--
-- Name: extraction_claim uq_extraction_claim; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_claim
    ADD CONSTRAINT uq_extraction_claim UNIQUE (extraction_id, ordinal);

--
-- Name: extraction_queue uq_extraction_queue_message; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_queue
    ADD CONSTRAINT uq_extraction_queue_message UNIQUE (message_id);

--
-- Name: memory_node uq_memory_node_kind_source; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_node
    ADD CONSTRAINT uq_memory_node_kind_source UNIQUE (kind, source_id);

--
-- Name: music_queue uq_music_queue_guild_position; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_queue
    ADD CONSTRAINT uq_music_queue_guild_position UNIQUE (guild_id, "position");

--
-- Name: presence_occupancy uq_occupancy_bin; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_occupancy
    ADD CONSTRAINT uq_occupancy_bin UNIQUE (subject_id, place_id, hour_of_week);

--
-- Name: platform_object_state uq_platform_object_state_object; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_object_state
    ADD CONSTRAINT uq_platform_object_state_object UNIQUE (platform, account_key, conversation_id, thread, kind, object_ref);

--
-- Name: platform_observation uq_platform_observation_source; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_observation
    ADD CONSTRAINT uq_platform_observation_source UNIQUE (platform, account_key, source_digest);

--
-- Name: tag_trace uq_tag_trace_turn_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tag_trace
    ADD CONSTRAINT uq_tag_trace_turn_id UNIQUE (turn_id);

--
-- Name: version_announcements version_announcements_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.version_announcements
    ADD CONSTRAINT version_announcements_pkey PRIMARY KEY (version, platform, conversation_id);

--
-- Name: video_readings video_readings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.video_readings
    ADD CONSTRAINT video_readings_pkey PRIMARY KEY (sha256, provider, model, chunk_seconds, chunk_max, reading_digest);

--
-- Name: idx_assess_report_kind_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_assess_report_kind_run ON public.assess_report USING btree (kind, run_at_ms);

--
-- Name: idx_blob_tombstone_sha; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_blob_tombstone_sha ON public.blob_tombstone USING btree (sha256, recorded_at);

--
-- Name: idx_bridge_action_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bridge_action_owner ON public.bridge_action USING btree (owner_kind, owner_id);

--
-- Name: idx_bridge_event_conv; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bridge_event_conv ON public.bridge_event USING btree (platform, account_key, conversation_id, seq);

--
-- Name: idx_bridge_event_stream; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_bridge_event_stream ON public.bridge_event USING btree (stream, stream_id);

--
-- Name: idx_bridge_work_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bridge_work_claim ON public.bridge_work USING btree (state, due_at);

--
-- Name: idx_bridge_work_conv; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bridge_work_conv ON public.bridge_work USING btree (platform, account_key, conversation_id, ordinal);

--
-- Name: idx_browser_tasks_scope_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_browser_tasks_scope_open ON public.browser_tasks USING btree (scope, instance) WHERE (status = 'open'::text);

--
-- Name: idx_cognition_carry_unit_stimulus; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognition_carry_unit_stimulus ON public.cognition_carry USING btree (unit, stimulus_id, id);

--
-- Name: idx_cognition_self_wake_unit_recorded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognition_self_wake_unit_recorded ON public.cognition_self_wake USING btree (unit, recorded_at);

--
-- Name: idx_cognition_self_wake_unit_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognition_self_wake_unit_ref ON public.cognition_self_wake USING btree (unit, wake_ref);

--
-- Name: idx_cognition_session_close_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognition_session_close_session ON public.cognition_session_close USING btree (session_id);

--
-- Name: idx_cognition_session_unit_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognition_session_unit_id ON public.cognition_session USING btree (unit, id);

--
-- Name: idx_cognition_wake_unit_mode_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognition_wake_unit_mode_id ON public.cognition_wake USING btree (unit, mode, id);

--
-- Name: idx_comprehend_result_work; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_comprehend_result_work ON public.comprehend_result USING btree (work_id, input_hash);

--
-- Name: idx_compute_jobs_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_compute_jobs_state ON public.compute_jobs USING btree (state);

--
-- Name: idx_computer_events_conv_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_computer_events_conv_ts ON public.computer_events USING btree (conversation_id, created_at);

--
-- Name: idx_computer_events_session_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_computer_events_session_ts ON public.computer_events USING btree (session_id, created_at);

--
-- Name: idx_computer_exports_artifact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_computer_exports_artifact ON public.computer_exports USING btree (artifact_id, created_at);

--
-- Name: idx_computer_exports_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_computer_exports_room ON public.computer_exports USING btree (conversation_id, created_at);

--
-- Name: idx_computer_sessions_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_computer_sessions_room ON public.computer_sessions USING btree (conversation_id, last_activity_at);

--
-- Name: idx_computer_tasks_scope_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_computer_tasks_scope_open ON public.computer_tasks USING btree (scope, created_at) WHERE (status = ANY (ARRAY['queued'::text, 'running'::text]));

--
-- Name: idx_config_revision_file_loaded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_config_revision_file_loaded ON public.config_revision USING btree (file, loaded_at);

--
-- Name: idx_culture_revision_key_written; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_culture_revision_key_written ON public.culture_revision USING btree (culture_key, written_at DESC, id DESC);

--
-- Name: idx_decision_log_conv_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_decision_log_conv_ts ON public.decision_log USING btree (conversation_id, ts DESC, id DESC);

--
-- Name: idx_decision_log_unit_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_decision_log_unit_ts ON public.decision_log USING btree (unit, ts DESC, id DESC);

--
-- Name: idx_doctrine_revision_corpus_loaded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_doctrine_revision_corpus_loaded ON public.doctrine_revision USING btree (corpus, loaded_at);

--
-- Name: idx_document_state_latest; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_document_state_latest ON public.document_state USING btree (document_id, id);

--
-- Name: idx_documents_creator; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_creator ON public.documents USING btree (created_by);

--
-- Name: idx_documents_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_room ON public.documents USING btree (platform, conversation_id);

--
-- Name: idx_entity_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_entity_name_trgm ON public.entity USING gin (name public.gin_trgm_ops);

--
-- Name: idx_event_revision_event; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_event_revision_event ON public.event_revision USING btree (event_id, recorded_at);

--
-- Name: idx_event_rsvps_event_person; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_event_rsvps_event_person ON public.event_rsvps USING btree (event_id, person_id, recorded_at);

--
-- Name: idx_events_conversation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_events_conversation ON public.events USING btree (conversation_id, status);

--
-- Name: idx_events_unit; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_events_unit ON public.events USING btree (unit_id, status);

--
-- Name: idx_exchange_observation_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_exchange_observation_scope ON public.exchange_observation USING btree (scope_id);

--
-- Name: idx_extraction_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_extraction_due ON public.extraction USING btree (state, due_at);

--
-- Name: idx_extraction_queue_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_extraction_queue_pending ON public.extraction_queue USING btree (extraction_id, queued_at);

--
-- Name: idx_fact_disputed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fact_disputed ON public.fact USING btree (unit) WHERE (disputed_at IS NOT NULL);

--
-- Name: idx_fact_premise_premise_fact_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fact_premise_premise_fact_id ON public.fact_premise USING btree (premise_fact_id);

--
-- Name: idx_fact_standing; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fact_standing ON public.fact USING btree (unit, subject_id) WHERE (superseded_at IS NULL);

--
-- Name: idx_graph_arrival_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_graph_arrival_pending ON public.graph_arrival USING btree (unit, room, queued_at) WHERE (batched IS FALSE);

--
-- Name: idx_instagram_summons_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_instagram_summons_state ON public.instagram_summons USING btree (state, mode);

--
-- Name: idx_language_observation_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_language_observation_scope ON public.language_observation USING btree (scope_id);

--
-- Name: idx_lesson_unit; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lesson_unit ON public.lesson USING btree (unit);

--
-- Name: idx_managed_identifier_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_identifier_account ON public.managed_identifier USING btree (account_id);

--
-- Name: idx_managed_link_decision_request; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_link_decision_request ON public.managed_link_decision USING btree (request_id);

--
-- Name: idx_managed_membership_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_membership_scope ON public.managed_membership USING btree (scope_kind, scope_id);

--
-- Name: idx_managed_operation_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_operation_state ON public.managed_operation USING btree (state);

--
-- Name: idx_memo_unit; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memo_unit ON public.memo USING btree (unit);

--
-- Name: idx_memory_edge_dst; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_edge_dst ON public.memory_edge USING btree (dst_kind, dst_id);

--
-- Name: idx_memory_node_embedding_256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_node_embedding_256 ON public.memory_node USING hnsw (((public.subvector(embedding, 1, 256))::public.halfvec(256)) public.halfvec_cosine_ops);

--
-- Name: idx_memory_node_origin_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_node_origin_room ON public.memory_node USING btree (origin_room);

--
-- Name: idx_memory_node_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_node_sha256 ON public.memory_node USING btree (sha256);

--
-- Name: idx_memory_node_text_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_node_text_trgm ON public.memory_node USING gin (text public.gin_trgm_ops);

--
-- Name: idx_memory_node_unembedded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_node_unembedded ON public.memory_node USING btree (embed_attempts, id DESC) WHERE ((embedding IS NULL) AND (state = 'live'::text) AND (kind = ANY (ARRAY['message'::text, 'media'::text, 'note'::text, 'memo'::text, 'event'::text, 'lesson'::text, 'character'::text, 'social'::text, 'social_media'::text, 'social_location'::text, 'profile_line'::text])));

--
-- Name: idx_memory_node_unit; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_node_unit ON public.memory_node USING btree (unit);

--
-- Name: idx_memory_work_item_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_memory_work_item_claim ON public.memory_work_item USING btree (historical, state, due_at, as_of);

--
-- Name: idx_message_delete_message; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_message_delete_message ON public.message_delete USING btree (message_id);

--
-- Name: idx_message_edit_message_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_message_edit_message_ts ON public.message_edit USING btree (message_id, ts);

--
-- Name: idx_message_reaction_message; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_message_reaction_message ON public.message_reaction USING btree (message_id);

--
-- Name: idx_messages_body_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_messages_body_trgm ON public.messages USING gin (body public.gin_trgm_ops);

--
-- Name: idx_messages_conv_platform_message_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_messages_conv_platform_message_id ON public.messages USING btree (conversation_id, platform_message_id);

--
-- Name: idx_messages_conv_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_messages_conv_ts ON public.messages USING btree (conversation_id, ts DESC);

--
-- Name: idx_messages_dream_lag; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_messages_dream_lag ON public.messages USING btree (conversation_id, id) WHERE (is_nora = 0);

--
-- Name: idx_messages_is_nora; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_messages_is_nora ON public.messages USING btree (is_nora);

--
-- Name: idx_note_anchor; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_note_anchor ON public.note USING btree (unit, anchor_date) WHERE (retired_at IS NULL);

--
-- Name: idx_note_merge_decision_unit_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_note_merge_decision_unit_ts ON public.note_merge_decision USING btree (unit, ts);

--
-- Name: idx_note_revision_body_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_note_revision_body_trgm ON public.note_revision USING gin (body public.gin_trgm_ops);

--
-- Name: idx_note_revision_note_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_note_revision_note_id ON public.note_revision USING btree (note_id);

--
-- Name: idx_note_standing; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_note_standing ON public.note USING btree (unit) WHERE (retired_at IS NULL);

--
-- Name: idx_notebook_entry_unit; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notebook_entry_unit ON public.notebook_entry USING btree (unit);

--
-- Name: idx_otp_challenge_person; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_otp_challenge_person ON public.otp_challenge USING btree (person_id, purpose, issued_at);

--
-- Name: idx_platform_object_state_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_object_state_room ON public.platform_object_state USING btree (platform, account_key, conversation_id, kind);

--
-- Name: idx_platform_observation_object; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_observation_object ON public.platform_observation USING btree (platform, account_key, conversation_id, kind, object_ref, id);

--
-- Name: idx_platform_observation_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_observation_target ON public.platform_observation USING btree (kind, target_message_id);

--
-- Name: idx_platform_observation_unresolved; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_observation_unresolved ON public.platform_observation USING btree (platform, account_key, conversation_id, target_key) WHERE (target_message_id IS NULL);

--
-- Name: idx_presence_corridors_build_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_corridors_build_subject ON public.presence_corridors USING btree (build_id, subject_id);

--
-- Name: idx_presence_corridors_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_corridors_subject ON public.presence_corridors USING btree (subject_id);

--
-- Name: idx_presence_derived_places_build_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_derived_places_build_subject ON public.presence_derived_places USING btree (build_id, subject_id);

--
-- Name: idx_presence_derived_places_subject_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_derived_places_subject_kind ON public.presence_derived_places USING btree (subject_id, kind);

--
-- Name: idx_presence_member_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_member_ts ON public.presence_fixes USING btree (circle_id, person_id, ts DESC);

--
-- Name: idx_presence_stays_build_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_stays_build_subject ON public.presence_stays USING btree (build_id, subject_id, started_ts);

--
-- Name: idx_presence_stays_subject_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_stays_subject_ts ON public.presence_stays USING btree (subject_id, started_ts DESC);

--
-- Name: idx_presence_trips_build_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_trips_build_subject ON public.presence_trips USING btree (build_id, subject_id, started_ts);

--
-- Name: idx_presence_trips_subject_started; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_presence_trips_subject_started ON public.presence_trips USING btree (subject_id, started_ts DESC);

--
-- Name: idx_profile_dispute_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_profile_dispute_key ON public.profile_dispute USING btree (profile_key, written_at);

--
-- Name: idx_profile_line_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_profile_line_key ON public.profile_line USING btree (profile_key, written_at);

--
-- Name: idx_reasoning_strip_log_path_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reasoning_strip_log_path_ts ON public.reasoning_strip_log USING btree (path, created_at);

--
-- Name: idx_relation_dst_walk; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relation_dst_walk ON public.relation USING btree (dst_kind, dst_id, rel) INCLUDE (unit);

--
-- Name: idx_relation_evidence_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relation_evidence_entity ON public.relation_evidence USING btree (entity_id, attribute);

--
-- Name: idx_relation_evidence_relation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relation_evidence_relation ON public.relation_evidence USING btree (relation_id);

--
-- Name: idx_relation_src_walk; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relation_src_walk ON public.relation USING btree (src_kind, src_id, rel) INCLUDE (unit);

--
-- Name: idx_reminders_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reminders_due ON public.reminders USING btree (state, due_at);

--
-- Name: idx_reminders_due_tick; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reminders_due_tick ON public.reminders USING btree (state, due_tick);

--
-- Name: idx_rendered_claim_window; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rendered_claim_window ON public.rendered_claim USING btree (conversation_id, last_rendered_at DESC);

--
-- Name: idx_rollup_colocation_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rollup_colocation_key ON public.rollup_colocation USING btree (build_id, unit, valid_from_ms);

--
-- Name: idx_rollup_daybook_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rollup_daybook_key ON public.rollup_daybook USING btree (build_id, unit, person_id, local_date);

--
-- Name: idx_rollup_outing_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rollup_outing_key ON public.rollup_outing USING btree (build_id, unit, valid_from_ms);

--
-- Name: idx_rollup_response_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rollup_response_key ON public.rollup_response USING btree (build_id, unit, message_id);

--
-- Name: idx_rollup_tie_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rollup_tie_key ON public.rollup_tie USING btree (build_id, unit, iso_week);

--
-- Name: idx_row_history_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_row_history_key ON public.row_history USING btree (table_name, row_key, recorded_at);

--
-- Name: idx_row_history_table_recorded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_row_history_table_recorded ON public.row_history USING btree (table_name, recorded_at);

--
-- Name: idx_self_tension_unit; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_self_tension_unit ON public.self_tension USING btree (unit, written_at);

--
-- Name: idx_social_item_count_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_item_count_item ON public.social_item_count USING btree (network, item_id, recorded_at);

--
-- Name: idx_social_item_person; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_item_person ON public.social_item USING btree (network, person, taken_at);

--
-- Name: idx_social_item_read; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_item_read ON public.social_item USING btree (read_id);

--
-- Name: idx_social_item_state_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_item_state_item ON public.social_item_state USING btree (network, item_id, recorded_at);

--
-- Name: idx_social_perception_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_perception_at ON public.social_perception USING btree (at);

--
-- Name: idx_social_perception_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_perception_item ON public.social_perception USING btree (network, item_id, at);

--
-- Name: idx_social_poll_person; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_poll_person ON public.social_poll USING btree (network, person, recorded_at);

--
-- Name: idx_source_health_source_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_source_health_source_at ON public.source_health USING btree (source, at_ms);

--
-- Name: idx_standing_commitment_revision_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_commitment_revision_scope ON public.standing_commitment_revision USING btree (unit, scope, platform, conversation_id);

--
-- Name: idx_standing_commitment_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_commitment_scope ON public.standing_commitment USING btree (unit, scope, platform, conversation_id);

--
-- Name: idx_standing_decision_revision_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_decision_revision_scope ON public.standing_decision_revision USING btree (unit, scope, platform, conversation_id);

--
-- Name: idx_standing_decision_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_decision_scope ON public.standing_decision USING btree (unit, scope, platform, conversation_id);

--
-- Name: idx_standing_revision_room_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_revision_room_updated ON public.standing_revision USING btree (platform, conversation_id, updated_at DESC, id DESC);

--
-- Name: idx_standing_thread_revision_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_thread_revision_scope ON public.standing_thread_revision USING btree (unit, scope, platform, conversation_id);

--
-- Name: idx_standing_thread_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_standing_thread_scope ON public.standing_thread USING btree (unit, scope, platform, conversation_id);

--
-- Name: idx_stimulus_claim_stimulus; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_claim_stimulus ON public.stimulus_claim USING btree (stimulus_id);

--
-- Name: idx_stimulus_claim_wake; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_claim_wake ON public.stimulus_claim USING btree (wake_id);

--
-- Name: idx_stimulus_unit_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_unit_due ON public.stimulus USING btree (unit, due_tick) WHERE (due_tick IS NOT NULL);

--
-- Name: idx_stimulus_unit_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_unit_id ON public.stimulus USING btree (unit, id);

--
-- Name: idx_stimulus_unit_message_recorded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_unit_message_recorded ON public.stimulus USING btree (unit, recorded_at) WHERE (kind = 'message'::text);

--
-- Name: idx_stimulus_unit_self_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_unit_self_item ON public.stimulus USING btree (unit, item) WHERE (kind = 'self'::text);

--
-- Name: idx_stimulus_unit_undated_recorded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stimulus_unit_undated_recorded ON public.stimulus USING btree (unit, recorded_at) WHERE (due_ms IS NULL);

--
-- Name: idx_tag_trace_conversation_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tag_trace_conversation_created ON public.tag_trace USING btree (conversation_id, created_at);

--
-- Name: idx_tag_trace_sent_messages; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tag_trace_sent_messages ON public.tag_trace USING gin (sent_message_ids);

--
-- Name: idx_tool_call_log_conv_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tool_call_log_conv_ts ON public.tool_call_log USING btree (conversation_id, created_at DESC);

--
-- Name: idx_turn_verdict_ungrounded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_turn_verdict_ungrounded ON public.turn_verdict USING btree (conversation_id, created_at) WHERE (grounded = false);

--
-- Name: note_candidate_create_anchor_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX note_candidate_create_anchor_key ON public.note_candidate USING btree (unit, anchor_date, anchor_entity_ids, lower(btrim(title))) WHERE (kind = 'create'::text);

--
-- Name: uq_cognition_wake_outcome_wake; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cognition_wake_outcome_wake ON public.cognition_wake_outcome USING btree (wake_id);

--
-- Name: uq_computer_sessions_open_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_computer_sessions_open_scope ON public.computer_sessions USING btree (scope) WHERE (status = 'open'::text);

--
-- Name: uq_entry_live_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_entry_live_subject ON public.notebook_entry USING btree (unit, subject) WHERE (NOT retired);

--
-- Name: uq_entry_revision_seq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_entry_revision_seq ON public.notebook_entry_revision USING btree (entry_id, seq);

--
-- Name: uq_lesson_revision_seq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_lesson_revision_seq ON public.lesson_revision USING btree (lesson_id, seq);

--
-- Name: uq_memo_revision_seq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_memo_revision_seq ON public.memo_revision USING btree (memo_id, seq);

--
-- Name: uq_otp_attempt_ok; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_otp_attempt_ok ON public.otp_attempt USING btree (challenge_id) WHERE ok;

--
-- Name: uq_profile_line_supersedes; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_profile_line_supersedes ON public.profile_line USING btree (supersedes) WHERE (supersedes IS NOT NULL);

--
-- Name: uq_reminders_proactive_open_note; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_reminders_proactive_open_note ON public.reminders USING btree (((payload ->> 'note_id'::text))) WHERE ((kind = 'proactive'::text) AND (state = ANY (ARRAY['pending'::text, 'firing'::text])));

--
-- Name: uq_reminders_proactive_open_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_reminders_proactive_open_subject ON public.reminders USING btree (((payload ->> 'subject_kind'::text)), ((payload ->> 'subject_id'::text)), COALESCE((payload ->> 'action'::text), ''::text), platform, conversation_id) WHERE ((kind = 'proactive'::text) AND (state = ANY (ARRAY['pending'::text, 'firing'::text])));

--
-- Name: uq_rollup_build_current; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_rollup_build_current ON public.rollup_build USING btree (status) WHERE (status = 'current'::text);

--
-- Name: uq_row_history_open; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_row_history_open ON public.row_history USING btree (table_name, row_key) WHERE (superseded_at IS NULL);

--
-- Name: uq_social_item_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_social_item_key ON public.social_item USING btree (network, item_id);

--
-- Name: uq_stimulus_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_stimulus_pending ON public.stimulus_pending USING btree (unit, mode, stimulus_id);

--
-- Name: uq_stimulus_retraction_stimulus; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_stimulus_retraction_stimulus ON public.stimulus_retraction USING btree (stimulus_id);

--
-- Name: uq_stimulus_rollup_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_stimulus_rollup_ref ON public.stimulus USING btree (unit, ref) WHERE (kind = 'rollup'::text);

--
-- Name: uq_stimulus_social_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_stimulus_social_ref ON public.stimulus USING btree (unit, ref) WHERE (kind = 'social'::text);

--
-- Name: uq_stimulus_time_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_stimulus_time_ref ON public.stimulus USING btree (unit, ref) WHERE (kind = 'time'::text);

--
-- Name: computer_events computer_events_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER computer_events_append_only BEFORE DELETE OR UPDATE ON public.computer_events FOR EACH ROW EXECUTE FUNCTION public.computer_events_refuse_change();

--
-- Name: computer_events computer_events_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER computer_events_no_truncate BEFORE TRUNCATE ON public.computer_events FOR EACH STATEMENT EXECUTE FUNCTION public.computer_events_refuse_change();

--
-- Name: computer_exports computer_exports_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER computer_exports_append_only BEFORE DELETE OR UPDATE ON public.computer_exports FOR EACH ROW EXECUTE FUNCTION public.computer_exports_refuse_change();

--
-- Name: computer_exports computer_exports_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER computer_exports_no_truncate BEFORE TRUNCATE ON public.computer_exports FOR EACH STATEMENT EXECUTE FUNCTION public.computer_exports_refuse_change();

--
-- Name: message_delete extraction_changed; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER extraction_changed BEFORE INSERT ON public.message_delete FOR EACH ROW EXECUTE FUNCTION public.extraction_source_changed();

--
-- Name: message_edit extraction_changed; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER extraction_changed BEFORE INSERT ON public.message_edit FOR EACH ROW EXECUTE FUNCTION public.extraction_source_changed();

--
-- Name: messages extraction_changed; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER extraction_changed BEFORE DELETE OR UPDATE ON public.messages FOR EACH ROW EXECUTE FUNCTION public.extraction_source_changed();

--
-- Name: analytics_watermark nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.analytics_watermark FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('deriver_name', 'subject_id');

--
-- Name: compute_jobs nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.compute_jobs FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: computer_sessions nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.computer_sessions FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: consolidation_watermark nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.consolidation_watermark FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('consolidator_name', 'scope_id');

--
-- Name: culture nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.culture FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('key');

--
-- Name: dream_schedule_state nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.dream_schedule_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('adaptor_name', 'scope_id');

--
-- Name: entity nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.entity FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: events nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.events FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: extraction nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: extraction_attempt nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction_attempt FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: extraction_claim nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction_claim FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: extraction_queue nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.extraction_queue FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: geocode_cache nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.geocode_cache FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('lat_rounded', 'lng_rounded');

--
-- Name: graph_arrival nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.graph_arrival FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('unit', 'message_id', 'revision');

--
-- Name: instagram_summons nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.instagram_summons FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: managed_account nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_account FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('account_id');

--
-- Name: managed_alias nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_alias FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('former_person_id');

--
-- Name: managed_authority_block nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_authority_block FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id');

--
-- Name: managed_identifier nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_identifier FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'kind', 'value');

--
-- Name: managed_identity_hold nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_identity_hold FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'operation_id');

--
-- Name: managed_link_request nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_link_request FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('request_id');

--
-- Name: managed_membership nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_membership FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id');

--
-- Name: managed_membership_support nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_membership_support FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id', 'source');

--
-- Name: managed_observation nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_observation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('service', 'collection', 'scope_kind', 'scope_id');

--
-- Name: managed_operation nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_operation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('operation_id');

--
-- Name: managed_person nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_person FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id');

--
-- Name: managed_scoped_name nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.managed_scoped_name FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('person_id', 'scope_kind', 'scope_id');

--
-- Name: media_objects nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.media_objects FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('sha256');

--
-- Name: memory_work_item nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.memory_work_item FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: message_delete nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.message_delete FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: message_edit nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.message_edit FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: message_reaction nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.message_reaction FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: messages nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.messages FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: music_queue nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.music_queue FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: music_session nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.music_session FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('guild_id');

--
-- Name: note nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.note FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: note_candidate nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.note_candidate FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: notebook_entry nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.notebook_entry FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: participation_window_state nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.participation_window_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'conversation_id');

--
-- Name: platform_object_state nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.platform_object_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: platform_observation nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.platform_observation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: presence_corridors nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_corridors FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: presence_derived_places nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_derived_places FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: presence_fixes nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_fixes FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: presence_occupancy nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_occupancy FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: presence_place_rhythm nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_place_rhythm FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('subject_id', 'place_id');

--
-- Name: presence_places nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_places FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('circle_id', 'place_id');

--
-- Name: presence_stays nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_stays FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: presence_trips nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.presence_trips FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: profile nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.profile FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('key');

--
-- Name: relation nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.relation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: relation_evidence nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.relation_evidence FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: reminders nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.reminders FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: rollup_build nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_build FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: rollup_colocation nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_colocation FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: rollup_daybook nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_daybook FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: rollup_fold_state nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_fold_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('build_id', 'subject_id');

--
-- Name: rollup_outing nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_outing FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: rollup_response nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_response FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: rollup_tie nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.rollup_tie FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: standing nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'conversation_id');

--
-- Name: standing_commitment nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing_commitment FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: standing_decision nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing_decision FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: standing_thread nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.standing_thread FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('id');

--
-- Name: sticker_index nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.sticker_index FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'fetch_token');

--
-- Name: tag_debounce_state nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.tag_debounce_state FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('platform', 'conversation_id');

--
-- Name: version_announcements nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.version_announcements FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('version', 'platform', 'conversation_id');

--
-- Name: video_readings nora_row_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history AFTER INSERT OR DELETE OR UPDATE ON public.video_readings FOR EACH ROW EXECUTE FUNCTION public.nora_row_history('sha256', 'provider', 'model', 'chunk_seconds', 'chunk_max', 'reading_digest');

--
-- Name: analytics_watermark nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.analytics_watermark FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: compute_jobs nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.compute_jobs FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: computer_sessions nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.computer_sessions FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: consolidation_watermark nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.consolidation_watermark FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: culture nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.culture FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: dream_schedule_state nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.dream_schedule_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: entity nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.entity FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: events nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.events FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: extraction nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: extraction_attempt nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction_attempt FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: extraction_claim nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction_claim FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: extraction_queue nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.extraction_queue FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: geocode_cache nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.geocode_cache FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: graph_arrival nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.graph_arrival FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: instagram_summons nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.instagram_summons FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_account nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_account FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_alias nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_alias FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_authority_block nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_authority_block FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_identifier nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_identifier FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_identity_hold nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_identity_hold FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_link_request nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_link_request FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_membership nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_membership FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_membership_support nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_membership_support FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_observation nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_observation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_operation nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_operation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_person nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_person FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: managed_scoped_name nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.managed_scoped_name FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: media_objects nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.media_objects FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: memory_work_item nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.memory_work_item FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: message_delete nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.message_delete FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: message_edit nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.message_edit FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: message_reaction nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.message_reaction FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: messages nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.messages FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: music_queue nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.music_queue FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: music_session nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.music_session FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: note nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.note FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: note_candidate nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.note_candidate FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: notebook_entry nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.notebook_entry FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: participation_window_state nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.participation_window_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: platform_object_state nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.platform_object_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: platform_observation nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.platform_observation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_corridors nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_corridors FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_derived_places nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_derived_places FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_fixes nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_fixes FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_occupancy nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_occupancy FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_place_rhythm nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_place_rhythm FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_places nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_places FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_stays nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_stays FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: presence_trips nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.presence_trips FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: profile nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.profile FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: relation nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.relation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: relation_evidence nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.relation_evidence FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: reminders nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.reminders FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_build nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_build FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_colocation nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_colocation FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_daybook nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_daybook FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_fold_state nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_fold_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_outing nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_outing FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_response nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_response FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: rollup_tie nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.rollup_tie FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: standing nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: standing_commitment nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing_commitment FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: standing_decision nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing_decision FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: standing_thread nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.standing_thread FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: sticker_index nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.sticker_index FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: tag_debounce_state nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.tag_debounce_state FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: version_announcements nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.version_announcements FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: video_readings nora_row_history_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON public.video_readings FOR EACH STATEMENT EXECUTE FUNCTION public.nora_row_history_refuse_truncate();

--
-- Name: bridge_action bridge_action_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_action
    ADD CONSTRAINT bridge_action_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id);

--
-- Name: bridge_event_alias bridge_event_alias_event_ref_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_event_alias
    ADD CONSTRAINT bridge_event_alias_event_ref_fkey FOREIGN KEY (event_ref) REFERENCES public.bridge_event(id);

--
-- Name: bridge_work bridge_work_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_work
    ADD CONSTRAINT bridge_work_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.bridge_event(id);

--
-- Name: cognition_self_wake cognition_self_wake_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_self_wake
    ADD CONSTRAINT cognition_self_wake_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.cognition_session(id);

--
-- Name: culture culture_head_revision_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.culture
    ADD CONSTRAINT culture_head_revision_id_fkey FOREIGN KEY (head_revision_id) REFERENCES public.culture_revision(id);

--
-- Name: entity entity_merged_into_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity
    ADD CONSTRAINT entity_merged_into_fkey FOREIGN KEY (merged_into) REFERENCES public.entity(id);

--
-- Name: event_revision event_revision_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_revision
    ADD CONSTRAINT event_revision_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.events(id);

--
-- Name: event_revision event_revision_parent_revision_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_revision
    ADD CONSTRAINT event_revision_parent_revision_id_fkey FOREIGN KEY (parent_revision_id) REFERENCES public.event_revision(id);

--
-- Name: event_rsvps event_rsvps_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_rsvps
    ADD CONSTRAINT event_rsvps_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.events(id);

--
-- Name: extraction_attempt extraction_attempt_extraction_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_attempt
    ADD CONSTRAINT extraction_attempt_extraction_id_fkey FOREIGN KEY (extraction_id) REFERENCES public.extraction(id);

--
-- Name: extraction_claim extraction_claim_extraction_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_claim
    ADD CONSTRAINT extraction_claim_extraction_id_fkey FOREIGN KEY (extraction_id) REFERENCES public.extraction(id);

--
-- Name: extraction_queue extraction_queue_extraction_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_queue
    ADD CONSTRAINT extraction_queue_extraction_id_fkey FOREIGN KEY (extraction_id) REFERENCES public.extraction(id);

--
-- Name: extraction_queue extraction_queue_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_queue
    ADD CONSTRAINT extraction_queue_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE SET NULL;

--
-- Name: fact_asserter fact_asserter_fact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_asserter
    ADD CONSTRAINT fact_asserter_fact_id_fkey FOREIGN KEY (fact_id) REFERENCES public.fact(id) ON DELETE CASCADE;

--
-- Name: fact fact_object_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact
    ADD CONSTRAINT fact_object_entity_id_fkey FOREIGN KEY (object_entity_id) REFERENCES public.fact_entity(id);

--
-- Name: fact_premise fact_premise_fact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_premise
    ADD CONSTRAINT fact_premise_fact_id_fkey FOREIGN KEY (fact_id) REFERENCES public.fact(id) ON DELETE CASCADE;

--
-- Name: fact_premise fact_premise_premise_fact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact_premise
    ADD CONSTRAINT fact_premise_premise_fact_id_fkey FOREIGN KEY (premise_fact_id) REFERENCES public.fact(id) ON DELETE CASCADE;

--
-- Name: fact fact_superseded_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fact
    ADD CONSTRAINT fact_superseded_by_fkey FOREIGN KEY (superseded_by) REFERENCES public.fact(id);

--
-- Name: cognition_session_close fk_cognition_session_close_session_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognition_session_close
    ADD CONSTRAINT fk_cognition_session_close_session_id FOREIGN KEY (session_id) REFERENCES public.cognition_session(id);

--
-- Name: managed_account managed_account_person_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_account
    ADD CONSTRAINT managed_account_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;

--
-- Name: managed_alias managed_alias_person_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_alias
    ADD CONSTRAINT managed_alias_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;

--
-- Name: managed_identifier managed_identifier_account_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_identifier
    ADD CONSTRAINT managed_identifier_account_fkey FOREIGN KEY (account_id) REFERENCES public.managed_account(account_id) ON DELETE RESTRICT;

--
-- Name: managed_identity_hold managed_identity_hold_person_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_identity_hold
    ADD CONSTRAINT managed_identity_hold_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE CASCADE;

--
-- Name: managed_link_decision managed_link_decision_request_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_link_decision
    ADD CONSTRAINT managed_link_decision_request_fkey FOREIGN KEY (request_id) REFERENCES public.managed_link_request(request_id) ON DELETE RESTRICT;

--
-- Name: managed_link_delivery managed_link_delivery_request_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_link_delivery
    ADD CONSTRAINT managed_link_delivery_request_fkey FOREIGN KEY (request_id) REFERENCES public.managed_link_request(request_id) ON DELETE RESTRICT;

--
-- Name: managed_membership managed_membership_person_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_membership
    ADD CONSTRAINT managed_membership_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;

--
-- Name: managed_membership_support managed_membership_support_person_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_membership_support
    ADD CONSTRAINT managed_membership_support_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE RESTRICT;

--
-- Name: managed_scoped_name managed_scoped_name_operation_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_scoped_name
    ADD CONSTRAINT managed_scoped_name_operation_fkey FOREIGN KEY (operation_id) REFERENCES public.managed_operation(operation_id) ON DELETE RESTRICT;

--
-- Name: managed_scoped_name managed_scoped_name_person_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_scoped_name
    ADD CONSTRAINT managed_scoped_name_person_fkey FOREIGN KEY (person_id) REFERENCES public.managed_person(person_id) ON DELETE CASCADE;

--
-- Name: message_delete message_delete_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_delete
    ADD CONSTRAINT message_delete_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;

--
-- Name: message_edit message_edit_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_edit
    ADD CONSTRAINT message_edit_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;

--
-- Name: message_reaction message_reaction_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_reaction
    ADD CONSTRAINT message_reaction_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.messages(id) ON DELETE CASCADE;

--
-- Name: note_entity note_entity_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_entity
    ADD CONSTRAINT note_entity_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.fact_entity(id);

--
-- Name: note_entity note_entity_note_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_entity
    ADD CONSTRAINT note_entity_note_id_fkey FOREIGN KEY (note_id) REFERENCES public.note(id);

--
-- Name: note_merge_decision note_merge_decision_duplicate_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_merge_decision
    ADD CONSTRAINT note_merge_decision_duplicate_fkey FOREIGN KEY (duplicate_id) REFERENCES public.note(id);

--
-- Name: note_merge_decision note_merge_decision_survivor_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_merge_decision
    ADD CONSTRAINT note_merge_decision_survivor_fkey FOREIGN KEY (survivor_id) REFERENCES public.note(id);

--
-- Name: note note_replaced_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note
    ADD CONSTRAINT note_replaced_by_fkey FOREIGN KEY (replaced_by) REFERENCES public.note(id);

--
-- Name: note_revision note_revision_note_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.note_revision
    ADD CONSTRAINT note_revision_note_id_fkey FOREIGN KEY (note_id) REFERENCES public.note(id);

--
-- Name: notebook_entry_revision notebook_entry_revision_base_revision_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notebook_entry_revision
    ADD CONSTRAINT notebook_entry_revision_base_revision_id_fkey FOREIGN KEY (base_revision_id) REFERENCES public.notebook_entry_revision(id);

--
-- Name: notebook_entry_revision notebook_entry_revision_entry_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notebook_entry_revision
    ADD CONSTRAINT notebook_entry_revision_entry_id_fkey FOREIGN KEY (entry_id) REFERENCES public.notebook_entry(id);

--
-- Name: platform_observation platform_observation_delivered_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_observation
    ADD CONSTRAINT platform_observation_delivered_fkey FOREIGN KEY (delivered_message_id) REFERENCES public.messages(id) ON DELETE SET NULL;

--
-- Name: platform_observation platform_observation_target_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_observation
    ADD CONSTRAINT platform_observation_target_fkey FOREIGN KEY (target_message_id) REFERENCES public.messages(id) ON DELETE SET NULL;

--
-- Name: relation_evidence relation_evidence_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relation_evidence
    ADD CONSTRAINT relation_evidence_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.entity(id);

--
-- Name: relation_evidence relation_evidence_relation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relation_evidence
    ADD CONSTRAINT relation_evidence_relation_id_fkey FOREIGN KEY (relation_id) REFERENCES public.relation(id);

--
-- Name: relation relation_superseded_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relation
    ADD CONSTRAINT relation_superseded_by_fkey FOREIGN KEY (superseded_by) REFERENCES public.relation(id);

--
-- PostgreSQL database dump complete
--

