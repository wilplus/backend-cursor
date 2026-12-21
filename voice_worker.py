"""Claim queued voice jobs and run the pipeline.

Enrollment: after the 6th line, ElevenLabs makes one reference file and the
open model keeps the voice from it. Practice: the reading voice says the
sentence the native way, the open model makes it sound like the person, and
that line is made once per sentence and reused.
"""

from __future__ import annotations

import logging
import tempfile
import time
import uuid
from pathlib import Path

from services.db import db
from services.lab_audio_storage import (
    get_exact_storage_object_bytes,
    put_lab_audio_bytes,
    storage_provider,
    target_bucket,
)
from services.voice_practice import remember_pattern
from voice import reader, tone
from voice.content import enrollment_lines, sentence_text, ui_copy
from voice.elevenlabs import ReferenceMissing, reference_for
from voice.ladder import last_word, pattern_in
from voice.measure.clean import reference_wav, to_wav
from voice.measure.signal import measure_wav

logger = logging.getLogger(__name__)
VOICE_FAILURES = (ReferenceMissing, reader.ReaderMissing, tone.ToneMissing)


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


def _enroll(job: dict, recording: dict, folder: Path, copy: dict) -> None:
    row = _voice_row(job["user_id"])
    paths = list(row.get("enrollment_paths") or [])
    if recording["path"] not in paths:
        paths.append(recording["path"])
    db.client.table("student_voice").upsert(
        {"user_id": job["user_id"], "enrollment_paths": paths}
    ).execute()
    if len(paths) >= 6:
        _progress(job["id"], [copy["cleaning"], copy["learning_voice"]])
        _ensure_voice(job["user_id"], folder)
    _finish(job["id"], "done", {"enrollment_count": len(paths)}, None)


def _practice(job: dict, recording: dict, folder: Path, copy: dict) -> None:
    user_id = job["user_id"]
    if len(_voice_row(user_id).get("enrollment_paths") or []) < 6:
        _finish(job["id"], "failed", None, "voice_unavailable")
        return
    sentence_id = recording.get("sentence_id") or ""
    spoken = sentence_text(sentence_id)
    if not spoken:
        _finish(job["id"], "failed", None, "alignment_failed")
        return
    source = folder / "take.audio"
    source.write_bytes(_read_audio(recording))
    wav = to_wav(source, folder / "take.wav", 16000)
    _progress(job["id"], [copy["cleaning"], copy["measuring"]])
    measured = measure_wav(str(wav))
    pattern = pattern_in(measured)
    _progress(job["id"], [copy["cleaning"], copy["measuring"], copy["making_clip"]])
    line = _line_for(user_id, job["id"], sentence_id, spoken, float(measured["median_hz"]), folder)
    say = remember_pattern(user_id, recording.get("session_id"), pattern)
    _finish(
        job["id"],
        "done",
        {
            "clip_path": line["path"],
            "clip_bucket": line["bucket"],
            "pattern": pattern,
            "say": say,
            "word": last_word(spoken) if pattern else None,
            "sentence_id": sentence_id,
            "segments": [],
        },
        None,
    )


def _line_for(user_id: str, job_id: str, sentence_id: str, text: str, median_hz: float, folder: Path) -> dict:
    """The sentence in the person's voice, said the native way. Made once, then reused."""
    embedding_key = _ensure_voice(user_id, folder)
    key = f"{Path(embedding_key).with_suffix('')}/lines/{sentence_id}.mp3"
    cached = (
        db.client.table("voice_clips")
        .select("path")
        .eq("user_id", user_id)
        .eq("path", key)
        .limit(1)
        .execute()
    )
    if cached.data:
        return {"path": key, "bucket": target_bucket()}
    npy = folder / "voice.npy"
    npy.write_bytes(_storage_bytes(embedding_key))
    read = reader.read(text, reader.voice_for(median_hz), folder / "read.wav")
    converted = tone.convert(read, npy, folder / "line.wav")
    mp3 = to_wav(converted, folder / "line.mp3", 44100)
    bucket = put_lab_audio_bytes(key, mp3.read_bytes(), "audio/mpeg")
    db.client.table("voice_clips").insert(
        {
            "job_id": job_id,
            "user_id": user_id,
            "path": key,
            "segments_json": [],
            "fallback_native": False,
        }
    ).execute()
    return {"path": key, "bucket": bucket}


def _ensure_voice(user_id: str, folder: Path) -> str:
    """The stored voice of the open model, made once from the ElevenLabs reference file."""
    row = _voice_row(user_id)
    current = str(row.get("embedding_path") or "")
    if current.endswith(".npy"):
        return current
    paths = list(row.get("enrollment_paths") or [])
    if len(paths) < 6:
        raise ReferenceMissing("voice_unavailable")
    parts = []
    for index, path in enumerate(paths):
        part = folder / f"enroll-{index}"
        part.write_bytes(_read_audio({"path": path, "bucket": _bucket(path)}))
        parts.append(part)
    text = " ".join(line["text"] for line in enrollment_lines(include_draft=True))
    reference = reference_for(user_id, reference_wav(parts, folder).read_bytes(), text)
    stem = f"voice/{user_id}/voice-{uuid.uuid4().hex[:8]}"
    put_lab_audio_bytes(f"{stem}-reference.mp3", reference, "audio/mpeg")
    mp3 = folder / "reference.mp3"
    mp3.write_bytes(reference)
    npy = tone.embedding(to_wav(mp3, folder / "reference.wav", 44100), folder / "voice.npy")
    key = f"{stem}.npy"
    put_lab_audio_bytes(key, npy.read_bytes(), "application/octet-stream")
    db.client.table("student_voice").update({"embedding_path": key}).eq("user_id", user_id).execute()
    return key


def _storage_bytes(key: str) -> bytes:
    return get_exact_storage_object_bytes(key, bucket=target_bucket(), storage_provider=storage_provider())


def _bucket(path: str) -> str:
    rows = (
        db.client.table("voice_recordings")
        .select("bucket")
        .eq("path", path)
        .limit(1)
        .execute()
    )
    if rows.data and rows.data[0].get("bucket"):
        return rows.data[0]["bucket"]
    return target_bucket()


def run_job(job: dict) -> None:
    copy = ui_copy()
    _progress(job["id"], [copy["cleaning"]])
    recording = (
        db.client.table("voice_recordings")
        .select("*")
        .eq("id", job["recording_id"])
        .execute()
    ).data[0]
    try:
        with tempfile.TemporaryDirectory() as folder:
            if recording.get("kind") == "enroll":
                _enroll(job, recording, Path(folder), copy)
            else:
                _practice(job, recording, Path(folder), copy)
    except VOICE_FAILURES:
        logger.exception("voice is not available")
        _finish(job["id"], "failed", None, "voice_unavailable")
    except Exception:
        logger.exception("voice job failed")
        _finish(job["id"], "failed", None, "alignment_failed")


def warm() -> None:
    """Load the reading voice and the open model before the first job."""
    try:
        reader.pipeline()
        tone.converter()
    except Exception:
        logger.exception("voice models did not load at start")


def loop() -> None:
    warm()
    while True:
        job = claim()
        if job is None:
            time.sleep(1)
            continue
        run_job(job)


if __name__ == "__main__":
    loop()
