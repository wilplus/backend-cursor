"""The chat reply. N832: the model stays wired and is off.

Every typed message gets one reply. Nothing is sent to a provider.
"""
from flask import jsonify, request

from auth import optional_auth
from routes.v2.blueprint import v2_bp
from routes.v2.processing_authorization import phase1_provider_route
from services.rate_limits import llm_limit

REPLY = "You can record, and you get a trembling result."
# Mistral stays wired and off (N832). The chat never calls this.
MODEL_ON = False


def _model_reply(question: str) -> str | None:
    if not MODEL_ON:
        return None
    from config import Config
    from services.llm_client import build_openai_client

    client = build_openai_client(
        Config.MISTRAL_API_KEY,
        timeout=20.0,
        max_retries=0,
        base_url=Config.MISTRAL_BASE_URL,
    )
    if client is None or not question:
        return None
    return None


def _question():
    if "multipart/form-data" in (request.content_type or "").lower():
        return (request.form.get("question") or "").strip()
    body = request.get_json(silent=True) or {}
    question = body.get("question")
    return question.strip() if isinstance(question, str) else ""


@v2_bp.route("/chat/query", methods=["POST"])
@phase1_provider_route
@llm_limit
@optional_auth
def v2_chat_query():
    question = _question()
    if not question:
        return jsonify({
            "code": "INVALID_INPUT",
            "error": "question must be a non-empty string",
        }), 400
    # Mistral stays wired and off. The reply below is the only answer.
    _model_reply(question)
    return jsonify({
        "answer": REPLY,
        "bubbles": [REPLY],
        "show_record_ui": True,
        "suggested_action": None,
        "suggested_actions": [],
        "terminal": True,
        "outcome": "reply",
        "retryable": False,
        "timeout": False,
        "failure": None,
    }), 200
