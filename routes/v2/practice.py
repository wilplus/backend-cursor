"""The speaker's limited chat: moments, Practice and a try (N790, N793).

A try is heard through the speaker's own processing authorization, at most
30 seconds, and is not a Take: it creates no session and does not count
toward the yearly hours (N790 item 11).
"""
from __future__ import annotations

import logging
from hashlib import sha256
from uuid import uuid4

from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from routes.v2.processing_authorization import phase1_provider_route
from services.db import db
from services.rate_limits import llm_limit
from services.refusal import Refusal

logger = logging.getLogger(__name__)

_ROOT = "/practice/takes/<take_id>"


def _refused(error: Refusal):
    return jsonify(error.body), error.status


@v2_bp.route(_ROOT + "/moments", methods=["GET"])
@require_auth
def v2_practice_moments(take_id):
    from services.practice_chat import moments

    if not _is_valid_uuid(take_id):
        return jsonify({"code": "NOT_FOUND"}), 404
    try:
        return jsonify(moments(db, str(request.user_id), take_id)), 200
    except Refusal as error:
        return _refused(error)


@v2_bp.route(_ROOT + "/moments/<moment_id>/practice", methods=["POST"])
@phase1_provider_route
@llm_limit
@require_auth
def v2_practice_moment(take_id, moment_id):
    from services.practice_chat import practice
    from routes.v2.voice_notebook import _adapter
    from services.processing_authorization import ProcessingAuthorizationError

    if not _is_valid_uuid(take_id):
        return jsonify({"code": "NOT_FOUND"}), 404
    try:
        adapter = _adapter(str(request.user_id))
        adapter.authorization.require_current(adapter.coordinates.acquisition_principal_id, operation="recording")
        body = request.get_json(silent=True)
        whole = isinstance(body, dict) and body.get("scope") == "moment"
        return jsonify(practice(db, str(request.user_id), take_id, str(moment_id), whole=whole)), 200
    except Refusal as error:
        return _refused(error)
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code}), error.status


@v2_bp.route(_ROOT + "/moments/<moment_id>/try", methods=["POST"])
@phase1_provider_route
@llm_limit
@require_auth
def v2_practice_try(take_id, moment_id):
    from routes.v2.voice_notebook import _adapter
    from services.chat_voice_attempt import _words
    from services.audio_metrics import decode_audio_to_pcm
    from services.practice_chat import TRY_MAX_MS, try_line, prepare_try
    from services.processing_authorization import ProcessingAuthorizationError
    from services.will_question import QuestionError, hear_answer_transcription

    if not _is_valid_uuid(take_id):
        return jsonify({"code": "NOT_FOUND"}), 404
    upload = request.files.get("audio")
    if upload is None:
        return jsonify({"code": "EMPTY_AUDIO"}), 400
    try:
        duration = int(request.form.get("duration_ms") or 0) or None
    except ValueError:
        duration = None
    if duration is not None and duration > TRY_MAX_MS:
        return jsonify({"code": "TRY_TOO_LONG"}), 413
    user = str(request.user_id)
    try:
        audio = upload.read()
        adapter = _adapter(user)
        adapter.authorization.require_current(adapter.coordinates.acquisition_principal_id, operation="recording")
        pcm = decode_audio_to_pcm(audio, max_seconds=31)
        if pcm is None:
            return jsonify({"code": "INVALID_AUDIO"}), 400
        if len(pcm) > 16000 * 30:
            return jsonify({"code": "TRY_TOO_LONG"}), 413
        turn = request.form.get("turn", "")
        fragment = request.form.get("fragment") or None
        # A transport retry is idempotent within its instruction and scope.
        key = repr((take_id, str(moment_id), turn, fragment)).encode()
        retry = sha256(key + audio).hexdigest()
        prepared = prepare_try(db, user, take_id, str(moment_id), turn, retry, fragment)
        if prepared[2]:
            return jsonify(prepared[2]), 200
        try:
            text, heard_ms, transcript = hear_answer_transcription(
                adapter, audio, user_id=user, take=str(uuid4()),
                filename=upload.filename or "try.webm", duration_ms=duration)
        except QuestionError as error:
            if error.code != "NO_WORDS":
                raise
            # A valid recording without usable words is still a try.
            text, heard_ms, transcript = "", duration, {}
        return jsonify(try_line(
            db, user, take_id, str(moment_id), heard=text, words=_words(transcript.get("words")),
            pcm=pcm, turn=turn, retry=retry, prepared=prepared, duration_ms=heard_ms or duration,
            fragment=fragment,
        )), 200
    except Refusal as error:
        return _refused(error)
    except QuestionError as error:
        return jsonify({"code": error.code}), error.status
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status
    except Exception:
        logger.error("practice try failed", exc_info=True)
        return jsonify({"code": "V2_ERROR"}), 500
