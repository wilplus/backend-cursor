"""Private replay and erasure for the archived baseline pilot."""
from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any
from uuid import UUID

from postgrest.types import ReturnMethod

from config import Config
from services import experiments

MODES = ("initial", "on_demand", "refresh")
VALENCES = ("pleasant", "unpleasant", "neutral", "mixed", "unsure")
ENERGIES = ("low", "low_to_medium", "medium", "medium_to_high", "high", "unsure")
_PAGE_SIZE = 50
_PROGRESS = "experiment_baseline_progress"


def error(code: str, status: int) -> experiments.ExperimentsError:
    return experiments.ExperimentsError(code, code, status)


def enabled(user_id: str) -> None:
    if not Config.EXPERIMENT_BASELINE_PILOT_ENABLED or user_id.lower() not in Config.EXPERIMENT_BASELINE_PILOT_USER_IDS:
        raise error("PILOT_UNAVAILABLE", 404)


def _text(value: Any, maximum: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= maximum


def _prompt(item: Any) -> dict:
    required = {"id", "prompt", "intended_energy"}
    if (not isinstance(item, dict)
            or not required <= item.keys() <= required | {"intended_valence", "partition"}
            or not _text(item["id"], 80) or not _text(item["prompt"], 2000)
            or item.get("intended_valence") not in (None, "pleasant", "unpleasant")
            or item["intended_energy"] not in ENERGIES[:-1]
            or item.get("partition", "calibration") not in ("calibration", "held_out")):
        raise ValueError("invalid pilot prompt")
    normalized = " ".join(unicodedata.normalize("NFKC", item["prompt"]).casefold().split())
    return {"partition": "calibration", **item, "prompt_sha256": hashlib.sha256(normalized.encode()).hexdigest()}


def protocol(language: str) -> dict | None:
    """Validate the operator-supplied, approved disclosure and prompt set."""
    try:
        value = json.loads(Config.EXPERIMENT_BASELINE_PILOT_PROTOCOL)
        if not isinstance(value, dict) or language not in ("en", "pl"):
            return None
        value = value.get(language) if set(value) == {"en", "pl"} else value
        if not isinstance(value, dict) or set(value) != {"version", "disclosure", "prompts"}:
            return None
        disclosure, prompts = value["disclosure"], value["prompts"]
        if (not _text(value["version"], 80)
                or not isinstance(disclosure, dict) or set(disclosure) != {"version", "recording", "purpose", "use"}
                or not _text(disclosure["version"], 80)
                or any(not _text(disclosure[key], 2000) for key in ("recording", "purpose", "use"))
                or not isinstance(prompts, list) or len(prompts) != 2):
            return None
        prompts = [_prompt(item) for item in prompts]
    except (ValueError, TypeError):
        return None
    if ([p["intended_energy"] for p in prompts] != ["low", "high"]
            or prompts[0]["id"] == prompts[1]["id"]
            or prompts[0]["prompt_sha256"] == prompts[1]["prompt_sha256"]):
        return None
    return {**value, "prompts": prompts}


def volunteer(database: Any, user_id: str) -> str | None:
    rows = experiments._data(database.client.table(experiments.KEYS).select("volunteer_id")
                             .eq("user_id", user_id).limit(1).execute())
    return str(rows[0]["volunteer_id"]) if rows else None


def _runs(database: Any, owner: str):
    return database.client.table(_PROGRESS).select("*").eq("volunteer_id", owner)


def _latest(database: Any, owner: str, mode: str) -> dict | None:
    rows = experiments._data(_runs(database, owner).eq("mode", mode)
                             .order("created_at", desc=True).order("id", desc=True).limit(1).execute())
    return rows[0] if rows else None


def _public_run(row: dict) -> dict:
    next_step = None
    if row["next_step_id"]:
        next_step = {"id": row["next_step_id"], "prompt": row["next_prompt"],
                     "state": row["next_step_state"]}
    return {**{key: row[key] for key in ("id", "mode", "protocol_version", "created_at", "completed_at")},
            "next_step": next_step}


def status(database: Any, user_id: str, language: str) -> dict:
    owner = volunteer(database, user_id)
    rows = {mode: _latest(database, owner, mode) if owner else None for mode in MODES}
    initial = rows["initial"]
    settings = protocol(language)
    return {
        "entry_allowed": bool(initial and initial["completed_at"]),
        "disclosure": settings["disclosure"] if settings else None,
        "runs": {mode: _public_run(row) if row else None for mode, row in rows.items()},
    }


def history(database: Any, user_id: str, mode: str, offset: int = 0) -> dict:
    if mode not in MODES or not 0 <= offset <= 2_147_483_647 - _PAGE_SIZE:
        raise error("PILOT_INPUT", 400)
    owner = volunteer(database, user_id)
    rows = experiments._data(
        _runs(database, owner).eq("mode", mode).order("created_at", desc=True).order("id", desc=True)
        .range(offset, offset + _PAGE_SIZE - 1).execute()
    ) if owner else []
    return {"runs": [_public_run(row) for row in rows],
            "next_offset": offset + _PAGE_SIZE if len(rows) == _PAGE_SIZE else None}


def _uuid(value: Any) -> str:
    if isinstance(value, str):
        try:
            return str(UUID(value))
        except ValueError:
            pass
    raise error("PILOT_INPUT", 400)


def _owned_run(database: Any, user_id: str, run_id: str) -> str:
    owner = volunteer(database, user_id)
    if owner and _runs(database, owner).eq("id", run_id).limit(1).execute().data:
        return owner
    raise error("PILOT_NOT_FOUND", 404)


def read_audio(database: Any, user_id: str, run_id: str, step_id: str) -> tuple[bytes, str]:
    """Keep the saved answer replayable when a private report resumes after reload."""
    from services.chats import _bytes

    run_id, step_id = _uuid(run_id), _uuid(step_id)
    _owned_run(database, user_id, run_id)
    rows = experiments._data(database.client.table("experiment_baseline_steps").select("audio,content_type")
                             .eq("run_id", run_id).eq("id", step_id).limit(1).execute())
    audio = _bytes(rows[0].get("audio")) if rows else b""
    if not audio:
        raise error("PILOT_NOT_FOUND", 404)
    return audio, rows[0]["content_type"]


def erase(database: Any, user_id: str) -> dict:
    owner = volunteer(database, user_id)
    if owner:
        (database.client.table("experiment_baseline_participants").delete(returning=ReturnMethod.minimal)
         .eq("volunteer_id", owner).execute())
    return {"deleted": True}
