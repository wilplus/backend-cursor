"""A playback copy of every spoken recording, in a format every browser plays
(founder 2026-10-10: "playback on these two doesn't work", on the iPhone and
on Safari on the Mac).

WHY. Every recording is captured as WebM/Opus (useDualCaptureMic asks for
nothing else), and Safari, on the iPhone and on the Mac alike, does not play
those files reliably in an <audio> element: the button turns to Pause and
nothing is heard, worst of all when the player seeks into a Take to play one
slide's window. Chrome plays them; Safari is half of the founder's speakers.

WHAT. Beside each recording ``…/name.webm`` we keep ``…/name.playback.m4a``:
the same audio as AAC in an MP4 with its index at the front (faststart), at
one loudness (N372), which Safari, Chrome and Firefox all play and seek. The original is never touched;
transcription, analysis and the purge inventory keep reading it. Only the
player-facing resolver (services/audio_ref_resolver.resolve_playable_ref)
hands out the copy, and only once it exists.

WHEN IT IS MADE. Right after a recording is stored (put_lab_audio_bytes): a
short practise attempt (under ``INLINE_MAX_BYTES``) during its upload, because
the judgement screen plays it the moment it is saved; a Take in a small
background pool, so its upload never waits on ffmpeg. For recordings stored
before this existed, the first time a player asks for one, in the background
(the resolver serves the original that once and the copy from then on). A page
read never waits on ffmpeg.

DELETION. The copy is the speaker's voice too. Every R2 deletion of a
recording deletes its copy first and fails closed if it cannot
(``delete_playback_copy``), so a purge never leaves the copy behind.

A file with a video stream gets no copy (a video Take keeps its own player),
and anything that fails keeps the original, logged. Switch:
``Config.PLAYBACK_COPY_ENABLED`` (a code constant).
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Where spoken recordings live. Decks, coach videos and journal media are
#: never copied.
RECORDING_PREFIXES: tuple[str, ...] = (
    "session_recordings/",
    "guest_funnel/",
    "willab_lab/",
    "snippets/",
    "casual_voice/",
    "mlc3-practice/",
    "confidence-practice/",
)

PLAYBACK_SUFFIX = ".playback.m4a"
PLAYBACK_CONTENT_TYPE = "audio/mp4"

_MISSING_RECHECK_SEC = 30.0
_lock = threading.Lock()
_present: set[tuple[str, str]] = set()
_missing_until: dict[tuple[str, str], float] = {}
_no_copy: set[tuple[str, str]] = set()
_in_flight: set[tuple[str, str]] = set()
_pool: Optional[ThreadPoolExecutor] = None



def playback_key(key: Any) -> Optional[str]:
    """The copy's key for a recording key, else None (not a recording)."""
    if not isinstance(key, str):
        return None
    clean = key.strip().lstrip("/")
    if not clean.lower().endswith(".webm"):
        return None
    if not clean.startswith(RECORDING_PREFIXES):
        return None
    return clean[: -len(".webm")] + PLAYBACK_SUFFIX


def _r2_client() -> Any:
    from services.coach_video_storage import _client, coach_videos_use_r2

    if not coach_videos_use_r2():
        return None
    return _client()


def _exists(client: Any, bucket: str, key: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except Exception as e:
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound"):
            logger.debug("playback copy: no %s/%s yet", bucket, key, exc_info=True)
        else:
            logger.warning("playback copy: head failed %s/%s: %s", bucket, key,
                           e, exc_info=True)
        return False





#: Every copy at one loudness, so a quiet speaker is heard as clearly as a loud
#: one (N372 item 2). Only the copy: the original, which transcription and the
#: feedback read, keeps its own levels. loudnorm keeps the timing (a slide's
#: window plays the same words) and works at 192 kHz, hence the -ar back to 48.
LEVEL_ARGS: tuple[str, ...] = ("-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000")



#: A recording this small (a practise attempt, a few seconds) gets its copy
#: during the upload itself, because it is played the moment it is saved; a
#: Take is long and is copied in the background.
INLINE_MAX_BYTES = 1_500_000





def delete_playback_copy(client: Any, bucket: str, key: str) -> None:
    """Delete a recording's copy before the recording itself. Raises on a
    provider error so the caller's deletion fails closed; a copy that was
    never made is not an error (S3 deletes of a missing key succeed)."""
    copy = playback_key(key)
    if not copy or not bucket:
        return
    client.delete_object(Bucket=bucket, Key=copy)
    with _lock:
        _present.discard((bucket, copy))
        _missing_until.pop((bucket, copy), None)


