"""Voice chat API. Every call needs a signed-in student."""

from __future__ import annotations

import json
import logging
import time

from flask import Response, jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from services import voice_practice
from services.db import db
from services.processing_authorization import (
    ProcessingAuthorizationError,
    ProcessingAuthorizationService,
)
from services.project_repository import ProjectOwnershipError, ProjectRepository
from voice.content import consent, ui_copy
from voice.settings import load

MAX_AUDIO_BYTES = 25 * 1024 * 1024
logger = logging.getLogger(__name__)


def _user_id() -> str:
    return str(getattr(request, "user_id", "") or "")


def _email() -> str:
    payload = getattr(request, "token_payload", None) or {}
    return str(payload.get("email") or "").lower()


def _drafts() -> bool:
    """Draft words are shown to the allowlist only, so the founder can read them in place."""
    return voice_practice.email_allowed(_email())


def _gate():
    if not voice_practice.can_use(_email()):
        return jsonify(
            {"code": "NOT_ON_ALLOWLIST", "copy": ui_copy()["not_on_allowlist"]}
        ), 403
    return None


def _authorize(user_id: str):
    service = ProcessingAuthorizationService(db)
    try:
        # The receipt is stored against the account owner, not the user id.
        # Passing the user id made an authorized speaker look withdrawn.
        owner = ProjectRepository(db).owner_for_user(user_id)
        principal = service.resolve_acquisition_principal(owner.id, user_id=user_id)
        service.require_current(principal, operation="recording")
    except ProjectOwnershipError:
        return jsonify({"code": "OWNER_REQUIRED", "error": "A verified owner is required."}), 403
    except ProcessingAuthorizationError as exc:
        return jsonify({"code": exc.code, "error": exc.message}), exc.status
    return None


@v2_bp.route("/voice/pilot", methods=["GET"])
@require_auth
def voice_pilot():
    return jsonify({"pilot": voice_practice.can_use(_email())})


@v2_bp.route("/voice/session", methods=["POST"])
@require_auth
def voice_session_start():
    blocked = _gate()
    if blocked:
        return blocked
    body = request.get_json(silent=True) or {}
    return jsonify(
        voice_practice.open_session(
            _user_id(),
            drafts=_drafts(),
            session_id=str(body.get("session_id") or "") or None,
            new=bool(body.get("new")),
        )
    )


@v2_bp.route("/voice/chats", methods=["GET"])
@require_auth
def voice_chats():
    blocked = _gate()
    if blocked:
        return blocked
    return jsonify({"chats": voice_practice.chats(_user_id(), drafts=_drafts())})


@v2_bp.route("/voice/chats/<session_id>", methods=["GET"])
@require_auth
def voice_chat_thread(session_id: str):
    blocked = _gate()
    if blocked:
        return blocked
    turns = voice_practice.thread(_user_id(), session_id, drafts=_drafts())
    if turns is None:
        return jsonify({"code": "NOT_FOUND"}), 404
    return jsonify({"session_id": session_id, "turns": turns})


@v2_bp.route("/voice/consent", methods=["POST"])
@require_auth
def voice_consent():
    blocked = _gate()
    if blocked:
        return blocked
    body = request.get_json(silent=True) or {}
    if not body.get("recording") or not body.get("voice_clone"):
        return jsonify({"code": "CONSENT_REQUIRED", "consent": consent()}), 400
    voice_practice.save_consent(_user_id())
    voice_practice.speaker_ref(_user_id())
    return jsonify({"ok": True, "version": consent()["version"]})


def _recording_refusal(user_id: str):
    blocked = _gate() or _authorize(user_id)
    if blocked:
        return blocked
    if not voice_practice.has_consent(user_id):
        return jsonify({"code": "CONSENT_REQUIRED"}), 403
    running = voice_practice.running_job_id(user_id)
    if running:
        # The chat follows this job. A bare refusal left the screen on
        # "Making your clip" with no way to see the clip or the failure.
        return jsonify({"code": "JOB_RUNNING", "job_id": running}), 429
    if voice_practice.turns_today(user_id) >= voice_practice.daily_cap():
        return jsonify({"code": "DAILY_CAP"}), 429
    if voice_practice.turns_this_minute(user_id) >= voice_practice.minute_cap():
        return jsonify({"code": "RATE_CAP"}), 429
    return None


def _audio_bytes():
    upload = request.files.get("audio")
    if upload is None:
        return None, (jsonify({"code": "INVALID_INPUT"}), 400)
    audio = upload.read(MAX_AUDIO_BYTES + 1)
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        return None, (jsonify({"code": "INVALID_INPUT"}), 400)
    return (audio, upload.mimetype or "application/octet-stream"), None


@v2_bp.route("/voice/recordings", methods=["POST"])
@require_auth
def voice_store_recording():
    blocked = _recording_refusal(_user_id())
    if blocked:
        return blocked
    audio, error = _audio_bytes()
    if error:
        return error
    kind = request.form.get("kind") or "first"
    saved = voice_practice.store_recording(
        _user_id(),
        audio[0],
        audio[1],
        kind,
        request.form.get("session_id"),
        request.form.get("sentence_id"),
    )
    return jsonify(saved), 201


@v2_bp.route("/voice/jobs/<job_id>", methods=["GET"])
@require_auth
def voice_job(job_id: str):
    job = voice_practice.read_job(_user_id(), job_id)
    if job is None:
        return jsonify({"code": "NOT_FOUND"}), 404
    if job.get("status") == "done":
        job = {**job, "result_json": _done(job_id, job, _drafts())}
    return jsonify(job)


def _done(job_id: str, job: dict, drafts: bool) -> dict:
    """A finished job, with the coach's words and the two clips to play."""
    result = dict(job.get("result_json") or {})
    if result.get("clip_path"):
        result["clip_url"] = f"/api/v2/voice/jobs/{job_id}/clip"
        result["take_url"] = f"/api/v2/voice/jobs/{job_id}/take"
        result["coach"] = voice_practice.coach_line(result, drafts)
    return result


@v2_bp.route("/voice/jobs/<job_id>/events", methods=["GET"])
@require_auth
def voice_job_events(job_id: str):
    user_id = _user_id()
    drafts = _drafts()
    limit = int(load()["limits"]["sse_seconds"])

    def stream():
        started = time.time()
        last = None
        while time.time() - started < limit:
            job = voice_practice.read_job(user_id, job_id)
            if job is None:
                yield 'event: failed\ndata: {"code":"NOT_FOUND"}\n\n'
                return
            payload = json.dumps(
                {"progress": job.get("progress_json") or [], "status": job["status"]}
            )
            if payload != last:
                yield f"event: progress\ndata: {payload}\n\n"
                last = payload
            if job["status"] == "done":
                done = json.dumps(_done(job_id, job, drafts))
                yield f"event: done\ndata: {done}\n\n"
                return
            if job["status"] == "failed":
                failed = json.dumps({"code": job.get("error")})
                yield f"event: failed\ndata: {failed}\n\n"
                return
            time.sleep(1)

    return Response(stream(), mimetype="text/event-stream")


@v2_bp.route("/voice/jobs/<job_id>/clip", methods=["GET"])
@require_auth
def voice_job_clip(job_id: str):
    blocked = _gate()
    if blocked:
        return blocked
    job = voice_practice.read_job(_user_id(), job_id)
    if job is None or job.get("status") != "done":
        return jsonify({"code": "NOT_FOUND"}), 404
    result = job.get("result_json") or {}
    clip_path = result.get("clip_path")
    if not clip_path:
        return jsonify({"code": "NOT_FOUND"}), 404
    from services.lab_audio_storage import get_exact_storage_object_bytes, storage_provider, target_bucket

    audio = get_exact_storage_object_bytes(
        clip_path,
        bucket=result.get("clip_bucket") or target_bucket(),
        storage_provider=storage_provider(),
    )
    return Response(audio, mimetype="audio/mpeg")


@v2_bp.route("/voice/jobs/<job_id>/take", methods=["GET"])
@require_auth
def voice_job_take(job_id: str):
    blocked = _gate()
    if blocked:
        return blocked
    job = voice_practice.read_job(_user_id(), job_id)
    if job is None or job.get("status") != "done":
        return jsonify({"code": "NOT_FOUND"}), 404
    recording = (
        db.client.table("voice_recordings")
        .select("path,bucket")
        .eq("id", job.get("recording_id"))
        .eq("user_id", _user_id())
        .execute()
    )
    if not recording.data:
        return jsonify({"code": "NOT_FOUND"}), 404
    from services.lab_audio_storage import get_exact_storage_object_bytes, storage_provider

    row = recording.data[0]
    audio = get_exact_storage_object_bytes(
        row["path"],
        bucket=row["bucket"],
        storage_provider=storage_provider(),
    )
    from voice.measure.clean import wav_bytes

    try:
        audio = wav_bytes(audio)
    except Exception:
        logger.exception("voice take could not be played as wav")
        return Response(audio, mimetype=_take_type(audio))
    return Response(audio, mimetype="audio/wav")


def _take_type(audio: bytes) -> str:
    if audio[:4] == b"RIFF":
        return "audio/wav"
    if audio[4:8] == b"ftyp":
        return "audio/mp4"
    return "audio/webm"
