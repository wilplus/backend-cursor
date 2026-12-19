"""Admin routes (v2). is_admin / require_admin used by v2_routes."""
from flask import Blueprint, request, jsonify
from services.db import db
import logging
import threading
import time

logger = logging.getLogger(__name__)
admin_bp = Blueprint("admin", __name__)

# A role answer is remembered for a minute per worker (founder 2026-10-14:
# every admin and coach request asked the database again). Removing someone
# from admin_users or coach_users therefore takes up to ROLE_TTL_S to bite on
# a worker that answered yes just before. A failed lookup is never kept. The
# entry is tied to the client object it was read with, so a rebuilt client
# (or a test's stand-in) always asks afresh.
ROLE_TTL_S = 60.0
ROLE_RETRY_PAUSE_S = 0.2
_role_cache: dict[tuple[str, str], tuple[float, int, bool]] = {}
_role_lock = threading.Lock()


def _role_lookup(table: str, email: str) -> bool:
    key = (table, email.strip().lower())
    client = db.client
    now = time.monotonic()
    with _role_lock:
        hit = _role_cache.get(key)
    if hit and hit[1] == id(client) and now - hit[0] < ROLE_TTL_S:
        return hit[2]
    try:
        answer = _read_role(client, table, email)
    except Exception:
        # A database blip must not lock out a real coach or admin: try once
        # more, then fall back on the last stored answer (never invent a yes).
        time.sleep(ROLE_RETRY_PAUSE_S)
        try:
            answer = _read_role(client, table, email)
        except Exception:
            if hit:
                logger.warning("Role lookup failed twice; using earlier answer for %s", table)
                return hit[2]
            raise
    with _role_lock:
        _role_cache[key] = (now, id(client), answer)
    return answer


def _read_role(client, table: str, email: str) -> bool:
    result = (
        client.table(table)
        .select("id")
        .eq("email", email)
        .eq("is_active", True)
        .execute()
    )
    return len(result.data) > 0


def is_admin(user_id: str) -> bool:
    """Check if user is an admin by email from token payload."""
    try:
        token_payload = getattr(request, "token_payload", None)
        if not token_payload:
            return False
        user_email = token_payload.get("email")
        if not user_email:
            return False
        return _role_lookup("admin_users", user_email)
    except Exception as e:
        logger.error(f"Error checking admin status: {str(e)}")
        return False


def require_admin(f):
    """Decorator to require admin authentication."""
    from functools import wraps
    from auth import require_auth as base_require_auth

    @wraps(f)
    @base_require_auth
    def decorated_function(*args, **kwargs):
        if not is_admin(request.user_id):
            return jsonify({"code": "FORBIDDEN", "error": "Admin access required"}), 403
        return f(*args, **kwargs)

    return decorated_function


def is_coach(user_id: str) -> bool:
    """Check if the caller is an allowlisted willab coach by token email.

    Mirrors is_admin (BE pre-flight B.5.2 decision: coach authz is an
    ALLOWLIST table, not a Supabase JWT `role` claim). Service-role read of
    coach_users; the FE `is_coach` flag is never the gate. user_id is accepted
    for signature parity with is_admin but, like is_admin, the lookup keys on
    the token email.
    """
    try:
        token_payload = getattr(request, "token_payload", None)
        if not token_payload:
            return False
        user_email = token_payload.get("email")
        if not user_email:
            return False
        return _role_lookup("coach_users", user_email)
    except Exception as e:
        logger.error(f"Error checking coach status: {str(e)}")
        return False




# ── The founder and the research role (founder 2026-09-30; ML-4, ML-6) ────





