-- N762. Only a chat created through the new draft path is eligible for reuse.
-- Existing chats, including deliberately identical titles, keep their identity.
ALTER TABLE public.own_chats ADD COLUMN IF NOT EXISTS empty_draft boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS own_chats_one_empty_draft ON public.own_chats (user_id) WHERE empty_draft;

CREATE OR REPLACE FUNCTION public.open_empty_own_chat(p_user uuid, p_title text, p_protect uuid[])
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    candidate public.own_chats;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('open-chat:' || p_user::text, 0));
    SELECT * INTO candidate FROM public.own_chats WHERE user_id = p_user AND empty_draft FOR UPDATE;
    IF FOUND THEN
        IF candidate.id = ANY(coalesce(p_protect, '{}'::uuid[]))
           OR candidate.archived_at IS NOT NULL OR candidate.deletion_requested_at IS NOT NULL
           OR candidate.arc_id IS NOT NULL OR candidate.legacy_place IS NOT NULL
           OR candidate.title NOT IN ('New chat', 'Nowy czat')
           OR EXISTS (
               SELECT 1 FROM public.lounge_messages m
               WHERE m.user_id = p_user AND m.metadata ? 'chat_id' AND m.metadata->>'chat_id' = candidate.id::text
                 AND NOT (m.role = 'bot' AND coalesce(m.metadata->'speaking_setup'->>'step', '') = 'topic'
                          AND coalesce(m.metadata->'speaking_setup'->>'introduction', '') = 'true'
                          AND coalesce(m.metadata->>'speaking_setup_chat', '') = candidate.id::text)
           ) THEN
            UPDATE public.own_chats SET empty_draft = false WHERE id = candidate.id AND user_id = p_user;
        ELSE
            RETURN jsonb_build_object('chat', to_jsonb(candidate), 'created', false);
        END IF;
    END IF;
    INSERT INTO public.own_chats (user_id, title, empty_draft)
    VALUES (p_user, CASE WHEN p_title = 'Nowy czat' THEN p_title ELSE 'New chat' END, true)
    RETURNING * INTO candidate;
    RETURN jsonb_build_object('chat', to_jsonb(candidate), 'created', true);
END $$;

REVOKE ALL ON FUNCTION public.open_empty_own_chat(uuid,text,uuid[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.open_empty_own_chat(uuid,text,uuid[]) TO service_role;
