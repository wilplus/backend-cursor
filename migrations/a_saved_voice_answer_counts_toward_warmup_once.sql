-- N724. A saved audio row and its measured speech commit together. The
-- attachment carries its contribution until the speaker erases that source.
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.lounge_voice_replies ADD COLUMN IF NOT EXISTS warmup_owner_id uuid;
GRANT DELETE ON public.user_vv_baseline TO service_role;

CREATE OR REPLACE FUNCTION public.require_live_vv_baseline_owner()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF NOT public.owner_chat_may_write_v1(NEW.user_id::uuid) THEN
        RAISE EXCEPTION 'Voice baseline owner is unavailable';
    END IF;
    RETURN NEW;
END;
$$;

-- Also protects the ancillary upserts from recreating data during erasure.
CREATE OR REPLACE TRIGGER require_live_vv_baseline_owner
    BEFORE INSERT ON public.user_vv_baseline FOR EACH ROW
    EXECUTE FUNCTION public.require_live_vv_baseline_owner();

-- A voice turn append follows the same owner lock as clear. This keeps
-- its logical key safe when clear and an outbox send run concurrently.
CREATE OR REPLACE TRIGGER require_live_lounge_voice_owner
    BEFORE INSERT ON public.lounge_messages FOR EACH ROW
    WHEN (NEW.metadata ->> 'voice_clip' = 'true')
    EXECUTE FUNCTION public.require_live_vv_baseline_owner();

CREATE OR REPLACE FUNCTION public.guard_saved_vv_warmup()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE speaker uuid;
BEGIN
    -- Run before require_live_lounge_voice_turn: acquire the existing
    -- owner/erasure lock in the same order as the other chat writers.
    SELECT user_id INTO STRICT speaker FROM public.lounge_messages
    WHERE id = NEW.message_id AND metadata ->> 'place' = 'speaking' AND role = 'user';
    IF NOT public.owner_chat_may_write_v1(speaker) THEN
        RAISE EXCEPTION 'Voice baseline owner is unavailable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER guard_saved_vv_warmup
    BEFORE INSERT ON public.lounge_voice_replies FOR EACH ROW
    WHEN (NEW.analysis -> 'warmup' IS NOT NULL)
    EXECUTE FUNCTION public.guard_saved_vv_warmup();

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
    IF measured_seconds IS NULL OR measured_seconds < 0.5 OR measured_seconds > 120
        OR jsonb_typeof(contribution -> 'cues') IS DISTINCT FROM 'object'
        OR contribution -> 'cues' = '{}'::jsonb THEN
        RETURN false;
    END IF;
    IF step = 1 THEN
        INSERT INTO public.user_vv_baseline (user_id) VALUES (speaker) ON CONFLICT (user_id) DO NOTHING;
    END IF;
    SELECT * INTO baseline FROM public.user_vv_baseline WHERE user_id = speaker FOR UPDATE;
    IF NOT FOUND OR (step = 1 AND baseline.speech_seconds >= 60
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
            ready_announced = baseline.ready_announced AND baseline.speech_seconds >= 60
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
    RETURN NEW;
END;
$$;

-- The winning insert is the only one that can contribute.
CREATE OR REPLACE TRIGGER collect_saved_vv_warmup
    AFTER INSERT ON public.lounge_voice_replies FOR EACH ROW
    WHEN (NEW.analysis -> 'warmup' IS NOT NULL)
    EXECUTE FUNCTION public.collect_saved_vv_warmup();

CREATE OR REPLACE FUNCTION public.forget_erased_vv_warmup()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.analysis IS NOT NULL THEN RETURN NEW; END IF;
        UPDATE public.lounge_voice_replies SET warmup_owner_id = NULL WHERE message_id = OLD.message_id;
    END IF;
    PERFORM public.change_vv_warmup(OLD.warmup_owner_id, OLD.analysis -> 'warmup', -1);
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER forget_erased_vv_warmup
    AFTER DELETE OR UPDATE OF analysis ON public.lounge_voice_replies FOR EACH ROW
    WHEN (OLD.warmup_owner_id IS NOT NULL)
    EXECUTE FUNCTION public.forget_erased_vv_warmup();

REVOKE ALL ON FUNCTION public.require_live_vv_baseline_owner() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.guard_saved_vv_warmup() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.collect_saved_vv_warmup() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.forget_erased_vv_warmup() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.change_vv_warmup(uuid, jsonb, integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.change_vv_warmup(uuid, jsonb, integer) TO service_role;

-- Remove the recorded content on clear, keeping the logical turn key so an
-- older outbox retry cannot restore an erased recording or its baseline.
CREATE OR REPLACE FUNCTION public.clear_lounge_thread_v1(p_user uuid)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF NOT public.owner_chat_may_write_v1(p_user) THEN RETURN false; END IF;
    UPDATE public.lounge_messages SET body = '', metadata = NULL, chat_erased = true
    WHERE user_id = p_user AND NOT chat_erased AND metadata ->> 'voice_clip' = 'true';
    DELETE FROM public.lounge_messages WHERE user_id = p_user AND NOT chat_erased;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.clear_lounge_thread_v1(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.clear_lounge_thread_v1(uuid) TO service_role;
NOTIFY pgrst, 'reload schema';
