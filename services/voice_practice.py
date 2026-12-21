"""Store a voice-chat recording and the job that follows it."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from services.db import db
from services.lab_audio_storage import put_lab_audio_bytes
from voice.content import consent, enrollment_lines, practice_sentences, ui_copy
from voice.settings import load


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


def open_session(user_id: str) -> dict:
    sentences = practice_sentences(include_draft=True)
    sentence = sentences[0] if sentences else None
    row = {
        "user_id": user_id,
        "current_sentence_id": sentence["id"] if sentence else None,
        "level": 1,
    }
    saved = db.client.table("voice_sessions").insert(row).execute()
    session = saved.data[0]
    return {
        "session_id": session["id"],
        "sentence": sentence,
        "progress": {"n": 1, "total": len(sentences)} if sentence else None,
        "enrollment": enrollment_lines(include_draft=True),
        "enrollment_count": _enrollment_count(user_id),
        "copy": ui_copy(),
        "consent": consent(),
        "has_consent": has_consent(user_id),
        "has_voice": _has_voice(user_id),
    }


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
    rows = (
        db.client.table("student_voice")
        .select("embedding_path")
        .eq("user_id", user_id)
        .execute()
    )
    return bool(rows.data and rows.data[0].get("embedding_path"))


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
    rows = (
        db.client.table("student_voice")
        .select("embedding_path,enrollment_paths")
        .eq("user_id", user_id)
        .execute()
    )
    if not rows.data:
        return
    db.client.table("student_voice").update(
        {"embedding_path": None, "enrollment_paths": []}
    ).eq("user_id", user_id).execute()
