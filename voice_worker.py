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
from voice.align.mfa import AlignmentFailed, align
from voice.clip.compose import assemble
from voice.content import sentence_text, ui_copy
from voice.measure.clean import clean_pair, to_wav
from voice.measure.signal import measure_wav
from voice.tone import ToneMissing, convert, embedding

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
    pieces = []
    for index, path in enumerate(paths):
        raw = folder / f"enroll-{index}.audio"
        raw.write_bytes(
            get_exact_storage_object_bytes(
                path, bucket=recording["bucket"], storage_provider=storage_provider()
            )
        )
        pieces.append(to_wav(raw, folder / f"enroll-{index}.wav", 22050))
    listing = folder / "enroll.txt"
    listing.write_text("\n".join(f"file '{piece}'" for piece in pieces))
    joined = folder / "enrollment.wav"
    import subprocess

    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-af", "loudnorm", str(joined)],
        check=True,
        capture_output=True,
    )
    npy = embedding(joined, folder / "voice.npy")
    key = f"audio/voices/{job['user_id']}.npy"
    put_lab_audio_bytes(key, npy.read_bytes(), "application/octet-stream")
    db.client.table("student_voice").upsert(
        {"user_id": job["user_id"], "embedding_path": key, "enrollment_paths": paths}
    ).execute()
    _finish(job["id"], "done", {"embedding_path": key}, None)


def _practice(job: dict, recording: dict, folder: Path, copy: dict) -> None:
    row = _voice_row(job["user_id"])
    if not row.get("embedding_path"):
        _finish(job["id"], "failed", None, "voice_unavailable")
        return
    source = folder / "take.audio"
    source.write_bytes(_read_audio(recording))
    analysis, clone = clean_pair(source, folder)
    lines = [copy["cleaning"], copy["matching"]]
    _progress(job["id"], lines)
    spoken = sentence_text(recording.get("sentence_id") or "")
    if not spoken:
        raise AlignmentFailed("alignment_failed")
    align(analysis, spoken, folder / "align")
    lines.append(copy["measuring"])
    _progress(job["id"], lines)
    measure_wav(str(analysis))
    npy = folder / "voice.npy"
    npy.write_bytes(
        get_exact_storage_object_bytes(
            row["embedding_path"],
            bucket=recording["bucket"],
            storage_provider=storage_provider(),
        )
    )
    before = convert(clone, npy, folder / "before.wav")
    after = convert(clone, npy, folder / "after.wav")
    tip = _coach_tip(folder)
    clip = folder / "clip.mp3"
    built = assemble(
        {"tip": tip, "before": before, "after": after, "sentence": after},
        clip,
    )
    key = f"voice/{job['user_id']}/{job['id']}.mp3"
    bucket = put_lab_audio_bytes(key, clip.read_bytes(), "audio/mpeg")
    db.client.table("voice_clips").insert(
        {
            "job_id": job["id"],
            "user_id": job["user_id"],
            "path": key,
            "segments_json": built["segments"],
            "fallback_native": tip.name == "tip-silence.wav",
        }
    ).execute()
    _finish(
        job["id"],
        "done",
        {
            "clip_path": key,
            "clip_bucket": bucket,
            "segments": built["segments"],
            "fallback_native": tip.name == "tip-silence.wav",
        },
        None,
    )


def _coach_tip(folder: Path) -> Path:
    coach = Path(__file__).resolve().parent / "content" / "coach_audio"
    found = sorted(coach.glob("*.wav")) + sorted(coach.glob("*.mp3"))
    if found:
        return found[0]
    silence = folder / "tip-silence.wav"
    import subprocess

    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "0.4", str(silence)],
        check=True,
        capture_output=True,
    )
    return silence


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
    except (AlignmentFailed, ToneMissing):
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
