"""The practice loop between a coach and their students.

The student:
  GET  /v2/practice                          what to do now, or role null
  POST /v2/practice/takes                    a recording (multipart ``audio``)

The coach (an email in coach_users, or an admin):
  GET    /v2/coach                           room, link, students
  POST   /v2/coach                           {name, kind}: open the room, or rename it
  GET    /v2/coach/students/<id>             the take that waits, and past ones
  POST   /v2/coach/takes/<id>/answer         {answer, fix_id}
  GET    /v2/coach/prompts                   POST {text}, DELETE /<id>
  GET    /v2/coach/fixes                     POST {title}, GET and DELETE /<id>
  POST   /v2/coach/fixes/<id>/video          {parts}: start sending a video
  PUT    /v2/coach/videos/<id>/parts/<n>     one part, raw bytes
  POST   /v2/coach/videos/<id>/done          all parts are here

Both people's recordings pass the processing-authorization path before
anything is stored.
"""
import functools
import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from services import coach_practice, coach_takes
from services.coach_practice import PracticeError, not_found
from services.db import db
from services.membership import refusal
from services.processing_authorization import (
    ProcessingAuthorizationError,
    ProcessingAuthorizationService,
)
from services.project_repository import ProjectOwnershipError, ProjectRepository
from services.rate_limits import limiter
from utils.ids import is_uuid

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 25 * 1024 * 1024
#: The person asked to leave, or took the consent for recordings back.
_GONE = ("PROCESSING_SERVICE_BLOCKED", "PROCESSING_RECORDING_WITHDRAWN")


def _me() -> str:
    return str(getattr(request, "user_id", "") or "")


def _payload() -> dict:
    return getattr(request, "token_payload", None) or {}


def _body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _answers(view):
    """The service's refusals as JSON; anything else is logged and a 500."""
    @functools.wraps(view)
    def run(*args, **kwargs):
        try:
            if any(not is_uuid(value) for name, value in kwargs.items() if name.endswith("_id")):
                raise not_found()
            return view(*args, **kwargs)
        except PracticeError as error:
            return jsonify({"code": error.code, "error": str(error)}), error.status
        except ProjectOwnershipError:
            return jsonify({"code": "OWNER_REQUIRED", "error": "A verified owner is required."}), 403
        except ProcessingAuthorizationError as error:
            return jsonify({"code": error.code, "error": error.message}), error.status
        except Exception as error:
            logger.error("practice %s failed: %s", view.__name__, error, exc_info=True)
            sentry_sdk.capture_exception(error)
            return jsonify({"code": "V2_ERROR", "error": "Something went wrong."}), 500
    return run


def _require_recording(user_id: str) -> None:
    """The receipt is kept against the account's owner, not the user id."""
    service = ProcessingAuthorizationService(db)
    owner = ProjectRepository(db).owner_for_user(user_id)
    principal = service.resolve_acquisition_principal(owner.id, user_id=user_id)
    service.require_current(principal, operation="recording")


def _has_left(student_id: str) -> bool:
    try:
        _require_recording(student_id)
    except ProcessingAuthorizationError as error:
        return error.code in _GONE
    return False


def _coach_role() -> bool:
    from routes.admin import is_admin, is_coach
    return is_coach(_me()) or is_admin(_me())


def coach_only(view):
    @functools.wraps(view)
    @require_auth
    def run(*args, **kwargs):
        if not _coach_role():
            return jsonify({"code": "COACH_ONLY", "error": "This page is for coaches."}), 403
        return _answers(view)(*args, **kwargs)
    return run


# ── The student ────────────────────────────────────────────────────────────

def _is_teaching() -> bool:
    """A coach, or an admin who opened a room to try it."""
    from routes.admin import is_admin, is_coach
    if is_coach(_me()):
        return True
    return is_admin(_me()) and coach_practice.room(db, _me()) is not None


@v2_bp.route("/practice", methods=["GET"])
@require_auth
@_answers
def practice_now():
    if _is_teaching():
        return jsonify({"role": "coach"})
    coach = coach_takes.coach_of(db, _me())
    if coach is None:
        return jsonify({"role": None})
    return jsonify(coach_takes.student_view(db, coach, _me()))


def _audio():
    upload = request.files.get("audio")
    body = upload.read(MAX_AUDIO_BYTES + 1) if upload else b""
    if not body or len(body) > MAX_AUDIO_BYTES:
        raise PracticeError("INVALID_INPUT", "The recording is empty or too large.")
    return body, upload.mimetype or "audio/webm"


@v2_bp.route("/practice/takes", methods=["POST"])
@limiter.limit("60 per hour", scope="practice_takes")
@require_auth
@_answers
def practice_record():
    refused = refusal(db, _me())
    if refused is not None:
        return jsonify(refused[0]), refused[1]
    coach = coach_takes.coach_of(db, _me())
    if coach is None:
        raise not_found()
    _require_recording(_me())
    audio, content_type = _audio()
    prompt_id = request.form.get("prompt_id")
    view = coach_takes.add_take(db, coach, _me(), audio, content_type,
                                prompt_id if is_uuid(prompt_id) else None)
    return jsonify(view), 201


# ── The coach ──────────────────────────────────────────────────────────────

@v2_bp.route("/coach", methods=["GET"])
@coach_only
def coach_home():
    from services.chat_links import my_link, name_of
    room = coach_practice.room(db, _me())
    if room is None:
        kinds = [{"id": s["id"], "name": s["name"]} for s in coach_practice.starters()]
        return jsonify({"open": False, "name": name_of(_payload()), "kinds": kinds})
    link = my_link(db, _me(), _payload(), name=room["name"])
    return jsonify({"open": True, "name": room["name"], "path": link["path"],
                    "students": coach_takes.coach_students(db, _me())})


@v2_bp.route("/coach", methods=["POST"])
@coach_only
def coach_open():
    body = _body()
    email = str(_payload().get("email") or "")
    room = coach_practice.open_room(db, _me(), email, body.get("name"), body.get("kind"))
    return jsonify({"open": True, "name": room["name"]})


@v2_bp.route("/coach/students/<student_id>", methods=["GET"])
@coach_only
def coach_one_student(student_id):
    view = coach_takes.coach_student(db, _me(), student_id)
    if _has_left(student_id):
        view = {**view, "waiting": None, "rounds": []}
    return jsonify(view)


@v2_bp.route("/coach/takes/<take_id>/answer", methods=["POST"])
@coach_only
def coach_answer(take_id):
    body = _body()
    fix_id = body.get("fix_id")
    return jsonify(coach_takes.answer_take(db, _me(), take_id, body.get("answer"),
                                           fix_id if is_uuid(fix_id) else None))


@v2_bp.route("/coach/prompts", methods=["GET", "POST"])
@coach_only
def coach_prompts():
    if request.method == "POST":
        return jsonify({"prompts": coach_practice.add_prompt(db, _me(), _body().get("text"))}), 201
    return jsonify({"prompts": coach_practice.prompts(db, _me())})


@v2_bp.route("/coach/prompts/<prompt_id>", methods=["DELETE"])
@coach_only
def coach_remove_prompt(prompt_id):
    return jsonify({"prompts": coach_practice.remove_prompt(db, _me(), prompt_id)})


@v2_bp.route("/coach/fixes", methods=["GET", "POST"])
@coach_only
def coach_fixes():
    if request.method == "POST":
        return jsonify(coach_practice.add_fix(db, _me(), _body().get("title"))), 201
    return jsonify({"fixes": coach_practice.fixes(db, _me())})


@v2_bp.route("/coach/fixes/<fix_id>", methods=["GET", "DELETE"])
@coach_only
def coach_one_fix(fix_id):
    if request.method == "DELETE":
        coach_practice.remove_fix(db, _me(), fix_id)
        return jsonify({"ok": True})
    return jsonify(coach_practice.fix(db, _me(), fix_id))


@v2_bp.route("/coach/fixes/<fix_id>/video", methods=["POST"])
@coach_only
def coach_begin_video(fix_id):
    _require_recording(_me())
    return jsonify(coach_practice.begin_video(db, _me(), fix_id, _body().get("parts"))), 201


@v2_bp.route("/coach/videos/<video_id>/parts/<int:number>", methods=["PUT"])
@coach_only
def coach_video_part(video_id, number):
    body = request.get_data(cache=False)
    coach_practice.store_part(db, _me(), video_id, number, body)
    return jsonify({"ok": True})


@v2_bp.route("/coach/videos/<video_id>/done", methods=["POST"])
@coach_only
def coach_video_done(video_id):
    return jsonify(coach_practice.finish_video(db, _me(), video_id))
