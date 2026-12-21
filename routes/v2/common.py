"""Helpers shared by more than one v2 route."""
from flask import request

from utils.ids import is_uuid as _is_valid_uuid  # noqa: F401


def _client_ip_from_request() -> str:
    xff = (request.headers.get("X-Forwarded-For") or "").strip()
    if xff:
        return xff.split(",")[0].strip() or (request.remote_addr or "0.0.0.0")
    return request.remote_addr or "0.0.0.0"
