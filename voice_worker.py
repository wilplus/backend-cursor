"""Claim queued voice jobs and run the pipeline."""

from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path

from services.db import db
from services.lab_audio_storage import (
    get_exact_storage_object_bytes,
    put_lab_audio_bytes,
    storage_provider,
)
from voice.content import sentence_text, ui_copy
from voice.grok import GrokVoiceMissing, speak_for
from voice.ladder import pattern_in
from voice.measure.clean import to_wav

logger = logging.getLogger(__name__)


def _progress(job_id: str, lines: list[str]) -> None:
    db.client.table("voice_jobs").update(
        {
            "progress_json": lines,
            "status": "running",
        }
    ).eq("id", job_id).execute()


def _finish(job_id: str, status: str, result: dict | None, error: str | None) -> None:
    db.client.table("voice_jobs").update(
        {
            "status": status,
            "result_json": result,
            "error": error,
        }
    ).eq("id", job_id).execute()


def claim() -> dict | None:
    rows = (
        db.client.table("voice_jobs")
        .select("*")
        .eq("status", "queued")
        .order("created_at")
        .limit(1)
        .execute()
    )
    if not rows.data:
        return None
    job = rows.data[0]
    updated = (
        db.client.table("voice_jobs")
        .update({"status": "running", "attempts": int(job.get("attempts") or 0) + 1})
        .eq("id", job["id"])
        .eq("status", "queued")
        .execute()
    )
    return updated.data[0] if updated.data else None


def _voice_row(user_id: str) -> dict:
    rows = (
        db.client.table("student_voice")
        .select("*")
        .eq("user_id", user_id)
        .execute()
    )
    if rows.data:
        return rows.data[0]
    db.client.table("student_voice").upsert({"user_id": user_id}).execute()
    return {"user_id": user_id, "embedding_path": None, "enrollment_paths": []}


def _read_audio(recording: dict) -> bytes:
    return get_exact_storage_object_bytes(
        recording["path"],
        bucket=recording["bucket"],
        storage_provider=storage_provider(),
    )


def _enroll(job: dict, recording: dict, folder: Path) -> None:
    row = _voice_row(job["user_id"])
    paths = list(row.get("enrollment_paths") or [])
    if recording["path"] not in paths:
        paths.append(recording["path"])
    db.client.table("student_voice").upsert(
        {"user_id": job["user_id"], "enrollment_paths": paths}
    ).execute()
    if len(paths) < 6:
        _finish(job["id"], "done", {"enrollment_count": len(paths)}, None)
        return
    source = folder / "enroll.audio"
    source.write_bytes(_read_audio(recording))
    wav = to_wav(source, folder / "enroll.wav", 16000)
    pattern = pattern_in(str(wav))
    _finish(job["id"], "done", {"enrollment_count": len(paths), "pattern": pattern}, None)


def _practice(job: dict, recording: dict, folder: Path, copy: dict) -> None:
    if len(_voice_row(job["user_id"]).get("enrollment_paths") or []) < 6:
        _finish(job["id"], "failed", None, "voice_unavailable")
        return
    source = folder / "take.audio"
    source.write_bytes(_read_audio(recording))
    wav = to_wav(source, folder / "take.wav", 16000)
    _progress(job["id"], [copy["cleaning"], copy["measuring"]])
    spoken = sentence_text(recording.get("sentence_id") or "")
    if not spoken:
        _finish(job["id"], "failed", None, "alignment_failed")
        return
    pattern = pattern_in(str(wav))
    audio = speak_for(job["user_id"], spoken, pattern)
    key = f"voice/{job['user_id']}/{job['id']}.mp3"
    bucket = put_lab_audio_bytes(key, audio, "audio/mpeg")
    db.client.table("voice_clips").insert(
        {
            "job_id": job["id"],
            "user_id": job["user_id"],
            "path": key,
            "segments_json": [],
            "fallback_native": False,
        }
    ).execute()
    _finish(
        job["id"],
        "done",
        {"clip_path": key, "clip_bucket": bucket, "pattern": pattern, "segments": []},
        None,
    )


def run_job(job: dict) -> None:
    copy = ui_copy()
    lines = [copy["cleaning"]]
    _progress(job["id"], lines)
    recording = (
        db.client.table("voice_recordings")
        .select("*")
        .eq("id", job["recording_id"])
        .execute()
    ).data[0]
    try:
        with tempfile.TemporaryDirectory() as folder:
            if recording.get("kind") == "enroll":
                _enroll(job, recording, Path(folder))
            else:
                _practice(job, recording, Path(folder), copy)
    except GrokVoiceMissing:
        logger.exception("grok voice failed")
        _finish(job["id"], "failed", None, "alignment_failed")
    except Exception:
        logger.exception("voice job failed")
        _finish(job["id"], "failed", None, "alignment_failed")


def loop() -> None:
    while True:
        job = claim()
        if job is None:
            time.sleep(1)
            continue
        run_job(job)


if __name__ == "__main__":
    loop()
