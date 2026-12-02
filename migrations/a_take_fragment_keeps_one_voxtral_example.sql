-- The example is private feedback on an existing practice row. Its take and
-- snippet already cascade through the registered purge graph. Add no subject
-- relation or separately stored object, so older sealed inventories stay valid.
ALTER TABLE public.confident_voice_practice
    ADD COLUMN IF NOT EXISTS voxtral_example JSONB,
    ADD COLUMN IF NOT EXISTS voxtral_audio TEXT;

CREATE INDEX IF NOT EXISTS confident_voice_practice_voxtral_object_idx
    ON public.confident_voice_practice ((voxtral_example->>'audio_object_id'))
    WHERE voxtral_example IS NOT NULL;

-- Use the same principal and project locks as erasure and the review desk.
CREATE OR REPLACE FUNCTION public.lock_take_fragment_voxtral_v1(
    p_owner UUID, p_take UUID, p_snippet UUID, p_source JSONB
) RETURNS BOOLEAN
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    source public.v2_sessions;
    principal UUID;
    owner_principal UUID;
    object_id UUID := (p_source->>'audio_object_id')::uuid;
    lock_owner UUID;
BEGIN
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
        RETURN FALSE;
    END IF;
    SELECT * INTO source FROM public.v2_sessions WHERE id = p_take AND user_id = p_owner;
    IF NOT FOUND OR source.arc_id IS NULL
       OR (source.project_id IS NOT NULL AND source.project_id::text <> source.arc_id::text)
       OR source.recording_id IS DISTINCT FROM (p_source->>'recording_id')::uuid THEN
        RETURN FALSE;
    END IF;
    SELECT acquisition_principal_id INTO principal
      FROM public.processing_recording_attempts WHERE recording_id = source.recording_id;
    owner_principal := source.owner_principal_id;
    IF principal IS NULL OR owner_principal IS NULL THEN RETURN FALSE; END IF;
    PERFORM id FROM public.owner_principals WHERE id IN (owner_principal, principal) ORDER BY id FOR SHARE;
    PERFORM 1 FROM public.projects
     WHERE id::text = source.arc_id::text AND owner_principal_id = owner_principal
       AND tombstoned_at IS NULL AND archived_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RETURN FALSE; END IF;
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(object_id::text, 752));
    FOR lock_owner IN
        SELECT id FROM public.owner_principals WHERE id IN (owner_principal, principal) ORDER BY id
    LOOP
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(lock_owner::text, 729));
    END LOOP;
    IF EXISTS (SELECT 1 FROM public.ai_voice_clones WHERE owner_user_id = p_owner AND NOT enabled)
       OR public.phase1_learning_stopped_v1(principal)
       OR public.phase1_learning_stopped_v1(owner_principal)
       OR (public.get_phase1_processing_authorization_v2(principal, false)->>'authorized') IS DISTINCT FROM 'true'
       OR (public.get_phase1_consent_choices_v1(owner_principal)->>'personalised_practice') IS DISTINCT FROM 'true'
       OR EXISTS (
           SELECT 1 FROM public.project_deletion_requests d
            WHERE d.project_id::text = source.arc_id::text AND d.state IN ('pending', 'confirmed', 'done'))
       OR EXISTS (
           SELECT 1 FROM public.data_purge_requests d
            WHERE d.acquisition_principal_id IN (principal, owner_principal)
              AND d.trigger_kind <> 'project_deletion' AND d.state <> 'done')
       OR EXISTS (
           SELECT 1 FROM public.data_purge_inventory_manifests m
           JOIN public.data_purge_requests d ON d.id = m.purge_request_id
            WHERE d.state <> 'done' AND public.frozen_scope_covers_real_take_review(
                m.subject_graph, principal, p_owner, source.arc_id::text, p_take, source.recording_id, NULL, NULL))
    THEN RETURN FALSE; END IF;
    RETURN EXISTS (
        SELECT 1 FROM public.v2_sessions AS t
        JOIN public.snippets AS s ON s.id = p_snippet
        JOIN public.recordings AS r ON r.id = t.recording_id
        JOIN public.processing_recording_attempts AS a ON a.recording_id = r.id
        JOIN public.processing_audio_objects AS o ON o.recording_attempt_id = a.id
        WHERE t.id = source.id AND t.user_id = p_owner AND t.arc_id = source.arc_id
          AND t.recording_id = source.recording_id AND s.session_id::text = t.id::text
          AND s.user_id::text = p_owner::text AND s.recording_id = r.id
          AND r.session_v2_id::text = t.id::text AND r.user_id::text = p_owner::text
          AND s.start_offset_ms = (p_source->>'start_ms')::int AND s.duration_ms >= 2000
          AND s.start_offset_ms + s.duration_ms = (p_source->>'end_ms')::int
          AND a.acquisition_principal_id = principal AND o.acquisition_principal_id = principal
          AND o.id = object_id AND o.exact_bytes_sha256 = p_source->>'audio_sha256'
          AND o.deleted_at IS NULL AND NOT EXISTS (
              SELECT 1 FROM public.processing_audio_object_deletion_events WHERE audio_object_id = o.id)
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.start_take_fragment_voxtral_practice_v1(
    p_row JSONB, p_source JSONB
) RETURNS UUID
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    new_practice public.confident_voice_practice := jsonb_populate_record(NULL::public.confident_voice_practice, p_row);
    result UUID;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.v2_sessions
         WHERE id = new_practice.take_session_id AND arc_id::text = new_practice.project_id::text
    ) OR NOT public.lock_take_fragment_voxtral_v1(
        new_practice.owner_user_id, new_practice.take_session_id, new_practice.snippet_id, p_source
    ) THEN RETURN NULL; END IF;
    INSERT INTO public.confident_voice_practice (
        owner_user_id, project_id, take_session_id, snippet_id, kind, exercise_id,
        exercise_version, exercise_snapshot, slide_index, paragraph_index, evidence_span,
        exact_passage, original_audio_ref, original_start_offset_ms, original_duration_ms,
        machine_assessment, acoustic_evidence, original_user_answer
    ) VALUES (
        new_practice.owner_user_id, new_practice.project_id, new_practice.take_session_id,
        new_practice.snippet_id, new_practice.kind, new_practice.exercise_id,
        new_practice.exercise_version, new_practice.exercise_snapshot, new_practice.slide_index,
        new_practice.paragraph_index, new_practice.evidence_span, new_practice.exact_passage,
        new_practice.original_audio_ref, new_practice.original_start_offset_ms, new_practice.original_duration_ms,
        new_practice.machine_assessment, new_practice.acoustic_evidence, new_practice.original_user_answer
    ) ON CONFLICT (take_session_id, snippet_id) DO NOTHING RETURNING id INTO result;
    RETURN COALESCE(result, (
        SELECT id FROM public.confident_voice_practice
         WHERE owner_user_id = new_practice.owner_user_id AND take_session_id = new_practice.take_session_id
           AND snippet_id = new_practice.snippet_id
    ));
END;
$$;

CREATE OR REPLACE FUNCTION public.issue_take_fragment_voxtral_permit_v1(
    p_owner UUID, p_practice UUID, p_claim UUID, p_params JSONB
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    practice public.confident_voice_practice;
    operation TEXT := p_params->>'p_operation_kind';
    provider TEXT := p_params->>'p_provider';
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_owner::text, 751));
    SELECT * INTO practice FROM public.confident_voice_practice
     WHERE id = p_practice AND owner_user_id = p_owner
       AND voxtral_example->>'state' IN ('pending', 'ready') AND voxtral_example->>'claim_id' = p_claim::text;
    IF NOT FOUND OR NOT public.lock_take_fragment_voxtral_v1(
        p_owner, practice.take_session_id, practice.snippet_id, practice.voxtral_example
    ) OR (p_params->>'p_source_take_id')::uuid IS DISTINCT FROM practice.take_session_id
       OR p_params->>'p_source_recording_id' IS DISTINCT FROM practice.voxtral_example->>'recording_id'
       OR NOT COALESCE((provider = 'mistral' AND operation = 'feedback_generation')
                       OR (provider = 'cloudflare_r2' AND operation = 'audio_download'), false)
    THEN RAISE EXCEPTION 'VOXTRAL_SOURCE_UNAVAILABLE'; END IF;
    RETURN public.issue_phase1_provider_permit_v1(
        (p_params->>'p_acquisition_principal_id')::uuid, practice.take_session_id,
        (practice.voxtral_example->>'recording_id')::uuid, provider, operation,
        p_params->>'p_pseudonymous_subject_ref', p_params->'p_minimum_data_manifest',
        p_params->>'p_idempotency_key', (p_params->>'p_ttl_seconds')::int
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.write_take_fragment_voxtral_v1(
    p_owner UUID, p_practice UUID, p_claim UUID, p_state TEXT,
    p_source JSONB, p_audio TEXT DEFAULT NULL
) RETURNS BOOLEAN
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    native public.confident_voice_practice%ROWTYPE;
    affected INTEGER;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_owner::text, 751));
    IF p_state = 'erase' THEN
        UPDATE public.confident_voice_practice SET voxtral_example = NULL, voxtral_audio = NULL
         WHERE owner_user_id = p_owner AND voxtral_example IS NOT NULL;
        RETURN TRUE;
    END IF;
    IF p_claim IS NULL OR p_state NOT IN ('pending', 'ready', 'failed') OR p_state IS NULL
       OR EXISTS (SELECT 1 FROM public.ai_voice_clones WHERE owner_user_id = p_owner AND NOT enabled) THEN
        RETURN FALSE;
    END IF;
    SELECT * INTO native FROM public.confident_voice_practice
     WHERE id = p_practice AND owner_user_id = p_owner;
    IF NOT FOUND OR NOT public.lock_take_fragment_voxtral_v1(
        p_owner, native.take_session_id, native.snippet_id, p_source
    ) THEN RETURN FALSE; END IF;
    SELECT * INTO native FROM public.confident_voice_practice
     WHERE id = p_practice AND owner_user_id = p_owner FOR UPDATE;
    IF NOT FOUND THEN RETURN FALSE; END IF;
    IF p_state = 'pending' THEN
        IF p_audio IS NOT NULL OR COALESCE(length(p_source->>'line'), 0) NOT BETWEEN 1 AND 600
           OR native.voxtral_example->>'state' = 'ready'
           OR (native.voxtral_example->>'claimed_at')::timestamptz > now() - interval '2 minutes' THEN
            RETURN FALSE;
        END IF;
        UPDATE public.confident_voice_practice
           SET voxtral_example = p_source || jsonb_build_object('state', p_state, 'claim_id', p_claim, 'claimed_at', now()),
               voxtral_audio = NULL
         WHERE id = p_practice;
        RETURN TRUE;
    END IF;
    IF (native.voxtral_example->>'claim_id')::uuid IS DISTINCT FROM p_claim
       OR native.voxtral_example->>'state' IS DISTINCT FROM 'pending'
       OR (native.voxtral_example - ARRAY['state', 'claim_id', 'claimed_at']) IS DISTINCT FROM (p_source - 'duration_ms')
       OR (p_state = 'ready' AND (COALESCE(length(p_audio), 0) NOT BETWEEN 1 AND 850000
                                  OR COALESCE((p_source->>'duration_ms')::int, 0) NOT BETWEEN 1 AND 20000))
       OR (p_state = 'failed' AND p_audio IS NOT NULL) THEN
        RETURN FALSE;
    END IF;
    UPDATE public.confident_voice_practice
       SET voxtral_example = native.voxtral_example || jsonb_build_object('state', p_state, 'duration_ms', p_source->'duration_ms'),
           voxtral_audio = p_audio
     WHERE id = p_practice;
    GET DIAGNOSTICS affected = ROW_COUNT;
    RETURN affected = 1;
END;
$$;

REVOKE ALL ON FUNCTION public.write_take_fragment_voxtral_v1(UUID,UUID,UUID,TEXT,JSONB,TEXT)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.write_take_fragment_voxtral_v1(UUID,UUID,UUID,TEXT,JSONB,TEXT) TO service_role;

-- Retention and rights deletion settle by recording this immutable receipt.
-- Erase generated bytes in the same transaction that revokes their source.
CREATE OR REPLACE FUNCTION public.erase_voxtral_example_with_source()
RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.audio_object_id::text, 752));
    UPDATE public.confident_voice_practice
       SET voxtral_example = NULL, voxtral_audio = NULL
     WHERE voxtral_example IS NOT NULL AND voxtral_example->>'audio_object_id' = NEW.audio_object_id::text;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.erase_voxtral_example_with_source() FROM PUBLIC, anon, authenticated;
CREATE OR REPLACE TRIGGER erase_voxtral_example_with_source
    AFTER INSERT ON public.processing_audio_object_deletion_events
    FOR EACH ROW EXECUTE FUNCTION public.erase_voxtral_example_with_source();

REVOKE ALL ON FUNCTION public.lock_take_fragment_voxtral_v1(UUID,UUID,UUID,JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.lock_take_fragment_voxtral_v1(UUID,UUID,UUID,JSONB) TO service_role;
REVOKE ALL ON FUNCTION public.start_take_fragment_voxtral_practice_v1(JSONB,JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.start_take_fragment_voxtral_practice_v1(JSONB,JSONB) TO service_role;
REVOKE ALL ON FUNCTION public.issue_take_fragment_voxtral_permit_v1(UUID,UUID,UUID,JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.issue_take_fragment_voxtral_permit_v1(UUID,UUID,UUID,JSONB) TO service_role;
