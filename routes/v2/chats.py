"""Join links and membership. N832.

  GET  /v2/chats/link
  POST /v2/chats/link
  GET  /v2/chats/join/<token>
  POST /v2/chats/join/<token>
  GET  /v2/me/access
"""
import logging

import sentry_sdk
from flask import jsonify, request

from auth import require_auth
from routes.v2.blueprint import v2_bp
from services.db import db
from services.rate_limits import client_ip, limiter

logger = logging.getLogger(__name__)


def _run(label: str, work):
    from services.chat_links import ChatsError
    try:
        result = work()
    except ChatsError as e:
        return jsonify({"code": e.code, "error": str(e)}), e.status
    except Exception as e:
        logger.error("chats %s failed: %s", label, e, exc_info=True)
        sentry_sdk.capture_exception(e)
        return jsonify({"code": "V2_ERROR", "error": "Failed to reach the chats"}), 500
    return jsonify(result), 200


@v2_bp.route("/chats/link", methods=["GET"])
@require_auth
def v2_chats_my_link():
    from services.chat_links import my_link
    payload = getattr(request, "token_payload", None)
    return _run("link", lambda: my_link(db, str(request.user_id), payload))


@v2_bp.route("/chats/link", methods=["POST"])
@limiter.limit("10 per hour", scope="chats_link_renew")
@require_auth
def v2_chats_renew_link():
    from services.chat_links import renew
    payload = getattr(request, "token_payload", None)
    return _run("renew", lambda: renew(db, str(request.user_id), payload))


@v2_bp.route("/chats/join/<token>", methods=["GET"])
@limiter.limit("60 per hour", key_func=client_ip, scope="chats_join_preview")
def v2_chats_join_preview(token):
    from services.chat_links import preview
    return _run("preview", lambda: preview(db, token))


@v2_bp.route("/chats/join/<token>", methods=["POST"])
@limiter.limit("30 per hour", scope="chats_join")
@require_auth
def v2_chats_join(token):
    from services.chat_links import join
    payload = getattr(request, "token_payload", None)
    return _run("join", lambda: join(db, str(request.user_id), token, payload))


@v2_bp.route("/me/access", methods=["GET"])
@require_auth
def v2_me_access():
    from services.membership import status
    return _run("access", lambda: status(db, str(request.user_id)))
