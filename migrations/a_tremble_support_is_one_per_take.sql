-- N782, N785. One written support for a trembling spot, the check, the
-- hold, Will's drafts, and a count of cards accepted unchanged.
-- Widens feedback_pairs so an edit of a draft can be kept, and
-- speaker_memory so the support can be remembered. Idempotent.
-- Drops nothing. The training-run checks stay on the five existing
-- surfaces, so these pairs cannot enter a fine-tune run.
-- MLC2_TRAINING_ENABLED and MLC2_PROMOTION_ENABLED stay false in code.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.tremble_ladder_rows (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    -- The catalog lists a table that carries recording_id. take_id is not scanned.
    recording_id uuid,
    user_id uuid,
    spot_id text NOT NULL CHECK (btrim(spot_id) <> ''),
    moment_id text,
    slide integer,
    sentence integer,
    cause text,
    step integer NOT NULL DEFAULT 0,
    support text,
    kind text NOT NULL CHECK (kind IN ('support', 'skip', 'check', 'hold', 'rehearsal')),
    did_it text CHECK (did_it IS NULL OR did_it IN ('yes', 'no', 'cant_tell')),
    steadier text CHECK (steadier IS NULL OR steadier IN ('yes', 'no', 'cant_tell')),
    decision text CHECK (decision IS NULL OR decision IN (
        'praise', 'no_credit', 'next_step', 'wait', 'left', 'improved_later')),
    credited boolean NOT NULL DEFAULT false,
    hold text CHECK (hold IS NULL OR hold IN ('held', 'not_held', 'cant_tell')),
    suitable boolean,
    sent boolean NOT NULL DEFAULT false,
    control boolean NOT NULL DEFAULT false,
    sampled boolean NOT NULL DEFAULT false,
    text text,
    offer text,
    after_skip text,
    did_it_means text,
    writer_version text,
    ladder_version text NOT NULL CHECK (btrim(ladder_version) <> ''),
    spot_at double precision,
    facts jsonb NOT NULL DEFAULT '{}'::jsonb,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (take_id, spot_id, kind, step, ladder_version),
    CHECK (jsonb_typeof(facts) = 'object'),
    CHECK (jsonb_typeof(payload) = 'object')
);
CREATE INDEX IF NOT EXISTS tremble_ladder_user
    ON public.tremble_ladder_rows (user_id, created_at);
ALTER TABLE public.tremble_ladder_rows ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.tremble_ladder_rows FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.tremble_ladder_rows TO service_role;
COMMENT ON TABLE public.tremble_ladder_rows IS
    'N782. One support, check, skip, rehearsal or hold for a trembling spot. Not shown to a speaker.';

CREATE TABLE IF NOT EXISTS public.tremble_drafts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    recording_id uuid,
    moment_id text NOT NULL CHECK (btrim(moment_id) <> ''),
    cause text NOT NULL CHECK (btrim(cause) <> ''),
    kind text NOT NULL CHECK (kind IN ('easier', 'coaching', 'rephrase', 'praise')),
    step integer NOT NULL DEFAULT 0,
    text text NOT NULL,
    original text,
    writer_version text NOT NULL CHECK (btrim(writer_version) <> ''),
    slide integer,
    spot_id text,
    edited boolean NOT NULL DEFAULT false,
    sent_text text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (take_id, moment_id, cause, kind, writer_version)
);
ALTER TABLE public.tremble_drafts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.tremble_drafts FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.tremble_drafts TO service_role;
COMMENT ON TABLE public.tremble_drafts IS
    'N782. Will''s draft for one writer card. An edit does not change sent_text.';

CREATE TABLE IF NOT EXISTS public.tremble_writer_accepts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    recording_id uuid,
    moment_id text NOT NULL CHECK (btrim(moment_id) <> ''),
    kind text NOT NULL CHECK (kind IN ('easier', 'coaching', 'rephrase', 'praise')),
    writer_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (take_id, moment_id, kind, writer_version)
);
ALTER TABLE public.tremble_writer_accepts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.tremble_writer_accepts FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.tremble_writer_accepts TO service_role;
COMMENT ON TABLE public.tremble_writer_accepts IS
    'N782. Next with no edit. One row per card. Not a training pair.';

ALTER TABLE public.feedback_pairs
    ADD COLUMN IF NOT EXISTS tremble_stamp jsonb;

ALTER TABLE public.feedback_pairs DROP CONSTRAINT IF EXISTS feedback_pairs_surface_check;
ALTER TABLE public.feedback_pairs ADD CONSTRAINT feedback_pairs_surface_check
    CHECK (surface IN (
        'praise_line', 'clearer_version', 'exercise_script',
        'coach_moment_line', 'coach_take_word',
        'tremble_coaching', 'tremble_rephrase', 'tremble_praise', 'tremble_easier_word'
    ));

ALTER TABLE public.feedback_pairs DROP CONSTRAINT IF EXISTS feedback_pairs_one_home;
ALTER TABLE public.feedback_pairs ADD CONSTRAINT feedback_pairs_one_home
    CHECK (
        request_id IS NOT NULL
        OR exercise_id IS NOT NULL
        OR take_word_id IS NOT NULL
        OR (
            surface IN (
                'tremble_coaching', 'tremble_rephrase', 'tremble_praise', 'tremble_easier_word'
            )
            AND take_session_id IS NOT NULL
        )
    );

CREATE UNIQUE INDEX IF NOT EXISTS feedback_pairs_one_tremble_card
    ON public.feedback_pairs (surface, take_session_id, pattern_key)
    WHERE surface IN (
        'tremble_coaching', 'tremble_rephrase', 'tremble_praise', 'tremble_easier_word'
    );

-- The rehearsal lane that finishes an old purge does not carry this table.
-- Production does (0480). Widen the kind there, and skip it where it is absent.
DO $$
BEGIN
    IF to_regclass('public.speaker_memory_events') IS NULL THEN
        RETURN;
    END IF;
    ALTER TABLE public.speaker_memory_events
        DROP CONSTRAINT IF EXISTS speaker_memory_events_kind_check;
    ALTER TABLE public.speaker_memory_events
        ADD CONSTRAINT speaker_memory_events_kind_check
        CHECK (kind IN ('answer', 'take', 'support'));
END $$;

-- A seal from before these tables. An in-flight purge frozen on one of
-- these hashes has no tremble-support rows to resolve.
CREATE OR REPLACE FUNCTION public.is_pre_tremble_support_manifest(
    p_resolver text, p_dependency_hash text
) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = ''
AS $$
    SELECT (p_resolver, p_dependency_hash) IN (
        ('phase1-purge-resolver-v4',
         '81f8f9407f68e12dadc6aa491666f58a37f1f70fe02bc89c5403731f161e37e6'),
        ('phase1-purge-resolver-v4',
         '069c77414945be8a68b709a2e0a1c74f0f1979b54ba2d4867cef39ff0298b823'),
        ('phase1-purge-resolver-v4',
         '8db07e805ebb325262434857d2d0867c72761990cd2b86a3f6c6163364b8ff95'),
        ('phase1-purge-resolver-v4',
         'e36c70cdcb9b746b7e96ec900ba40cce0efe1d641208c4938c1f9a95895c2192'),
        ('phase1-purge-resolver-v4',
         'e61d3b9c5f0dab8ea225a39a8e15b92aea4157972f6b1563ef4d35374bc4dbfc'),
        ('phase1-project-purge-resolver-v1',
         '1880f99ec6fc023a6f491dea5f240094575bda03fd25dd1f493ba5db52a57f8e'),
        ('phase1-project-purge-resolver-v1',
         '63b13e15f70897ce7d45ddc13001ed5eaf8f8937d753742b59a94ce753cfb93d'),
        ('phase1-project-purge-resolver-v1',
         'acbc078d17ef592674196a3f4fdb6cdff0428991f0e60abbbe3d1cd1beb7897b'),
        ('phase1-project-purge-resolver-v1',
         'a16c8086fc5e3d6564e7c0fecb693ee1fd4e4aa142ea00083a17b8145a80c541'),
        ('phase1-project-purge-resolver-v1',
         '9344fb2b4de078bc9d4bd1ccc99e7e800f033aee4d7d53c3803541d8770b76cb')
    )
$$;
REVOKE ALL ON FUNCTION public.is_pre_tremble_support_manifest(text, text) FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.guard_pre_tremble_support_manifest()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF (NEW.resolver_version, NEW.dependency_manifest_sha256) IN (
        ('phase1-purge-resolver-v4',
         'e61d3b9c5f0dab8ea225a39a8e15b92aea4157972f6b1563ef4d35374bc4dbfc'),
        ('phase1-project-purge-resolver-v1',
         '9344fb2b4de078bc9d4bd1ccc99e7e800f033aee4d7d53c3803541d8770b76cb')
    ) THEN
        RAISE EXCEPTION 'PURGE_TREMBLE_SUPPORT_CATALOG_UPGRADED';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_pre_tremble_support_manifest() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER guard_pre_tremble_support_manifest
    BEFORE INSERT ON public.data_purge_inventory_manifests
    FOR EACH ROW EXECUTE FUNCTION public.guard_pre_tremble_support_manifest();

CREATE OR REPLACE FUNCTION public.prove_tremble_support_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_tremble_support_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.tremble_ladder_rows l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
          AND NOT EXISTS (
              SELECT 1 FROM public.tremble_drafts d
              WHERE (m.subject_graph->'take_ids') ? d.take_id::text
          )
          AND NOT EXISTS (
              SELECT 1 FROM public.tremble_writer_accepts a
              WHERE (m.subject_graph->'take_ids') ? a.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_tremble_support_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_tremble_support_absent_v1(uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.block_tremble_support_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_tremble_support_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_tremble_support_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_tremble_ladder_during_purge
    BEFORE INSERT ON public.tremble_ladder_rows
    FOR EACH ROW EXECUTE FUNCTION public.block_tremble_support_during_purge();
CREATE OR REPLACE TRIGGER block_tremble_draft_during_purge
    BEFORE INSERT ON public.tremble_drafts
    FOR EACH ROW EXECUTE FUNCTION public.block_tremble_support_during_purge();
CREATE OR REPLACE TRIGGER block_tremble_accept_during_purge
    BEFORE INSERT ON public.tremble_writer_accepts
    FOR EACH ROW EXECUTE FUNCTION public.block_tremble_support_during_purge();

NOTIFY pgrst, 'reload schema';
