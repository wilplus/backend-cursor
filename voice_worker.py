"""Claim queued voice jobs and run the pipeline."""

from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path

from services.db import db
from services.lab_audio_storage import (
    get_exact_storage_object_bytes,
    storage_provider,
)
from voice.align.mfa import AlignmentFailed, align
from voice.content import ui_copy
from voice.measure.clean import clean_pair
from voice.measure.signal import measure_wav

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
        audio = get_exact_storage_object_bytes(
            recording["path"],
            bucket=recording["bucket"],
            storage_provider=storage_provider(),
        )
    except Exception:
        logger.exception("voice recording could not be read")
        _finish(job["id"], "failed", None, "alignment_failed")
        return
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "take.webm"
        source.write_bytes(audio)
        try:
            analysis, _clone = clean_pair(source, Path(folder))
            lines.append(copy["matching"])
            _progress(job["id"], lines)
            align(analysis, recording.get("sentence_id") or "", Path(folder) / "align")
            lines.append(copy["measuring"])
            _progress(job["id"], lines)
            measure_wav(str(analysis))
        except AlignmentFailed:
            _finish(job["id"], "failed", None, "alignment_failed")
            return
        except Exception:
            logger.exception("voice job failed")
            _finish(job["id"], "failed", None, "alignment_failed")
            return
    _finish(job["id"], "failed", None, "voice_unavailable")


def loop() -> None:
    while True:
        job = claim()
        if job is None:
            time.sleep(1)
            continue
        run_job(job)


if __name__ == "__main__":
    loop()
