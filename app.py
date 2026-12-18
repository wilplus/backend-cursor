from flask import Flask, jsonify, send_from_directory, request
from flask_cors import CORS
import os
from werkzeug.exceptions import RequestEntityTooLarge
import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration
from config import Config

config = Config()

# ROOT LOGGING — FIRST, before anything that logs (founder 2026-08-12:
# "a recording went through and no timer fired!").
#
# Under gunicorn the root logger has NO handler, so every `logger.info(...)`
# in this process fell through to logging.lastResort (WARNING) and was
# discarded — the pipeline timers, the auto-send result, the intervention
# funnel, all of it. This has to run before the boot checks below, because
# those log too and they are the first thing anyone reads in a Railway boot
# log. See services/logging_setup.py.
from services.logging_setup import configure_logging  # noqa: E402

configure_logging()

# Initialize Sentry.
#
# traces_sample_rate was 1.0 — a performance transaction for EVERY request,
# including the health checks Railway polls continuously. That burns the
# quota on noise, and a burned quota means no ERROR visibility on the live
# loop when it matters. Sampling is env-tunable (SENTRY_TRACES_SAMPLE_RATE)
# and defaults to 5% in production / 0 elsewhere; error capture is
# unaffected — it is not sampled.
if config.SENTRY_DSN:
    sentry_sdk.init(
        dsn=config.SENTRY_DSN,
        integrations=[FlaskIntegration()],
        traces_sample_rate=config.SENTRY_TRACES_SAMPLE_RATE,
        profiles_sample_rate=config.SENTRY_PROFILES_SAMPLE_RATE,
        environment=config.ENV,
        release=config.RELEASE_SHA or None,
        # Never let Sentry itself become the leak this sweep is closing:
        # no request bodies, no headers, no user PII in the event payload.
        send_default_pii=False,
        max_request_body_size="never",
        # sentry-sdk 2.61 stopped cutting long strings; an exception message
        # can carry a speaker's words, so keep the 1024 cut 2.19 had.
        max_value_length=1024,
    )

# Secret configuration audit (P2 ops sweep 2026-08-03). Runs before the
# app is built: in production and staging a placeholder credential, a
# truncated key, a staging box pointed at the production database or a
# live Stripe key raise here and the deploy rolls back to the last good
# release. In development it only logs. Never prints a secret VALUE.
from services.secrets import enforce_at_boot  # noqa: E402

enforce_at_boot()

# Provenance boot check (SPEC-immutable-provenance §5, founder decision
# 2026-08-10): hash the live detector definitions against detector_version.
# A mismatch logs CRITICAL and marks new rows suspect — it NEVER stops the
# boot (LIVE LOOP). Never raises; the worker is covered lazily on first write.
from services.provenance_check import check_at_boot  # noqa: E402

check_at_boot()

# Which snippet table this process resolved, and whether it can read it.
# Logs the name unconditionally so a cutover is VISIBLE, and CRITICAL if the
# table is unreachable — snippet writers swallow their exceptions, so without
# this a wrong name is a silent, total write failure (incident 2026-08-10).
# Never raises; an unreachable table is a reason to shout, not to refuse boot.
from services.snippet_tables import check_at_boot as snippets_check  # noqa: E402

snippets_check()

app = Flask(__name__)
# Global request cap: must allow both recording uploads and larger admin reference video uploads.
app.config["MAX_CONTENT_LENGTH"] = max(
    int(getattr(config, "MAX_AUDIO_SIZE_MB", 25)),
    int(getattr(config, "MAX_REFERENCE_VIDEO_SIZE_MB", 500)),
) * 1024 * 1024
# Explicit headers so browser uploads from Next admin (Bearer + multipart) pass
# preflight. Accept + X-Requested-With added 2026-07-15: big deck uploads
# (>~4.5MB) bypass the Vercel BFF body cap and hit
# POST /v2/lab/presentation/extract DIRECTLY from the browser — the fetch
# sends those two headers, and a preflight fails on ANY unlisted header even
# when the origin matches. X-Willab-Guest-Owner added 2026-10-08: with
# PLF1_PROCESSING_AUTHORIZATION_MODE=enforce the core gate covers /v2/lab/,
# so a guest's direct deck upload must carry its owner token or it is refused.
CORS(
    app,
    origins=config.CORS_ORIGINS,
    supports_credentials=True,
    allow_headers=["Authorization", "Content-Type", "X-Internal-Secret",
                   "Accept", "X-Requested-With", "X-Dev-Key",
                   "X-Willab-Guest-Owner"],
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)

# One id per request on every log line, Sentry event and queued job
# (services/request_context.py). The BFF sends it as X-Request-Id.
from services.request_context import install_request_id  # noqa: E402

install_request_id(app)

# Register blueprints (v2 / taskmaster MVP only)
from routes.auth import auth_bp
from routes.v2 import register_domains
register_domains()
from routes.v2.blueprint import v2_bp
from routes.deletion_completion_webhook import deletion_completion_webhook_bp
from routes.retention_cleaner_webhook import retention_cleaner_webhook_bp

app.register_blueprint(auth_bp, url_prefix="/auth")
app.register_blueprint(v2_bp)
app.register_blueprint(deletion_completion_webhook_bp)
app.register_blueprint(retention_cleaner_webhook_bp)

from routes.v2.admin_tokens import admin_tokens_bp
app.register_blueprint(admin_tokens_bp)
from routes.v2.people import people_bp
app.register_blueprint(people_bp)

# Rate limiting (services/rate_limits.py). The @rate_limits.*_limit
# decorators on the paid routes registered themselves while the blueprints
# above were imported; this call attaches the storage + the before_request
# check. It never raises — a limiter that can't start must not stop the app
# from serving (live loop).
from services import rate_limits
rate_limits.init_app(app)


@app.errorhandler(RequestEntityTooLarge)
@app.errorhandler(413)
def handle_413(e):
    """Return JSON when request body exceeds MAX_CONTENT_LENGTH."""
    path = (request.path or "").strip()
    if "/v2/admin/copilot/reference-videos/upload" in path:
        return jsonify({
            "code": "PAYLOAD_TOO_LARGE",
            "error": (
                f"Reference video is too large. Max allowed is "
                f"{int(getattr(config, 'MAX_REFERENCE_VIDEO_SIZE_MB', 500))}MB."
            ),
        }), 413
    return jsonify({
        "code": "PAYLOAD_TOO_LARGE",
        "error": f"Request body exceeds {config.MAX_AUDIO_SIZE_MB}MB limit. Keep recording under {config.MAX_AUDIO_SIZE_MB}MB.",
    }), 413


@app.errorhandler(405)
def handle_405(e):
    return jsonify({"code": "METHOD_NOT_ALLOWED", "error": "Method not allowed"}), 405


# Global JSON error net (P0 audit 2026-08-03). Catches what route-level
# try/except cannot — exceptions raised before a route's own handler,
# abort() calls, and Flask's stock HTML 404/500 pages. Clients get
# {code, error, ref} with GENERIC copy; the real exception goes to the log
# + Sentry under the same ref. Registered AFTER the 413/405 handlers above
# so their specific copy still wins (Flask resolves most-specific first).
from utils.errors import register_error_handlers  # noqa: E402

register_error_handlers(app)


def _health_response():
    """Single response for all health endpoints so frontend gets 200 regardless of path."""
    return {"status": "ok"}, 200


@app.route("/", methods=["GET"])
def root():
    """Public root health check; frontend may use base URL with no path."""
    return _health_response()


@app.route("/health", methods=["GET"])
def health():
    return _health_response()


@app.route("/health/", methods=["GET"])
def health_trailing():
    """Health with trailing slash (some clients or proxies normalize to this)."""
    return _health_response()


@app.route("/api/health", methods=["GET"])
def api_health():
    """Health at /api/health in case frontend or BFF uses this path."""
    return _health_response()

# Serve static assets (e.g. coach avatar for assignment email)
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


@app.route("/static/<path:filename>", methods=["GET"])
def serve_static(filename):
    """Serve files from static/ (e.g. coach-avatar.png for assignment email)."""
    return send_from_directory(STATIC_DIR, filename)


@app.route("/health/jwks", methods=["GET"])
def health_jwks():
    """Health check endpoint to verify JWKS connectivity"""
    from auth import get_jwks_client, _normalize_supabase_url
    import logging
    import httpx
    
    logger = logging.getLogger(__name__)
    
    try:
        # Test JWKS connectivity by initializing the client
        get_jwks_client()
        
        # Try to fetch JWKS to verify connectivity
        supabase_url = _normalize_supabase_url(config.SUPABASE_URL)
        jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
        
        # Make a direct request to verify the endpoint is accessible
        response = httpx.get(jwks_url, timeout=5)
        response.raise_for_status()
        jwks = response.json()
        keys_count = len(jwks.get("keys", []))
        
        return {
            "status": "ok",
            "jwks_accessible": True,
            "keys_count": keys_count,
            "jwks_url": jwks_url,
            "supabase_url": config.SUPABASE_URL
        }, 200
    except Exception as e:
        # PUBLIC endpoint — no auth. It used to echo the exception plus the
        # Supabase project URL to anyone who asked; an httpx error carries
        # the full request URL, and a JWKS 401 carries key material in the
        # SDK's message. Operators read the detail from the log line.
        from utils.errors import new_ref, scrub

        ref = new_ref()
        logger.error("JWKS health check failed [ref=%s]: %s", ref, scrub(e))
        return {
            "status": "error",
            "jwks_accessible": False,
            "error": "JWKS endpoint unreachable.",
            "ref": ref,
        }, 503

def _startup_cleanup():
    """One-time housekeeping on first request: recover stale upload jobs left by prior restarts."""
    import logging
    _logger = logging.getLogger(__name__)
    try:
        from services.db import db
        n = db.mark_stale_upload_jobs_failed(stale_minutes=30)
        if n:
            _logger.info("Startup: marked %d stale upload job(s) as failed", n)
    except Exception as exc:
        _logger.warning("Startup cleanup skipped: %s", exc)
    # Durable pipeline jobs (async-queue work): re-enqueue orphans / fail
    # exhausted ones so a web redeploy also doubles as a recovery pass.
    # No-op (cheap SELECT) when the queue is off or nothing is stale.
    try:
        from services.job_queue import queue_configured
        if queue_configured():
            from services.pipeline_jobs import sweep_stale_jobs
            counts = sweep_stale_jobs()
            if counts.get("requeued") or counts.get("failed"):
                _logger.info("Startup: pipeline job sweep %s", counts)
    except Exception as exc:
        _logger.warning("Startup pipeline-job sweep skipped: %s", exc)
    # CONFIG-FIRST (docs/MIGRATIONS.md): the panel shows what was typed, the
    # log shows what the process READ. The stored bookmark set is per-service
    # and its absence is invisible from the outside — a web container with it
    # on and a worker with it off looks healthy and silently stores nothing.
    try:
        from services.ideal_text_feedback_bake import _bake_enabled
        _logger.info("stored bookmark set is %s",
                     "ON" if _bake_enabled() else "OFF")
    except Exception as exc:
        _logger.warning("stored bookmark set unreadable: %s", exc)
    # CONFIG-FIRST for the gate flags (J1-4/B-1, audit 2026-09-22). Same
    # rule as the stored bookmark set above and deliberately the same
    # words, so ONE log filter across both services answers the question
    # instead of two searches where somebody runs only the easy one.
    try:
        from services.gate_flags import gate_summary
        _logger.info("gate flags %s", gate_summary())
    except Exception as exc:
        _logger.warning("gate flags unreadable: %s", exc)


with app.app_context():
    _startup_cleanup()


if __name__ == "__main__":
    app.run(debug=not config.is_production, host="0.0.0.0", port=5000)
