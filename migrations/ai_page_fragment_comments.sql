-- One immutable version per reviewed moment. Existing RLS, insert-only
-- grants, Take deletion and purge guards cover the comments too.
SET LOCAL lock_timeout = '5s';

-- A first listen is evidence, not a completed label. Keep it with the original
-- moment so erasure and visibility follow the same Take. Never update scores.
ALTER TABLE public.ai_page_moments ADD COLUMN IF NOT EXISTS first_review jsonb;
-- Only the founder can resume unfinished work. A later label supersedes it.
ALTER TABLE public.ai_page_moments ADD COLUMN IF NOT EXISTS cause_checkpoint jsonb;
GRANT UPDATE (first_review, cause_checkpoint) ON public.ai_page_moments TO service_role;
CREATE OR REPLACE FUNCTION public.ai_freeze_first_review() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF OLD.first_review IS NOT NULL AND NEW.first_review IS DISTINCT FROM OLD.first_review THEN
        RAISE EXCEPTION 'The first listen is immutable';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.ai_freeze_first_review() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER ai_freeze_first_review BEFORE UPDATE OF first_review
    ON public.ai_page_moments FOR EACH ROW EXECUTE FUNCTION public.ai_freeze_first_review();

ALTER TABLE public.ai_page_labels ADD COLUMN IF NOT EXISTS fragment_review jsonb;

-- Append to N806 in place so the exclusions keep their input columns and dependencies.
CREATE OR REPLACE VIEW public.ai_page_current_reviews
WITH (security_invoker = true) AS
SELECT r.take_id, r.moment_id, r.trembling, r.cause, r.fragment_start_ms, r.fragment_end_ms, r.labeled_at,
       r.start_ms, r.end_ms, r.fragments,
       CASE WHEN r.trembling = 'skip' THEN ARRAY(
           SELECT DISTINCT f->>'id'
           FROM public.ai_page_labels l
           CROSS JOIN LATERAL jsonb_array_elements(l.fragments) f
           WHERE l.take_id = r.take_id AND l.moment_id = r.moment_id AND f->>'id' IS NOT NULL
       ) END AS excluded_fragment_ids, r.id, r.fragment_review
FROM (
    SELECT DISTINCT ON (take_id, moment_id) *
    FROM (
        SELECT id, take_id, moment_id, trembling, cause, fragment_start_ms, fragment_end_ms, labeled_at,
               start_ms, end_ms, fragments, fragment_review
        FROM public.ai_page_labels
        UNION ALL
        SELECT id, take_id, moment_id, 'skip'::text, NULL::text, NULL::integer, NULL::integer, skipped_at,
               start_ms, end_ms, NULL::jsonb, NULL::jsonb
        FROM public.ai_page_moments
        WHERE skipped_at IS NOT NULL
    ) AS reviews
    ORDER BY take_id, moment_id, labeled_at DESC, (trembling = 'skip') DESC, id DESC
) r;

REVOKE ALL ON public.ai_page_current_reviews FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.ai_page_current_reviews TO service_role;
NOTIFY pgrst, 'reload schema';
