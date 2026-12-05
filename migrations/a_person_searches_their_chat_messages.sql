-- pg_trgm may already live in the Supabase extensions schema or in public.
CREATE EXTENSION IF NOT EXISTS pg_trgm;
DO $$
DECLARE op_schema name;
BEGIN
    SELECT n.nspname INTO STRICT op_schema FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
    WHERE e.extname = 'pg_trgm';
    EXECUTE format('CREATE INDEX IF NOT EXISTS lounge_search_body_idx ON public.lounge_messages USING gin (lower(body) %I.gin_trgm_ops)
                    WHERE NOT chat_erased AND kind IN (''text'',''joke'',''cadence'')', op_schema);
    EXECUTE format('CREATE INDEX IF NOT EXISTS member_search_body_idx ON public.chat_messages USING gin (lower(body) %I.gin_trgm_ops)
                    WHERE kind = ''text''', op_schema);
    EXECUTE format('CREATE INDEX IF NOT EXISTS member_search_words_idx ON public.chat_message_audio USING gin (lower(words) %I.gin_trgm_ops)
                    WHERE words IS NOT NULL', op_schema);
END $$;

-- Collected expression statistics keep common and rare terms on appropriate plans.
CREATE STATISTICS IF NOT EXISTS public.lounge_search_text_stats ON (lower(body)) FROM public.lounge_messages;
CREATE STATISTICS IF NOT EXISTS public.member_search_text_stats ON (lower(body)) FROM public.chat_messages;
CREATE STATISTICS IF NOT EXISTS public.member_search_audio_stats ON (lower(words)) FROM public.chat_message_audio;
CREATE INDEX IF NOT EXISTS lounge_named_chat_idx ON public.lounge_messages (user_id, (metadata->>'chat_id'))
    WHERE metadata ? 'chat_id';
ANALYZE public.lounge_messages;
ANALYZE public.chat_messages;
ANALYZE public.chat_message_audio;

-- A stable, account-scoped cursor across the two message stores. The API applies
-- the ordinary thread visibility rules to these bounded candidates before delivery.
CREATE OR REPLACE FUNCTION public.search_chat_candidates(
    p_user uuid, p_members boolean, p_query text, p_before timestamptz, p_source integer, p_id uuid, p_limit integer
) RETURNS TABLE (
    source integer, message_id uuid, sent_at timestamptz, thread_id uuid, member_id uuid,
    author_id uuid, kind text, words text, meta jsonb, blocked_spans jsonb
) LANGUAGE sql STABLE SECURITY INVOKER SET search_path = '' SET plan_cache_mode = force_custom_plan AS $$
    WITH pattern AS NOT MATERIALIZED (
        SELECT '%' || replace(replace(replace(lower(p_query), chr(92), chr(92) || chr(92)),
                                 '%', chr(92) || '%'), '_', chr(92) || '_') || '%' AS term
    ), lounge AS (
        SELECT 0 AS source, m.client_id AS message_id, m.client_created_at AS sent_at,
               NULL::uuid AS thread_id, NULL::uuid AS member_id, NULL::uuid AS author_id,
               m.kind, m.body AS words, m.metadata AS meta, NULL::jsonb AS blocked_spans
          FROM public.lounge_messages m CROSS JOIN pattern
         WHERE m.user_id = p_user AND NOT m.chat_erased AND m.kind IN ('text','joke','cadence')
           AND (p_before IS NULL OR (m.client_created_at, 0, m.client_id) < (p_before, p_source, p_id))
           AND lower(m.body) LIKE pattern.term
         ORDER BY m.client_created_at DESC, m.client_id DESC LIMIT greatest(1, least(p_limit, 51))
    ), written AS (
        SELECT 1 AS source, m.id AS message_id, m.created_at AS sent_at, m.thread_id, me.id AS member_id,
               m.author_member_id AS author_id, m.kind, m.body AS words, m.meta, me.blocked_spans
          FROM public.chat_members me JOIN public.chat_messages m ON m.thread_id = me.thread_id
          CROSS JOIN pattern
         WHERE p_members AND me.user_id = p_user AND m.kind = 'text'
           AND (p_before IS NULL OR (m.created_at, 1, m.id) < (p_before, p_source, p_id))
           AND lower(m.body) LIKE pattern.term
         ORDER BY m.created_at DESC, m.id DESC LIMIT greatest(1, least(p_limit, 51))
    ), spoken AS (
        SELECT 1 AS source, m.id AS message_id, m.created_at AS sent_at, m.thread_id, me.id AS member_id,
               m.author_member_id AS author_id, m.kind, a.words AS words, m.meta, me.blocked_spans
          FROM public.chat_members me JOIN public.chat_messages m ON m.thread_id = me.thread_id
          JOIN public.chat_message_audio a ON a.message_id = m.id AND a.thread_id = m.thread_id
          CROSS JOIN pattern
         WHERE p_members AND me.user_id = p_user AND m.kind = 'voice' AND m.meta->>'answer' IS DISTINCT FROM 'true' AND a.words IS NOT NULL
           AND (p_before IS NULL OR (m.created_at, 1, m.id) < (p_before, p_source, p_id))
           AND lower(a.words) LIKE pattern.term
         ORDER BY m.created_at DESC, m.id DESC LIMIT greatest(1, least(p_limit, 51))
    ), answers AS (
        SELECT 1 AS source, m.id AS message_id, m.created_at AS sent_at, m.thread_id, me.id AS member_id,
               m.author_member_id AS author_id, m.kind, content.words AS words, m.meta, me.blocked_spans
          FROM public.chat_members me JOIN public.chat_messages m ON m.thread_id = me.thread_id
          JOIN public.chat_members author ON author.id = m.author_member_id AND author.thread_id = m.thread_id
          JOIN public.v2_sessions s ON s.user_id = author.user_id AND s.id = CASE
              WHEN m.meta->>'take' ~* '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' THEN (m.meta->>'take')::uuid END
          CROSS JOIN LATERAL (
              SELECT left(string_agg(btrim(part->>'transcript'), E'\n\n' ORDER BY
                         CASE WHEN part->>'index' ~ '^[0-9]{1,9}$' THEN (part->>'index')::integer ELSE 0 END, pos), 20000) AS words
                FROM jsonb_array_elements(CASE WHEN jsonb_typeof(s.slide_transcripts) = 'array'
                                              THEN s.slide_transcripts ELSE '[]'::jsonb END)
                     WITH ORDINALITY AS pieces(part,pos)
               WHERE btrim(part->>'transcript') <> ''
          ) content
          CROSS JOIN pattern
         WHERE p_members AND me.user_id = p_user AND m.kind = 'voice' AND m.meta->>'answer' = 'true'
           AND (p_before IS NULL OR (m.created_at, 1, m.id) < (p_before, p_source, p_id))
           AND lower(content.words) LIKE pattern.term
         ORDER BY m.created_at DESC, m.id DESC LIMIT greatest(1, least(p_limit, 51))
    )
    SELECT * FROM (SELECT * FROM lounge UNION ALL SELECT * FROM written
                   UNION ALL SELECT * FROM spoken UNION ALL SELECT * FROM answers) AS matches
    ORDER BY sent_at DESC, source DESC, message_id DESC LIMIT greatest(1, least(p_limit, 51));
$$;

REVOKE ALL ON FUNCTION public.search_chat_candidates(uuid,boolean,text,timestamptz,integer,uuid,integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_chat_candidates(uuid,boolean,text,timestamptz,integer,uuid,integer) TO service_role;
