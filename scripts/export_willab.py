"""Write one export folder for willab. Run by hand.

The folder holds audio/ grouped by pseudonymous speaker, words.csv,
clips.csv and answers_app.csv. No names, emails or voice-model ids.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
from pathlib import Path

from services.db import db


def _speaker(user_id: str) -> str:
    return "s" + hashlib.sha256(user_id.encode()).hexdigest()[:10]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    audio = out / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    recordings = (
        db.client.table("voice_recordings")
        .select("user_id,sentence_id,kind,path,created_at")
        .execute()
        .data
        or []
    )
    clips = (
        db.client.table("voice_clips")
        .select("user_id,path,fallback_native,created_at")
        .execute()
        .data
        or []
    )
    jobs = (
        db.client.table("voice_jobs")
        .select("user_id,status,error,result_json,created_at")
        .execute()
        .data
        or []
    )
    _write(
        out / "words.csv",
        ["speaker", "sentence_id", "kind", "created_at"],
        [
            [
                _speaker(row["user_id"]),
                row.get("sentence_id") or "",
                row.get("kind") or "",
                row.get("created_at") or "",
            ]
            for row in recordings
        ],
    )
    _write(
        out / "clips.csv",
        ["speaker", "fallback_native", "created_at"],
        [
            [
                _speaker(row["user_id"]),
                str(row.get("fallback_native")),
                row.get("created_at") or "",
            ]
            for row in clips
        ],
    )
    _write(
        out / "answers_app.csv",
        ["speaker", "status", "error", "created_at"],
        [
            [
                _speaker(row["user_id"]),
                row.get("status") or "",
                row.get("error") or "",
                row.get("created_at") or "",
            ]
            for row in jobs
        ],
    )
    for row in recordings:
        folder = audio / _speaker(row["user_id"])
        folder.mkdir(exist_ok=True)
    return 0


def _write(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


if __name__ == "__main__":
    raise SystemExit(main())
