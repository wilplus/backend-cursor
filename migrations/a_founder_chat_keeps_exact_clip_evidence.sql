-- The original blind review owns each private Take conversation. The
-- explicitly named external audit case lives outside the training corpus.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.founder_clip_chat_events (
    id uuid PRIMARY KEY,
    sequence bigint GENERATED ALWAYS AS IDENTITY,
    curator_id uuid REFERENCES auth.users(id) ON DELETE CASCADE,
    scope text,
    review_id uuid,
    source_audio_object_id uuid REFERENCES public.processing_audio_objects(id) ON DELETE CASCADE,
    observation_version integer NOT NULL DEFAULT 0 CHECK (observation_version = 0),
    kind text CHECK (kind IN ('demonstration', 'exchange', 'approval', 'original')),
    detail jsonb NOT NULL CHECK (jsonb_typeof(detail) = 'object'),
    audio text,
    erased_at timestamptz,
    FOREIGN KEY (review_id, observation_version)
        REFERENCES public.real_take_reviews(review_id, version) ON DELETE CASCADE,
    CHECK ((erased_at IS NULL AND curator_id IS NOT NULL AND scope IS NOT NULL AND kind IS NOT NULL
             AND scope = COALESCE(review_id::text, 'katie-fosdem-2025')
             AND ((review_id IS NULL) = (source_audio_object_id IS NULL))
             AND ((kind = 'demonstration') = (audio IS NOT NULL)))
        OR (erased_at IS NOT NULL AND curator_id IS NULL AND scope IS NULL AND kind IS NULL
             AND review_id IS NULL AND source_audio_object_id IS NULL AND audio IS NULL AND detail = '{}'::jsonb)),
    CHECK (audio IS NULL OR length(audio) BETWEEN 1 AND 4000000)
);

CREATE INDEX IF NOT EXISTS founder_clip_chat_scope_sequence
    ON public.founder_clip_chat_events(curator_id, scope, sequence);
CREATE INDEX IF NOT EXISTS founder_clip_chat_review
    ON public.founder_clip_chat_events(review_id) WHERE review_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS founder_clip_chat_source_audio
    ON public.founder_clip_chat_events(source_audio_object_id) WHERE source_audio_object_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS founder_clip_chat_approval_version
    ON public.founder_clip_chat_events(curator_id, scope, (detail->>'version')) WHERE kind = 'approval';

ALTER TABLE public.founder_clip_chat_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.founder_clip_chat_events FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON SEQUENCE public.founder_clip_chat_events_sequence_seq FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON public.founder_clip_chat_events TO service_role;

-- Take the same locks as the account scrub, rights requests and source-audio
-- settlement. Lock audio before the review FK so retention can settle first.
CREATE OR REPLACE FUNCTION public.guard_founder_clip_chat_event()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    curator_principal uuid;
    lock_principal uuid;
    review public.real_take_reviews;
    take public.v2_sessions;
    bound_project text;
    consent jsonb;
BEGIN
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503';
    END IF;
    SELECT id INTO curator_principal FROM public.owner_principals WHERE user_id = NEW.curator_id;
    IF curator_principal IS NULL THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
    IF NEW.source_audio_object_id IS NOT NULL THEN
        SELECT * INTO review FROM public.real_take_reviews
         WHERE review_id = NEW.review_id AND version = 0 AND curator_id = NEW.curator_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
        SELECT * INTO take FROM public.v2_sessions WHERE id = review.take_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
        bound_project := take.arc_id::text;
    END IF;
    PERFORM id FROM public.owner_principals
     WHERE id IN (curator_principal, review.principal_id) ORDER BY id FOR SHARE;
    PERFORM 1 FROM auth.users WHERE id = NEW.curator_id AND deleted_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;

    IF NEW.source_audio_object_id IS NOT NULL THEN
        PERFORM 1 FROM public.projects WHERE id::text = bound_project AND owner_principal_id = review.principal_id
            AND archived_at IS NULL AND tombstoned_at IS NULL FOR SHARE;
        IF NOT FOUND OR EXISTS (SELECT 1 FROM public.project_deletion_requests WHERE project_id::text = bound_project
            AND state IN ('pending', 'confirmed', 'done'))
        THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
        -- Match the Voxtral writer: acquire the object lock before 729.
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.source_audio_object_id::text, 752));
    END IF;
    FOR lock_principal IN SELECT id FROM public.owner_principals
        WHERE id IN (curator_principal, review.principal_id) ORDER BY id
    LOOP
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(lock_principal::text, 729));
    END LOOP;
    IF EXISTS (SELECT 1 FROM public.data_purge_requests WHERE acquisition_principal_id = curator_principal
        AND trigger_kind IN ('account_deletion', 'service_termination', 'lawful_deletion') AND state <> 'done')
        OR (public.get_phase1_processing_authorization_v2(curator_principal, false)->>'authorized') IS DISTINCT FROM 'true'
    THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
    IF NEW.source_audio_object_id IS NOT NULL THEN
        consent := public.get_mlc2_training_consent_status_v2(review.principal_id);
        IF public.phase1_learning_stopped_v1(review.principal_id)
           OR consent->>'active' IS DISTINCT FROM 'true'
           OR consent->>'grant_event_id' IS DISTINCT FROM review.grant_id::text
           OR EXISTS (SELECT 1 FROM public.data_purge_requests WHERE acquisition_principal_id = review.principal_id
                AND trigger_kind <> 'project_deletion' AND state <> 'done')
           OR EXISTS (SELECT 1 FROM public.processing_audio_object_deletion_events WHERE audio_object_id = NEW.source_audio_object_id)
           OR EXISTS (SELECT 1 FROM public.retention_cleaner_audio_claims WHERE audio_object_id = NEW.source_audio_object_id)
        THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
        SELECT * INTO take FROM public.v2_sessions WHERE id = review.take_id FOR SHARE;
        IF NOT FOUND OR take.arc_id::text IS DISTINCT FROM bound_project OR take.recording_id IS DISTINCT FROM review.recording_id
            OR public.real_take_review_source_authorized(review.principal_id, take) IS DISTINCT FROM true
        THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
        PERFORM 1 FROM public.real_take_reviews AS saved
        JOIN public.processing_recording_attempts AS attempt ON attempt.recording_id = saved.recording_id
            AND attempt.acquisition_principal_id = saved.principal_id
        JOIN public.processing_audio_objects AS audio ON audio.recording_attempt_id = attempt.id
            AND audio.acquisition_principal_id = saved.principal_id
        WHERE saved.review_id = NEW.review_id AND saved.version = 0 AND saved.curator_id = NEW.curator_id
          AND saved.withdrawn_at IS NULL AND audio.id = NEW.source_audio_object_id AND audio.deleted_at IS NULL
        FOR SHARE OF saved;
        IF NOT FOUND THEN RAISE EXCEPTION 'FOUNDER_CLIP_UNAVAILABLE' USING ERRCODE = '23503'; END IF;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_founder_clip_chat_event() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER guard_founder_clip_chat_event BEFORE INSERT ON public.founder_clip_chat_events
    FOR EACH ROW EXECUTE FUNCTION public.guard_founder_clip_chat_event();

CREATE OR REPLACE FUNCTION public.erase_founder_clip_chat_with_source()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.audio_object_id::text, 752));
    UPDATE public.founder_clip_chat_events
       SET curator_id = NULL, scope = NULL, review_id = NULL, source_audio_object_id = NULL,
           kind = NULL, detail = '{}'::jsonb, audio = NULL, erased_at = now()
     WHERE source_audio_object_id = NEW.audio_object_id;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.erase_founder_clip_chat_with_source() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER erase_founder_clip_chat_with_source AFTER INSERT ON public.processing_audio_object_deletion_events
    FOR EACH ROW EXECUTE FUNCTION public.erase_founder_clip_chat_with_source();
CREATE OR REPLACE TRIGGER erase_founder_clip_chat_at_retention_claim AFTER INSERT ON public.retention_cleaner_audio_claims
    FOR EACH ROW EXECUTE FUNCTION public.erase_founder_clip_chat_with_source();

CREATE OR REPLACE FUNCTION public.erase_founder_clip_chat_with_account()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    UPDATE public.founder_clip_chat_events
       SET curator_id = NULL, scope = NULL, review_id = NULL, source_audio_object_id = NULL,
           kind = NULL, detail = '{}'::jsonb, audio = NULL, erased_at = now()
     WHERE curator_id = NEW.id;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.erase_founder_clip_chat_with_account() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER erase_founder_clip_chat_with_account AFTER UPDATE OF deleted_at ON auth.users
    FOR EACH ROW WHEN (OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL)
    EXECUTE FUNCTION public.erase_founder_clip_chat_with_account();

CREATE OR REPLACE FUNCTION public.erase_founder_clip_chat_with_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.acquisition_principal_id::text, 729));
    UPDATE public.founder_clip_chat_events AS event
       SET curator_id = NULL, scope = NULL, review_id = NULL, source_audio_object_id = NULL,
           kind = NULL, detail = '{}'::jsonb, audio = NULL, erased_at = now()
      FROM public.owner_principals AS principal
     WHERE principal.id = NEW.acquisition_principal_id AND event.curator_id = principal.user_id;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.erase_founder_clip_chat_with_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER erase_founder_clip_chat_with_purge AFTER UPDATE OF state ON public.data_purge_requests
    FOR EACH ROW WHEN (NEW.state = 'done' AND OLD.state IS DISTINCT FROM NEW.state
        AND NEW.trigger_kind IN ('account_deletion', 'service_termination', 'lawful_deletion'))
    EXECUTE FUNCTION public.erase_founder_clip_chat_with_purge();

NOTIFY pgrst, 'reload schema';
