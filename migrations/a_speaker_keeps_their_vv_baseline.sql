-- One VV baseline per speaker (N718). Mean and spread of each cue, and
-- the seconds of neutral speech they came from. Later energy and feeling
-- clips have empty columns. The old pilot tables are not touched.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.user_vv_baseline (
    user_id text PRIMARY KEY,
    version text NOT NULL DEFAULT 'vv-1',
    speech_seconds double precision NOT NULL DEFAULT 0,
    cues jsonb NOT NULL DEFAULT '{}'::jsonb,
    energy_low jsonb,
    energy_high jsonb,
    feeling_positive jsonb,
    feeling_negative jsonb,
    listeners jsonb NOT NULL DEFAULT '{}'::jsonb,
    appraisal boolean NOT NULL DEFAULT false,
    ready_announced boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.user_vv_baseline ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.user_vv_baseline FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.user_vv_baseline TO service_role;

COMMENT ON TABLE public.user_vv_baseline IS
    'N718. One row per speaker: the mean and spread of each VV-suite cue, '
    'and the seconds of neutral speech behind them. energy_* and feeling_* '
    'stay empty until a later step. listeners remembers who hears each presentation.';
