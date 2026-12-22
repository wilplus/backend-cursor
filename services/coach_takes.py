"""The practice loop between a student and their coach.

The student records a take for a prompt. The coach hears it and answers with
one tap: it sounds good, or one thing to fix, which sends the student that
fix's video. The student tries again, and the coach says better or not yet.
Then comes the next prompt. The takes for one prompt, first try to last, are
a round (``coach_takes.round_id``).

Recording never waits for the coach: a student may record a waiting take
again, and the new one takes its place.

The coach's own ear decides. Nothing here guesses for them.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Iterable, Optional

from services import coach_practice as practice
from services import practice_media as media
from services.coach_practice import PracticeError, not_found, now, one, rows, table

logger = logging.getLogger(__name__)

TAKES = "coach_takes"
#: The answers that end a round, and the ones that ask for another try.
DONE = ("good", "better")
FIRST_ANSWERS, RETRY_ANSWERS = ("good", "fix"), ("better", "not_yet")
_ROUNDS_SHOWN = 10
_CHUNK = 100
_UNIQUE_VIOLATION = "23505"


def _in_chunks(database: Any, name: str, columns: str, column: str, values: Iterable[str]) -> list[dict]:
    wanted = sorted(set(values))
    found: list[dict] = []
    for start in range(0, len(wanted), _CHUNK):
        found += rows(table(database, name).select(columns)
                      .in_(column, wanted[start:start + _CHUNK]))
    return found


# ── Who teaches whom ───────────────────────────────────────────────────────

def _joined_threads(database: Any, student_id: str) -> list[dict]:
    """The student's chats made through someone's link, newest first."""
    seats = rows(table(database, "chat_members").select("thread_id").eq("user_id", student_id))
    threads = _in_chunks(database, "chat_threads", "id,link_id,created_at", "id",
                         [str(seat["thread_id"]) for seat in seats])
    return sorted((t for t in threads if t.get("link_id")),
                  key=lambda t: str(t.get("created_at")), reverse=True)


def coach_of(database: Any, student_id: str) -> Optional[dict]:
    """The student's coach: whose link they joined through last."""
    threads = _joined_threads(database, student_id)
    links = _in_chunks(database, "chat_links", "id,user_id", "id",
                       [str(t["link_id"]) for t in threads])
    owners = {str(link["id"]): str(link["user_id"]) for link in links}
    found = _in_chunks(database, practice.ROOMS, "*", "user_id", set(owners.values()) - {student_id})
    rooms = {str(room["user_id"]): room for room in found}
    coaches = (rooms.get(owners.get(str(thread["link_id"]), "")) for thread in threads)
    return next((coach for coach in coaches if coach and practice.is_on(coach)), None)


def _students(database: Any, coach_id: str) -> dict[str, dict]:
    """The people who joined through the coach's links, by user id."""
    links = rows(table(database, "chat_links").select("id").eq("user_id", coach_id))
    threads = _in_chunks(database, "chat_threads", "id,created_at", "link_id",
                         [str(link["id"]) for link in links])
    joined = {str(t["id"]): t.get("created_at") for t in threads}
    seats = _in_chunks(database, "chat_members", "thread_id,user_id,display_name", "thread_id", joined)
    return {str(s["user_id"]): {"id": str(s["user_id"]), "name": s.get("display_name") or "",
                                "joined_at": joined[str(s["thread_id"])]}
            for s in seats if s.get("user_id") and str(s["user_id"]) != coach_id}


# ── The student's screen ───────────────────────────────────────────────────

def _takes(database: Any, coach_id: str, student_id: str) -> list[dict]:
    """Newest first."""
    return rows(table(database, TAKES).select("*").eq("coach_id", coach_id)
                .eq("student_id", student_id).order("created_at", desc=True).limit(500))


def _next_prompt(prompts: list[dict], takes: list[dict]) -> Optional[dict]:
    """The first prompt the student has not finished; once all are finished,
    the one finished longest ago, so there is always something to record."""
    finished: dict[str, str] = {}
    for take in takes:
        if take.get("answer") in DONE and take.get("prompt_id"):
            finished.setdefault(str(take["prompt_id"]), str(take["created_at"]))
    return min(prompts, key=lambda p: finished.get(str(p["id"]), ""), default=None)


def _step(latest: Optional[dict]) -> str:
    if latest is None:
        return "record"
    return "waiting" if latest["state"] == "waiting" else str(latest["answer"])


def _round(takes: list[dict], take: dict) -> list[dict]:
    return [t for t in takes if t["round_id"] == take["round_id"]]


def _playable(take: Optional[dict]) -> Optional[dict]:
    if not take:
        return None
    return {"id": take["id"], "created_at": take["created_at"],
            "url": media.play_url(take["bucket"], take["path"])}


def _before(takes: list[dict], take: dict) -> Optional[dict]:
    """The round's first try, when this take is a later one."""
    first = _round(takes, take)[-1]
    return first if first["id"] != take["id"] else None


def _shown_fix(database: Any, fix_id: Any, *, with_video: bool) -> Optional[dict]:
    if not fix_id:
        return None
    row = one(table(database, practice.FIXES).select("id,title").eq("id", str(fix_id)))
    if not row:
        return None
    video = practice.video_of(database, str(fix_id)) if with_video else {}
    return {"id": row["id"], "title": row["title"], **video}


def student_view(database: Any, coach: dict, student_id: str) -> dict:
    coach_id = str(coach["user_id"])
    takes = _takes(database, coach_id, student_id)
    latest = takes[0] if takes else None
    step = _step(latest)
    view: dict = {"role": "student", "coach": {"name": coach["name"]}, "step": step,
                  "take": _playable(latest), "before": None, "fix": None}
    if latest is None or step in DONE:
        view["prompt"] = _next_prompt(practice.prompts(database, coach_id), takes)
    else:
        view["prompt"] = {"id": latest["prompt_id"], "text": latest["prompt_text"]}
    if latest is not None:
        view["before"] = _playable(_before(takes, latest))
        view["fix"] = _shown_fix(database, latest.get("fix_id"), with_video=step in ("fix", "not_yet"))
    return view


# ── A new take ─────────────────────────────────────────────────────────────

def _prompt_for(database: Any, coach_id: str, takes: list[dict], shown: Any) -> dict:
    """The prompt the student had on screen, even if the coach has just
    removed it; else the one that is next."""
    if shown:
        found = one(table(database, practice.PROMPTS).select("id,text")
                    .eq("id", str(shown)).eq("coach_id", coach_id))
        if found:
            return found
    return _next_prompt(practice.prompts(database, coach_id), takes) or {"id": None, "text": ""}


def _replace_waiting(database: Any, waiting: dict, new: dict) -> bool:
    """Put the new take in the waiting one's place, under a new id, so an
    answer to the old one can never land on a take the coach has not heard.
    False when the coach answered it meanwhile."""
    changed = rows(table(database, TAKES).update({**new, "created_at": now()})
                   .eq("id", waiting["id"]).eq("state", "waiting"))
    if not changed:
        return False
    try:
        media.delete(waiting["bucket"], [waiting["path"]])
    except Exception:
        logger.warning("replaced take %s was not deleted", waiting["id"], exc_info=True)
    return True


def _save(database: Any, coach_id: str, student_id: str, shown: Any, new: dict) -> bool:
    takes = _takes(database, coach_id, student_id)
    latest = takes[0] if takes else None
    step = _step(latest)
    if latest is not None and step == "waiting":
        return _replace_waiting(database, latest, new)
    if latest is not None and step not in DONE:
        about = {"round_id": latest["round_id"], "prompt_id": latest["prompt_id"],
                 "prompt_text": latest["prompt_text"]}
    else:
        prompt = _prompt_for(database, coach_id, takes, shown)
        about = {"round_id": str(uuid.uuid4()), "prompt_id": prompt["id"],
                 "prompt_text": prompt["text"]}
    try:
        rows(table(database, TAKES).insert({**new, **about, "coach_id": coach_id,
                                            "student_id": student_id, "state": "waiting",
                                            "answer": None, "fix_id": None}))
    except Exception as error:
        # Two takes at once: the other one is waiting now, so this replaces it.
        if _UNIQUE_VIOLATION not in str(error):
            raise
        return False
    return True


def add_take(database: Any, coach: dict, student_id: str, audio: bytes, content_type: str,
             prompt_id: Any = None) -> dict:
    coach_id = str(coach["user_id"])
    take_id = str(uuid.uuid4())
    body, kind = media.playable_take(audio, content_type)
    suffix = "m4a" if kind == media.TAKE_TYPE else "webm"
    key = f"{media.folder(student_id)}/takes/{take_id}.{suffix}"
    new = {"id": take_id, "bucket": media.store(key, body, kind), "path": key}
    if not (_save(database, coach_id, student_id, prompt_id, new)
            or _save(database, coach_id, student_id, prompt_id, new)):
        raise PracticeError("NOT_SAVED", "Could not save the recording.", 503)
    return student_view(database, coach, student_id)


# ── The coach's screens ────────────────────────────────────────────────────

def _listed(student: dict, takes: list[dict]) -> dict:
    """One row of the coach's list. Takes come newest first."""
    latest = takes[0] if takes else {}
    return {**student, "waiting": latest.get("state") == "waiting", "takes": len(takes),
            "last_at": latest.get("created_at"), "last_answer": latest.get("answer")}


def coach_students(database: Any, coach_id: str) -> list[dict]:
    """Everyone who joined: whoever waits longest first, then the latest."""
    takes: dict[str, list[dict]] = {}
    for take in rows(table(database, TAKES).select("id,student_id,state,answer,created_at")
                     .eq("coach_id", coach_id).order("created_at", desc=True).limit(5000)):
        takes.setdefault(str(take["student_id"]), []).append(take)
    listed = [_listed(student, takes.get(key, []))
              for key, student in _students(database, coach_id).items()]
    waiting = sorted((s for s in listed if s["waiting"]), key=lambda s: str(s["last_at"]))
    rest = sorted((s for s in listed if not s["waiting"]),
                  key=lambda s: str(s["last_at"] or s["joined_at"] or ""), reverse=True)
    return waiting + rest


def coach_student(database: Any, coach_id: str, student_id: str) -> dict:
    student = _students(database, coach_id).get(student_id)
    if not student:
        raise not_found()
    takes = _takes(database, coach_id, student_id)
    waiting = takes[0] if takes and takes[0]["state"] == "waiting" else None
    return {"id": student["id"], "name": student["name"],
            "waiting": _to_answer(database, takes, waiting) if waiting else None,
            "rounds": _past_rounds(database, takes, waiting)}


def _sent_fix(takes: list[dict], take: dict) -> Optional[str]:
    """The fix the student is working on in this round, if any."""
    return next((str(t["fix_id"]) for t in _round(takes, take) if t.get("fix_id")), None)


def _to_answer(database: Any, takes: list[dict], take: dict) -> dict:
    return {"take": _playable(take), "prompt": take["prompt_text"],
            "before": _playable(_before(takes, take)),
            "fix": _shown_fix(database, _sent_fix(takes, take), with_video=False)}


def _past_rounds(database: Any, takes: list[dict], waiting: Optional[dict]) -> list[dict]:
    """The rounds already answered, newest first: the first try and the last."""
    seen: dict[str, dict] = {}
    for take in takes:
        if waiting and take["round_id"] == waiting["round_id"]:
            continue
        seen.setdefault(str(take["round_id"]), take)
    shown = []
    for last in list(seen.values())[:_ROUNDS_SHOWN]:
        shown.append({"prompt": last["prompt_text"], "answer": last["answer"],
                      "take": _playable(last), "before": _playable(_before(takes, last)),
                      "fix": _shown_fix(database, _sent_fix(takes, last), with_video=False)})
    return shown


def _fix_for(database: Any, coach_id: str, takes: list[dict], take: dict, answer: str,
             fix_id: Any) -> Optional[str]:
    if answer in DONE:
        return None
    if answer == "not_yet":
        return _sent_fix(takes, take)
    chosen = one(table(database, practice.FIXES).select("id").eq("id", str(fix_id or ""))
                 .eq("coach_id", coach_id).is_("removed_at", "null")) if fix_id else None
    if not chosen:
        raise PracticeError("PICK_ONE", "Pick one thing to fix.")
    if not practice.has_video(database, str(chosen["id"])):
        raise PracticeError("NO_VIDEO", "This one has no video yet.", 409)
    return str(chosen["id"])


def answer_take(database: Any, coach_id: str, take_id: str, answer: Any, fix_id: Any = None) -> dict:
    """The coach's one tap. A take answered or recorded again meanwhile is
    refused (409), so the coach hears the new one first."""
    take = one(table(database, TAKES).select("*").eq("id", take_id).eq("coach_id", coach_id))
    if not take or take["state"] != "waiting":
        raise PracticeError("TAKE_CHANGED", "This recording was answered or replaced.", 409)
    takes = _takes(database, coach_id, str(take["student_id"]))
    allowed = RETRY_ANSWERS if _before(takes, take) else FIRST_ANSWERS
    if answer not in allowed:
        raise PracticeError("INVALID_INPUT", "Pick one of the answers.")
    fix = _fix_for(database, coach_id, takes, take, str(answer), fix_id)
    saved = rows(table(database, TAKES).update(
        {"state": "answered", "answer": answer, "fix_id": fix, "answered_at": now()})
        .eq("id", take_id).eq("state", "waiting"))
    if not saved:
        raise PracticeError("TAKE_CHANGED", "This recording was answered or replaced.", 409)
    return {"student_id": str(take["student_id"]), "answer": answer}
