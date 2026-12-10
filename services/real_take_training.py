"""One reviewed Take's speaker-split labels for the founder's preview and export."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from services.content_language import resolve_content_language
from services import real_take_reviews
from services.feedback_data_contract import content_hash
from services.real_take_interventions import (
    INSTRUCTION_PROMPT_VERSION, LEGACY_COACHING_PROMPT_VERSION, coaching_context, instruction_context, selected_words,
)
from services.real_take_reviews import NO_EXERCISE_JUDGMENTS
from services.refusal import Refusal
from services.speaker_split import SPLIT_POLICY_VERSION, speaker_export_identity

logger = logging.getLogger(__name__)

SCHEMA = "willpowerlab-take-training-v2"
PILOT_FORMAT = "pilot-jsonl-v1"
_DECISIONS = {"error": "coach", "praise": "praise", "control": "leave_alone"}
_EXERCISE_KEYS = ("tool", "direction", "pause_after")
_COMPONENTS = ("moment_picker", "intervention_picker", "mistral_coaching_writer")
_CONFIRMED = ("yes", "changed")
_TARGETS = {"spot": "moment_picker", "exercise": "intervention_picker",
            "note": "retry_instruction", "coaching_text": "coaching_text"}
_DRAFT_VERSION_KEYS = ("provider", "model", "prompt_version")


def _pick(data: dict, keys: tuple[str, ...]) -> dict:
    return {key: data[key] for key in keys if key in data}


def _base_row(original, approved, split, speaker_code):
    return {
        "schema": SCHEMA, "split": split, "split_policy": SPLIT_POLICY_VERSION, "speaker_code": speaker_code,
        "source": {"take_id": str(original["take_id"]), "review_id": str(original["review_id"]),
                   "recording_id": str(original["recording_id"]), "start_ms": original["start_ms"],
                   "end_ms": original["end_ms"], "observation_version": 0,
                   "approval_version": approved["version"] if approved else None},
    }


def _writer_row(common, exercise, snapshot, words, stamp):
    proposal = snapshot.get("coaching") or snapshot.get("proposal") or {}
    proposed_exercise = proposal.get("exercise") or {}
    prior_instruction = _pick(proposed_exercise, ("line", "instruction"))
    instruction = exercise.get("instruction") or ""
    if exercise["tool"] == "none" or not instruction.strip():
        return None
    if instruction.strip() == (prior_instruction.get("instruction") or "").strip() and any(
        exercise.get(key) != proposed_exercise.get(key) for key in (*_EXERCISE_KEYS, "line")
    ):
        # Older approvals can carry the proposal's text onto a different target.
        return None

    inputs = instruction_context(words, exercise)
    if inputs is None:
        return None
    original_draft = {
        **_pick(proposal.get("instruction_draft") or {}, _DRAFT_VERSION_KEYS),
        **prior_instruction, "exercise": _pick(proposed_exercise, _EXERCISE_KEYS) or None,
    } if prior_instruction else None
    return {
        **common, "component": "mistral_coaching_writer", "task": "retry_instruction", "input": inputs,
        "target": {"instruction": instruction},
        "provenance": {"label": "approved_instruction", "stamp": stamp, "prompt_version": INSTRUCTION_PROMPT_VERSION,
                       "original_draft": original_draft},
    }


def _coaching_row(common, approved, proposal, observation, words):
    stamp = approved.get("coaching_text_stamp")
    text = approved.get("coaching_text", "")
    if not proposal or stamp not in _CONFIRMED or not text:
        return None
    draft = proposal.get("coaching_draft") or {}
    version = draft.get("prompt_version") or LEGACY_COACHING_PROMPT_VERSION
    note = observation["description"] if version != LEGACY_COACHING_PROMPT_VERSION else None
    intent = "praise" if observation["kind"] == "praise" else "feedback"
    context = coaching_context(words, intent, proposal, coach_observation=note)
    return {**common, "component": "mistral_coaching_writer", "task": "coaching_text",
            "input": context, "target": {"coaching_text": text, "rewrite": approved.get("rewrite", "")},
            "provenance": {"label": "approved_coaching_text", "stamp": stamp, "prompt_version": version,
                           **_pick(approved, ("rewrite_stamp",)),
                           "original_draft": {**_pick(draft, _DRAFT_VERSION_KEYS),
                                              "coaching_text": proposal["coaching_text"], "rewrite": proposal["rewrite"]}}}


def _moment_row(common, context, observation, snapshot, stamp):
    return {
        **common, "component": "moment_picker", "input": context,
        "target": {"decision": _DECISIONS[observation["kind"]], "observation": observation["description"]},
        "provenance": {"label": "blind_coach", "review_mode": "blind", "stamp": stamp,
                       "nomination": _pick(snapshot, ("id", "start_ms", "end_ms", "relation", "picker_version")) or None},
    }


def _rows(original, approved, words, split, speaker_code):
    observation = original["observation"]
    snapshot = original["nomination"]
    proposal = snapshot.get("proposal") or {}
    coaching = snapshot.get("coaching") or {}
    draft = (coaching or proposal).get("instruction_draft") or {}
    fragment = observation["words"]
    context = {"fragment": fragment,
               "language": resolve_content_language(recording_language=draft.get("language"), typed_message=fragment)}
    common = _base_row(original, approved, split, speaker_code)
    if approved is None:
        # A first-pass "Nothing needed" is an explicit label without a second-pass stamp.
        return [_moment_row(common, context, observation, snapshot, None)]
    decision = _DECISIONS[observation["kind"]]
    approved_fields = approved["approved"]
    stamps = approved_fields.get("stamps") or {}
    intervention = approved_fields.get("intervention") or {}
    exercise = intervention.get("exercise") if intervention.get("decision") == "approve" else None
    rows: list[dict] = []
    if stamps.get("spot") in _CONFIRMED:
        rows.append(_moment_row(common, context, observation, snapshot, stamps["spot"]))
    if exercise is None or (observation["kind"] in NO_EXERCISE_JUDGMENTS and exercise["tool"] != "none"):
        return rows
    if stamps.get("exercise") in _CONFIRMED:
        rows.append({
            **common, "component": "intervention_picker", "input": {**context, "moment_decision": decision},
            "target": _pick(exercise, _EXERCISE_KEYS),
            "provenance": {"label": "approved_exercise", "stamp": stamps["exercise"],
                           "original_proposal": _pick(proposal.get("exercise") or {}, _EXERCISE_KEYS) or None,
                           "proposal_version": proposal.get("version")},
        })
    note = stamps.get("note")
    if note in _CONFIRMED and (writer := _writer_row(common, exercise, snapshot, words, note)):
        rows.append(writer)
    if decision in ("coach", "praise") and (coaching_row := _coaching_row(common, approved_fields, coaching, observation, words)):
        rows.append(coaching_row)
    return rows


def _attach_picker_evidence(rows, original, included):
    moments = [row for row in rows if row["component"] == "moment_picker"]
    evidence = (original["nomination"] or {}).get("picker_evidence")
    if moments and evidence:
        reference = content_hash(evidence)
        for row in moments:
            row["provenance"]["picker_snapshot"] = reference
        # Include the ordered comparison set once even if coverage added many windows.
        if reference not in included:
            moments[0]["provenance"]["picker_evidence"] = evidence
            included.add(reference)


def _exclusion(original, approval, selected, non_controls):
    if not real_take_reviews.guided_blind_observation(original):
        return "outside_blind_pass"
    kind = original["observation"]["kind"]
    if kind == "unsure":
        return "unsure"
    tokens = [word["text"] for word in selected]
    if original["nomination"].get("word_tokens") != tokens or " ".join(tokens) != original["observation"]["words"]:
        return "alignment_changed"
    if approval and real_take_reviews._rejected(approval):
        return "rejected"
    if kind == "control":
        if any(start < original["end_ms"] and end > original["start_ms"] for start, end in non_controls):
            return "overlapping_judgment"
        return None
    return "approval_pending" if approval is None else None


def _judgment(original, approval, windows, exclusion, rows):
    stored = approval["approved"] if approval else {}
    snapshot = original["nomination"] or {}
    start, end = original["start_ms"], original["end_ms"]
    stamps = dict(stored.get("stamps") or {})
    if "coaching_text_stamp" in stored:
        stamps["coaching_text"] = stored["coaching_text_stamp"]
    exported = [row.get("task", row["component"]) for row in rows]
    proposal = snapshot.get("proposal") or {}
    coaching = snapshot.get("coaching") or {}
    return {
        "review_id": str(original["review_id"]), "start_ms": start, "end_ms": end,
        "window": "passage" if (start, end) in windows else "additional_fragment",
        "judgment": original["observation"]["kind"],
        "review_mode": snapshot.get("review_mode", "legacy"),
        "rubric_version": snapshot.get("rubric_version"), "observation_builds": snapshot.get("observation_builds"),
        "observed_at": original.get("created_at"),
        "approval_version": approval["version"] if approval else None,
        "approval_decision": (stored.get("intervention") or {}).get("decision"),
        "reviewed_at": approval.get("created_at") if approval else None,
        "draft_versions": {
            "picker": (snapshot.get("picker_evidence") or {}).get("rules"),
            "intervention": proposal.get("version"),
            "retry_instruction": _pick((coaching or proposal).get("instruction_draft") or {}, _DRAFT_VERSION_KEYS),
            "coaching_text": _pick(coaching.get("coaching_draft") or {}, _DRAFT_VERSION_KEYS),
        },
        "stamps": stamps,
        **_pick(stored, ("rewrite_stamp", "feedforward_skipped")),
        "exclusion": exclusion or (None if rows else "no_approved_targets"),
        "exported": exported,
        "missing_targets": [task for key, task in _TARGETS.items()
                            if stamps.get(key) in _CONFIRMED and task not in exported],
    }


def _reviewed_rows(database, curator, take_id, review_id):
    take = real_take_reviews._take(database, real_take_reviews._uuid(take_id))
    events = real_take_reviews._events(database, curator, [take])
    snippets, words, _ = real_take_reviews._source(database, take)
    real_take_reviews.require_complete_pass(snippets, words, events, requested=True)
    moments = real_take_reviews._review_moments(snippets, words)
    observations = sorted((row for row in events if row["version"] == 0), key=lambda row: (row["start_ms"], row["end_ms"]))
    blind = [row for row in observations if real_take_reviews.guided_blind_observation(row)]
    if not real_take_reviews.blind_pass_complete(moments, blind):
        raise Refusal("GUIDED_PASS_REQUIRED", "Training export needs a complete blind pass in Chat.", 409)
    real_take_reviews.retained_audio_id(database, take)
    split, speaker_code = speaker_export_identity(database, take["principal"])
    latest = {str(row["review_id"]): row for row in events if row["version"] > 0}
    windows = {(moment["start_ms"], moment["end_ms"]) for moment in moments}
    non_controls = [(row["start_ms"], row["end_ms"]) for row in observations if row["observation"]["kind"] != "control"]
    if review_id is not None:
        observations = [row for row in observations if str(row["review_id"]) == review_id]
        if not observations:
            raise real_take_reviews._unavailable()
        approval = latest.get(review_id)
        if approval is None or real_take_reviews._rejected(approval):
            raise Refusal("APPROVAL_REQUIRED", "Approve the Take review in Library first.", 409)
    rows, judgments = [], []
    evidence = set()
    negatives = 0
    for original in observations:
        approval = latest.get(str(original["review_id"]))
        selected = selected_words(words, original["start_ms"], original["end_ms"])
        exclusion = _exclusion(original, approval, selected, non_controls)
        current = [] if exclusion else _rows(original, approval, selected, split, speaker_code)
        if original["observation"]["kind"] == "control" and approval is None:
            negatives += len(current)
        _attach_picker_evidence(current, original, evidence)
        rows.extend(current)
        judgments.append(_judgment(original, approval, windows, exclusion, current))
    _attach_cause_picks(rows, database, take["id"])
    return take, split, speaker_code, rows, judgments, negatives


def _attach_cause_picks(rows, database, take_id):
    """The founder's training row can carry the stored suggestion. A speaker never sees it."""
    from services.cause_picker_vv import for_training

    picks = for_training(database, str(take_id))
    summary = [{
        "moment_id": row.get("moment_id"), "spot": row.get("spot"),
        "suggestion": row.get("suggestion"), "also_heard": row.get("also_heard"),
        "kind": row.get("kind"), "opening": row.get("opening"),
        "rules_version": row.get("rules_version"),
    } for row in picks if row.get("spot") == "tremble"]
    if not summary:
        return
    for row in rows:
        if row.get("component") == "moment_picker":
            row.setdefault("provenance", {})["cause_pick"] = summary
            return


def _manifest(take, curator, review_id, split, speaker_code, rows, judgments, missing, body):
    partial = bool(review_id or missing or any(item["exclusion"] or item["missing_targets"]
                                               or "skip" in item["stamps"].values() for item in judgments))
    return {
        "type": "manifest", "schema": "willpowerlab-take-training-manifest-v1", "row_schema": SCHEMA,
        "purpose": "coach_pilot", "coverage": "partial" if partial else "complete",
        "scope": "take" if review_id is None else "review", "take_id": str(take["id"]),
        "review_id": review_id, "recording_id": str(take["recording_id"]),
        "reviewer_code": "coach_" + content_hash(["willab-take-training-reviewer-v1", curator])[:24],
        "speaker_code": speaker_code, "split": split, "split_policy": SPLIT_POLICY_VERSION,
        "training_consent": {"grant_event_id": take["grant"], "granted_at": take["granted_at"],
                             "policy_version": take.get("grant_policy")},
        "export_builds": real_take_reviews.workbench_builds(body),
        "row_count": len(rows), "missing_components": missing, "judgments": judgments,
    }


def preview_or_export(database, curator: str, body: dict) -> dict:
    action = body.get("action")
    if action not in ("preview", "export"):
        raise Refusal("INVALID_INPUT", "Choose preview or export.")
    if not body.get("take_id"):
        raise Refusal("REAL_TAKE_REQUIRED", "Training data comes from eligible real Takes.", 409)
    if action == "export" and body.get("format") != PILOT_FORMAT:
        raise Refusal("EXPORT_FORMAT_REQUIRED", "Refresh the workbench to download pilot data.", 409)
    review_id = None if body.get("scope") == "take" else real_take_reviews._uuid(body.get("review_id"))
    take, split, speaker_code, rows, judgments, negative_count = _reviewed_rows(
        database, curator, body["take_id"], review_id,
    )
    approval_version = judgments[0]["approval_version"] if review_id else None
    missing = [name for name in _COMPONENTS if all(row["component"] != name for row in rows)]
    manifest = _manifest(take, curator, review_id, split, speaker_code, rows, judgments, missing, body)
    fingerprint = content_hash({"manifest": manifest, "rows": rows})
    if action == "export":
        if body.get("fingerprint") != fingerprint:
            raise Refusal("PREVIEW_CHANGED", "The review changed. Refresh the preview before exporting.", 409)
        if split is None or speaker_code is None or not rows:
            raise Refusal("EXPORT_UNAVAILABLE", "Export needs a speaker split and a usable review.", 409)
        logger.info("founder Take training export curator=%s speaker=%s take=%s review=%s version=%s split=%s rows=%d",
                    curator, take["user_id"], take["id"], review_id, approval_version, split, len(rows))
        manifest["exported_at"] = datetime.now(timezone.utc).isoformat()
        jsonl = "".join(json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
                        for item in [manifest, *rows])
        suffix = "-partial" if manifest["coverage"] == "partial" else ""
        return {"jsonl": jsonl, "filename": f"take-training-pilot{suffix}.jsonl"}
    return {"approval_version": approval_version, "split": split, "speaker_code": speaker_code,
            "fingerprint": fingerprint, "rows": rows, "whole_take_negative_count": negative_count,
            "missing": missing, "manifest": manifest}
