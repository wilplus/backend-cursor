"""One private, replayable Voxtral example for an authorized Take fragment."""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import uuid
from typing import Any

import httpx

from config import Config
from services.authorized_provider import AuthorizedProviderAdapter, ProviderCoordinates
from services.chats import _rows, _table
from services.lounge_clips import owned_chat_moment
from services.processing_authorization import ProcessingAuthorizationService
from services.refusal import Refusal

MODEL = "voxtral-mini-tts-3-0"
SOURCE = "voxtral_fragment"
TABLE = "confident_voice_practice"
_MAX_AUDIO_B64 = 850_000  # The workbench's signed audio preview limit.
_MAX_RECORDING_BYTES = 60 * 1024 * 1024
logger = logging.getLogger(__name__)


def _unavailable() -> Refusal:
    return Refusal("MOMENT_UNAVAILABLE", "The example for this fragment is unavailable.", 404)


def _first(query):
    rows = _rows(query.limit(1))
    return rows[0] if rows else None


def _scope(database, user: str, arc: str, take_id: str, snippet_id: str):
    from services.ai_voice_clone import available_to
    from services.lounge_clips import _practice_allowed
    from services.take_door import practice_allowed

    owned = owned_chat_moment(database, user, take_id, snippet_id)
    if not owned or str(owned[0]["arc_id"]) != arc or not available_to(user, voxtral=True):
        raise _unavailable()
    from services.ai_page import blocked_clip
    if (not _practice_allowed(user, database) or not practice_allowed(database, take_id)
            or blocked_clip(database, take_id, snippet_id)):
        raise _unavailable()
    take, snippet = owned
    principal = ProcessingAuthorizationService(database).resolve_acquisition_principal(
        str(take.get("owner_principal_id") or ""), user_id=user, recording_id=str(take.get("recording_id") or ""))
    stored = _source_object(database, principal, str(take.get("recording_id") or ""))
    if not stored:
        raise _unavailable()
    start, end = _span(snippet)
    source = {"recording_id": str(take["recording_id"]), "start_ms": start, "end_ms": end,
              "audio_object_id": stored["id"], "audio_sha256": stored["exact_bytes_sha256"]}
    allowed = database.client.rpc("lock_take_fragment_voxtral_v1", {
        "p_owner": user, "p_take": take_id, "p_snippet": snippet_id, "p_source": source,
    }).execute().data
    if not allowed:
        raise _unavailable()
    return take, snippet, source


def _span(snippet) -> tuple[int, int]:
    start, length = snippet.get("start_offset_ms"), snippet.get("duration_ms")
    if type(start) is not int or type(length) is not int or start < 0 or length < 2000:
        raise _unavailable()
    return start, start + length


def _source_object(database, principal: str, recording_id: str):
    if not recording_id:
        return None
    attempt = _first(_table(database, "processing_recording_attempts").select("id")
                     .eq("recording_id", recording_id).eq("acquisition_principal_id", principal))
    if not attempt:
        return None
    return _first(_table(database, "processing_audio_objects")
                    .select("id,storage_provider,bucket,object_key,byte_size,exact_bytes_sha256")
                    .eq("recording_attempt_id", attempt["id"]).eq("acquisition_principal_id", principal)
                    .is_("deleted_at", "null").order("created_at"))



def _reference_sample(database, adapter, source: dict) -> bytes:
    from services.audio_metrics import extract_window_as_wav

    recording_id = source["recording_id"]
    stored = _source_object(database, adapter.coordinates.acquisition_principal_id, recording_id)
    if (not stored or stored["id"] != source["audio_object_id"]
            or stored["exact_bytes_sha256"] != source["audio_sha256"]
            or not 0 < (stored.get("byte_size") or 0) <= _MAX_RECORDING_BYTES):
        raise _unavailable()
    audio = adapter.download_audio(
        storage_provider=stored["storage_provider"], bucket=stored["bucket"], object_key=stored["object_key"],
        idempotency_key=f"voxtral-reference:{recording_id}:{uuid.uuid4()}",
    )
    if hashlib.sha256(audio).hexdigest() != source["audio_sha256"]:
        raise _unavailable()
    start, end = source["start_ms"], source["end_ms"]
    sample = extract_window_as_wav(audio, start_offset_ms=start, duration_ms=min(end - start, 8000))
    if not sample:
        raise _unavailable()
    return sample


def _speech_input(line: str, exercise: dict | None, delivery: dict | None = None) -> str:
    # Recorder transcripts and coach inputs are words, not provider controls.
    clean = re.sub(r"[\[\]]", "", line).strip()
    if delivery is not None:
        pace = delivery.get("pace_ratio", 1.0)
        prefix = "[pace=slow]" if pace < .97 else "[pace=fast]" if pace > 1.03 else ""
        energy = delivery.get("pitch_range_st", 0) + (delivery.get("pitch_shift_st", 0) + delivery.get("gain_db", 0)) / 2
        ending = delivery.get("pitch_end_sign", 0)
        if energy >= .6 or ending > .45:
            prefix += "[emotion=excited]"
        elif energy <= -.6:
            prefix += "[emotion=calm]"
        elif ending < -.45:
            prefix += "[emotion=assertive]"
        boundary = delivery.get("pause_after")
        parts = clean.split()
        if isinstance(boundary, int) and 0 < boundary < len(parts):
            before = " ".join(parts[:boundary]).rstrip(".,;:")
            separator = " " if before.endswith(("?", "!")) else ". "
            clean = before + separator + " ".join(parts[boundary:])
        return prefix + clean
    plan = exercise or {}
    if plan.get("tool") == "sniper":
        pace = {"slower": "slow", "quicker": "fast"}.get(str(plan.get("direction") or ""))
        if pace:
            return f"[pace={pace}]{clean}"
    if plan.get("tool") == "pause" and plan.get("direction") == "add":
        parts = clean.split()
        boundary = plan.get("pause_after")
        if isinstance(boundary, int) and 0 < boundary < len(parts):
            return " ".join(parts[:boundary]).rstrip(".,;:") + ". " + " ".join(parts[boundary:])
    return clean


def _starting_direction(database, practice_id: str, line: str) -> dict | None:
    """Keep the original exercise's exact pause target when it fits this line."""
    from services.ai_voice_store import get_cycle

    cycle = get_cycle(database, practice_id) or {}
    selection = cycle.get("selection") or {}
    phrase = str(selection.get("target_phrase") or "").strip()
    words = line.split()
    if cycle.get("exercise") != "pause" or not phrase:
        return None
    requested = [word.casefold().strip(".,;:!?") for word in phrase.split()]
    recorded = [word.casefold().strip(".,;:!?") for word in words]
    matches = [index for index in range(1, len(words)) if recorded[index:index + len(requested)] == requested]
    if len(matches) == 1:
        return {"tool": "pause", "direction": "add", "pause_after": matches[0]}
    return None


class _FragmentAuthorization(ProcessingAuthorizationService):
    def __init__(self, database, owner: str, practice_id: str, claim_id: str):
        super().__init__(database)
        self._scope = {"p_owner": owner, "p_practice": practice_id, "p_claim": claim_id}

    def _issue_permit_rpc(self, params):
        return self.client.rpc("issue_take_fragment_voxtral_permit_v1", {
            **self._scope, "p_params": dict(params),
        }).execute()


def render(database, take: dict, source: dict, line: str, *, practice_id: str, claim_id: str,
           exercise: dict | None = None, delivery: dict | None = None) -> dict:
    from services.audio_metrics import SAMPLE_RATE, decode_audio_to_pcm

    owner, take_id, recording = str(take["user_id"]), str(take["id"]), source["recording_id"]
    authorization = _FragmentAuthorization(database, owner, practice_id, claim_id)
    if not authorization.enforced or not Config.MISTRAL_API_KEY or not 1 <= len(line) <= 600:
        raise _unavailable()
    principal = authorization.resolve_acquisition_principal(
        str(take.get("owner_principal_id") or ""), user_id=owner, recording_id=recording)
    adapter = AuthorizedProviderAdapter(database, ProviderCoordinates(principal, take_id, recording),
                                        authorization=authorization)
    sample = _reference_sample(database, adapter, source)
    permit = adapter.authorize_operation(
        "feedback_generation", provider="mistral",
        manifest={"content": ["bounded_transcript_sentence", "short_exact_speaker_sample"],
                  "purpose": "practice_examples", "surface": "fragment_voxtral"},
        idempotency_key=f"mistral:fragment_voxtral:{take_id}:{uuid.uuid4()}",
    )
    permit_id = str((permit or {}).get("permit_id") or "") or None
    authorization.record_provider_event(permit_id, "started")
    try:
        with httpx.Client(timeout=18.0, follow_redirects=False) as client:
            response = client.post(
                f"{Config.MISTRAL_BASE_URL}/audio/speech",
                headers={"Authorization": f"Bearer {Config.MISTRAL_API_KEY}"},
                json={"model": MODEL, "input": _speech_input(line, exercise, delivery), "response_format": "mp3",
                      "ref_audio": base64.b64encode(sample).decode("ascii"), "watermarking": True},
            )
            response.raise_for_status()
            audio = response.json()["audio_data"]
        if not isinstance(audio, str) or not 0 < len(audio) <= _MAX_AUDIO_B64:
            raise ValueError("Invalid Voxtral audio size")
        pcm = decode_audio_to_pcm(base64.b64decode(audio, validate=True), max_seconds=21)
        if pcm is None or not SAMPLE_RATE // 2 <= len(pcm) <= SAMPLE_RATE * 20:
            raise ValueError("Invalid Voxtral audio duration")
        media = {"audio": audio, "content_type": "audio/mpeg", "source": SOURCE,
                 "duration_ms": round(len(pcm) * 1000 / SAMPLE_RATE)}
    except Exception as error:
        authorization.record_provider_event(permit_id, "failed", error_code=type(error).__name__)
        raise
    authorization.record_provider_event(permit_id, "completed", metadata={"result_kind": SOURCE})
    return media


def original(database, practice_id: str, *, audio: bool = False):
    row = _first(_table(database, TABLE).select("voxtral_example" + (",voxtral_audio" if audio else ""))
                 .eq("id", practice_id))
    if not row or not isinstance(row.get("voxtral_example"), dict):
        return None
    return {**row["voxtral_example"], **({"audio": row.get("voxtral_audio")} if audio else {})}


def _write(database, owner: str, practice: str | None, claim: str | None,
           state: str, source: dict[str, Any], audio: str | None = None) -> bool:
    value = database.client.rpc("write_take_fragment_voxtral_v1", {
        "p_owner": owner, "p_practice": practice, "p_claim": claim, "p_state": state,
        "p_source": source, "p_audio": audio,
    }).execute().data
    return value is True


def _matches(row: dict, source: dict) -> bool:
    return all(row.get(key) == value for key, value in source.items())


def _start_practice(database, user, arc, take_id, snippet_id, source):
    from services.ai_voice_clip import _start_chat_practice

    def create(row):
        practice_id = database.client.rpc("start_take_fragment_voxtral_practice_v1", {
            "p_row": row, "p_source": source,
        }).execute().data
        if not practice_id:
            raise _unavailable()
        return {"id": practice_id}

    return _start_chat_practice(database, arc, take_id, snippet_id, user, create=create)


def _state(row: dict | None, arc: str, take: str, snippet: str) -> dict:
    if not row or row.get("state") == "failed":
        return {"state": "unavailable"}
    if row["state"] == "pending":
        return {"state": "pending"}
    return {"state": "ready", "duration_ms": row.get("duration_ms"),
            "url": f"/v2/user/lounge/moment/{snippet}/voxtral/{arc}/{take}/audio"}


def _coach_example(database, take_id: str, snippet: dict, source: dict) -> dict | None:
    from services.real_take_reviews import approved_coach_example

    return approved_coach_example(database, take_id, source, snippet)


def _spoken_line(snippet: dict) -> str:
    return " ".join(str(snippet.get("transcript") or snippet.get("transcription_text") or "").split())


def prepare(database, user: str, arc: str, take_id: str, snippet_id: str, *, prefer_approved=False,
            verbatim=False) -> dict:
    take, snippet, source = _scope(database, user, arc, take_id, snippet_id)
    if prefer_approved and not verbatim and (example := _coach_example(database, take_id, snippet, source)):
        return _state({"state": "ready", "duration_ms": example["duration_ms"]}, arc, take_id, snippet_id)
    line = _spoken_line(snippet)
    if not 1 <= len(line) <= 600:
        raise _unavailable()
    practice = (database.get_confident_voice_practice_by_moment(take_id, snippet_id, user)
                or _start_practice(database, user, arc, take_id, snippet_id, source))
    pid = str(practice["id"])
    row = original(database, pid)
    if row and not _matches(row, source):
        raise _unavailable()
    claim = str(uuid.uuid4())
    seed = {**source, "line": line}
    if not (row and row["state"] == "ready") and _write(database, user, pid, claim, "pending", seed):
        media = None
        try:
            direction = _starting_direction(database, pid, line)
            media = render(database, take, source, line, practice_id=pid, claim_id=claim, exercise=direction)
            _scope(database, user, arc, take_id, snippet_id)
        except Exception:
            media = None
            logger.info("fragment Voxtral failed", exc_info=True)
        if media:
            _write(database, user, pid, claim, "ready", {**seed, "duration_ms": media["duration_ms"]}, media["audio"])
        else:
            _write(database, user, pid, claim, "failed", seed)
        row = original(database, pid)
    elif row is None:
        row = original(database, pid)
    if verbatim and row and row.get("line") != line:
        raise _unavailable()
    return _state(row, arc, take_id, snippet_id)


def playback(database, user: str, arc: str, take_id: str, snippet_id: str, *, verbatim=False) -> bytes:
    from services.real_take_reviews import approved_voxtral_example

    take, snippet, source = _scope(database, user, arc, take_id, snippet_id)
    if not verbatim and (example := _coach_example(database, take_id, snippet, source)):
        return base64.b64decode(example["audio"], validate=True)
    practice = database.get_confident_voice_practice_by_moment(take_id, snippet_id, user)
    row = original(database, str(practice["id"]), audio=True) if practice else None
    if not row or row["state"] != "ready" or not _matches(row, source):
        raise _unavailable()
    if verbatim:
        line = _spoken_line(snippet)
        if not line or row.get("line") != line:
            raise _unavailable()
        return base64.b64decode(row["audio"], validate=True)
    correction = approved_voxtral_example(
        database, take_id, str(take["recording_id"]), *_span(snippet), row["claim_id"],
    )
    return base64.b64decode((correction or row)["audio"], validate=True)


def erase_owner_examples(database, user: str) -> None:
    if not _write(database, user, None, None, "erase", {}):
        raise RuntimeError("The speaker's examples could not be removed")
