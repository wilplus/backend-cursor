"""Store a voice-chat recording and the job that follows it."""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone

from services.db import db
from services.lab_audio_storage import put_lab_audio_bytes
from voice.content import (
    approved_enrollment,
    consent,
    enrollment_lines,
    practice_sentences,
    say_text,
    tip_text,
    ui_copy,
)
from voice.settings import load

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def email_allowed(email: str) -> bool:
    rows = (
        db.client.table("pilot_allowlist")
        .select("email")
        .eq("email", email.lower())
        .execute()
    )
    return bool(rows.data)


def can_use(email: str) -> bool:
    """Every signed-in person, once the enrollment lines are approved. Until then, the allowlist."""
    return bool(approved_enrollment()) or email_allowed(email)


def has_consent(user_id: str) -> bool:
    version = consent()["version"]
    rows = (
        db.client.table("voice_consents")
        .select("kind")
        .eq("user_id", user_id)
        .eq("text_version", version)
        .execute()
    )
    kinds = {row["kind"] for row in rows.data or []}
    return {"recording", "voice_clone"} <= kinds


def save_consent(user_id: str) -> None:
    version = consent()["version"]
    for kind in ("recording", "voice_clone"):
        db.client.table("voice_consents").upsert(
            {
                "user_id": user_id,
                "kind": kind,
                "text_version": version,
                "accepted_at": _now(),
            }
        ).execute()


def speaker_ref(user_id: str) -> str:
    rows = (
        db.client.table("student_voice")
        .select("user_id")
        .eq("user_id", user_id)
        .execute()
    )
    if not rows.data:
        db.client.table("student_voice").upsert(
            {"user_id": user_id, "enrollment_paths": []}
        ).execute()
    return user_id


def next_target(current_target, sentence_id, pattern, sentence_ids):
    """What the coach says after a take, and which sentence comes next.

    A first take with one thing to work on stays on the sentence. A clean
    first take, and every retry, opens the next sentence.
    """
    first = not current_target
    if first and pattern:
        return sentence_id, pattern, "tip"
    say = "sounds_right" if first else ("move_on" if pattern else "fixed")
    if sentence_id not in sentence_ids:
        return sentence_id, None, say
    index = sentence_ids.index(sentence_id)
    if index + 1 >= len(sentence_ids):
        return sentence_id, None, say
    return sentence_ids[index + 1], None, say


def open_session(user_id: str, *, drafts: bool = True, session_id: str | None = None,
                 new: bool = False) -> dict:
    """Open a chat. A new chat goes on from the person's place on the ladder."""
    sentences = practice_sentences(include_draft=drafts)
    latest = _latest_session(user_id)
    session = _session(user_id, session_id) if session_id and not new else None
    if session is None and not new:
        session = latest
    if session is None:
        start = _sentence_by_id((latest or {}).get("current_sentence_id"), sentences)
        saved = db.client.table("voice_sessions").insert(
            {
                "user_id": user_id,
                "current_sentence_id": start["id"] if start else None,
                "level": 1,
            }
        ).execute()
        session = saved.data[0]
    sentence = _sentence_by_id(session.get("current_sentence_id"), sentences)
    return {
        "session_id": session["id"],
        "sentence": sentence,
        "retry": bool(session.get("current_target")),
        "progress": _progress(sentence, sentences),
        "enrollment": enrollment_lines(include_draft=drafts),
        "enrollment_count": _enrollment_count(user_id),
        "copy": ui_copy(),
        "say": {key: say_text(key, include_draft=drafts) for key in ("first_sentence", "next_sentence")},
        "consent": consent(),
        "has_consent": has_consent(user_id),
        "has_voice": _has_voice(user_id),
    }


def _progress(sentence: dict | None, sentences: list[dict]) -> dict | None:
    if not sentence:
        return None
    ids = [row["id"] for row in sentences]
    n = ids.index(sentence["id"]) + 1 if sentence["id"] in ids else 1
    return {"n": n, "total": len(sentences)}


def _session(user_id: str, session_id: str) -> dict | None:
    rows = (
        db.client.table("voice_sessions")
        .select("*")
        .eq("id", session_id)
        .eq("user_id", user_id)
        .execute()
    )
    return rows.data[0] if rows.data else None


def chats(user_id: str, drafts: bool = True) -> list[dict]:
    """The person's chats, newest first, named by the sentence they are on."""
    rows = (
        db.client.table("voice_sessions")
        .select("id,started_at,current_sentence_id")
        .eq("user_id", user_id)
        .order("started_at", desc=True)
        .limit(50)
        .execute()
    )
    sentences = practice_sentences(include_draft=drafts)
    out = []
    for row in rows.data or []:
        sentence = _sentence_by_id(row.get("current_sentence_id"), sentences)
        out.append(
            {
                "id": row["id"],
                "started_at": row.get("started_at"),
                "title": sentence["text"] if sentence else "",
                "progress": _progress(sentence, sentences),
            }
        )
    return out


def thread(user_id: str, session_id: str, drafts: bool = True) -> list[dict] | None:
    """Every practice take in one chat, with what the coach said and the two clips."""
    if _session(user_id, session_id) is None:
        return None
    recordings = (
        db.client.table("voice_recordings")
        .select("id,sentence_id,kind,created_at")
        .eq("user_id", user_id)
        .eq("session_id", session_id)
        .neq("kind", "enroll")
        .order("created_at")
        .execute()
    ).data or []
    ids = [row["id"] for row in recordings]
    jobs = {}
    if ids:
        for job in (
            db.client.table("voice_jobs")
            .select("id,recording_id,status,result_json,error")
            .eq("user_id", user_id)
            .in_("recording_id", ids)
            .execute()
        ).data or []:
            jobs[job["recording_id"]] = job
    sentences = {row["id"]: row["text"] for row in practice_sentences(include_draft=True)}
    return [_turn(row, jobs.get(row["id"]), sentences, drafts) for row in recordings]


def _turn(recording: dict, job: dict | None, sentences: dict, drafts: bool) -> dict:
    turn = {
        "recording_id": recording["id"],
        "sentence_id": recording.get("sentence_id"),
        "sentence": sentences.get(recording.get("sentence_id") or "", ""),
        "created_at": recording.get("created_at"),
        "job_id": (job or {}).get("id"),
        "status": (job or {}).get("status") or "queued",
        "error": (job or {}).get("error"),
    }
    result = (job or {}).get("result_json") or {}
    if turn["status"] == "done" and result.get("clip_path"):
        turn.update(
            {
                "pattern": result.get("pattern"),
                "word": result.get("word"),
                "say": coach_line(result, drafts),
                "take_url": f"/api/v2/voice/jobs/{turn['job_id']}/take",
                "clip_url": f"/api/v2/voice/jobs/{turn['job_id']}/clip",
            }
        )
    return turn


def coach_line(result: dict, drafts: bool) -> str | None:
    """The coach's words after a take. Only approved words, or drafts for the founder."""
    key = result.get("say")
    word = result.get("word") or ""
    if key == "tip" and result.get("pattern"):
        text = tip_text(str(result["pattern"]), 1, include_draft=drafts)
    elif key:
        text = say_text(str(key), include_draft=drafts)
    else:
        text = None
    if not text:
        return None
    return text.replace("{last_word}", word).replace("{word}", word)


def _latest_session(user_id: str) -> dict | None:
    rows = (
        db.client.table("voice_sessions")
        .select("*")
        .eq("user_id", user_id)
        .order("started_at", desc=True)
        .limit(1)
        .execute()
    )
    return rows.data[0] if rows.data else None


def _sentence_by_id(sentence_id: str | None, sentences: list[dict]) -> dict | None:
    for row in sentences:
        if row.get("id") == sentence_id:
            return row
    return sentences[0] if sentences else None


def remember_pattern(user_id: str, session_id: str | None, pattern: str | None) -> str | None:
    """Move the chat on the ladder. Returns what the coach says next."""
    if not session_id:
        return None
    rows = (
        db.client.table("voice_sessions")
        .select("id,current_sentence_id,current_target")
        .eq("id", session_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not rows.data:
        return None
    row = rows.data[0]
    ids = [item["id"] for item in practice_sentences(include_draft=True)]
    sentence_id, target, say = next_target(
        row.get("current_target"), row.get("current_sentence_id"), pattern, ids
    )
    db.client.table("voice_sessions").update(
        {"current_sentence_id": sentence_id, "current_target": target}
    ).eq("id", session_id).eq("user_id", user_id).execute()
    return say


def _enrollment_count(user_id: str) -> int:
    rows = (
        db.client.table("student_voice")
        .select("enrollment_paths")
        .eq("user_id", user_id)
        .execute()
    )
    if not rows.data:
        return 0
    return len(rows.data[0].get("enrollment_paths") or [])


def _has_voice(user_id: str) -> bool:
    return _enrollment_count(user_id) >= 6


def running_job_id(user_id: str) -> str | None:
    rows = (
        db.client.table("voice_jobs")
        .select("id")
        .eq("user_id", user_id)
        .in_("status", ["queued", "running"])
        .execute()
    )
    if not rows.data:
        return None
    return str(rows.data[0]["id"])


def running_job(user_id: str) -> bool:
    return running_job_id(user_id) is not None


def turns_this_minute(user_id: str) -> int:
    start = datetime.now(timezone.utc).timestamp() - 60
    rows = (
        db.client.table("voice_jobs")
        .select("id,created_at")
        .eq("user_id", user_id)
        .execute()
    )
    count = 0
    for row in rows.data or []:
        created = row.get("created_at") or ""
        try:
            stamp = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if stamp >= start:
            count += 1
    return count


def turns_today(user_id: str) -> int:
    start = (
        datetime.now(timezone.utc)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .isoformat()
    )
    rows = (
        db.client.table("voice_jobs")
        .select("id")
        .eq("user_id", user_id)
        .gte("created_at", start)
        .execute()
    )
    return len(rows.data or [])


def store_recording(
    user_id: str,
    audio: bytes,
    content_type: str,
    kind: str,
    session_id: str | None,
    sentence_id: str | None,
) -> dict:
    recording_id = str(uuid.uuid4())
    key = f"voice/{user_id}/{recording_id}"
    bucket = put_lab_audio_bytes(key, audio, content_type)
    db.client.table("voice_recordings").insert(
        {
            "id": recording_id,
            "user_id": user_id,
            "session_id": session_id,
            "sentence_id": sentence_id,
            "kind": kind,
            "path": key,
            "bucket": bucket,
        }
    ).execute()
    job = (
        db.client.table("voice_jobs")
        .insert(
            {
                "recording_id": recording_id,
                "user_id": user_id,
                "status": "queued",
                "idempotency_key": recording_id,
                "progress_json": [],
            }
        )
        .execute()
    )
    return {"job_id": job.data[0]["id"], "recording_id": recording_id}


def read_job(user_id: str, job_id: str) -> dict | None:
    rows = (
        db.client.table("voice_jobs")
        .select("*")
        .eq("id", job_id)
        .eq("user_id", user_id)
        .execute()
    )
    return rows.data[0] if rows.data else None


def daily_cap() -> int:
    return int(load()["limits"]["daily_turns_per_student"])


def minute_cap() -> int:
    return int(load()["limits"]["turns_per_minute"])


def delete_voice(user_id: str) -> None:
    """Forget the voice: the open model's voice, the enrollment list, and the reference file that voices from before 23 Dec 2026 have."""
    rows = (
        db.client.table("student_voice")
        .select("embedding_path,enrollment_paths")
        .eq("user_id", user_id)
        .execute()
    )
    if not rows.data:
        return
    embedding = str(rows.data[0].get("embedding_path") or "")
    if embedding.endswith(".npy"):
        stem = embedding[: -len(".npy")]
        for key in (embedding, f"{stem}-reference.mp3"):
            _delete_file(key)
    db.client.table("student_voice").update(
        {"embedding_path": None, "enrollment_paths": []}
    ).eq("user_id", user_id).execute()


def _delete_file(key: str) -> None:
    from services.lab_audio_storage import (
        delete_verified_lab_audio_object,
        get_exact_storage_object_bytes,
        storage_provider,
        target_bucket,
    )

    provider, bucket = storage_provider(), target_bucket()
    try:
        body = get_exact_storage_object_bytes(key, bucket=bucket, storage_provider=provider)
    except Exception:
        logger.info("voice file %s is already gone", key, exc_info=True)
        return
    delete_verified_lab_audio_object(
        key, bucket=bucket, storage_provider=provider,
        expected_sha256=hashlib.sha256(body).hexdigest(),
    )
