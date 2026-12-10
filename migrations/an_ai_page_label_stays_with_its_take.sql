-- The founder's answer on one trembling moment (the AI page), and the
-- moments the page showed the first time that recording was opened.
-- A changed answer is a new row. The newest row wins. Skip writes nothing.
-- The cause is text, not a closed list, so a later cause needs no migration.
-- A later rules version may add its own moment rows. It does not replace these.
-- Nothing here is dropped.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.ai_page_labels (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    recording_id uuid,
    principal_id uuid,
    moment_id text NOT NULL CHECK (btrim(moment_id) <> ''),
    start_ms integer NOT NULL CHECK (start_ms >= 0),
    end_ms integer NOT NULL CHECK (end_ms > start_ms),
    trembling text NOT NULL CHECK (trembling IN ('yes', 'no')),
    fragment_start_ms integer,
    fragment_end_ms integer,
    cause text,
    labeled_by uuid NOT NULL,
    labeled_at timestamptz NOT NULL DEFAULT now(),
    blind boolean NOT NULL DEFAULT true CHECK (blind),
    rules_version text NOT NULL CHECK (btrim(rules_version) <> ''),
    CHECK (
        (trembling = 'no'
         AND cause IS NULL
         AND fragment_start_ms IS NULL
         AND fragment_end_ms IS NULL)
        OR (trembling = 'yes'
            AND cause IS NOT NULL AND btrim(cause) <> ''
            AND fragment_start_ms IS NOT NULL
            AND fragment_end_ms IS NOT NULL
            AND fragment_start_ms >= 0
            AND fragment_end_ms >= fragment_start_ms + 200)
    )
);
CREATE INDEX IF NOT EXISTS ai_page_label_take
    ON public.ai_page_labels (take_id, labeled_at);
ALTER TABLE public.ai_page_labels ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ai_page_labels FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.ai_page_labels TO service_role;

-- A seal from before this table, or from the review table's own rollout.
-- An in-flight purge frozen on one of these hashes has no label rows to resolve.
CREATE OR REPLACE FUNCTION public.is_pre_ai_page_label_manifest(
    p_resolver text, p_dependency_hash text
) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = ''
AS $$
    SELECT (p_resolver, p_dependency_hash) IN (
        ('phase1-purge-resolver-v4',
         '81f8f9407f68e12dadc6aa491666f58a37f1f70fe02bc89c5403731f161e37e6'),
        ('phase1-purge-resolver-v4',
         '069c77414945be8a68b709a2e0a1c74f0f1979b54ba2d4867cef39ff0298b823'),
        ('phase1-project-purge-resolver-v1',
         '1880f99ec6fc023a6f491dea5f240094575bda03fd25dd1f493ba5db52a57f8e'),
        ('phase1-project-purge-resolver-v1',
         '63b13e15f70897ce7d45ddc13001ed5eaf8f8937d753742b59a94ce753cfb93d')
    )
$$;
REVOKE ALL ON FUNCTION public.is_pre_ai_page_label_manifest(text, text) FROM PUBLIC, anon, authenticated, service_role;

-- New inserts of the hash that was current before this table are refused.
-- The older review-only hashes stay on their own trigger, so that refusal
-- keeps its own name. A manifest already written can still finish.
CREATE OR REPLACE FUNCTION public.guard_pre_ai_page_label_manifest()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF (NEW.resolver_version, NEW.dependency_manifest_sha256) IN (
        ('phase1-purge-resolver-v4',
         '069c77414945be8a68b709a2e0a1c74f0f1979b54ba2d4867cef39ff0298b823'),
        ('phase1-project-purge-resolver-v1',
         '63b13e15f70897ce7d45ddc13001ed5eaf8f8937d753742b59a94ce753cfb93d')
    ) THEN
        RAISE EXCEPTION 'PURGE_AI_PAGE_LABEL_CATALOG_UPGRADED';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_pre_ai_page_label_manifest() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER guard_pre_ai_page_label_manifest
    BEFORE INSERT ON public.data_purge_inventory_manifests
    FOR EACH ROW EXECUTE FUNCTION public.guard_pre_ai_page_label_manifest();

CREATE OR REPLACE FUNCTION public.prove_ai_page_labels_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_ai_page_label_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.ai_page_labels l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_ai_page_labels_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_ai_page_labels_absent_v1(uuid) TO service_role;

-- A purge already frozen without this table must not gain a label.
CREATE OR REPLACE FUNCTION public.block_ai_page_label_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_ai_page_label_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_ai_page_label_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_ai_page_label_during_purge
    BEFORE INSERT ON public.ai_page_labels
    FOR EACH ROW EXECUTE FUNCTION public.block_ai_page_label_during_purge();

-- The moments shown for one recording. Insert once. The same pre-page seals
-- predate this table, because it ships with the labels.
CREATE TABLE IF NOT EXISTS public.ai_page_moments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    take_id uuid NOT NULL REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    -- The catalog lists a table that carries recording_id. take_id is not scanned.
    recording_id uuid,
    moment_id text NOT NULL CHECK (btrim(moment_id) <> ''),
    start_ms integer NOT NULL CHECK (start_ms >= 0),
    end_ms integer NOT NULL CHECK (end_ms > start_ms),
    rules_version text NOT NULL CHECK (btrim(rules_version) <> ''),
    computed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (take_id, moment_id, rules_version)
);
ALTER TABLE public.ai_page_moments ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ai_page_moments FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.ai_page_moments TO service_role;

CREATE OR REPLACE FUNCTION public.prove_ai_page_moments_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_ai_page_label_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.ai_page_moments l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_ai_page_moments_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_ai_page_moments_absent_v1(uuid) TO service_role;

-- A purge already frozen without this table must not gain a moment.
CREATE OR REPLACE FUNCTION public.block_ai_page_moment_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_ai_page_label_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_ai_page_moment_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_ai_page_moment_during_purge
    BEFORE INSERT ON public.ai_page_moments
    FOR EACH ROW EXECUTE FUNCTION public.block_ai_page_moment_during_purge();

NOTIFY pgrst, 'reload schema';
