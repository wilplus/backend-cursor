-- N725. Preserve the completed first-generation baseline and use the new
-- speech minimum for new and still-in-progress speakers.
SET LOCAL lock_timeout = '5s';

-- Match the write order of the voice attachment and its contribution.
LOCK TABLE public.lounge_voice_replies IN ACCESS EXCLUSIVE MODE;

ALTER TABLE public.lounge_voice_replies ADD COLUMN IF NOT EXISTS setup_source_owner_id uuid;
ALTER TABLE public.lounge_voice_replies DROP CONSTRAINT IF EXISTS lounge_voice_replies_content_type_check;
ALTER TABLE public.lounge_voice_replies ADD CONSTRAINT lounge_voice_replies_content_type_check
    CHECK (content_type IN ('audio/webm', 'audio/mp4', 'audio/ogg', 'audio/wav', 'audio/mpeg',
                            'audio/x-m4a', 'audio/aac', 'audio/flac', 'audio/x-wav'));
ALTER TABLE public.lounge_voice_replies DROP CONSTRAINT IF EXISTS lounge_voice_replies_audio_check;
ALTER TABLE public.lounge_voice_replies ADD CONSTRAINT lounge_voice_replies_audio_check
    CHECK (octet_length(audio) BETWEEN 1 AND 12582912);

ALTER TABLE public.user_vv_baseline ADD COLUMN IF NOT EXISTS setup_continued boolean NOT NULL DEFAULT false;
ALTER TABLE public.user_vv_baseline ADD COLUMN IF NOT EXISTS setup_attempted boolean NOT NULL DEFAULT false;
ALTER TABLE public.user_vv_baseline ADD COLUMN IF NOT EXISTS setup_sample jsonb;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'user_vv_baseline'
            AND column_name = 'version' AND column_default = '''vv-1''::text'
    ) THEN
        UPDATE public.user_vv_baseline SET version = 'vv-2' WHERE version = 'vv-1'
            AND (speech_seconds < 60 OR (SELECT count(*) FROM jsonb_object_keys(cues)) < 3);
        ALTER TABLE public.user_vv_baseline ALTER COLUMN version SET DEFAULT 'vv-2';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.change_vv_warmup(p_owner uuid, contribution jsonb, step integer)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    speaker text := p_owner::text;
    measured_seconds double precision := (contribution ->> 'seconds')::double precision;
    baseline public.user_vv_baseline%ROWTYPE;
    cue record;
    stats jsonb;
    samples integer;
    previous_mean double precision;
    mean double precision;
    m2 double precision;
BEGIN
    IF measured_seconds IS NULL OR measured_seconds < 0.5 OR measured_seconds > 900
        OR jsonb_typeof(contribution -> 'cues') IS DISTINCT FROM 'object'
        OR contribution -> 'cues' = '{}'::jsonb THEN
        RETURN false;
    END IF;
    IF step = 1 THEN
        INSERT INTO public.user_vv_baseline (user_id) VALUES (speaker) ON CONFLICT (user_id) DO NOTHING;
    END IF;
    SELECT * INTO baseline FROM public.user_vv_baseline WHERE user_id = speaker FOR UPDATE;
    IF NOT FOUND OR (step = 1 AND baseline.speech_seconds >= CASE WHEN baseline.version = 'vv-2' THEN 300 ELSE 60 END
        AND (SELECT count(*) FROM jsonb_object_keys(baseline.cues)) >= 3) THEN
        RETURN false;
    END IF;

    FOR cue IN SELECT key, value::double precision AS measured FROM jsonb_each(contribution -> 'cues')
    LOOP
        stats := baseline.cues -> cue.key;
        samples := coalesce((stats ->> 'n')::integer, 0) + step;
        IF samples <= 0 THEN
            baseline.cues := baseline.cues - cue.key;
            CONTINUE;
        END IF;
        previous_mean := coalesce((stats ->> 'mean')::double precision, 0);
        mean := previous_mean + step * (cue.measured - previous_mean) / samples;
        m2 := greatest(coalesce((stats ->> 'm2')::double precision, 0)
            + step * (cue.measured - previous_mean) * (cue.measured - mean), 0);
        baseline.cues := jsonb_set(baseline.cues, ARRAY[cue.key], jsonb_build_object(
            'n', samples, 'mean', mean, 'm2', m2, 'sd', sqrt(m2 / samples)
        ));
    END LOOP;

    baseline.speech_seconds := greatest(
        round((baseline.speech_seconds + step * measured_seconds)::numeric, 3)::double precision, 0);
    UPDATE public.user_vv_baseline
        SET speech_seconds = baseline.speech_seconds, cues = baseline.cues, updated_at = now(),
            ready_announced = baseline.ready_announced AND baseline.speech_seconds >= CASE WHEN baseline.version = 'vv-2' THEN 300 ELSE 60 END
                AND (SELECT count(*) FROM jsonb_object_keys(baseline.cues)) >= 3
        WHERE user_id = speaker;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.collect_saved_vv_warmup()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE speaker uuid;
BEGIN
    SELECT user_id INTO STRICT speaker FROM public.lounge_messages WHERE id = NEW.message_id;
    IF public.change_vv_warmup(speaker, NEW.analysis -> 'warmup', 1) THEN
        UPDATE public.lounge_voice_replies SET warmup_owner_id = speaker WHERE message_id = NEW.message_id;
    END IF;
    IF NEW.analysis ? 'setup_sample' OR NEW.analysis ? 'setup_refs' THEN
        UPDATE public.lounge_voice_replies SET setup_source_owner_id = speaker WHERE message_id = NEW.message_id;
    END IF;
    IF NEW.analysis ? 'setup_sample' THEN
        UPDATE public.user_vv_baseline SET setup_sample = NEW.analysis -> 'setup_sample'
        WHERE user_id = speaker::text AND version = 'vv-2' AND NOT setup_continued;
    ELSIF NEW.analysis ? 'setup_refs' THEN
        UPDATE public.user_vv_baseline SET
            energy_low = coalesce(energy_low, NEW.analysis -> 'setup_refs' -> 'energy_low'),
            energy_high = coalesce(energy_high, NEW.analysis -> 'setup_refs' -> 'energy_high')
        WHERE user_id = speaker::text AND version = 'vv-2' AND NOT setup_continued;
    END IF;
    RETURN NEW;
END;
$$;

-- Save an upload message and its audio in one transaction. The client id
-- is derived from the authenticated owner and file digest by the service.
CREATE OR REPLACE FUNCTION public.save_vv_setup_upload_v1(
    p_owner uuid, p_turn uuid, p_body text, p_at timestamptz, p_duration integer,
    p_audio bytea, p_type text, p_digest text, p_analysis jsonb)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE source_id uuid;
BEGIN
    IF NOT public.owner_chat_may_write_v1(p_owner) THEN RETURN false; END IF;
    INSERT INTO public.lounge_messages (id, user_id, client_id, role, kind, body, client_created_at, metadata)
    VALUES (p_turn, p_owner, p_turn, 'user', 'text', p_body, p_at,
            jsonb_build_object('place', 'speaking', 'voice_clip', true, 'duration_ms', p_duration))
    ON CONFLICT (user_id, client_id) DO NOTHING;
    SELECT id INTO source_id FROM public.lounge_messages
        WHERE user_id = p_owner AND client_id = p_turn AND NOT chat_erased FOR UPDATE;
    IF NOT FOUND OR source_id IS DISTINCT FROM p_turn THEN RETURN false; END IF;
    INSERT INTO public.lounge_voice_replies (message_id, content_type, audio, sha256, analysis)
    VALUES (source_id, p_type, p_audio, p_digest, p_analysis)
    ON CONFLICT (message_id) DO NOTHING;
    RETURN EXISTS (SELECT 1 FROM public.lounge_voice_replies WHERE message_id = source_id AND sha256 = p_digest);
END;
$$;
REVOKE ALL ON FUNCTION public.save_vv_setup_upload_v1(uuid, uuid, text, timestamptz, integer, bytea, text, text, jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.save_vv_setup_upload_v1(uuid, uuid, text, timestamptz, integer, bytea, text, text, jsonb)
    TO service_role;

CREATE OR REPLACE FUNCTION public.continue_vv_setup_v1(p_owner uuid)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF NOT public.owner_chat_may_write_v1(p_owner) THEN RETURN false; END IF;
    UPDATE public.user_vv_baseline SET setup_continued = true
        WHERE user_id = p_owner::text AND (setup_attempted OR speech_seconds > 0 OR setup_continued);
    RETURN FOUND;
END;
$$;
REVOKE ALL ON FUNCTION public.continue_vv_setup_v1(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.continue_vv_setup_v1(uuid) TO service_role;

-- Store reports on their exact source. A newer pending prompt cannot
-- overwrite a saved answer or misapply a retry to the new recording.
CREATE OR REPLACE FUNCTION public.save_voice_setup_report_v1(p_owner uuid, p_turn text, p_kind text, p_value text)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    answer jsonb;
    reference jsonb;
    source_id uuid;
BEGIN
    IF p_kind IS NULL OR p_value IS NULL OR NOT (
        (p_kind = 'energy' AND p_value IN ('low', 'medium', 'high', 'unsure')) OR
        (p_kind = 'feeling' AND p_value IN ('pleasant', 'neutral', 'unpleasant', 'mixed', 'unsure'))
    ) OR NOT public.owner_chat_may_write_v1(p_owner) THEN
        RETURN false;
    END IF;
    SELECT r.message_id, r.analysis -> 'warmup', coalesce(r.analysis -> 'setup_report', '{}'::jsonb)
    INTO source_id, reference, answer FROM public.lounge_voice_replies r
    JOIN public.lounge_messages m ON m.id = r.message_id
    WHERE m.user_id = p_owner AND m.client_id::text = p_turn AND NOT m.chat_erased
        AND r.setup_source_owner_id = p_owner AND r.analysis ? 'setup_sample'
    FOR UPDATE OF r;
    IF NOT FOUND OR reference IS NULL OR (p_kind = 'feeling' AND NOT (answer ? 'energy')) THEN
        RETURN false;
    END IF;
    IF answer ? p_kind THEN RETURN answer ->> p_kind = p_value; END IF;
    UPDATE public.lounge_voice_replies SET analysis = jsonb_set(
        analysis, '{setup_report}', answer || jsonb_build_object(p_kind, p_value))
    WHERE message_id = source_id;
    reference := reference || jsonb_build_object('message_id', source_id, 'source', 'speaker_report');
    UPDATE public.user_vv_baseline SET
        setup_sample = CASE WHEN setup_sample ->> 'message_id' = source_id::text
                           THEN setup_sample || jsonb_build_object(p_kind, p_value) ELSE setup_sample END,
        energy_low = CASE WHEN p_kind = 'energy' AND p_value = 'low' THEN reference ELSE energy_low END,
        energy_high = CASE WHEN p_kind = 'energy' AND p_value = 'high' THEN reference ELSE energy_high END,
        feeling_positive = CASE WHEN p_kind = 'feeling' AND p_value = 'pleasant' THEN reference ELSE feeling_positive END,
        feeling_negative = CASE WHEN p_kind = 'feeling' AND p_value = 'unpleasant' THEN reference ELSE feeling_negative END
    WHERE user_id = p_owner::text;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.save_voice_setup_report_v1(uuid, text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.save_voice_setup_report_v1(uuid, text, text, text) TO service_role;

-- Reported and measured references must not outlive the exact clip.
CREATE OR REPLACE FUNCTION public.forget_erased_vv_warmup()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE speaker uuid;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.analysis IS NOT NULL THEN RETURN NEW; END IF;
        UPDATE public.lounge_voice_replies SET warmup_owner_id = NULL, setup_source_owner_id = NULL WHERE message_id = OLD.message_id;
    END IF;
    IF OLD.warmup_owner_id IS NOT NULL THEN
        PERFORM public.change_vv_warmup(OLD.warmup_owner_id, OLD.analysis -> 'warmup', -1);
    END IF;
    speaker := coalesce(OLD.warmup_owner_id, OLD.setup_source_owner_id);
    UPDATE public.user_vv_baseline
    SET setup_sample = CASE WHEN setup_sample ->> 'message_id' = OLD.message_id::text THEN NULL ELSE setup_sample END,
        energy_low = CASE WHEN energy_low ->> 'message_id' = OLD.message_id::text THEN NULL ELSE energy_low END,
        energy_high = CASE WHEN energy_high ->> 'message_id' = OLD.message_id::text THEN NULL ELSE energy_high END,
        feeling_positive = CASE WHEN feeling_positive ->> 'message_id' = OLD.message_id::text THEN NULL ELSE feeling_positive END,
        feeling_negative = CASE WHEN feeling_negative ->> 'message_id' = OLD.message_id::text THEN NULL ELSE feeling_negative END
    WHERE user_id = speaker::text;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER forget_erased_vv_warmup
    AFTER DELETE OR UPDATE OF analysis ON public.lounge_voice_replies FOR EACH ROW
    WHEN (OLD.analysis -> 'warmup' IS NOT NULL)
    EXECUTE FUNCTION public.forget_erased_vv_warmup();

NOTIFY pgrst, 'reload schema';
