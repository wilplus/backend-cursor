"""One reviewed Take's speaker-split labels for the founder's preview and export."""
from __future__ import annotations

import logging

from services.content_language import resolve_content_language
from services import real_take_reviews
from services.feedback_data_contract import content_hash
from services.founder_clip_chat import case_with_review
from services.real_take_interventions import (
    COACHING_PROMPT_VERSION, INSTRUCTION_PROMPT_VERSION, coaching_context, instruction_context, selected_words,
)
from services.real_take_reviews import NO_EXERCISE_JUDGMENTS
from services.refusal import Refusal
from services.speaker_split import SPLIT_POLICY_VERSION, speaker_export_identity

logger = logging.getLogger(__name__)

SCHEMA = "willpowerlab-take-training-v2"
_DECISIONS = {"error": "coach", "praise": "praise", "control": "leave_alone"}
_EXERCISE_KEYS = ("tool", "direction", "pause_after")
_COMPONENTS = ("moment_picker", "intervention_picker", "mistral_coaching_writer")
_CONFIRMED = ("yes", "changed")


def _pick(data: dict, keys: tuple[str, ...]) -> dict:
    return {key: data[key] for key in keys if key in data}


def _base_row(original, approved, split, speaker_code):
    return {
        "schema": SCHEMA, "split": split, "split_policy": SPLIT_POLICY_VERSION, "speaker_code": speaker_code,
        "source": {"take_id": str(original["take_id"]), "review_id": str(original["review_id"]),
                   "recording_id": str(original["recording_id"]), "start_ms": original["start_ms"],
                   "end_ms": original["end_ms"], "observation_version": 0, "approval_version": approved["version"]},
    }


def _writer_row(common, exercise, snapshot, context, words, stamp):
    proposal = snapshot.get("coaching") or snapshot.get("proposal") or {}
    proposed_exercise = proposal.get("exercise") or {}
    prior_instruction = _pick(proposed_exercise, ("line", "instruction"))
    instruction = exercise.get("instruction") or ""
    if exercise["tool"] == "none" or not instruction.strip():
        return None
    if instruction.strip() == (prior_instruction.get("instruction") or "").strip() and any(
        exercise.get(key) != proposed_exercise.get(key) for key in _EXERCISE_KEYS
    ):
        # Older approvals can carry the proposal's text onto a different target.
        return None

    tokens = snapshot.get("word_tokens")
    aligned = [{"text": token} for token in tokens] if tokens else words
    if " ".join(word["text"] for word in aligned) != context["fragment"]:
        return None
    inputs = instruction_context(aligned, exercise)
    if inputs is None:
        return None
    original_draft = {
        **_pick(proposal.get("instruction_draft") or {}, ("provider", "model", "prompt_version")),
        **prior_instruction, "exercise": _pick(proposed_exercise, _EXERCISE_KEYS) or None,
    } if prior_instruction else None
    return {
        **common, "component": "mistral_coaching_writer", "input": inputs,
        "target": {"instruction": instruction},
        "provenance": {"label": "approved_instruction", "stamp": stamp, "prompt_version": INSTRUCTION_PROMPT_VERSION,
                       "original_draft": original_draft},
    }


def _coaching_row(common, approved, proposal, snapshot, decision, words):
    stamp = approved.get("coaching_text_stamp")
    text = approved.get("coaching_text", "")
    tokens = snapshot.get("word_tokens")
    if not proposal or not tokens or stamp not in _CONFIRMED or not text or tokens != [word["text"] for word in words]:
        return None
    draft = proposal.get("coaching_draft") or {}
    context = coaching_context(words, "praise" if decision == "praise" else "feedback", proposal)
    return {**common, "component": "mistral_coaching_writer", "task": "coaching_text",
            "input": context, "target": {"coaching_text": text, "rewrite": approved.get("rewrite", "")},
            "provenance": {"label": "approved_coaching_text", "stamp": stamp, "prompt_version": COACHING_PROMPT_VERSION,
                           "original_draft": {**draft, "coaching_text": proposal["coaching_text"], "rewrite": proposal["rewrite"]}}}


def _rows(original: dict, approved: dict, words: list[dict], split: str | None, speaker_code: str | None) -> list[dict]:
    observation = original["observation"]
    decision = _DECISIONS.get(observation["kind"])
    if decision is None:
        return []
    fragment = observation["words"]
    snapshot = original["nomination"] or {}
    proposal = snapshot.get("proposal") or {}
    coaching = snapshot.get("coaching") or {}
    approved_fields = approved["approved"]
    stamps = approved_fields.get("stamps") or {}
    intervention = approved_fields.get("intervention") or {}
    exercise = intervention.get("exercise") if intervention.get("decision") == "approve" else None
    draft = (coaching or proposal).get("instruction_draft") or {}
    context = {"fragment": fragment, "language": resolve_content_language(recording_language=draft.get("language"), typed_message=fragment)}
    common = _base_row(original, approved, split, speaker_code)
    review_mode = snapshot.get("review_mode", "legacy")
    rows: list[dict] = []
    if stamps.get("spot") in _CONFIRMED:
        rows.append({
            **common, "component": "moment_picker", "input": context,
            "target": {"decision": decision, "observation": observation["description"]},
            "provenance": {"label": "blind_coach" if review_mode == "blind" else "coach",
                           "review_mode": review_mode, "stamp": stamps["spot"], "nomination": _pick(
                               snapshot, ("id", "start_ms", "end_ms", "relation", "picker_version"),
                           ) or None},
        })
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
    if note in _CONFIRMED and (writer := _writer_row(common, exercise, snapshot, context, words, note)):
        rows.append(writer)
    if decision in ("coach", "praise") and (coaching_row := _coaching_row(common, approved_fields, coaching, snapshot, decision, words)):
        rows.append(coaching_row)
    return rows


def _coverage_rows(original, proof, split, speaker_code):
    if proof is None:
        return []
    coverage = proof["approved"]["coverage"]
    rows = []
    for window in coverage["windows"]:
        row = _base_row({**original, **window}, proof, split, speaker_code)
        row["source"]["snippet_id"] = window["snippet_id"]
        fragment = window["fragment"]
        rows.append({
            **row, "component": "moment_picker",
            "input": {"fragment": fragment, "language": resolve_content_language(typed_message=fragment)},
            "target": {"decision": "leave_alone"},
            "provenance": {"label": "unmarked_after_whole_take_review", "coverage": coverage["review_set"]},
        })
    return rows


def _attach_picker_evidence(rows, original, included=None):
    moments = [row for row in rows if row["component"] == "moment_picker"]
    evidence = (original["nomination"] or {}).get("picker_evidence")
    if moments and evidence:
        reference = content_hash(evidence)
        for row in moments:
            row["provenance"]["picker_snapshot"] = reference
        # Include the ordered comparison set once even if coverage added many windows.
        if included is None or reference not in included:
            moments[0]["provenance"]["picker_evidence"] = evidence
            if included is not None:
                included.add(reference)


def _take_rows(database, curator, take_id):
    take = real_take_reviews._take(database, real_take_reviews._uuid(take_id))
    events = real_take_reviews._events(database, curator, [take])
    snippets, words, _ = real_take_reviews._source(database, take)
    real_take_reviews.require_complete_pass(snippets, words, events, requested=True)
    split, speaker_code = speaker_export_identity(database, take["principal"])
    observations = sorted((row for row in events if row["version"] == 0), key=lambda row: (row["start_ms"], row["end_ms"]))
    latest = {row["review_id"]: row for row in events if row["version"] > 0}
    definite = [row for row in observations if row["observation"]["kind"] in real_take_reviews.COACHING_JUDGMENTS]
    rows = []
    evidence = set()
    negatives = 0
    for original in observations:
        approved = latest.get(original["review_id"])
        selected = selected_words(words, original["start_ms"], original["end_ms"])
        if approved:
            current = [] if real_take_reviews._rejected(approved) else _rows(original, approved, selected, split, speaker_code)
        elif (real_take_reviews._guided_observation(original) and original["observation"]["kind"] == "control"
              and not any(row["start_ms"] < original["end_ms"] and row["end_ms"] > original["start_ms"] for row in definite)):
            # A completed first pass is itself the explicit coach label for
            # a quiet passage. A conflicting, more focused mark wins.
            current = _rows(original, {"version": None, "approved": {"stamps": {"spot": "yes"}}}, selected, split, speaker_code)
            negatives += len(current)
        else:
            current = []
        _attach_picker_evidence(current, original, evidence)
        rows.extend(current)
    return take, split, speaker_code, rows, negatives


def preview_or_export(database, curator: str, body: dict) -> dict:
    if body.get("action") not in ("preview", "export"):
        raise Refusal("INVALID_INPUT", "Choose preview or export.")
    if body.get("scope") == "take":
        take, split, speaker_code, rows, negative_count = _take_rows(database, curator, body.get("take_id"))
        review_id, approval_version = None, None
    else:
        case, original, latest = case_with_review(database, curator, body)
        if case.take is None or original is None:
            raise Refusal("REAL_TAKE_REQUIRED", "Training data comes from eligible real Takes.", 409)
        if latest is None or case.take_approval_version is None:
            raise Refusal("APPROVAL_REQUIRED", "Approve the Take review in Library first.", 409)
        take, review_id, approval_version = case.take, case.scope, latest["version"]
        split, speaker_code = speaker_export_identity(database, take["principal"])
        coverage_rows = _coverage_rows(original, case.coverage, split, speaker_code)
        negative_count = len(coverage_rows)
        rows = _rows(original, latest, case.words, split, speaker_code) + coverage_rows
        _attach_picker_evidence(rows, original)
    fingerprint = content_hash(rows)
    if body["action"] == "export":
        if body.get("fingerprint") != fingerprint:
            raise Refusal("PREVIEW_CHANGED", "The review changed. Refresh the preview before exporting.", 409)
        if split is None or speaker_code is None or not rows:
            raise Refusal("EXPORT_UNAVAILABLE", "Export needs a speaker split and a usable review.", 409)
        logger.info("founder Take training export curator=%s speaker=%s take=%s review=%s version=%s split=%s rows=%d",
                    curator, take["user_id"], take["id"], review_id, approval_version, split, len(rows))
    return {"approval_version": approval_version, "split": split, "speaker_code": speaker_code,
            "fingerprint": fingerprint, "rows": rows, "whole_take_negative_count": negative_count,
            "missing": [name for name in _COMPONENTS if all(row["component"] != name for row in rows)]}
