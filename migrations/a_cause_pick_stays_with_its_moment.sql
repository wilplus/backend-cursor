-- N781. The cause picker's suggestion for one trembling moment, and the
-- measures of the Take's steady reference (no cause). Insert once per
-- rules version. A later version adds its own rows. Nothing is dropped.
-- suggestion_shown stays false until a screen the founder designs may show it.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.ai_page_cause_picks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    -- The catalog lists a table that carries recording_id. take_id is not scanned.
    recording_id uuid,
    moment_id text NOT NULL CHECK (btrim(moment_id) <> ''),
    spot text NOT NULL CHECK (spot IN ('tremble', 'steady')),
    suggestion text,
    also_heard jsonb NOT NULL DEFAULT '[]'::jsonb,
    kind text,
    opening text,
    pulled jsonb NOT NULL DEFAULT '[]'::jsonb,
    measures jsonb NOT NULL,
    suggestion_shown boolean NOT NULL DEFAULT false,
    rules_version text NOT NULL CHECK (btrim(rules_version) <> ''),
    strayed boolean,
    computed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (take_id, moment_id, spot, rules_version),
    CHECK (jsonb_typeof(also_heard) = 'array'),
    CHECK (jsonb_typeof(pulled) = 'array'),
    CHECK (jsonb_typeof(measures) = 'object'),
    CHECK (suggestion IS NULL OR suggestion IN ('breath_and_pause', 'searching')),
    CHECK (opening IS NULL OR opening IN ('yes', 'no')),
    CHECK (
        kind IS NULL OR kind IN (
            'none_before_phrase', 'mid_phrase',
            'first_take', 'repeated', 'long_silence_after_fluent_speech'
        )
    ),
    CHECK (
        (suggestion IS NULL AND kind IS NULL)
        OR (suggestion = 'breath_and_pause' AND kind IN ('none_before_phrase', 'mid_phrase'))
        OR (suggestion = 'searching' AND kind IN (
            'first_take', 'repeated', 'long_silence_after_fluent_speech'))
    ),
    CHECK (
        (spot = 'steady' AND suggestion IS NULL AND kind IS NULL AND opening IS NULL)
        OR (spot = 'tremble' AND opening IN ('yes', 'no'))
    )
);
CREATE INDEX IF NOT EXISTS ai_page_cause_pick_take
    ON public.ai_page_cause_picks (take_id, moment_id);
ALTER TABLE public.ai_page_cause_picks ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ai_page_cause_picks FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.ai_page_cause_picks TO service_role;

COMMENT ON TABLE public.ai_page_cause_picks IS
    'N781. One cause suggestion, or the steady reference measures with no cause. Insert once. Not shown to a speaker.';

-- A seal from before this table. An in-flight purge frozen on one of these
-- hashes has no cause-pick rows to resolve.
CREATE OR REPLACE FUNCTION public.is_pre_cause_pick_manifest(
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
        ('phase1-project-purge-resolver-v1',
         '1880f99ec6fc023a6f491dea5f240094575bda03fd25dd1f493ba5db52a57f8e'),
        ('phase1-project-purge-resolver-v1',
         '63b13e15f70897ce7d45ddc13001ed5eaf8f8937d753742b59a94ce753cfb93d'),
        ('phase1-project-purge-resolver-v1',
         'acbc078d17ef592674196a3f4fdb6cdff0428991f0e60abbbe3d1cd1beb7897b'),
        ('phase1-project-purge-resolver-v1',
         'a16c8086fc5e3d6564e7c0fecb693ee1fd4e4aa142ea00083a17b8145a80c541')
    )
$$;
REVOKE ALL ON FUNCTION public.is_pre_cause_pick_manifest(text, text) FROM PUBLIC, anon, authenticated, service_role;

-- New inserts of the hash that was current before this table are refused.
-- Older hashes stay on their own triggers. A manifest already written can still finish.
CREATE OR REPLACE FUNCTION public.guard_pre_cause_pick_manifest()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF (NEW.resolver_version, NEW.dependency_manifest_sha256) IN (
        ('phase1-purge-resolver-v4',
         'e36c70cdcb9b746b7e96ec900ba40cce0efe1d641208c4938c1f9a95895c2192'),
        ('phase1-project-purge-resolver-v1',
         'a16c8086fc5e3d6564e7c0fecb693ee1fd4e4aa142ea00083a17b8145a80c541')
    ) THEN
        RAISE EXCEPTION 'PURGE_CAUSE_PICK_CATALOG_UPGRADED';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_pre_cause_pick_manifest() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER guard_pre_cause_pick_manifest
    BEFORE INSERT ON public.data_purge_inventory_manifests
    FOR EACH ROW EXECUTE FUNCTION public.guard_pre_cause_pick_manifest();

CREATE OR REPLACE FUNCTION public.prove_ai_page_cause_picks_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_cause_pick_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.ai_page_cause_picks l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_ai_page_cause_picks_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_ai_page_cause_picks_absent_v1(uuid) TO service_role;

-- A purge already frozen without this table must not gain a row.
CREATE OR REPLACE FUNCTION public.block_ai_page_cause_pick_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_cause_pick_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_ai_page_cause_pick_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_ai_page_cause_pick_during_purge
    BEFORE INSERT ON public.ai_page_cause_picks
    FOR EACH ROW EXECUTE FUNCTION public.block_ai_page_cause_pick_during_purge();

NOTIFY pgrst, 'reload schema';
