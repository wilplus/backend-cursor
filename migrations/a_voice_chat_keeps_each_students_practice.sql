-- Voice chat prototype. New tables only. Nothing is dropped.
-- Audio stays in object storage. Rows hold paths.
-- Apply before the new API reads these tables.
-- Idempotent and additive.

CREATE TABLE IF NOT EXISTS public.pilot_allowlist (
    email TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.voice_consents (
    user_id UUID NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('recording', 'voice_clone')),
    text_version TEXT NOT NULL,
    accepted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, kind, text_version)
);

CREATE TABLE IF NOT EXISTS public.student_voice (
    user_id UUID PRIMARY KEY,
    speaker_ref TEXT NOT NULL,
    eleven_voice_id TEXT,
    enrollment_paths JSONB NOT NULL DEFAULT '[]'::jsonb,
    similarity DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.king_templates (
    user_id UUID NOT NULL,
    sentence_id TEXT NOT NULL,
    audio_path TEXT NOT NULL,
    template_json JSONB NOT NULL,
    measure_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, sentence_id)
);

CREATE TABLE IF NOT EXISTS public.voice_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    current_sentence_id TEXT,
    current_target TEXT,
    level INTEGER NOT NULL DEFAULT 1,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.voice_recordings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    session_id UUID,
    sentence_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('enroll', 'first', 'retake', 'probe', 'noise')),
    path TEXT NOT NULL,
    bucket TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.voice_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    recording_id UUID,
    user_id UUID NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    idempotency_key TEXT NOT NULL,
    progress_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    result_json JSONB,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS voice_jobs_queued_idx
    ON public.voice_jobs (created_at)
    WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS public.voice_clips (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL,
    user_id UUID NOT NULL,
    path TEXT NOT NULL,
    segments_json JSONB NOT NULL,
    fallback_king BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.student_profile (
    user_id UUID PRIMARY KEY,
    patterns_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    best_takes_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    requeued_words_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.voice_research_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL,
    user_ref TEXT NOT NULL,
    data_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.eleven_usage (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    job_id UUID,
    endpoint TEXT NOT NULL,
    seconds_or_chars DOUBLE PRECISION,
    est_credits DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE public.pilot_allowlist ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.voice_consents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.student_voice ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.king_templates ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.voice_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.voice_recordings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.voice_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.voice_clips ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.student_profile ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.voice_research_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.eleven_usage ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.pilot_allowlist FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.voice_consents FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.student_voice FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.king_templates FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.voice_sessions FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.voice_recordings FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.voice_jobs FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.voice_clips FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.student_profile FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.voice_research_log FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.eleven_usage FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pilot_allowlist TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.voice_consents TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.student_voice TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.king_templates TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.voice_sessions TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.voice_recordings TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.voice_jobs TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.voice_clips TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.student_profile TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.voice_research_log TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.eleven_usage TO service_role;

GRANT SELECT ON TABLE public.voice_consents TO authenticated;
GRANT SELECT ON TABLE public.student_voice TO authenticated;
GRANT SELECT ON TABLE public.king_templates TO authenticated;
GRANT SELECT ON TABLE public.voice_sessions TO authenticated;
GRANT SELECT ON TABLE public.voice_recordings TO authenticated;
GRANT SELECT ON TABLE public.voice_jobs TO authenticated;
GRANT SELECT ON TABLE public.voice_clips TO authenticated;
GRANT SELECT ON TABLE public.student_profile TO authenticated;

DROP POLICY IF EXISTS voice_consents_own ON public.voice_consents;
CREATE POLICY voice_consents_own ON public.voice_consents
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS student_voice_own ON public.student_voice;
CREATE POLICY student_voice_own ON public.student_voice
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS king_templates_own ON public.king_templates;
CREATE POLICY king_templates_own ON public.king_templates
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS voice_sessions_own ON public.voice_sessions;
CREATE POLICY voice_sessions_own ON public.voice_sessions
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS voice_recordings_own ON public.voice_recordings;
CREATE POLICY voice_recordings_own ON public.voice_recordings
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS voice_jobs_own ON public.voice_jobs;
CREATE POLICY voice_jobs_own ON public.voice_jobs
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS voice_clips_own ON public.voice_clips;
CREATE POLICY voice_clips_own ON public.voice_clips
    FOR SELECT TO authenticated USING (user_id = auth.uid());
DROP POLICY IF EXISTS student_profile_own ON public.student_profile;
CREATE POLICY student_profile_own ON public.student_profile
    FOR SELECT TO authenticated USING (user_id = auth.uid());
