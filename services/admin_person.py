"""The home-screen mark on the account."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import httpx

from config import Config
from services.secrets import supabase_key_headers

config = Config()


def _auth_url(user_id: str) -> str:
    return f"{(config.SUPABASE_URL or '').rstrip('/')}/auth/v1/admin/users/{user_id}"


def _auth_headers() -> dict:
    return supabase_key_headers(config.SUPABASE_SERVICE_ROLE_KEY)


def auth_user(user_id: str) -> Optional[dict]:
    resp = httpx.get(_auth_url(user_id), headers=_auth_headers(), timeout=10)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def set_metadata(user_id: str, values: dict) -> None:
    resp = httpx.put(_auth_url(user_id), headers=_auth_headers(),
                     json={"user_metadata": values}, timeout=10)
    resp.raise_for_status()


def mark_home_screen(user_id: str) -> str:
    user = auth_user(user_id) or {}
    at = (user.get("user_metadata") or {}).get("home_screen_at")
    if not at:
        at = datetime.now(timezone.utc).isoformat()
        set_metadata(user_id, {"home_screen_at": at})
    return at
