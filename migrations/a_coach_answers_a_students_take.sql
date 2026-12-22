-- The coach's practice loop. New tables only. Nothing is dropped.
-- A coach has a room (their name and what they coach), a list of things to
-- fix, one video for each, and a list of prompts. A student records a take
-- for a prompt; the coach answers it with one tap; the student tries again.
-- Audio and video stay in object storage. Rows hold paths.
-- A student belongs to a coach through the join link that already exists
-- (chat_threads.link_id), so no new relation is stored for it.
-- Idempotent and additive. Safe to apply before the code that uses it.

CREATE TABLE IF NOT EXISTS public.coach_rooms (
    user_id UUID PRIMARY KEY,
    email TEXT NOT NULL,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
    kind TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.coach_prompts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    coach_id UUID NOT NULL,
    text TEXT NOT NULL CHECK (char_length(text) BETWEEN 1 AND 300),
    position INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    removed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS coach_prompts_coach_idx
    ON public.coach_prompts (coach_id, position);

CREATE TABLE IF NOT EXISTS public.coach_fixes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    coach_id UUID NOT NULL,
    title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 80),
    position INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    removed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS coach_fixes_coach_idx
    ON public.coach_fixes (coach_id, position);

-- The newest ready row is the fix's video. A new one replaces it only once
-- it is ready, so a student never meets a fix whose video went missing.
CREATE TABLE IF NOT EXISTS public.coach_videos (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    coach_id UUID NOT NULL,
    fix_id UUID NOT NULL,
    state TEXT NOT NULL DEFAULT 'sending'
        CHECK (state IN ('sending', 'preparing', 'ready', 'failed')),
    parts INTEGER NOT NULL CHECK (parts BETWEEN 1 AND 100),
    attempts INTEGER NOT NULL DEFAULT 0,
    bucket TEXT,
    path TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS coach_videos_fix_idx
    ON public.coach_videos (fix_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.coach_takes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    round_id UUID NOT NULL,
    coach_id UUID NOT NULL,
    student_id UUID NOT NULL,
    prompt_id UUID,
    prompt_text TEXT NOT NULL,
    bucket TEXT NOT NULL,
    path TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'waiting'
        CHECK (state IN ('waiting', 'answered')),
    answer TEXT CHECK (answer IN ('good', 'fix', 'better', 'not_yet')),
    fix_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    answered_at TIMESTAMPTZ,
    CONSTRAINT coach_takes_answered_has_an_answer
        CHECK ((state = 'answered') = (answer IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS coach_takes_pair_idx
    ON public.coach_takes (coach_id, student_id, created_at DESC);
CREATE INDEX IF NOT EXISTS coach_takes_student_idx
    ON public.coach_takes (student_id);
-- One take waits at a time for each student and coach.
CREATE UNIQUE INDEX IF NOT EXISTS coach_takes_one_waiting_idx
    ON public.coach_takes (coach_id, student_id)
    WHERE state = 'waiting';

ALTER TABLE public.coach_rooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coach_prompts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coach_fixes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coach_videos ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coach_takes ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.coach_rooms FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.coach_prompts FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.coach_fixes FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.coach_videos FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.coach_takes FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.coach_rooms TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.coach_prompts TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.coach_fixes TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.coach_videos TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.coach_takes TO service_role;
