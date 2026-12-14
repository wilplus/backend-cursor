"""Domain modules carved out of the routes/v2_routes.py god-file.

Every module here registers on the shared ``v2_bp`` from
``routes.v2.blueprint``, so endpoint names and the URL map are unchanged
by the split.
"""

# Import order is load-bearing: every module below registers its routes on
# the shared v2_bp at import time, and app.py must have imported all of them
# BEFORE the blueprint is registered on the app (Flask rejects route
# additions to an already-registered blueprint). This is the order the
# routes/v2_routes.py façade used until audit Q-A3 removed it (2026-09-14);
# endpoint names and the URL map are unchanged.
DOMAIN_MODULES = (
    "blueprint", "common", "arcs", "explore_ideal_text", "user_account",
    "mlc2_consent", "training_consent",
    # coach_guidance_delivery (the composers' lanes) and the two mlc3_*
    # 410 tombstones were deleted with the MLC-3 service loop (founder
    # 2026-09-30, L8; contract 66; tombstones removed 2026-10-11).
    "processing_authorization", "lounge", "coach",
    "coach_exercises",
    # The internals N792 removes are gone from this list (life, plan,
    # coaches, Confident Voice, models, social, experiments).
    # A person's own chats stay: the limited chat lists them, makes a new
    # one, renames and archives them (N790 items 2 and 8).
    "own_chats",
    "coach_plans",
    "coach_bubbles",
    "admin", "coaching", "canonical_publish", "auth_alias", "lab_recording",
    "projects", "learning_exposures", "user_sessions", "rings",
    "voice_notebook", "walk_voice",
    "account_security", "signup_count", "first_visit", "login_code",
    "chats",
    "speaking_calibration", "ai_page", "intervention_picker", "practice",
)


def register_domains() -> None:
    """Import every /v2 domain module, in order, so each registers its routes
    on ``routes.v2.blueprint.v2_bp``. Idempotent: Python caches imports."""
    import importlib

    for name in DOMAIN_MODULES:
        importlib.import_module(f"routes.v2.{name}")
