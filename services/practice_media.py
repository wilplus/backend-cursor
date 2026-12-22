"""The practice loop's audio and video files: convert, store, play, delete.

A student's phone records WebM or MP4 and a coach's phone records HEVC or
MOV, and no browser plays all of them. So every take becomes an M4A and every
coach video an H.264 MP4, which Safari and Chrome both play. If a take cannot
be converted the original is kept: a recording is never lost here.

A player gets a signed link that ends after a few hours. The storage answers
byte ranges itself, which Safari needs to play anything at all.

One person's files live under one folder (``practice/<user>/``), so a deleted
account's files go by folder (``delete_person_files``).
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from services.lab_audio_storage import (
    get_exact_storage_object_bytes,
    put_lab_audio_bytes,
    storage_provider,
)
from utils.ids import is_uuid

logger = logging.getLogger(__name__)

LINK_SECONDS = 6 * 60 * 60
TAKE_TYPE = "audio/mp4"
VIDEO_TYPE = "video/mp4"
_TAKE_TIMEOUT_S = 90
_VIDEO_TIMEOUT_S = 20 * 60
#: How often a running conversion says it is still running.
BEAT_SECONDS = 15
#: A video longer than this is cut: one fix is one short lesson.
MAX_VIDEO_SECONDS = 10 * 60
#: Everything a person records in the app, by the folder their id names.
PERSON_FOLDERS = ("practice", "voice", "mvp")

TAKE_ARGS = ("-vn", "-ac", "1", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
             "-ar", "44100", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart")
#: The short side is at most 720, whichever way the phone was held.
_SCALE = ("scale='if(gt(iw,ih),-2,min(720,trunc(iw/2)*2))'"
          ":'if(gt(iw,ih),min(720,trunc(ih/2)*2),-2)'")
VIDEO_ARGS = ("-t", str(MAX_VIDEO_SECONDS), "-map", "0:v:0", "-map", "0:a:0?",
              "-vf", _SCALE, "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
              "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-b:a", "96k",
              "-movflags", "+faststart", "-threads", "2")


def folder(user_id: str) -> str:
    return f"practice/{user_id}"


def _ffmpeg() -> str:
    return os.getenv("FFMPEG_PATH") or shutil.which("ffmpeg") or "ffmpeg"


def _command(source: Path, dest: Path, args: tuple[str, ...]) -> list[str]:
    return [_ffmpeg(), "-nostdin", "-v", "error", "-y", "-i", str(source), *args, str(dest)]


def playable_video(source: Path, dest: Path, still_working: Callable[[], None]) -> None:
    """The coach's video as MP4. ``still_working`` is called while it runs, so
    a video whose server stopped halfway can be told from a slow one."""
    command = _command(source, dest, VIDEO_ARGS)
    ends = time.monotonic() + _VIDEO_TIMEOUT_S
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as job:
        while True:
            try:
                code = job.wait(timeout=BEAT_SECONDS)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() > ends:
                    job.kill()
                    raise
                still_working()
    if code != 0:
        raise subprocess.CalledProcessError(code, command[0])


def playable_take(audio: bytes, content_type: str) -> tuple[bytes, str]:
    """The take as M4A at one loudness, or the original when it cannot be."""
    with tempfile.TemporaryDirectory() as root:
        source, dest = Path(root) / "take", Path(root) / "take.m4a"
        source.write_bytes(audio)
        try:
            subprocess.run(_command(source, dest, TAKE_ARGS), check=True,
                           capture_output=True, timeout=_TAKE_TIMEOUT_S)
            return dest.read_bytes(), TAKE_TYPE
        except (OSError, subprocess.SubprocessError):
            logger.error("a take could not be converted; keeping the original", exc_info=True)
    kind = content_type if content_type.startswith("audio/") else "audio/webm"
    return audio, kind


def store(key: str, body: bytes, content_type: str) -> str:
    """Store one file; the bucket it landed in."""
    return put_lab_audio_bytes(key, body, content_type)


def read(bucket: str, key: str) -> bytes:
    return get_exact_storage_object_bytes(key, bucket=bucket, storage_provider=storage_provider())


def play_url(bucket: str | None, key: str | None) -> str | None:
    """A link that plays this file for a few hours."""
    if not bucket or not key:
        return None
    if storage_provider() == "r2":
        from services.lab_audio_storage import _client
        return _client().generate_presigned_url(
            "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=LINK_SECONDS)
    from services.db import db
    signed = db.client.storage.from_(bucket).create_signed_url(key, LINK_SECONDS)
    return signed.get("signedURL") or signed.get("signedUrl")


def delete(bucket: str, keys: list[str]) -> None:
    """Delete these files. One already gone is not an error."""
    if not keys:
        return
    if storage_provider() == "r2":
        from services.lab_audio_storage import _client
        for key in keys:
            _client().delete_object(Bucket=bucket, Key=key)
        return
    from services.db import db
    db.client.storage.from_(bucket).remove(keys)


# ── A deleted account's files ──────────────────────────────────────────────

def _r2_keys(bucket: str, prefix: str) -> list[str]:
    from services.lab_audio_storage import _client
    pages = _client().get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{prefix}/")
    return [item["Key"] for page in pages for item in page.get("Contents") or []]


def _supabase_keys(bucket: Any, prefix: str) -> list[str]:
    keys: list[str] = []
    offset, size = 0, 1000
    while True:
        page = bucket.list(prefix, {"limit": size, "offset": offset}) or []
        for item in page:
            path = f"{prefix}/{item['name']}"
            # A folder has no id in the listing; its files are one level down.
            keys.extend([path] if item.get("id") else _supabase_keys(bucket, path))
        if len(page) < size:
            return keys
        offset += size


def _keys_under(bucket: str, prefix: str) -> list[str]:
    if storage_provider() == "r2":
        return _r2_keys(bucket, prefix)
    from services.db import db
    return _supabase_keys(db.client.storage.from_(bucket), prefix)


def delete_person_files(user_id: str) -> int:
    """Delete everything this person recorded in the app. Raises when a file
    may be left, so the caller does not call the deletion finished."""
    from services.lab_audio_storage import coach_bucket, target_bucket

    if not is_uuid(user_id):
        raise ValueError("a user id is required")
    gone = 0
    for bucket in sorted({target_bucket(), coach_bucket()}):
        for root in PERSON_FOLDERS:
            prefix = f"{root}/{user_id}"
            keys = _keys_under(bucket, prefix)
            for start in range(0, len(keys), 500):
                delete(bucket, keys[start:start + 500])
            if keys and _keys_under(bucket, prefix):
                raise RuntimeError("PERSON_FILES_REMAIN")
            gone += len(keys)
    return gone
