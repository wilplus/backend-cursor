-- N804. A Skip is a private exclusion on the existing Take-owned moment.
-- Preserve the immutable yes/no history. The caller writes 'now' (timestamptz)
-- using the same database clock as ai_page_labels.labeled_at.
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.ai_page_moments
    ADD COLUMN IF NOT EXISTS skipped_at timestamptz;
GRANT UPDATE (skipped_at) ON public.ai_page_moments TO service_role;

-- Resolve the latest answer before API row limits apply. A tie favors Skip.
-- No stored copy of a Take or its labels. Existing RLS and erasure still apply.
CREATE OR REPLACE VIEW public.ai_page_current_reviews
WITH (security_invoker = true) AS
SELECT DISTINCT ON (take_id, moment_id)
    take_id, moment_id, trembling, cause, fragment_start_ms, fragment_end_ms, labeled_at
FROM (
    SELECT id, take_id, moment_id, trembling, cause, fragment_start_ms, fragment_end_ms, labeled_at
    FROM public.ai_page_labels
    UNION ALL
    SELECT id, take_id, moment_id, 'skip'::text, NULL::text, NULL::integer, NULL::integer, skipped_at
    FROM public.ai_page_moments
    WHERE skipped_at IS NOT NULL
) AS reviews
ORDER BY take_id, moment_id, labeled_at DESC, (trembling = 'skip') DESC, id DESC;

REVOKE ALL ON public.ai_page_current_reviews FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.ai_page_current_reviews TO service_role;
NOTIFY pgrst, 'reload schema';
