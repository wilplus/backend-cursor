"""Consent and permissions for historical Life Panel records."""
from __future__ import annotations

import time
from typing import Optional

from config import Config
from services import life_store as store

config = Config()


def is_enabled() -> bool:
    return bool(getattr(config, "LIFE_PANEL_ENABLED", False))


def is_allowlisted(user_id: Optional[str]) -> bool:
    if not user_id:
        return False
    return str(user_id) in set(getattr(config, "LIFE_PANEL_ALLOWLIST", ()) or ())


_CONSENT_TTL_SECONDS = 300
_CONSENT_CACHE_MAX = 5000
_consent_cache: dict[str, tuple[float, bool]] = {}


def invalidate_consent(user_id: str) -> None:
    """Drop the cached answer for one user. Called on grant and on hard
    delete — the only two moments the answer can change."""
    for key in [k for k in _consent_cache if k.startswith(f"{user_id}:")]:
        _consent_cache.pop(key, None)


def has_consented(user_id: str) -> bool:
    version = getattr(config, "LIFE_PANEL_CONSENT_VERSION", "1.0")
    key = f"{user_id}:{version}"
    hit = _consent_cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    answer = bool(store.get_consent(user_id, version=version))
    if len(_consent_cache) >= _CONSENT_CACHE_MAX:
        # Bounded rather than clever. This runs in a web worker that gets
        # recycled; an LRU here would be more machinery than the problem.
        _consent_cache.clear()
    _consent_cache[key] = (time.monotonic() + _CONSENT_TTL_SECONDS, answer)
    return answer
