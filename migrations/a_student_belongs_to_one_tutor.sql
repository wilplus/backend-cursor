-- A student belongs to one tutor (N827 step 2). The founder is the first,
-- seeded from their account when that account already exists. A later tutor
-- is a row here. Joining through a tutor's link writes tutor_students once;
-- a second link does not move the student.
--
-- Idempotent and additive. Nothing is dropped. Read and written by the
-- backend (service role) only. No environment variable.

BEGIN;

CREATE TABLE IF NOT EXISTS public.tutors (
    user_id    UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.tutor_students (
    student_id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    tutor_id   UUID NOT NULL REFERENCES public.tutors(user_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO public.tutors (user_id)
SELECT id FROM auth.users WHERE lower(email) = 'artur@willonski.com'
ON CONFLICT (user_id) DO NOTHING;

ALTER TABLE public.tutors ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tutor_students ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.tutors FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.tutor_students FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.tutors TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.tutor_students TO service_role;

COMMIT;
