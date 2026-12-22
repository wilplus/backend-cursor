"""The coach's side of the practice loop: their room, prompts, list of things
to fix, and one video for each.

A coach is an email in ``coach_users`` (the founder adds it, and switches it
off with ``is_active``) or an admin. The room is made once, from a starter
list for what they coach (``content/coach_starters.json``). Their students
are the people who joined through their link (services/chat_links.py); no
other relation is stored.

A video is sent in parts, because one request to the website may carry only a
few megabytes. The parts are joined and turned into an MP4 in the background
(services/practice_media.py). A video whose server stopped halfway is taken
up again the next time anyone looks at it.
"""
from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from services import practice_media as media

logger = logging.getLogger(__name__)

STARTERS = Path(__file__).resolve().parent.parent / "content" / "coach_starters.json"
ROOMS, PROMPTS, FIXES, VIDEOS = "coach_rooms", "coach_prompts", "coach_fixes", "coach_videos"
MAX_NAME, MAX_TITLE, MAX_PROMPT = 60, 80, 300
MAX_PARTS = 100
MAX_PART_BYTES = 5 * 1024 * 1024
MAX_ITEMS = 60
_ATTEMPTS = 3
_STALE = timedelta(seconds=media.BEAT_SECONDS * 6)
_ABANDONED = timedelta(days=1)

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="coach-video")


class PracticeError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def not_found() -> PracticeError:
    return PracticeError("NOT_FOUND", "Not found.", 404)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def table(database: Any, name: str) -> Any:
    return database.client.table(name)


def rows(query: Any) -> list[dict]:
    return list(query.execute().data or [])


def one(query: Any) -> Optional[dict]:
    found = rows(query.limit(1))
    return found[0] if found else None


def _text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise PracticeError("EMPTY", "Write something first.")
    return text[:limit]


# ── The room ───────────────────────────────────────────────────────────────

def starters() -> list[dict]:
    return json.loads(STARTERS.read_text(encoding="utf-8"))["kinds"]


def room(database: Any, coach_id: str) -> Optional[dict]:
    return one(table(database, ROOMS).select("*").eq("user_id", coach_id))


def is_on(coach: dict) -> bool:
    """Whether this coach may still teach here. Switched off, their students
    get the app without a coach."""
    from routes.admin import _role_lookup
    email = str(coach.get("email") or "")
    return bool(email) and (_role_lookup("coach_users", email) or _role_lookup("admin_users", email))


def open_room(database: Any, coach_id: str, email: str, name: Any, kind: Any) -> dict:
    """Make the room the first time; after that, only the name changes."""
    name = _text(name, MAX_NAME)
    found = room(database, coach_id)
    if found:
        table(database, ROOMS).update({"name": name, "email": email, "updated_at": now()}) \
            .eq("user_id", coach_id).execute()
        return {**found, "name": name, "email": email}
    starter = next((s for s in starters() if s["id"] == kind), None)
    if starter is None:
        raise PracticeError("UNKNOWN_KIND", "Pick what you coach.")
    # The lists first: a crash before the room leaves nothing half made,
    # because the next try starts from what is there.
    _seed(database, PROMPTS, coach_id, "text", starter["prompts"])
    _seed(database, FIXES, coach_id, "title", starter["fixes"])
    made = {"user_id": coach_id, "email": email, "name": name, "kind": starter["id"]}
    rows(table(database, ROOMS).insert(made))
    return made


def _seed(database: Any, name: str, coach_id: str, column: str, items: list[str]) -> None:
    if one(table(database, name).select("id").eq("coach_id", coach_id)):
        return
    rows(table(database, name).insert([
        {"coach_id": coach_id, column: text, "position": place}
        for place, text in enumerate(items)]))


# ── The two lists: prompts, and things to fix ──────────────────────────────

def _live(database: Any, name: str, coach_id: str) -> list[dict]:
    return rows(table(database, name).select("*").eq("coach_id", coach_id)
                .is_("removed_at", "null").order("position"))


def _add(database: Any, name: str, coach_id: str, column: str, text: str) -> dict:
    live = _live(database, name, coach_id)
    if len(live) >= MAX_ITEMS:
        raise PracticeError("TOO_MANY", "The list is full.")
    place = max([int(row["position"]) for row in live], default=-1) + 1
    return rows(table(database, name).insert(
        {"coach_id": coach_id, column: text, "position": place}))[0]


def _mine(database: Any, name: str, coach_id: str, item_id: str) -> dict:
    found = one(table(database, name).select("*").eq("id", item_id).eq("coach_id", coach_id)
                .is_("removed_at", "null"))
    if not found:
        raise not_found()
    return found


def _remove(database: Any, name: str, coach_id: str, item_id: str) -> None:
    _mine(database, name, coach_id, item_id)
    if len(_live(database, name, coach_id)) < 2:
        raise PracticeError("LAST_ONE", "Keep at least one.", 409)
    table(database, name).update({"removed_at": now()}).eq("id", item_id).execute()


def prompts(database: Any, coach_id: str) -> list[dict]:
    return [{"id": row["id"], "text": row["text"]} for row in _live(database, PROMPTS, coach_id)]


def add_prompt(database: Any, coach_id: str, text: Any) -> list[dict]:
    _add(database, PROMPTS, coach_id, "text", _text(text, MAX_PROMPT))
    return prompts(database, coach_id)


def remove_prompt(database: Any, coach_id: str, prompt_id: str) -> list[dict]:
    _remove(database, PROMPTS, coach_id, prompt_id)
    return prompts(database, coach_id)


def fixes(database: Any, coach_id: str) -> list[dict]:
    live = _live(database, FIXES, coach_id)
    found: dict[str, list[dict]] = {}
    for video in rows(table(database, VIDEOS).select("*").eq("coach_id", coach_id)
                      .order("created_at", desc=True)):
        found.setdefault(str(video["fix_id"]), []).append(video)
    return [{"id": row["id"], "title": row["title"],
             "video": _video_state(database, found.get(str(row["id"]), []))} for row in live]


def fix(database: Any, coach_id: str, fix_id: str) -> dict:
    row = _mine(database, FIXES, coach_id, fix_id)
    return {"id": row["id"], "title": row["title"], **video_of(database, fix_id)}


def add_fix(database: Any, coach_id: str, title: Any) -> dict:
    row = _add(database, FIXES, coach_id, "title", _text(title, MAX_TITLE))
    return {"id": row["id"], "title": row["title"], "video": "none", "video_url": None}


def remove_fix(database: Any, coach_id: str, fix_id: str) -> None:
    """Gone from the coach's list. A student it was already sent to keeps it."""
    _remove(database, FIXES, coach_id, fix_id)


# ── The video of one fix ───────────────────────────────────────────────────

def _videos(database: Any, fix_id: str) -> list[dict]:
    return rows(table(database, VIDEOS).select("*").eq("fix_id", fix_id)
                .order("created_at", desc=True))


def _newest(database: Any, videos: list[dict]) -> str:
    """What the newest video is doing. One still being sent counts as none:
    only the page that sends it knows. A stuck one is taken up again."""
    sent = [v for v in videos if v["state"] != "sending"]
    if not sent:
        return "none"
    _take_up_again(database, sent[0])
    return str(sent[0]["state"])


def _ready(videos: list[dict]) -> Optional[dict]:
    return next((v for v in videos if v["state"] == "ready"), None)


def _video_state(database: Any, videos: list[dict]) -> str:
    """For a list: "ready" as soon as any video plays, because then the fix
    can be sent; else what the newest one is doing."""
    newest = _newest(database, videos)
    return "ready" if _ready(videos) else newest


def video_of(database: Any, fix_id: str) -> dict:
    """For one fix: the video that plays now, and what the newest one is
    doing, so a coach who changes a video sees it getting ready, or that it
    did not work."""
    videos = _videos(database, fix_id)
    ready = _ready(videos)
    return {"video": _newest(database, videos),
            "video_url": media.play_url(ready["bucket"], ready["path"]) if ready else None}


def has_video(database: Any, fix_id: str) -> bool:
    return _video_state(database, _videos(database, fix_id)) in ("ready", "preparing")


def begin_video(database: Any, coach_id: str, fix_id: str, parts: Any) -> dict:
    _mine(database, FIXES, coach_id, fix_id)
    if not isinstance(parts, int) or not 1 <= parts <= MAX_PARTS:
        raise PracticeError("TOO_LONG", "This video is too long.")
    _clear_abandoned(database, coach_id)
    made = rows(table(database, VIDEOS).insert(
        {"coach_id": coach_id, "fix_id": fix_id, "state": "sending", "parts": parts,
         "attempts": 0}))[0]
    return {"id": made["id"]}


def _part_key(video: dict, number: int) -> str:
    return f"{media.folder(video['coach_id'])}/parts/{video['id']}/{number:03d}"


def _my_video(database: Any, coach_id: str, video_id: str) -> dict:
    found = one(table(database, VIDEOS).select("*").eq("id", video_id).eq("coach_id", coach_id))
    if not found:
        raise not_found()
    return found


def store_part(database: Any, coach_id: str, video_id: str, number: int, body: bytes) -> None:
    """One part. Sending the same part twice is fine: the phone tries again
    when the network drops."""
    video = _my_video(database, coach_id, video_id)
    if video["state"] != "sending" or not 0 <= number < int(video["parts"]):
        raise not_found()
    if not body or len(body) > MAX_PART_BYTES:
        raise PracticeError("INVALID_INPUT", "This part is empty or too large.")
    key = _part_key(video, number)
    if video.get("bucket"):
        # Some storage refuses to write over a file, so a second try clears it.
        media.delete(video["bucket"], [key])
    bucket = media.store(key, body, "application/octet-stream")
    if not video.get("bucket"):
        table(database, VIDEOS).update({"bucket": bucket}).eq("id", video_id).execute()


def finish_video(database: Any, coach_id: str, video_id: str) -> dict:
    """All parts are here: join and convert them in the background."""
    video = _my_video(database, coach_id, video_id)
    if video["state"] == "sending":
        table(database, VIDEOS).update({"state": "preparing", "updated_at": now()}) \
            .eq("id", video_id).eq("state", "sending").execute()
        _pool.submit(prepare_video, database, video_id)
    return {"id": video_id, "fix_id": video["fix_id"]}


def _take_up_again(database: Any, video: dict) -> None:
    """A video left "preparing" by a server that stopped: one caller takes it."""
    if video["state"] != "preparing" or not _older(video.get("updated_at"), _STALE):
        return
    taken = rows(table(database, VIDEOS).update({"updated_at": now()})
                 .eq("id", video["id"]).eq("updated_at", video["updated_at"]))
    if taken:
        _pool.submit(prepare_video, database, str(video["id"]))


def _older(moment: Any, age: timedelta) -> bool:
    try:
        then = datetime.fromisoformat(str(moment).replace("Z", "+00:00"))
    except ValueError:
        return False
    return datetime.now(timezone.utc) - then > age


def prepare_video(database: Any, video_id: str) -> None:
    """Join the parts, convert, store, and retire the fix's older videos."""
    video = one(table(database, VIDEOS).select("*").eq("id", video_id))
    if not video or video["state"] != "preparing":
        return
    attempts = int(video.get("attempts") or 0) + 1
    _mark(database, video_id, attempts=attempts)
    try:
        bucket, key = _convert(database, video)
    except subprocess.CalledProcessError:
        logger.error("coach video %s is not a video we can read", video_id, exc_info=True)
        _mark(database, video_id, state="failed")
        _drop_parts(video)
        return
    except Exception:
        logger.error("coach video %s failed, try %s", video_id, attempts, exc_info=True)
        if attempts >= _ATTEMPTS:
            _mark(database, video_id, state="failed")
        return
    _mark(database, video_id, state="ready", bucket=bucket, path=key)
    _drop_parts(video)
    _retire(database, video)


def _mark(database: Any, video_id: str, **changes: Any) -> None:
    table(database, VIDEOS).update({**changes, "updated_at": now()}).eq("id", video_id).execute()


def _convert(database: Any, video: dict) -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as root:
        source, dest = Path(root) / "source", Path(root) / "video.mp4"
        with source.open("wb") as joined:
            for number in range(int(video["parts"])):
                joined.write(media.read(video["bucket"], _part_key(video, number)))
        media.playable_video(source, dest, lambda: _mark(database, video["id"]))
        key = f"{media.folder(video['coach_id'])}/videos/{uuid.uuid4()}.mp4"
        return media.store(key, dest.read_bytes(), media.VIDEO_TYPE), key


def _drop_parts(video: dict) -> None:
    """The parts are spare once the video is made; a miss is only untidy."""
    if not video.get("bucket"):
        return
    try:
        media.delete(video["bucket"], [_part_key(video, n) for n in range(int(video["parts"]))])
    except Exception:
        logger.warning("parts of coach video %s were not deleted", video["id"], exc_info=True)


def _retire(database: Any, kept: dict) -> None:
    for old in _videos(database, kept["fix_id"]):
        if old["id"] == kept["id"] or str(old["created_at"]) > str(kept["created_at"]):
            continue
        _forget(database, old)


def _forget(database: Any, video: dict) -> None:
    try:
        if video.get("path"):
            media.delete(video["bucket"], [video["path"]])
        else:
            _drop_parts(video)
        table(database, VIDEOS).delete().eq("id", video["id"]).execute()
    except Exception:
        logger.warning("old coach video %s was not deleted", video["id"], exc_info=True)


def _clear_abandoned(database: Any, coach_id: str) -> None:
    """Uploads the coach started and never finished."""
    for video in rows(table(database, VIDEOS).select("*").eq("coach_id", coach_id)
                      .eq("state", "sending")):
        if _older(video.get("created_at"), _ABANDONED):
            _forget(database, video)
