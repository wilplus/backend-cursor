-- N729. A review is an immutable observation followed by approved versions.
-- Neither source nor better-Take audio is copied into the Waiting Room.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.real_take_reviews (
    review_id uuid NOT NULL,
    version integer NOT NULL CHECK (version >= 0),
    command_id uuid NOT NULL,
    curator_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    grant_id uuid NOT NULL REFERENCES public.ml_consent_events(id),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    recording_id uuid NOT NULL,
    better_take_id uuid REFERENCES public.v2_sessions(id) ON DELETE SET NULL,
    better_recording_id uuid,
    start_ms integer NOT NULL CHECK (start_ms >= 0),
    end_ms integer NOT NULL CHECK (end_ms > start_ms),
    observation jsonb,
    nomination jsonb,
    approved jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    withdrawn_at timestamptz,
    PRIMARY KEY (review_id, version),
    UNIQUE (curator_id, command_id),
    CHECK (
        (version = 0
         AND jsonb_typeof(observation) IS NOT DISTINCT FROM 'object'
         AND coalesce(observation->>'kind', '') IN ('error', 'praise', 'control', 'unsure')
         AND jsonb_typeof(observation->'description') IS NOT DISTINCT FROM 'string'
         AND coalesce(btrim(observation->>'description'), '') <> ''
         AND jsonb_typeof(observation->'words') IS NOT DISTINCT FROM 'string'
         AND coalesce(btrim(observation->>'words'), '') <> ''
         AND approved IS NULL AND better_take_id IS NULL)
        OR (version > 0 AND observation IS NULL AND nomination IS NULL AND jsonb_typeof(approved) IS NOT DISTINCT FROM 'object')
    )
);
CREATE UNIQUE INDEX IF NOT EXISTS real_take_review_once
    ON public.real_take_reviews(curator_id, take_id, start_ms, end_ms) WHERE version = 0;
CREATE INDEX IF NOT EXISTS real_take_review_take ON public.real_take_reviews(take_id);
CREATE INDEX IF NOT EXISTS real_take_review_better_take ON public.real_take_reviews(better_take_id)
    WHERE better_take_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS real_take_review_principal ON public.real_take_reviews(principal_id);
CREATE INDEX IF NOT EXISTS real_take_review_pending_erasure ON public.real_take_reviews(withdrawn_at)
    WHERE withdrawn_at IS NOT NULL;
ALTER TABLE public.real_take_reviews ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.real_take_reviews FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, DELETE ON public.real_take_reviews TO service_role;
-- A Take erasure can unlink its retry while preserving the original review.
GRANT UPDATE (better_take_id) ON public.real_take_reviews TO service_role;

-- Erasing a later Take clears its opaque recording reference as well.
CREATE OR REPLACE FUNCTION public.clear_real_take_review_retry()
RETURNS trigger LANGUAGE plpgsql SET search_path = ''
AS $$
BEGIN
    IF NEW.better_take_id IS NULL THEN
        NEW.better_recording_id := NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.clear_real_take_review_retry() FROM PUBLIC, anon, authenticated;
CREATE OR REPLACE TRIGGER clear_real_take_review_retry
    BEFORE UPDATE OF better_take_id ON public.real_take_reviews
    FOR EACH ROW EXECUTE FUNCTION public.clear_real_take_review_retry();

-- Old worker snapshots can arrive after this DDL commits. The manifest
-- trigger shares DDL/INSERT locking on the same table: old inserts either
-- committed before the review table existed, or are refused after rollout.
CREATE OR REPLACE FUNCTION public.is_pre_real_take_purge_manifest(
    p_resolver text, p_dependency_hash text
) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = ''
AS $$
    SELECT (p_resolver, p_dependency_hash) IN (
        ('phase1-purge-resolver-v4',
         '81f8f9407f68e12dadc6aa491666f58a37f1f70fe02bc89c5403731f161e37e6'),
        ('phase1-project-purge-resolver-v1',
         '1880f99ec6fc023a6f491dea5f240094575bda03fd25dd1f493ba5db52a57f8e')
    )
$$;
REVOKE ALL ON FUNCTION public.is_pre_real_take_purge_manifest(text, text)
    FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.guard_pre_real_take_purge_manifest()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF public.is_pre_real_take_purge_manifest(NEW.resolver_version, NEW.dependency_manifest_sha256) THEN
        RAISE EXCEPTION 'PURGE_REAL_TAKE_REVIEW_CATALOG_UPGRADED';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_pre_real_take_purge_manifest() FROM PUBLIC, anon, authenticated;
CREATE OR REPLACE TRIGGER guard_pre_real_take_purge_manifest
    BEFORE INSERT ON public.data_purge_inventory_manifests
    FOR EACH ROW EXECUTE FUNCTION public.guard_pre_real_take_purge_manifest();

-- A legacy freeze inserts its manifest before its final request UPDATE.
-- Install the manifest trigger first so that freeze can still finish
-- while this migration waits on the manifest table.
-- Source reviews must serialize with an account purge even when it was
-- requested directly, without the account-deletion request's owner lock.
CREATE OR REPLACE FUNCTION public.lock_real_take_review_purge()
RETURNS trigger LANGUAGE plpgsql SET search_path = ''
AS $$
BEGIN
    IF NEW.trigger_kind <> 'project_deletion' THEN
        PERFORM pg_catalog.pg_advisory_xact_lock(
            pg_catalog.hashtextextended(NEW.acquisition_principal_id::text, 729));
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.lock_real_take_review_purge() FROM PUBLIC, anon, authenticated;
CREATE OR REPLACE TRIGGER lock_real_take_review_purge
    BEFORE INSERT ON public.data_purge_requests FOR EACH ROW
    EXECUTE FUNCTION public.lock_real_take_review_purge();

-- Include the four new dependency coordinates plus the enclosing project
-- and pinned recordings. Frozen attribution is broader than a request's
-- current principal (for example after an account/guest claim).
CREATE OR REPLACE FUNCTION public.frozen_scope_covers_real_take_review(
    p_graph jsonb, p_principal uuid, p_curator uuid, p_project text,
    p_take uuid, p_recording uuid, p_better_take uuid, p_better_recording uuid
) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = ''
AS $$
    SELECT coalesce(
        (p_graph->'principal_ids') ? p_principal::text
        OR (p_graph->'user_ids') ? p_curator::text
        OR (p_graph->'project_ids') ? p_project
        OR (p_graph->'take_ids') ? p_take::text
        OR (p_graph->'take_ids') ? p_better_take::text
        OR (p_graph->'recording_ids') ? p_recording::text
        OR (p_graph->'recording_ids') ? p_better_recording::text,
        false
    )
$$;
REVOKE ALL ON FUNCTION public.frozen_scope_covers_real_take_review(
    jsonb, uuid, uuid, text, uuid, uuid, uuid, uuid
) FROM PUBLIC, anon, authenticated, service_role;

-- Read-only proof against the exact immutable manifest. Includes withdrawn
-- rows pending removal. Only the draft-independent database proof can attest
-- that a pre-N729 seal has no new review data to resolve.
CREATE OR REPLACE FUNCTION public.prove_real_take_reviews_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_real_take_purge_manifest(m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.real_take_reviews r
              LEFT JOIN public.v2_sessions t ON t.id = r.take_id
              WHERE public.frozen_scope_covers_real_take_review(
                  m.subject_graph, r.principal_id, r.curator_id, coalesce(t.project_id::text, t.arc_id::text),
                  r.take_id, r.recording_id, r.better_take_id, r.better_recording_id
              )
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_real_take_reviews_absent_v1(uuid)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.prove_real_take_reviews_absent_v1(uuid) TO service_role;

-- Check the exact capture's owner and its current processing receipt.
CREATE OR REPLACE FUNCTION public.real_take_review_source_authorized(
    p_principal uuid, p_take public.v2_sessions
) RETURNS boolean
LANGUAGE sql STABLE SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.recordings r
        WHERE r.id = p_take.recording_id AND r.session_v2_id = p_take.id
          AND r.user_id::text = p_take.user_id::text AND r.recording_origin = 'willab_lab'
    ) AND coalesce(
        (SELECT a.acquisition_principal_id FROM public.processing_recording_attempts a
         WHERE a.recording_id = p_take.recording_id LIMIT 1),
        public.resolve_phase1_acquisition_principal_v1(p_principal, p_take.user_id::uuid)
    ) = p_principal
      AND (public.get_phase1_processing_authorization_v2(p_principal, false)->>'authorized') = 'true'
$$;
REVOKE ALL ON FUNCTION public.real_take_review_source_authorized(uuid, public.v2_sessions)
    FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.save_real_take_review(
    p_curator uuid, p_principal uuid, p_grant uuid, p_take uuid, p_recording uuid,
    p_review uuid, p_command uuid, p_version integer, p_start integer, p_end integer,
    p_observation jsonb, p_nomination jsonb, p_approved jsonb, p_better_take uuid, p_better_recording uuid
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    consent jsonb;
    saved public.real_take_reviews;
    original public.real_take_reviews;
    source public.v2_sessions;
    retry public.v2_sessions;
    v_project_id text;
    owner_user uuid;
    curator_principal uuid;
    lock_owner uuid;
BEGIN
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
        RETURN NULL;
    END IF;
    -- Account deletion takes the same principal row lock. Both the
    -- speaker and the curator can have review rows in their purge inventory.
    SELECT id INTO curator_principal FROM public.owner_principals WHERE user_id = p_curator;
    IF curator_principal IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM id FROM public.owner_principals
    WHERE id IN (p_principal, curator_principal) ORDER BY id FOR SHARE;
    SELECT user_id INTO owner_user FROM public.owner_principals WHERE id = p_principal;
    IF owner_user IS NULL OR NOT EXISTS (
        SELECT 1 FROM public.owner_principals WHERE id = curator_principal AND user_id = p_curator
    ) THEN
        RETURN NULL;
    END IF;
    SELECT arc_id::text INTO v_project_id FROM public.v2_sessions WHERE id = p_take;
    PERFORM 1 FROM public.projects p
    WHERE p.id::text = v_project_id AND p.owner_principal_id = p_principal
      AND p.tombstoned_at IS NULL AND p.archived_at IS NULL
    FOR SHARE;
    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM public.project_deletion_requests d
        WHERE d.project_id::text = v_project_id AND d.state IN ('pending', 'confirmed', 'done')
    ) THEN
        RETURN NULL;
    END IF;
    FOR lock_owner IN
        SELECT id FROM public.owner_principals WHERE id IN (p_principal, curator_principal) ORDER BY id
    LOOP
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(lock_owner::text, 729));
    END LOOP;
    IF public.phase1_learning_stopped_v1(p_principal)
       OR public.phase1_learning_stopped_v1(curator_principal)
       OR EXISTS (
           SELECT 1 FROM public.data_purge_requests d
           WHERE d.acquisition_principal_id IN (p_principal, curator_principal)
             AND d.trigger_kind <> 'project_deletion' AND d.state <> 'done'
       ) THEN
        RETURN NULL;
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_real_take_purge_manifest(m.resolver_version, m.dependency_manifest_sha256)
          AND public.frozen_scope_covers_real_take_review(
              m.subject_graph, p_principal, p_curator, v_project_id,
              p_take, p_recording, p_better_take, p_better_recording
          )
    ) THEN
        RETURN NULL;
    END IF;
    SELECT public.get_mlc2_training_consent_status_v2(p_principal) INTO consent;
    IF consent->>'active' IS DISTINCT FROM 'true'
       OR consent->>'grant_event_id' IS DISTINCT FROM p_grant::text
       OR EXISTS (
           SELECT 1 FROM public.ml_consent_events e
           JOIN public.ml_consent_event_purposes ep ON ep.consent_event_id = e.id
           WHERE e.supersedes_event_id = p_grant AND e.event_kind = 'withdraw'
             AND ep.purpose = 'pooled_model_improvement'
       ) THEN
        -- The explicit withdrawal check also sees events committed after this
        -- transaction started, regardless of the ledger reader's now().
        RETURN NULL;
    END IF;
    SELECT * INTO source FROM public.v2_sessions WHERE id = p_take FOR SHARE;
    PERFORM 1 FROM public.recordings WHERE id = p_recording FOR SHARE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF source.id IS NULL OR source.source IS DISTINCT FROM 'audit_upload'
       OR source.arc_id::text IS DISTINCT FROM v_project_id
       OR (source.project_id IS NOT NULL AND source.project_id::text <> v_project_id)
       OR source.recording_id IS DISTINCT FROM p_recording
       OR source.user_id::text IS DISTINCT FROM owner_user::text
       OR (source.owner_principal_id IS NOT NULL AND source.owner_principal_id <> p_principal)
       OR source.analysis_state IS DISTINCT FROM 'ready'
       OR source.created_at < (consent->>'granted_at')::timestamptz
       OR public.real_take_review_source_authorized(p_principal, source) IS DISTINCT FROM true THEN
        RETURN NULL;
    END IF;
    IF (p_better_take IS NULL) <> (p_better_recording IS NULL) THEN
        RETURN NULL;
    END IF;
    IF p_better_take IS NOT NULL THEN
        SELECT * INTO retry FROM public.v2_sessions WHERE id = p_better_take FOR SHARE;
        PERFORM 1 FROM public.recordings WHERE id = p_better_recording FOR SHARE;
        IF NOT FOUND OR retry.id IS NULL OR retry.user_id IS DISTINCT FROM source.user_id
           OR retry.arc_id::text IS DISTINCT FROM v_project_id
           OR (retry.project_id IS NOT NULL AND retry.project_id::text <> v_project_id)
           OR (retry.owner_principal_id IS NOT NULL AND retry.owner_principal_id <> p_principal)
           OR retry.recording_id IS DISTINCT FROM p_better_recording
           OR retry.source IS DISTINCT FROM 'audit_upload'
           OR retry.analysis_state IS DISTINCT FROM 'ready'
           OR retry.created_at <= source.created_at
           OR public.real_take_review_source_authorized(p_principal, retry) IS DISTINCT FROM true THEN
            RETURN NULL;
        END IF;
    END IF;

    SELECT * INTO saved FROM public.real_take_reviews
    WHERE curator_id = p_curator AND command_id = p_command;
    IF FOUND THEN
        IF saved.withdrawn_at IS NULL AND saved.review_id = p_review AND saved.version = p_version
           AND saved.take_id = p_take AND saved.grant_id = p_grant
           AND saved.recording_id = source.recording_id
           AND saved.start_ms = p_start AND saved.end_ms = p_end
           AND saved.observation IS NOT DISTINCT FROM p_observation
           AND saved.nomination IS NOT DISTINCT FROM p_nomination
           AND saved.approved IS NOT DISTINCT FROM p_approved
           AND saved.better_take_id IS NOT DISTINCT FROM p_better_take
           AND saved.better_recording_id IS NOT DISTINCT FROM p_better_recording THEN
            RETURN pg_catalog.to_jsonb(saved);
        END IF;
        RETURN NULL;
    END IF;

    IF p_version > 0 THEN
        SELECT * INTO original FROM public.real_take_reviews AS r
        WHERE r.review_id = p_review AND r.curator_id = p_curator AND r.version = 0
          AND r.take_id = p_take AND r.grant_id = p_grant
          AND r.recording_id = source.recording_id AND r.withdrawn_at IS NULL
          AND r.start_ms = p_start AND r.end_ms = p_end;
        IF NOT FOUND OR p_version <> 1 + (
            SELECT max(version) FROM public.real_take_reviews WHERE review_id = p_review
        ) THEN
            RETURN NULL;
        END IF;
    END IF;

    INSERT INTO public.real_take_reviews (
        review_id, version, command_id, curator_id, principal_id, grant_id,
        take_id, recording_id, better_take_id, better_recording_id, start_ms, end_ms, observation, nomination, approved
    ) VALUES (
        p_review, p_version, p_command, p_curator, p_principal, p_grant,
        p_take, p_recording, p_better_take, p_better_recording, p_start, p_end, p_observation, p_nomination, p_approved
    )
    ON CONFLICT DO NOTHING
    RETURNING * INTO saved;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    RETURN pg_catalog.to_jsonb(saved);
END;
$$;
REVOKE ALL ON FUNCTION public.save_real_take_review(
    uuid, uuid, uuid, uuid, uuid, uuid, uuid, integer, integer, integer, jsonb, jsonb, jsonb, uuid, uuid
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.save_real_take_review(
    uuid, uuid, uuid, uuid, uuid, uuid, uuid, integer, integer, integer, jsonb, jsonb, jsonb, uuid, uuid
) TO service_role;

CREATE OR REPLACE FUNCTION public.erase_withdrawn_real_take_reviews()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    owner_id uuid;
BEGIN
    IF NEW.purpose <> 'pooled_model_improvement' THEN
        RETURN NEW;
    END IF;
    SELECT event.acquisition_principal_id INTO owner_id
    FROM public.ml_consent_events AS event
    JOIN public.ml_consent_policies AS policy ON policy.version = event.consent_policy_version
    WHERE event.id = NEW.consent_event_id AND event.event_kind = 'withdraw'
      AND policy.grant_scope = 'training_only';
    IF owner_id IS NOT NULL THEN
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(owner_id::text, 729));
        UPDATE public.real_take_reviews SET withdrawn_at = clock_timestamp()
        WHERE principal_id = owner_id AND grant_id = (
            SELECT supersedes_event_id FROM public.ml_consent_events WHERE id = NEW.consent_event_id
        ) AND withdrawn_at IS NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.erase_withdrawn_real_take_reviews() FROM PUBLIC, anon, authenticated;
CREATE OR REPLACE TRIGGER erase_withdrawn_real_take_reviews
    AFTER INSERT ON public.ml_consent_event_purposes
    FOR EACH ROW EXECUTE FUNCTION public.erase_withdrawn_real_take_reviews();

NOTIFY pgrst, 'reload schema';
