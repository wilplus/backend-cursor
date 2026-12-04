"""One reviewed Take's speaker-split labels for the founder's preview and export."""
from __future__ import annotations

import logging

from services.content_language import resolve_content_language
from services.feedback_data_contract import content_hash
from services.founder_clip_chat import case_with_review
from services.refusal import Refusal
from services.speaker_split import SPLIT_POLICY_VERSION, speaker_splits

logger = logging.getLogger(__name__)

SCHEMA = "willpowerlab-take-training-v1"
_DECISIONS = {"error": "coach", "praise": "praise", "control": "leave_alone"}
_EXERCISE_KEYS = ("tool", "direction", "pause_after")
_COMPONENTS = ("moment_picker", "intervention_picker", "mistral_coaching_writer")


def _pick(data: dict, keys: tuple[str, ...]) -> dict:
    return {key: data[key] for key in keys if key in data}


def _exercise_target(exercise: dict) -> dict:
    return _pick(exercise, _EXERCISE_KEYS)


def _rows(original: dict, approved: dict, split: str | None) -> list[dict]:
    observation = original["observation"]
    decision = _DECISIONS.get(observation["kind"])
    if decision is None:
        return []
    fragment = observation["words"]
    snapshot = original["nomination"] or {}
    proposal = snapshot.get("proposal") or {}
    previous_exercise = _exercise_target(proposal.get("exercise") or {})
    draft = proposal.get("instruction_draft") or {}
    intervention = (approved["approved"].get("intervention") or {})
    exercise = intervention.get("exercise") if intervention.get("decision") == "approve" else None
    language = resolve_content_language(recording_language=draft.get("language"), typed_message=fragment)

    common = {
        "schema": SCHEMA, "split": split, "split_policy": SPLIT_POLICY_VERSION,
        "source": {"take_id": str(original["take_id"]), "review_id": str(original["review_id"]),
                   "recording_id": str(original["recording_id"]), "start_ms": original["start_ms"],
                   "end_ms": original["end_ms"], "observation_version": 0, "approval_version": approved["version"]},
    }
    context = {"fragment": fragment, "language": language}
    rows = [{
        **common, "component": "moment_picker", "input": context,
        "target": {"decision": decision, "observation": observation["description"]},
        "provenance": {"label": "blind_coach", "nomination": _pick(
            snapshot, ("id", "start_ms", "end_ms", "relation", "picker_version"),
        ) or None},
    }]
    if exercise is None or (decision == "leave_alone" and exercise["tool"] != "none"):
        return rows

    rows.append({
        **common, "component": "intervention_picker", "input": {**context, "moment_decision": decision},
        "target": _exercise_target(exercise),
        "provenance": {"label": "approved_exercise", "original_proposal": previous_exercise or None,
                       "proposal_version": proposal.get("version")},
    })
    if exercise["tool"] != "none" and exercise["instruction"].strip():
        prior_instruction = _pick(proposal.get("exercise") or {}, ("line", "instruction"))
        original_draft = {**_pick(draft, ("provider", "model", "prompt_version")), **prior_instruction,
                          "exercise": previous_exercise or None} if prior_instruction else None
        rows.append({
            **common, "component": "mistral_coaching_writer",
            "input": {**context, "exercise": _exercise_target(exercise),
                      "practice_line": exercise["line"], "goal": exercise["goal"]},
            "target": {"instruction": exercise["instruction"]},
            "provenance": {"label": "approved_instruction", "original_draft": original_draft},
        })
    return rows


def preview_or_export(database, curator: str, body: dict) -> dict:
    if body.get("action") not in ("preview", "export"):
        raise Refusal("INVALID_INPUT", "Choose preview or export.")
    case, original, latest = case_with_review(database, curator, body)
    if case.take is None or original is None:
        raise Refusal("REAL_TAKE_REQUIRED", "Training data comes from eligible real Takes.", 409)
    if latest is None or case.take_approval_version is None:
        raise Refusal("APPROVAL_REQUIRED", "Approve the Take review in Library first.", 409)
    principal = case.take["principal"]
    split = speaker_splits(database, [principal]).get(principal)
    rows = _rows(original, latest, split)
    fingerprint = content_hash(rows)
    if body["action"] == "export":
        if body.get("fingerprint") != fingerprint:
            raise Refusal("PREVIEW_CHANGED", "The review changed. Refresh the preview before exporting.", 409)
        if split is None or not rows:
            raise Refusal("EXPORT_UNAVAILABLE", "Export needs a speaker split and a usable review.", 409)
        logger.info("founder Take training export curator=%s speaker=%s take=%s review=%s version=%s split=%s rows=%d",
                    curator, case.take["user_id"], case.take["id"], case.scope, latest["version"], split, len(rows))
    return {"approval_version": latest["version"], "split": split, "fingerprint": fingerprint, "rows": rows,
            "missing": [name for name in _COMPONENTS if all(row["component"] != name for row in rows)]}
