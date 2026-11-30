"""Play the short example from an exact, authorized appraisal reply (N730)."""
from __future__ import annotations

import base64
from collections.abc import Generator, Iterator
import json
import re
import uuid

import httpx

from config import Config
from services.authorized_provider import AuthorizedProviderAdapter, ProviderCoordinates
from services.coach_wording import proposal
from services.refusal import Refusal

META = "appraisal_audio"
MODEL = "voxtral-mini-tts-3-0"
_TAG = re.compile(r"\[[^\]\n]+\]")
_EMOTIONS = {"assertive", "calm", "confident", "determined", "excited", "happy", "warm"}
_PACES = {"slow", "moderate", "fast"}
_MAX_AUDIO_BYTES = 2_000_000


def _voice(language: str) -> str:
    return {"en": Config.VOXTRAL_APPRAISAL_VOICE_EN,
            "pl": Config.VOXTRAL_APPRAISAL_VOICE_PL}.get(language, "")


def _style(direction: str) -> dict:
    # Provider-supported cues stay internal.
    tags = dict(re.findall(r"\[(emotion|pace)=([a-z-]+)\]", direction))
    return {key: value for key, value in tags.items()
            if value in (_EMOTIONS if key == "emotion" else _PACES)}


def offer(value, language: str, *, source: dict | None = None) -> dict | None:
    if not (wording := proposal(value)):
        return None
    words = _TAG.sub("", wording["words"]).strip()
    if not words:
        return None
    style = _style(wording.get("delivery", ""))
    result = {"words": words, "language": language, "playable": bool(Config.MISTRAL_API_KEY and _voice(language)),
              "style": style}
    if source:
        result["source"] = {key: source[key] for key in ("arc_id", "take_session_id", "snippet_id")}
    return result


def with_words(answer: str, sample: dict | None, language: str) -> str:
    words = (sample or {}).get("words")
    if not words:
        return answer
    if words.casefold() not in answer.casefold():
        answer = f"{answer}\n\n{words}"
    if language == "pl":
        return answer if "swoimi słowami" in answer.casefold() or "własnymi słowami" in answer.casefold() else (
            f"{answer}\n\nSpróbuj teraz powiedzieć to własnymi słowami."
        )
    return answer if "own words" in answer.casefold() else f"{answer}\n\nNow try it in your own words."


def _fallback(language: str) -> tuple[str, str]:
    if language == "pl":
        return "Zacznij od jednej myśli, którą chcesz przekazać w tej chwili.", "Zacznę od tego, co tutaj najważniejsze."
    return "Start with the one point you want them to hear in that moment.", "I’ll start with what matters most here."


def grounded_reply(answer: str, sample: dict, language: str, statements: list[str], *,
                   surface: str, user: str | None, source: dict | None) -> tuple[str, dict]:
    from services.llm import chat_complete
    from services.llm_config import SPEC_APPRAISAL_GROUNDING
    from services.prompts.coaching_evidence import APPRAISAL_GROUNDING

    evidence = {"speaker_statements": [line[:1200] for line in statements[-6:]],
                "draft_answer": answer, "draft_words": sample["words"]}
    coordinates = source or {}
    result = chat_complete(
        spec=SPEC_APPRAISAL_GROUNDING, surface=surface, user_id=user,
        arc_id=coordinates.get("arc_id"), session_id=coordinates.get("take_session_id"),
        system=APPRAISAL_GROUNDING, user=json.dumps(evidence, ensure_ascii=False),
    )
    try:
        review = json.loads(getattr(result, "text", "") or "{}")
    except (TypeError, ValueError):
        review = {}
    fallback_answer, fallback_words = _fallback(language)
    if not isinstance(review, dict) or review.get("answer_supported") is not True:
        answer = fallback_answer
    if not isinstance(review, dict) or review.get("words_supported") is not True:
        sample = {**sample, "words": fallback_words}
    return answer, sample


def prepare_reply(answer: str, wording, language: str, statements: list[str], *,
                  surface: str, user: str | None, source: dict | None,
                  scope: dict | None = None) -> tuple[str, dict | None]:
    sample = offer(wording, language, source=source)
    if sample and answer:
        answer, sample = grounded_reply(answer, sample, language, statements, surface=surface,
                                       user=user, source=source or scope)
    else:
        answer, words = _fallback(language)
        sample = offer({"words": words}, language, source=source)
    return with_words(answer, sample, language), sample


def _coordinates(database, adapter: AuthorizedProviderAdapter, user: str, meta: dict,
                 sample: dict) -> ProviderCoordinates:
    from services.lounge_clips import owned_chat_moment
    from services.project_deletion import ProjectDeletionService

    principal = adapter.coordinates.acquisition_principal_id
    project = meta.get("arc_id")
    if project:
        visibility = ProjectDeletionService(database)
        if (str(database.get_project_owner_principal(project)) != principal
                or visibility.erased_projects([project]) or visibility.archived_projects([project])):
            raise Refusal("NOT_FOUND", "The example is unavailable.", 404)
    source = sample.get("source")
    if not source:
        return adapter.coordinates
    owned = owned_chat_moment(database, user, source["take_session_id"], source["snippet_id"])
    if not owned or str(owned[0].get("arc_id")) != source["arc_id"] or (project and source["arc_id"] != project):
        raise Refusal("NOT_FOUND", "The example is unavailable.", 404)
    take, clip = owned
    recording = clip.get("recording_id") or take.get("recording_id")
    return ProviderCoordinates(principal, source["take_session_id"], str(recording) if recording else None)


def _chunks(lines: Iterator[str]) -> Iterator[bytes]:
    total = 0
    for line in lines:
        if not line.startswith("data:"):
            continue
        event = json.loads(line[5:])
        data = event.get("data", event)
        kind = event.get("event") or data.get("type")
        if kind == "speech.audio.done" and total:
            return
        if kind != "speech.audio.delta":
            continue
        chunk = base64.b64decode(data["audio_data"], validate=True)
        total += len(chunk)
        if total > _MAX_AUDIO_BYTES:
            raise ValueError("Voxtral example exceeded the audio limit")
        if chunk:
            yield chunk
    raise ValueError("Voxtral example did not complete")


def stream(database, owner: str, reply: str, *, adapter: AuthorizedProviderAdapter | None) -> Generator[bytes, None, None]:
    from services.chat_practice import _signed_bot_metadata

    row = database.get_lounge_message_by_client_id(owner, reply) or {}
    meta = _signed_bot_metadata(row, owner)
    sample = meta.get(META)
    if not adapter or not isinstance(sample, dict) or not sample.get("words") or sample.get("playable") is not True:
        raise Refusal("NOT_FOUND", "The example is unavailable.", 404)
    voice = _voice(sample["language"])
    if not Config.MISTRAL_API_KEY or not voice:
        raise Refusal("AI_VOICE_UNAVAILABLE", "The example is unavailable.", 503)
    coordinates = _coordinates(database, adapter, owner, meta, sample)
    authorization = adapter.authorization
    permit = AuthorizedProviderAdapter(database, coordinates, authorization=authorization).authorize_operation(
        "feedback_generation", provider="mistral",
        manifest={"content": ["bounded_example_sentence", "delivery_tags"],
                  "purpose": "practice_examples", "surface": "appraisal_audio"},
        idempotency_key=f"mistral:appraisal_audio:{reply}:{uuid.uuid4()}",
    )
    permit_id = str((permit or {}).get("permit_id") or "") or None
    authorization.record_provider_event(permit_id, "started")
    # Voxtral documents these tags for English. Polish uses natural reading
    # until the tags have been tested for that language.
    style = sample["style"] if sample["language"] == "en" else {}
    tags = "".join(f"[{key}={value}]" for key, value in style.items())
    try:
        with httpx.stream("POST", f"{Config.MISTRAL_BASE_URL}/audio/speech",
                          headers={"Authorization": f"Bearer {Config.MISTRAL_API_KEY}", "Accept": "text/event-stream"},
                          json={"model": MODEL, "input": tags + sample["words"], "voice_id": voice,
                                "response_format": "mp3", "stream": True}, timeout=8.0) as response:
            response.raise_for_status()
            yield from _chunks(response.iter_lines())
    except (Exception, GeneratorExit) as error:
        authorization.record_provider_event(permit_id, "failed", error_code=type(error).__name__)
        raise
    authorization.record_provider_event(permit_id, "completed", metadata={"result_kind": "appraisal_audio"})
