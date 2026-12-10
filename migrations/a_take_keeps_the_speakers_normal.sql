-- N780. An official Take adds its kept clips to the one voice reference once,
-- and keeps the spot lists and steady-moment offer that go with it.
-- Erasing the row subtracts the speech it added. Nothing is dropped.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.take_voice_contributions (
    take_id uuid PRIMARY KEY REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    contribution jsonb NOT NULL,
    applied boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (jsonb_typeof(contribution) = 'object')
);

CREATE TABLE IF NOT EXISTS public.take_spot_lists (
    take_id uuid PRIMARY KEY REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    spot_version text NOT NULL,
    official boolean NOT NULL DEFAULT true,
    flagged jsonb NOT NULL DEFAULT '[]'::jsonb,
    gaps jsonb NOT NULL DEFAULT '[]'::jsonb,
    stretches jsonb NOT NULL DEFAULT '[]'::jsonb,
    syllable_times jsonb NOT NULL DEFAULT '[]'::jsonb,
    fillers jsonb NOT NULL DEFAULT '[]'::jsonb,
    word_times jsonb NOT NULL DEFAULT '[]'::jsonb,
    duration_rough boolean NOT NULL DEFAULT true,
    syllables_rough boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.take_steady_picks (
    take_id uuid PRIMARY KEY REFERENCES public.v2_sessions(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    candidates jsonb NOT NULL,
    shown_order jsonb NOT NULL,
    steadier text NOT NULL CHECK (steadier IN ('a', 'b')),
    answer text CHECK (answer IS NULL OR answer IN ('a', 'b', 'neither')),
    agreed boolean,
    picked_by uuid,
    picked_at timestamptz,
    rules_version text NOT NULL,
    offered boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS take_spot_lists_user
    ON public.take_spot_lists (user_id, created_at);
CREATE INDEX IF NOT EXISTS take_steady_picks_answered
    ON public.take_steady_picks (picked_at DESC) WHERE answer IS NOT NULL;

ALTER TABLE public.take_voice_contributions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.take_spot_lists ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.take_steady_picks ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.take_voice_contributions FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.take_spot_lists FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.take_steady_picks FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.take_voice_contributions TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.take_spot_lists TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.take_steady_picks TO service_role;

-- The same running average as a saved chat answer, one sample per kept clip,
-- without the chat rule that stops once the reference is ready.
CREATE OR REPLACE FUNCTION public.change_vv_take_samples(p_owner uuid, contribution jsonb, step integer)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    speaker text := p_owner::text;
    measured_seconds double precision := (contribution ->> 'seconds')::double precision;
    baseline public.user_vv_baseline%ROWTYPE;
    samples jsonb;
    sample jsonb;
    n_samples integer;
    index integer;
    cue record;
    stats jsonb;
    samples_n integer;
    previous_mean double precision;
    mean double precision;
    m2 double precision;
    measured double precision;
BEGIN
    IF contribution ->> 'source' IS DISTINCT FROM 'take'
        OR step NOT IN (-1, 1)
        OR measured_seconds IS NULL OR measured_seconds < 0.5 OR measured_seconds > 3600
        OR jsonb_typeof(contribution -> 'samples') IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'take voice contribution was not counted';
    END IF;
    samples := contribution -> 'samples';
    n_samples := jsonb_array_length(samples);
    IF n_samples < 1 THEN
        RAISE EXCEPTION 'take voice contribution was not counted';
    END IF;
    IF step = 1 THEN
        -- The same owner check the chat writer uses, before a row can be created.
        -- A late analysis must not rebuild the baseline during an account erasure.
        -- Kept inside this branch so a subtraction does not require the function.
        IF NOT public.owner_chat_may_write_v1(p_owner) THEN
            RETURN false;
        END IF;
        INSERT INTO public.user_vv_baseline (user_id) VALUES (speaker) ON CONFLICT (user_id) DO NOTHING;
    END IF;
    SELECT * INTO baseline FROM public.user_vv_baseline WHERE user_id = speaker FOR UPDATE;
    IF NOT FOUND THEN
        -- Erasing a Take or an account must not fail when the row is already gone.
        IF step = -1 THEN
            RETURN false;
        END IF;
        RAISE EXCEPTION 'take voice contribution has no baseline row';
    END IF;

    FOR index IN 0 .. n_samples - 1 LOOP
        IF step = 1 THEN
            sample := samples -> index;
        ELSE
            sample := samples -> (n_samples - 1 - index);
        END IF;
        IF jsonb_typeof(sample -> 'cues') IS DISTINCT FROM 'object' THEN
            CONTINUE;
        END IF;
        FOR cue IN SELECT key, value FROM jsonb_each(sample -> 'cues')
        LOOP
            IF jsonb_typeof(cue.value) IS DISTINCT FROM 'number' THEN
                CONTINUE;
            END IF;
            measured := (cue.value #>> '{}')::double precision;
            stats := baseline.cues -> cue.key;
            samples_n := coalesce((stats ->> 'n')::integer, 0) + step;
            IF samples_n <= 0 THEN
                baseline.cues := baseline.cues - cue.key;
                CONTINUE;
            END IF;
            previous_mean := coalesce((stats ->> 'mean')::double precision, 0);
            mean := previous_mean + step * (measured - previous_mean) / samples_n;
            m2 := greatest(coalesce((stats ->> 'm2')::double precision, 0)
                + step * (measured - previous_mean) * (measured - mean), 0);
            baseline.cues := jsonb_set(baseline.cues, ARRAY[cue.key], jsonb_build_object(
                'n', samples_n, 'mean', mean, 'm2', m2, 'sd', sqrt(m2 / samples_n)
            ));
        END LOOP;
    END LOOP;

    baseline.speech_seconds := greatest(
        round((baseline.speech_seconds + step * measured_seconds)::numeric, 3)::double precision, 0);
    UPDATE public.user_vv_baseline
        SET speech_seconds = baseline.speech_seconds, cues = baseline.cues, updated_at = now(),
            ready_announced = baseline.ready_announced AND baseline.speech_seconds >= 60
                AND (SELECT count(*) FROM jsonb_object_keys(baseline.cues)) >= 3
        WHERE user_id = speaker;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.collect_take_voice_samples()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    -- A contribution that cannot be counted raises, so the insert rolls back
    -- and a later analysis can try again. No row is removed here. An add that
    -- returns false was not stored, so applied stays false and a later delete
    -- does not subtract it.
    IF public.change_vv_take_samples(NEW.user_id, NEW.contribution, 1) THEN
        UPDATE public.take_voice_contributions SET applied = true WHERE take_id = NEW.take_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.forget_take_voice_samples()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF OLD.applied THEN
        PERFORM public.change_vv_take_samples(OLD.user_id, OLD.contribution, -1);
    END IF;
    RETURN OLD;
END;
$$;

CREATE OR REPLACE FUNCTION public.keep_steady_pick_answer()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF OLD.answer IS NOT NULL AND NEW.answer IS DISTINCT FROM OLD.answer THEN
        RAISE EXCEPTION 'steady pick is already answered';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS collect_take_voice_samples ON public.take_voice_contributions;
CREATE TRIGGER collect_take_voice_samples
    AFTER INSERT ON public.take_voice_contributions
    FOR EACH ROW
    WHEN (NEW.applied IS NOT TRUE)
    EXECUTE FUNCTION public.collect_take_voice_samples();

DROP TRIGGER IF EXISTS forget_take_voice_samples ON public.take_voice_contributions;
CREATE TRIGGER forget_take_voice_samples
    AFTER DELETE ON public.take_voice_contributions
    FOR EACH ROW
    EXECUTE FUNCTION public.forget_take_voice_samples();

DROP TRIGGER IF EXISTS keep_steady_pick_answer ON public.take_steady_picks;
CREATE TRIGGER keep_steady_pick_answer
    BEFORE UPDATE OF answer ON public.take_steady_picks
    FOR EACH ROW
    EXECUTE FUNCTION public.keep_steady_pick_answer();

REVOKE ALL ON FUNCTION public.change_vv_take_samples(uuid, jsonb, integer) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.collect_take_voice_samples() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.forget_take_voice_samples() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.keep_steady_pick_answer() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.change_vv_take_samples(uuid, jsonb, integer) TO service_role;

COMMENT ON TABLE public.take_voice_contributions IS
    'N780. One official Take adds its kept clips to user_vv_baseline once. Deleting the row subtracts them.';
COMMENT ON TABLE public.take_spot_lists IS
    'N780. Gaps, stretches, syllable times and fillers for one Take. Lists of a different spot_version are not pooled.';
COMMENT ON TABLE public.take_steady_picks IS
    'N780. The two steadiest moments and the reviewer''s one answer. Automatic mode stays off until the founder turns it on.';

-- A seal from before these tables: the review rollout, the AI page, and the
-- hash that was current when the AI page tables shipped. An in-flight purge
-- frozen on one of these hashes has no rows here to resolve.
CREATE OR REPLACE FUNCTION public.is_pre_speaker_normal_manifest(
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
        ('phase1-project-purge-resolver-v1',
         '1880f99ec6fc023a6f491dea5f240094575bda03fd25dd1f493ba5db52a57f8e'),
        ('phase1-project-purge-resolver-v1',
         '63b13e15f70897ce7d45ddc13001ed5eaf8f8937d753742b59a94ce753cfb93d'),
        ('phase1-project-purge-resolver-v1',
         'acbc078d17ef592674196a3f4fdb6cdff0428991f0e60abbbe3d1cd1beb7897b')
    )
$$;
REVOKE ALL ON FUNCTION public.is_pre_speaker_normal_manifest(text, text) FROM PUBLIC, anon, authenticated, service_role;

-- New inserts of the hash that was current before these tables are refused.
-- The older review and AI-page hashes stay on their own triggers, so those
-- refusals keep their own names. A manifest already written can still finish.
CREATE OR REPLACE FUNCTION public.guard_pre_speaker_normal_manifest()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF (NEW.resolver_version, NEW.dependency_manifest_sha256) IN (
        ('phase1-purge-resolver-v4',
         '8db07e805ebb325262434857d2d0867c72761990cd2b86a3f6c6163364b8ff95'),
        ('phase1-project-purge-resolver-v1',
         'acbc078d17ef592674196a3f4fdb6cdff0428991f0e60abbbe3d1cd1beb7897b')
    ) THEN
        RAISE EXCEPTION 'PURGE_SPEAKER_NORMAL_CATALOG_UPGRADED';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_pre_speaker_normal_manifest() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER guard_pre_speaker_normal_manifest
    BEFORE INSERT ON public.data_purge_inventory_manifests
    FOR EACH ROW EXECUTE FUNCTION public.guard_pre_speaker_normal_manifest();

CREATE OR REPLACE FUNCTION public.prove_take_voice_contributions_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_speaker_normal_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.take_voice_contributions l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_take_voice_contributions_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_take_voice_contributions_absent_v1(uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.prove_take_spot_lists_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_speaker_normal_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.take_spot_lists l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_take_spot_lists_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_take_spot_lists_absent_v1(uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.prove_take_steady_picks_absent_v1(p_purge_request_id uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        WHERE m.purge_request_id = p_purge_request_id
          AND public.is_pre_speaker_normal_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND NOT EXISTS (
              SELECT 1 FROM public.take_steady_picks l
              WHERE (m.subject_graph->'take_ids') ? l.take_id::text
          )
    )
$$;
REVOKE ALL ON FUNCTION public.prove_take_steady_picks_absent_v1(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.prove_take_steady_picks_absent_v1(uuid) TO service_role;

-- A purge already frozen without these tables must not gain a row.
CREATE OR REPLACE FUNCTION public.block_take_voice_contribution_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_speaker_normal_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_take_voice_contribution_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_take_voice_contribution_during_purge
    BEFORE INSERT ON public.take_voice_contributions
    FOR EACH ROW EXECUTE FUNCTION public.block_take_voice_contribution_during_purge();

CREATE OR REPLACE FUNCTION public.block_take_spot_list_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_speaker_normal_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_take_spot_list_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_take_spot_list_during_purge
    BEFORE INSERT ON public.take_spot_lists
    FOR EACH ROW EXECUTE FUNCTION public.block_take_spot_list_during_purge();

CREATE OR REPLACE FUNCTION public.block_take_steady_pick_during_purge()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.data_purge_inventory_manifests m
        JOIN public.data_purge_requests d ON d.id = m.purge_request_id
        WHERE d.state <> 'done'
          AND public.is_pre_speaker_normal_manifest(
              m.resolver_version, m.dependency_manifest_sha256)
          AND (m.subject_graph->'take_ids') ? NEW.take_id::text
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.block_take_steady_pick_during_purge() FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE TRIGGER block_take_steady_pick_during_purge
    BEFORE INSERT ON public.take_steady_picks
    FOR EACH ROW EXECUTE FUNCTION public.block_take_steady_pick_during_purge();

NOTIFY pgrst, 'reload schema';
