-- N723. The accepted preview belongs to its acted session's private owner
-- review. Reuse its existing erasure and do not change frozen inventories.
SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION public.save_training_accepted_after(
    p_session uuid, p_owner text, p_snippet uuid, p_line text, p_audio text,
    p_revision integer, p_receipt_sha256 text
) RETURNS boolean
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    current_after jsonb;
BEGIN
    IF p_audio IS NULL OR octet_length(p_audio) NOT BETWEEN 1 AND 4000000
       OR p_revision IS NULL OR p_revision < 0
       OR p_receipt_sha256 IS NULL OR p_receipt_sha256 !~ '^[a-f0-9]{64}$' THEN
        RETURN false;
    END IF;

    -- Serialize acceptance and any concurrent update to this moment.
    PERFORM 1 FROM public.v2_sessions AS s
    WHERE s.id = p_session
      AND s.user_id::text = p_owner
      AND s.source = 'training_import'
      AND jsonb_typeof(s.intake_context::jsonb->'acted') = 'object'
      AND s.intake_context#>>'{acted,removed_at}' IS NULL
      AND EXISTS (SELECT 1 FROM public.snippets c WHERE c.id = p_snippet AND c.session_id = p_session)
    FOR UPDATE OF s;
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    SELECT e.document->'training_after' INTO current_after
    FROM public.take_review_edits AS e
    WHERE e.take_session_id = p_session AND e.user_id::text = p_owner FOR UPDATE;
    IF current_after->>'receipt_sha256' = p_receipt_sha256 THEN
        RETURN true;
    END IF;
    IF coalesce((current_after->>'revision')::integer, 0) <> p_revision THEN
        RETURN false;
    END IF;

    INSERT INTO public.take_review_edits AS e (take_session_id, user_id, revision, document)
    VALUES (p_session, p_owner::uuid, 1, jsonb_build_object('training_after', jsonb_build_object(
        'snippet_id', p_snippet, 'line', p_line, 'audio', p_audio,
        'revision', p_revision + 1, 'receipt_sha256', p_receipt_sha256)))
    ON CONFLICT (take_session_id) DO UPDATE SET document = e.document || EXCLUDED.document,
        revision = e.revision + 1
    WHERE e.user_id = EXCLUDED.user_id;
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    UPDATE public.v2_sessions AS s SET intake_context = jsonb_set(
        jsonb_set(s.intake_context::jsonb, '{acted,snippet_id}', to_jsonb(p_snippet)),
        '{acted,accepted_at}', to_jsonb(now()))
    WHERE s.id = p_session;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.save_training_accepted_after(uuid, text, uuid, text, text, integer, text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.save_training_accepted_after(uuid, text, uuid, text, text, integer, text)
    TO service_role;

NOTIFY pgrst, 'reload schema';
