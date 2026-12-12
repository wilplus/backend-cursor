-- N793. The AI page lists every part of a recording, shakiest first.
-- The place in that order is kept on the row, so the list stays one read.
-- Additive and idempotent. Nothing is dropped. Old rows keep a null rank
-- and stay in time order until a recording is filled again.
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.ai_page_moments
    ADD COLUMN IF NOT EXISTS rank integer;

NOTIFY pgrst, 'reload schema';
