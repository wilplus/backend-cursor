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
    "blueprint", "common", "arcs", "explore_ideal_text", "tremble_support", "user_account",
    "user_whatsapp", "mlc2_consent", "training_consent", "rooting_phrase_qualification",
    "confident_moment_bundles",
    # coach_guidance_delivery (the composers' lanes) and the two mlc3_*
    # 410 tombstones were deleted with the MLC-3 service loop (founder
    # 2026-09-30, L8; contract 66; tombstones removed 2026-10-11).
    "confidence_chain_coach",
    "processing_authorization", "lounge", "coach",
    "coach_exercises", "line_bank",
    "communities",
    # A model's API and its money (N528, N531, N583); its own line, so other
    # slices that add a module at the end of the tuple never conflict with it.
    "model_api",
    # A person's own chats, one kind of chat (N700); its own line, as above.
    "own_chats",
    "coach_preference", "coach_audit", "coach_words", "coach_plans",
    "coach_bubbles",
    "admin", "coaching", "canonical_publish", "auth_alias", "lab_recording",
    "projects", "learning_exposures", "user_sessions", "rings",
    "learning_admin", "research", "ai_voice", "voice_notebook", "life_goals", "your_why", "strengths", "walk_quote", "walk_voice", "plan",
    "account_security", "signup_count", "first_visit", "login_code", "whatsapp_webhook",
    "roadmap_admin", "chats", "push_devices", "take_matches", "learning_models", "model_setup",
    "silent_tries", "speaking_calibration", "speaking_patterns", "real_take_reviews", "ai_page", "founder_clip_chat",
    "experiments", "human_coach", "experiment_baseline",
)


def register_domains() -> None:
    """Import every /v2 domain module, in order, so each registers its routes
    on ``routes.v2.blueprint.v2_bp``. Idempotent: Python caches imports."""
    import importlib

    for name in DOMAIN_MODULES:
        importlib.import_module(f"routes.v2.{name}")
