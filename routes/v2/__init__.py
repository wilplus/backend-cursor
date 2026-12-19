"""Domain modules that still serve the MVP.

Every module here registers on the shared ``v2_bp``.
"""

DOMAIN_MODULES = (
    "blueprint",
    "common",
    "training_consent",
    "processing_authorization",
    "projects",
    "coaching",
    "auth_alias",
    "rings",
    "account_security",
    "signup_count",
    "first_visit",
    "login_code",
    "chats",
    "mvp_recording",
    "user_whatsapp",
)


def register_domains() -> None:
    """Import every kept /v2 domain module so each registers its routes."""
    import importlib

    for name in DOMAIN_MODULES:
        importlib.import_module(f"routes.v2.{name}")
