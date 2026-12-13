-- N806. One append-only Yes contains every confirmed range. Existing single
-- labels remain readable, and the original Take's purge still owns all rows.
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.ai_page_labels ADD COLUMN IF NOT EXISTS fragments jsonb
    CHECK (fragments IS NULL OR (trembling = 'yes' AND jsonb_typeof(fragments) = 'array'
           AND jsonb_array_length(fragments) > 0));

CREATE OR REPLACE VIEW public.ai_page_current_reviews
WITH (security_invoker = true) AS
SELECT r.take_id, r.moment_id, r.trembling, r.cause, r.fragment_start_ms, r.fragment_end_ms, r.labeled_at,
       r.start_ms, r.end_ms, r.fragments,
       CASE WHEN r.trembling = 'skip' THEN ARRAY(
           SELECT DISTINCT f->>'id'
           FROM public.ai_page_labels l
           CROSS JOIN LATERAL jsonb_array_elements(l.fragments) f
           WHERE l.take_id = r.take_id AND l.moment_id = r.moment_id AND f->>'id' IS NOT NULL
       ) END AS excluded_fragment_ids
FROM (
    SELECT DISTINCT ON (take_id, moment_id) *
    FROM (
        SELECT id, take_id, moment_id, trembling, cause, fragment_start_ms, fragment_end_ms, labeled_at,
               start_ms, end_ms, fragments
        FROM public.ai_page_labels
        UNION ALL
        SELECT id, take_id, moment_id, 'skip'::text, NULL::text, NULL::integer, NULL::integer, skipped_at,
               start_ms, end_ms, NULL::jsonb
        FROM public.ai_page_moments
        WHERE skipped_at IS NOT NULL
    ) AS reviews
    ORDER BY take_id, moment_id, labeled_at DESC, (trembling = 'skip') DESC, id DESC
) r;

-- Consumers using a complete clip (steady picks, historical samples and
-- legacy exercises) must exclude it even for a partial overlap.
CREATE OR REPLACE VIEW public.ai_page_excluded_moments
WITH (security_invoker = true) AS
SELECT DISTINCT m.take_id, m.moment_id
FROM public.ai_page_moments m
JOIN public.ai_page_current_reviews r ON m.take_id = r.take_id AND r.trembling = 'skip'
LEFT JOIN public.ai_page_current_reviews own ON own.take_id = m.take_id AND own.moment_id = m.moment_id
WHERE m.moment_id = r.moment_id OR (m.start_ms < r.end_ms AND r.start_ms < m.end_ms)
   OR m.moment_id = ANY(r.excluded_fragment_ids)
   OR EXISTS (SELECT 1 FROM jsonb_array_elements(own.fragments) part
              WHERE part->>'id' = ANY(r.excluded_fragment_ids));

-- Subtract only samples already folded into this speaker's running totals.
CREATE OR REPLACE VIEW public.ai_page_excluded_samples
WITH (security_invoker = true) AS
SELECT c.user_id, c.take_id, e.moment_id, sample.value AS sample, sample.ord
FROM public.take_voice_contributions c
CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(c.contribution->'samples') = 'array'
    THEN c.contribution->'samples' ELSE '[]'::jsonb END) WITH ORDINALITY AS sample(value, ord)
JOIN public.ai_page_excluded_moments e ON e.take_id = c.take_id AND e.moment_id = sample.value->>'snippet_id'
WHERE c.applied;

REVOKE ALL ON public.ai_page_current_reviews, public.ai_page_excluded_moments,
    public.ai_page_excluded_samples FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.ai_page_current_reviews, public.ai_page_excluded_moments,
    public.ai_page_excluded_samples TO service_role;
NOTIFY pgrst, 'reload schema';
