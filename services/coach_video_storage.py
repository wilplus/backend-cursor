"""
Coach / reference / feedback videos: Supabase Storage OR Cloudflare R2 (S3 API).

When R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, and R2_SECRET_ACCESS_KEY are set, all new
coach-video bytes use R2. Otherwise behavior matches legacy Supabase Storage.

Presigned PUT: send raw file bytes as the request body (Content-Type must match
the value used when minting the URL). Do not use multipart/form-data.
"""
from __future__ import annotations

import logging

from services.r2_client import build_r2_client

logger = logging.getLogger(__name__)

_cfg = None
_s3_client = None

#: TTL for a deck/user-content ref re-signed on read. A week, which is the
#: clamp maximum — see refreshed_media_url for why it is generous rather than
#: tight. It is NOT a storage lifetime: the signature is re-minted on every
#: read, so this only has to outlast a single sitting with the document open.
_DECK_REF_TTL = 604800


def _config():
    global _cfg
    if _cfg is None:
        from config import Config

        _cfg = Config()
    return _cfg


def coach_videos_use_r2() -> bool:
    c = _config()
    return bool(
        (getattr(c, "R2_ACCOUNT_ID", None) or "").strip()
        and (getattr(c, "R2_ACCESS_KEY_ID", None) or "").strip()
        and (getattr(c, "R2_SECRET_ACCESS_KEY", None) or "").strip()
    )






def r2_bucket_name() -> str:
    """R2 Bucket name (S3 API). Falls back to COACH_FEEDBACK_VIDEO_BUCKET."""
    c = _config()
    return ((getattr(c, "R2_BUCKET_NAME", None) or "").strip() or c.COACH_FEEDBACK_VIDEO_BUCKET).strip()


def default_media_bucket() -> str:
    """The bucket a coach-media / pre-split lab write lands in RIGHT NOW.

    Since #484 the caller's bucket string is authoritative on the R2 branch
    of ``put_coach_object_bytes``, so a writer that passes the literal
    ``COACH_FEEDBACK_VIDEO_BUCKET`` targets a bucket that may not exist
    wherever ``R2_BUCKET_NAME`` names another one (see
    ``routes/v2/lab_recording._store_presentation_pdf``). Writers pass this,
    and the readers of a BARE key (no ``s3://bucket/`` in the ref) default to
    it, so a key is read from the bucket it was written to:
    ``r2_bucket_name()`` under R2, ``COACH_FEEDBACK_VIDEO_BUCKET`` on the
    Supabase fallback (unchanged there). ``s3://bucket/key`` refs on existing
    rows stay authoritative and never consult this.
    """
    if coach_videos_use_r2():
        return r2_bucket_name()
    return (getattr(_config(), "COACH_FEEDBACK_VIDEO_BUCKET", None)
            or "coach_feedback_videos").strip()






#: Each public base and the bucket it actually serves. A public development
#: domain belongs to ONE bucket, so the base a stored ref was minted on is what
#: names the bucket its key lives in. "" means the coach default, which
#: `r2_bucket_name()` resolves (R2_BUCKET_NAME, else COACH_FEEDBACK_VIDEO_BUCKET).
_PUBLIC_BASE_BUCKETS: tuple = (
    ("R2_PUBLIC_BASE_URL", ""),
    ("R2_AUDIO_PUBLIC_BASE_URL", "R2_AUDIO_BUCKET_NAME"),
    ("R2_LAB_AUDIO_PUBLIC_BASE_URL", "R2_LAB_AUDIO_BUCKET"),
    ("R2_JOURNAL_PUBLIC_BASE_URL", "R2_JOURNAL_BUCKET"),
    ("R2_USER_MEDIA_PUBLIC_BASE_URL", "R2_USER_MEDIA_BUCKET"),
)












def _client():
    global _s3_client
    if _s3_client is not None:
        return _s3_client
    _s3_client = build_r2_client(_config())
    return _s3_client





def put_coach_object_bytes(bucket: str, key: str, body: bytes, content_type: str) -> None:
    key = key.lstrip("/")
    if coach_videos_use_r2():
        b = (bucket or "").strip() or r2_bucket_name()
        _client().put_object(Bucket=b, Key=key, Body=body, ContentType=content_type)
        return
    from services.db import db

    db.upload_audio((bucket or "").strip() or r2_bucket_name(), key, body, content_type)



