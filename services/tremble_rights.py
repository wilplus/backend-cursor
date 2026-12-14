"""N809. Only the offline operator supplies the current private permission register."""
import hashlib
import json
import os
import re
import stat
from datetime import datetime, timezone
from uuid import UUID

from services import corpus_split
from services.chats import _rows, _table


def register(path):
    if path is None:
        return {}
    with open(path, opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW)) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Use an operator-owned private rights file (chmod 600)")
        data = json.load(stream)
    grants, identities, voices, recordings = {}, {}, {}, set()
    now = datetime.now(timezone.utc)
    withdrawn = set(data["withdrawn_speakers"])
    for row in data["grants"]:
        for field in ("speaker_id", "session_id", "recording_id", "verified_by"):
            if str(UUID(row[field])) != row[field]:
                raise ValueError("Expected canonical UUID")
        for field in ("evidence_sha256", "identity_sha256", "upload_sha256"):
            if not re.fullmatch("[0-9a-f]{64}", row[field]):
                raise ValueError("Missing or invalid verification evidence")
        sid, speaker = row["session_id"], row["speaker_id"]
        key = row.get("principal_id", speaker)
        if str(UUID(key)) != key:
            raise ValueError("Invalid principal")
        identity = row["identity_sha256"]
        if (identities.setdefault(identity, (speaker, key)) != (speaker, key)
                or voices.setdefault(speaker, (identity, key)) != (identity, key)):
            raise ValueError("Conflicting speaker evidence")
        if (row["purpose"] != "tremble_training_and_evaluation" or row["withdrawn"] is not False
                or speaker in withdrawn or key in withdrawn
                or not datetime.fromisoformat(row["verified_at"]) <= now < datetime.fromisoformat(row["expires_at"])):
            continue
        if sid in grants or row["upload_sha256"] in recordings:
            raise ValueError("Duplicate recording permission")
        recordings.add(row["upload_sha256"])
        grants[sid] = row
    return grants


def registered(db, sid, rid):
    rows = _rows(_table(db, "corpus_import_registrations").select("basis_id")
                 .eq("session_id", sid).eq("recording_id", rid))
    if len(rows) != 1:
        return False
    bases = _rows(_table(db, "corpus_processing_bases").select("id")
                  .eq("id", rows[0]["basis_id"]).eq("covers_source", "training_import").is_("retired_at", "null"))
    return len(bases) == 1 and not _rows(_table(db, "processing_recording_attempts").select("recording_id")
                                         .eq("recording_id", rid).limit(1))


def external(db, take, rights):
    """Reopen the live register even when checking a previously extracted batch."""
    from services.ai_page import _recording
    sid, rid = str(take["id"]), str(take["recording_id"])
    grant = register(rights).get(sid)
    ctx = take.get("intake_context") or {}
    if (not grant or grant["recording_id"] != rid or take.get("owner_principal_id") or take.get("project_id")
            or ctx.get("archived_at") or ctx.get("acted") or take.get("analysis_state") != "ready"
            or grant["upload_sha256"] != ctx.get("upload_sha256")):
        return None
    speaker = grant["speaker_id"]
    rec = _recording(db, take)
    if (speaker != (ctx.get("admin_speaker") or {}).get("id") or speaker != ctx.get("speaker_label")
            or rec.get("recording_origin") != "admin_import" or str(rec.get("session_v2_id")) != sid
            or speaker != (rec.get("source_metadata") or {}).get("speaker_label") or not registered(db, sid, rid)):
        return None
    stored = corpus_split.read_speaker_split(db, speaker)
    key = grant.get("principal_id", speaker)
    if not stored or (key != speaker and stored["split"] != corpus_split.corpus_split(key)):
        return None
    digest = hashlib.sha256(json.dumps(grant, sort_keys=True).encode()).hexdigest()
    return key, digest, stored["split"]
