"""Storage for willab Lab audio — the user's own takes.

WHY THIS MODULE EXISTS (P0 audit, founder 2026-08-03)
-----------------------------------------------------
Lab takes were being written to ``coach_feedback_videos``. That started
as a transport shortcut and turned into a data-separation problem:

  * ``coach_feedback_videos`` is the COACH's content — feedback videos
    and reference material, long-lived, curated, effectively public
    (``R2_PUBLIC_BASE_URL`` serves it).
  * Lab takes are the USER's voice. Sensitive, per-user, subject to
    deletion requests, and on a different retention clock.

Worse, the separation was already fictional in production:
``coach_video_storage.put_coach_object_bytes(bucket, ...)`` IGNORES its
``bucket`` argument whenever R2 is configured — it always writes
``r2_bucket_name()``. So passing ``"coach_feedback_videos"`` vs anything
else changed nothing: every take, every coach video, every extracted PDF
and every learning artifact landed in ONE bucket, under one access
policy, with one lifecycle rule. Real segregation needs a real second
bucket, which is what this module targets.

HOW THE CUTOVER IS SAFE
-----------------------
Flipping a storage destination on a live product is exactly the kind of
change that breaks the loop, so this one is inert until deliberately
switched on:

  WRITES go to the lab bucket ONLY when both ``R2_LAB_AUDIO_BUCKET`` and
  ``R2_LAB_AUDIO_PUBLIC_BASE_URL`` are set. Missing either one and every
  call behaves exactly as before (coach bucket, coach public base). The
  public-base half of that condition is load-bearing: writing to a new
  bucket while still minting URLs against the OLD public domain produces
  rows whose ``audio_url`` 404s on playback.

  READS never assume. ``get_lab_audio_bytes`` tries the lab bucket, then
  the coach bucket, then the interview-audio bucket. Objects written
  before the flip stay exactly where they are — there is no migration to
  run and no window where old takes are unreadable. That also makes the
  flip reversible: unset the env vars and new writes go back to the old
  bucket while everything written meanwhile still reads.

So merging this changes nothing observable. Provisioning the bucket and
setting the two vars is the actual cutover, and it is a Railway-side
action (see docs/OPS-SECRETS-AND-STAGING.md).
"""
from __future__ import annotations

import hashlib
import logging
import threading
import posixpath


logger = logging.getLogger(__name__)

_cfg = None


def _config():
    global _cfg
    if _cfg is None:
        from config import Config

        _cfg = Config()
    return _cfg


def lab_audio_bucket() -> str:
    """The dedicated lab-audio bucket name, or "" when unconfigured."""
    return (getattr(_config(), "R2_LAB_AUDIO_BUCKET", None) or "").strip()


def coach_bucket() -> str:
    """The legacy destination — where lab audio lived before the split.

    The bucket a pre-split write actually lands in (``target_bucket``'s
    non-segregated branch): ``r2_bucket_name()`` under R2, else
    ``COACH_FEEDBACK_VIDEO_BUCKET``. Reading the literal here while writes
    went to ``r2_bucket_name()`` sent the read fallback to a bucket the
    bytes were never in wherever ``R2_BUCKET_NAME`` names another one.
    """
    from services.coach_video_storage import default_media_bucket

    return default_media_bucket()



def lab_audio_segregated() -> bool:
    """True when NEW lab audio should go to its own bucket.

    Requires the bucket AND its public base URL (see the module docstring
    on why the URL half matters), plus the shared R2 credentials — with
    no R2 the process is on the Supabase dev fallback, where
    ``put_coach_object_bytes`` does honour its bucket argument and the
    split needs no new machinery.
    """
    from services.coach_video_storage import coach_videos_use_r2

    return bool(
        lab_audio_bucket()
        and (getattr(_config(), "R2_LAB_AUDIO_PUBLIC_BASE_URL", None) or "").strip()
        and coach_videos_use_r2()
    )


def target_bucket() -> str:
    """Bucket that a write RIGHT NOW would land in.

    Persist this alongside the object key (the pipeline job payload does)
    so a later read knows where to look first.
    """
    if lab_audio_segregated():
        return lab_audio_bucket()
    from services.coach_video_storage import (
        coach_videos_use_r2, r2_bucket_name,
    )

    return r2_bucket_name() if coach_videos_use_r2() else coach_bucket()


def storage_provider() -> str:
    """Provider used by a write at this instant."""
    from services.coach_video_storage import coach_videos_use_r2

    return "r2" if coach_videos_use_r2() else "supabase"


_lab_client = None
_lab_client_lock = threading.Lock()


def _client():
    """The lab bucket's boto3 client, built once per process (it was built
    afresh on every call, ~0.1-0.3 s each; founder 2026-10-14 speed plan)."""
    global _lab_client
    if _lab_client is None:
        with _lab_client_lock:
            if _lab_client is None:
                _lab_client = _build_client()
    return _lab_client


def _build_client():
    """boto3 client for the lab bucket.

    Same credentials as coach media — one R2 account, several buckets —
    but its own cached client so neither subsystem's config changes can
    surprise the other.
    """
    import boto3
    from botocore.config import Config as BotoConfig

    c = _config()
    account = (getattr(c, "R2_ACCOUNT_ID", None) or "").strip()
    # A fresh Session per client: plain boto3.client() uses the shared default
    # session, which is not thread-safe to create clients from (gthread workers).
    return boto3.session.Session().client(
        "s3",
        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        aws_access_key_id=(getattr(c, "R2_ACCESS_KEY_ID", None) or "").strip(),
        aws_secret_access_key=(getattr(c, "R2_SECRET_ACCESS_KEY", None) or "").strip(),
        config=BotoConfig(signature_version="s3v4"),
        region_name="auto",
    )



def put_lab_audio_bytes(key: str, body: bytes, content_type: str) -> str:
    """Store lab audio. Returns the bucket it actually landed in.

    The return value is the point: callers persist it (recording rows,
    queue payloads) so reads don't have to guess, and so objects written
    either side of the cutover stay individually addressable.
    """
    key = key.lstrip("/")
    if lab_audio_segregated():
        bucket = lab_audio_bucket()
        _client().put_object(Bucket=bucket, Key=key, Body=body,
                             ContentType=content_type)
        return bucket
    # Pre-cutover (or no R2): unchanged behaviour, unchanged destination.
    from services.coach_video_storage import put_coach_object_bytes

    bucket = target_bucket()
    put_coach_object_bytes(bucket, key, body, content_type)
    return bucket





def get_exact_storage_object_bytes(
    key: str, *, bucket: str, storage_provider: str,
) -> bytes:
    """Read exactly one provider/bucket/key without compatibility fallback."""
    key = key.lstrip("/")
    bucket = (bucket or "").strip()
    if not key or not bucket:
        raise ValueError("exact bucket and object key are required")
    provider = (storage_provider or "").strip().lower()
    if provider == "r2":
        return _client().get_object(Bucket=bucket, Key=key)["Body"].read()
    if provider == "supabase":
        from services.db import db

        return db.client.storage.from_(bucket).download(key)
    raise ValueError("unsupported storage provider")


def verify_lab_audio_object_absent(
    key: str, *, bucket: str, storage_provider: str,
) -> bool:
    """Verify exact absence without treating provider errors as absence."""
    key = key.lstrip("/")
    bucket = (bucket or "").strip()
    if not key or not bucket:
        raise ValueError("exact bucket and object key are required")
    provider = (storage_provider or "").strip().lower()
    if provider == "r2":
        return _r2_object_absent(bucket, key)
    if provider == "supabase":
        return _supabase_object_absent(bucket, key)
    raise ValueError("unsupported storage provider")


def _r2_missing(error: Exception) -> bool:
    response = getattr(error, "response", {}) or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    code = str((response.get("Error") or {}).get("Code") or "")
    return status == 404 and code in ("404", "NoSuchKey", "NotFound")


def _r2_object_absent(bucket: str, key: str) -> bool:
    try:
        _client().head_object(Bucket=bucket, Key=key)
    except Exception as error:
        if _r2_missing(error):
            return True
        raise
    return False


def _supabase_object_absent(bucket: str, key: str) -> bool:
    from services.db import db

    folder, name = posixpath.split(key)
    listing = db.client.storage.from_(bucket).list(
        folder, {"search": name, "limit": 100},
    )
    return name not in {
        str(item.get("name") or "")
        for item in (listing or []) if isinstance(item, dict)
    }


def _exact_coordinates(key: str, bucket: str, storage_provider: str, expected_sha256: str):
    key = key.lstrip("/")
    bucket = (bucket or "").strip()
    expected_sha256 = (expected_sha256 or "").strip().lower()
    if (not key or not bucket or len(expected_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_sha256)):
        raise ValueError("exact object coordinates and SHA-256 are required")
    return key, bucket, expected_sha256, (storage_provider or "").strip().lower()


def delete_verified_lab_audio_object(
    key: str, *, bucket: str, storage_provider: str,
    expected_sha256: str,
) -> bool:
    """Delete one exact object only after byte-hash verification.

    No fallback bucket search is allowed here. A purge inventory identifies
    one provider/bucket/key, and the expected SHA-256 must match the bytes at
    those coordinates immediately before deletion. Authentication or network
    errors fail closed and are never treated as proof of absence.
    """
    key, bucket, expected_sha256, provider = _exact_coordinates(
        key, bucket, storage_provider, expected_sha256)
    _require_checksum(key, bucket, provider, expected_sha256)
    if provider == "r2":
        return _delete_r2_object(bucket, key)
    if provider == "supabase":
        return _delete_supabase_object(bucket, key)
    raise ValueError("unsupported storage provider")


def _require_checksum(key: str, bucket: str, provider: str, expected_sha256: str) -> None:
    before = get_exact_storage_object_bytes(key, bucket=bucket, storage_provider=provider)
    if hashlib.sha256(before).hexdigest() != expected_sha256:
        raise ValueError("object checksum does not match purge inventory")


def _delete_r2_object(bucket: str, key: str) -> bool:
    client = _client()
    # The playback copy is the same voice: it goes first, and a failure
    # here stops the purge before the original is touched.
    from services.playback_copy import delete_playback_copy
    delete_playback_copy(client, bucket, key)
    client.delete_object(Bucket=bucket, Key=key)
    return verify_lab_audio_object_absent(key, bucket=bucket, storage_provider="r2")


def _delete_supabase_object(bucket: str, key: str) -> bool:
    from services.db import db

    removed = db.client.storage.from_(bucket).remove([key])
    if removed is None:
        raise RuntimeError("storage provider did not acknowledge deletion")
    return verify_lab_audio_object_absent(key, bucket=bucket, storage_provider="supabase")
