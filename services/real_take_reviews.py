"""Founder-only blind reviews of exact, training-authorized Take ranges (N729)."""
from __future__ import annotations

import math
import re
import uuid
from bisect import bisect_right
from datetime import datetime, timezone
from functools import partial
from typing import Any

import logging

import httpx

from services import acted_examples, moment_picker_vv, real_take_interventions, speaking_patterns, voice_feedback_features, vv_baseline
from services.account_deletion import learning_stopped
from services.chats import _rows, _table
from services.feedback_data_contract import code_commit, content_hash
from services.pair_consent import consent_for_principal, possible_training_grants
from services.parallel import run_in_parallel
from services.project_deletion import ProjectDeletionService
from services.refusal import Refusal
from services.audio_ref_resolver import resolve_playable_ref
from services.processing_authorization import ProcessingAuthorizationError, ProcessingAuthorizationService

logger = logging.getLogger(__name__)

TABLE = "real_take_reviews"
PAGE = 24
COUNT_PAGE = 100
FIRST_PICKER_FRAGMENT_TARGET = 200
_COUNTED_JUDGMENTS = frozenset({"error", "praise", "control"})
TAKE_FIELDS = "id,user_id,arc_id,project_id,owner_principal_id,recording_id,analysis_state,source,take_index,created_at"
APPROVED_FIELDS = ("rewrite", "delivery", "appraisal")
STAMP_FIELDS = ("spot", "exercise", "note")
STAMP_CHOICES = ("yes", "changed", "skip")
REWRITE_STAMPS = (*STAMP_CHOICES, "keep_original")
NO_EXERCISE_JUDGMENTS = ("control",)
COACHING_JUDGMENTS = ("error", "praise")
_JUDGMENT_LABELS = {"error": "Needs feedback", "praise": "Strength", "control": "Nothing needed", "unsure": "Unsure"}
GUIDED_RUBRIC_VERSION = "founder-take-two-pass-v1"
_FRONTEND_BUILD = re.compile(r"(?:[a-f0-9]{12,40}|local-[0-9]{1,16})")


def _unavailable():
    return Refusal("NOT_FOUND", "This Take or review is unavailable.", 404)


def _invalid():
    return Refusal("INVALID_REAL_TAKE_REVIEW", "Check the selected words and the review.", 400)


def _conflict():
    return Refusal("REVIEW_CHANGED", "This review changed. Open the saved review and try again.", 409)


def _time(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _take_time(value: object) -> datetime | None:
    # v2_sessions.created_at is a legacy UTC timestamp without time zone.
    # A date alone is not enough to determine whether a Take had consent.
    if str(value)[10:11] not in ("T", " "):
        return None
    stamp = _time(value)
    if stamp is not None and stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp


def _at_or_after_grant(created_at: object, granted_at: object) -> bool:
    recorded, granted = _take_time(created_at), _time(granted_at)
    return recorded is not None and granted is not None and granted.tzinfo is not None and recorded >= granted


def _take_query(database):
    return (_table(database, "v2_sessions").select(TAKE_FIELDS)
            .eq("source", "audit_upload").eq("analysis_state", "ready"))


def _principal_ids(database, users):
    if not users:
        return {}
    rows = _rows(_table(database, "owner_principals").select("id,user_id").in_("user_id", users))
    return {str(r["user_id"]): str(r["id"]) for r in rows}


def _pending_erasure(database, principal_ids):
    if not principal_ids:
        return set()
    rows = _rows(_table(database, "data_purge_requests").select("acquisition_principal_id")
                 .in_("acquisition_principal_id", sorted(principal_ids))
                 .neq("trigger_kind", "project_deletion").neq("state", "done"))
    return {str(r["acquisition_principal_id"]) for r in rows}


def _owned_project(take, principal, arc):
    owner = take.get("owner_principal_id")
    project = take.get("project_id")
    return owner in (None, principal) and project in (None, arc)


def _project_ids(rows):
    return {str(t["arc_id"]) for t in rows if t.get("arc_id")}


def _attempt_principals(database, recording_ids):
    """{recording_id: acquirer} from one read, or None when that read failed.

    None sends each Take down the ordinary resolver. A dict, even an empty
    one, means the read worked and a missing id has no stored attempt.
    """
    client = getattr(database, "client", None)
    ids = sorted({str(item) for item in recording_ids if item})
    if client is None or not ids:
        return {} if client is not None else None
    found = {}
    try:
        for start in range(0, len(ids), 100):
            result = _table(database, "processing_recording_attempts").select(
                "recording_id,acquisition_principal_id", count="exact").in_(
                    "recording_id", ids[start:start + 100]).execute()
            rows = getattr(result, "data", None)
            if not isinstance(rows, list) or getattr(result, "count", None) != len(rows):
                return None
            for row in rows:
                if not isinstance(row, dict):
                    return None
                recording_id = str(row.get("recording_id") or "")
                principal = row.get("acquisition_principal_id")
                if not recording_id or not principal or recording_id in found:
                    return None
                found[recording_id] = str(principal)
    except Exception:
        logger.warning("take acquirers unreadable", exc_info=True)
        return None
    return found


def _review_owners(database, arcs):
    """Read the authoritative project owners in batches, never from a Take's copy."""
    ids = sorted(arcs)
    if len(ids) == 1:
        return {ids[0]: str(database.get_project_owner_principal(ids[0]) or "")}
    owners = {}
    for start in range(0, len(ids), 100):
        rows = _rows(_table(database, "projects").select("id,owner_principal_id")
                     .in_("id", ids[start:start + 100]))
        for row in rows:
            if row.get("owner_principal_id"):
                owners[str(row["id"])] = str(row["owner_principal_id"])
    return owners


def _review_principals(database, users):
    principals = _principal_ids(database, users)
    candidates = possible_training_grants(database, set(principals.values()))
    candidates = candidates - _pending_erasure(database, candidates)
    return {user: owner for user, owner in principals.items() if owner in candidates}


def _acquirer(auth, attempts, principal, user_id, recording_id, resolved):
    # Only a complete batch proves there is no recording-specific attempt.
    # Otherwise keep the normal per-recording lookup and resolver.
    if attempts is None:
        return auth.resolve_acquisition_principal(principal, user_id=user_id, recording_id=recording_id)
    if recording_id in attempts:
        return attempts[recording_id]
    if user_id not in resolved:
        resolved[user_id] = auth.resolve_acquisition_principal(principal, user_id=user_id)
    return resolved[user_id]


def _authorized_takes(database, principal, takes, attempts):
    """One current grant and processing status per owner, scoped to this request."""
    grant = consent_for_principal(database, principal)
    if (grant.get("active") is not True or not grant.get("grant_event_id")
            or learning_stopped(database, principal)):
        return []
    auth = ProcessingAuthorizationService(database, mode="enforce")
    status = None
    resolved = {}
    allowed = []
    for index, take in takes:
        if not _at_or_after_grant(take["created_at"], grant.get("granted_at")):
            continue
        try:
            recording_id = str(take["recording_id"])
            acquirer = _acquirer(auth, attempts, principal, str(take["user_id"]), recording_id, resolved)
            if acquirer != principal:
                continue
            if status is None:
                status = auth.status(principal)
            auth.require_current(principal, operation="ai_conversation", status=status)
        except ProcessingAuthorizationError:
            continue
        allowed.append((index, {**take, "principal": principal, "grant": str(grant["grant_event_id"]),
                                "granted_at": str(grant["granted_at"]), "grant_policy": grant.get("consent_policy_version")}))
    return allowed


def _eligible(database, rows):
    """Check current authority per owner and restore the original ordering."""
    arcs = _project_ids(rows)
    if not arcs:
        return []
    users = sorted({str(t["user_id"]) for t in rows if t.get("user_id")})
    projects = ProjectDeletionService(database)
    principals, owners, erased, archived, pending, attempts = run_in_parallel(
        lambda: _review_principals(database, users),
        lambda: _review_owners(database, arcs),
        lambda: projects.erased_projects(arcs),
        lambda: projects.archived_projects(arcs),
        lambda: projects.open_for_projects(arcs),
        lambda: _attempt_principals(database, [take.get("recording_id") for take in rows]),
        max_workers=3,
    )
    excluded = erased | archived | set(pending)
    grouped: dict[str, list] = {}
    for index, take in enumerate(rows):
        arc = str(take.get("arc_id") or "")
        principal = owners.get(arc)
        if (arc in excluded or not principal or not take.get("recording_id") or not take.get("user_id")
                or principals.get(str(take["user_id"])) != principal or not _owned_project(take, principal, arc)):
            continue
        grouped.setdefault(principal, []).append((index, take))
    groups = run_in_parallel(*(
        partial(_authorized_takes, database, owner, takes, attempts)
        for owner, takes in grouped.items()
    ))
    return [take for _, take in sorted(item for group in groups for item in group)]


def _take(database, take_id):
    rows = _eligible(database, _rows(_take_query(database).eq("id", take_id)))
    if not rows:
        raise _unavailable()
    return rows[0]


def _summary(take):
    return {key: take.get(key) for key in ("id", "take_index", "created_at")}


def withdrawn_principals(database, limit):
    rows = _rows(_table(database, TABLE).select("principal_id").not_.is_("withdrawn_at", "null")
                 .order("withdrawn_at").limit(limit))
    return {str(r["principal_id"]) for r in rows}


def erase_withdrawn(database, principal):
    _table(database, TABLE).delete().eq("principal_id", principal).not_.is_("withdrawn_at", "null").execute()


def _scope_events(database, curator, take_ids, fields="*"):
    return (_table(database, TABLE).select(fields).eq("curator_id", curator)
            .in_("take_id", take_ids).order("version").order("review_id"))


def _read_review_event(row):
    observation = row.get("observation")
    if observation and observation.get("note_provided") is False:
        return {**row, "observation": {**observation, "description": ""}}
    return row


def _events(database, curator, takes, fields="*"):
    if not takes:
        return []
    sources = {str(t["id"]): (t["grant"], str(t["recording_id"])) for t in takes}
    query = _scope_events(database, curator, list(sources), fields)
    return [_read_review_event(r) for r in _rows(query) if not r.get("withdrawn_at")
            and sources.get(str(r["take_id"])) == (str(r["grant_id"]), str(r["recording_id"]))]


def _review_rows(events):
    reviews = {}
    for row in events:
        key = str(row["review_id"])
        if row["version"] == 0:
            snapshot = row["nomination"] or {}
            nomination = ({key: snapshot[key] for key in
                           ("id", "start_ms", "end_ms", "words", "picker_version", "suggestion", "rewrite", "relation")
                           if key in snapshot} if snapshot.get("id") else None)
            reviews[key] = {"id": key, "start_ms": row["start_ms"], "end_ms": row["end_ms"],
                            "observation": row["observation"], "nomination": nomination,
                            "proposal": snapshot.get("proposal"), "versions": []}
            if snapshot.get("guided"):
                reviews[key]["guided"] = True
                reviews[key]["coaching"] = snapshot.get("coaching")
        elif key in reviews:
            reviews[key]["versions"].append({"version": row["version"],
                                            "approved": real_take_interventions.public_approved(row["approved"]),
                                            "better_take_id": row["better_take_id"],
                                            "better_recording_id": row["better_recording_id"]})
    return list(reviews.values())


def _rejected(version):
    return (version["approved"].get("intervention") or {}).get("decision") == "reject"


def _count_pages(query):
    offset = 0
    while True:
        rows = _rows(query.range(offset, offset + COUNT_PAGE - 1))
        if rows:
            yield rows
        if len(rows) < COUNT_PAGE:
            return
        offset += COUNT_PAGE


def _counted_reviews(database, curator, takes):
    sources = {str(take["id"]): (take["grant"], str(take["recording_id"])) for take in takes}
    if not sources:
        return {}
    # Only the independent judgment and source coordinates are needed. Never
    # fetch the draft, transcript or any retained audio to count reviews.
    query = (_table(database, TABLE).select("review_id,take_id,grant_id,recording_id,kind:observation->>kind")
             .eq("curator_id", curator).eq("version", 0).is_("withdrawn_at", "null")
             .in_("take_id", list(sources)).order("review_id"))
    counted = {}
    for rows in _count_pages(query):
        for row in rows:
            take_id = str(row["take_id"])
            if row["kind"] in _COUNTED_JUDGMENTS and sources.get(take_id) == (
                    str(row["grant_id"]), str(row["recording_id"])):
                counted[str(row["review_id"])] = take_id
    return counted


def progress(database, curator):
    eligible = set()
    reviews = {}
    for raw in _count_pages(_take_query(database).order("created_at", desc=True).order("id")):
        takes = _eligible(database, raw)
        eligible.update(str(take["id"]) for take in takes)
        reviews.update(_counted_reviews(database, curator, takes))
    reviewed = set(reviews.values())
    return {"takes_reviewed": len(reviewed), "takes_to_review": len(eligible - reviewed),
            "reviewed_fragments": len(reviews), "first_picker_target": FIRST_PICKER_FRAGMENT_TARGET}


def page(database, curator, room, offset):
    if room == "library":
        # Page observations once per selection. Resolve versions only for
        # their eligible source Takes.
        originals = _rows(_table(database, TABLE).select("review_id,take_id").eq("curator_id", curator)
                          .eq("version", 0).order("created_at", desc=True).order("review_id")
                          .range(offset, offset + PAGE - 1))
        ids = sorted({str(r["take_id"]) for r in originals})
        takes = _eligible(database, _rows(_take_query(database).in_("id", ids))) if ids else []
        by_id = {str(t["id"]): t for t in takes}
        rows = _events(database, curator, takes,
                       "review_id,take_id,grant_id,recording_id,version,withdrawn_at,observation,decision:approved->intervention->>decision")
        observations = {str(row["review_id"]): row["observation"] for row in rows if row["version"] == 0}
        latest = {str(row["review_id"]): row for row in rows if row["version"] > 0}
        items = []
        for original in originals:
            key = str(original["review_id"])
            observation, version = observations.get(key), latest.get(key)
            if observation and version and version["decision"] != "reject":
                items.append({"take": _summary(by_id[str(original["take_id"])]),
                              "review_id": key, "words": observation["words"], "kind": observation["kind"]})
        count = len(originals)
    else:
        raw = _rows(_take_query(database).order("created_at", desc=True).order("id").range(offset, offset + PAGE - 1))
        takes = _eligible(database, raw)
        reviewed = set(_counted_reviews(database, curator, takes).values())
        items = [{"take": _summary(take), "reviewed": str(take["id"]) in reviewed} for take in takes]
        count = len(raw)
    return {"items": items, "next_offset": offset + count if count == PAGE else None}


def _words(snippets):
    """Snippet word times are already absolute to the original recording."""
    unique = {}
    for snippet_index, snippet in enumerate(snippets):
        for word in snippet.get("words") or []:
            if not isinstance(word, dict):
                continue
            text, start, end = word.get("word"), word.get("start"), word.get("end")
            if not isinstance(text, str) or not text.strip():
                continue
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end):
                continue
            start_ms, end_ms = int(start * 1000), int(end * 1000)
            if end_ms > start_ms:
                unique.setdefault((start_ms, end_ms, text.strip()), snippet_index)

    words = []
    last_by_word = {}
    for start, end, text in sorted(unique):
        snippet_index = unique[start, end, text]
        key = text.casefold().strip(".,!?;:…\"“”„()[]") or text
        previous = last_by_word.get(key)
        if previous is not None and _same_word_timing(previous, start, end, snippet_index):
            continue
        last_by_word[key] = (start, end, snippet_index)
        words.append({"text": text, "start_ms": start, "end_ms": end})
    return words


def _same_word_timing(previous, start, end, snippet_index):
    old_start, old_end, old_snippet = previous
    overlap = min(end, old_end) - max(start, old_start)
    # Neighbouring snippets may each include the same boundary token. A
    # spoken repetition occupies distinct time, even when its text matches.
    return (old_snippet != snippet_index and abs(start - old_start) <= 40 and abs(end - old_end) <= 40
            and 4 * overlap >= 3 * max(end - start, old_end - old_start))


def _excerpt(words, start, end):
    return " ".join(w["text"] for w in words if w["end_ms"] > start and w["start_ms"] < end)


def _source(database, take):
    owner = str(take["user_id"])
    recording = database.get_recording(str(take["recording_id"]), user_id=owner) or {}
    if (str(recording.get("session_v2_id") or "") != str(take["id"])
            or str(recording.get("user_id") or "") != owner or recording.get("recording_origin") != "willab_lab"):
        raise _unavailable()
    snippets = [s for s in database.get_snippets_by_session(str(take["id"]), strict=True)
                if str(s.get("user_id")) == owner and str(s.get("recording_id")) == str(take["recording_id"])
                and str(s.get("session_id")) == str(take["id"])]
    words = _words(snippets)
    if not words:
        raise _unavailable()
    ref = recording.get("audio_url") or recording.get("storage_path")
    url = resolve_playable_ref(ref, expires_in=300)
    if not url or not url.startswith(("https://", "http://")):
        raise _unavailable()
    duration = recording.get("duration") or 0
    return snippets, words, {"url": url, "duration_ms": max(max(w["end_ms"] for w in words), int(duration * 1000))}


def _snippet_window(snippet):
    start, duration = snippet.get("start_offset_ms"), snippet.get("duration_ms")
    if type(start) is int and type(duration) is int and start >= 0 and duration > 0:
        return start, start + duration
    return None


def _review_moments(snippets, words):
    """Partition aligned speech at the Take's own boundaries, without Picker input."""
    starts = sorted({window[0] for snippet in snippets if (window := _snippet_window(snippet))})
    moments = []
    start, end = words[0]["start_ms"], words[0]["end_ms"]
    piece = bisect_right(starts, start)
    for word in words[1:]:
        word_start = word["start_ms"]
        next_piece = bisect_right(starts, word_start)
        # A boundary inside a word or overlapping words waits for the next
        # gap so the same spoken token is never played in two moments.
        if next_piece > piece and word_start >= end:
            moments.append({"start_ms": start, "end_ms": end})
            start, piece = word_start, next_piece
        end = max(end, word["end_ms"])
    moments.append({"start_ms": start, "end_ms": end})
    return moments


def _guided_observation(row):
    return row["version"] == 0 and (row.get("nomination") or {}).get("guided") is True


def guided_blind_observation(row):
    return _guided_observation(row) and row["nomination"].get("review_mode") == "blind"


def blind_pass_complete(moments, events):
    observed = {(row["start_ms"], row["end_ms"]) for row in events if row["version"] == 0}
    return bool(moments) and all((moment["start_ms"], moment["end_ms"]) in observed for moment in moments)


def require_complete_pass(snippets, words, events, requested=False):
    if (requested or any(_guided_observation(row) for row in events)) and not blind_pass_complete(_review_moments(snippets, words), events):
        raise Refusal("BLIND_PASS_INCOMPLETE", "Finish the first pass before opening coaching drafts.", 409)


def retained_audio_id(database, take):
    from services.ai_voice_voxtral import _source_object

    stored = _source_object(database, take["principal"], take["recording_id"])
    if not stored:
        raise _unavailable()
    for relation in ("processing_audio_object_deletion_events", "retention_cleaner_audio_claims"):
        if _rows(_table(database, relation).select("audio_object_id").eq("audio_object_id", stored["id"]).limit(1)):
            raise _unavailable()
    return str(stored["id"])


def _review_set(events):
    # A new observation can contradict a prior claim that the rest was checked.
    return content_hash(sorted(str(row["review_id"]) for row in events if row["version"] == 0))


def current_coverage(events):
    decisions = [row for row in events if row["version"] > 0 and "coverage" in row["approved"]]
    if not decisions:
        return None
    latest = max(decisions, key=lambda row: (str(row.get("created_at") or ""), row["version"], str(row["review_id"])))
    coverage = latest["approved"]["coverage"]
    return latest if coverage and coverage["review_set"] == _review_set(events) else None


def _unmarked_windows(snippets, words, events, duration_ms):
    marked = [(row["start_ms"], row["end_ms"]) for row in events if row["version"] == 0]
    windows = {}
    for snippet in snippets:
        window = _snippet_window(snippet)
        if not window or window[1] > duration_ms:
            continue
        start, end = window
        if any(start < marked_end and end > marked_start for marked_start, marked_end in marked):
            continue
        fragment = _excerpt(words, start, end)
        if fragment:
            windows.setdefault(window, {"snippet_id": str(snippet["id"]), "start_ms": start, "end_ms": end,
                                        "fragment": fragment})
    return [windows[window] for window in sorted(windows)]


def _nominations(database, curator, snippets, words, baseline, evidence=None):
    # Reuse the current VV Picker and acted Library. This read never calls a
    # provider or creates a new proposal. Its score and stored rewrite stay
    # private until the observation on that exact selection has been saved.
    from services.take_error_match import _suites
    suites = _suites(snippets)
    examples = acted_examples.listing(database, curator)["recordings"] if suites else []
    report = moment_picker_vv.for_recording(suites, examples, baseline, retain_evidence=evidence is not None)
    if evidence is not None:
        evidence.update(report["evidence"])
        deviations = {key: value["deviation"] for key, value in evidence["clips"].items()}
    else:
        deviations = (moment_picker_vv.deviations(suites, baseline)
                      or moment_picker_vv._from_library(suites, examples))
    found = []
    for clip in snippets:
        hit = report["suggestions"].get(str(clip["id"]))
        window = _snippet_window(clip)
        if not hit or not window:
            continue
        start, end = window
        excerpt = _excerpt(words, start, end)
        if excerpt:
            found.append({"id": str(clip["id"]), "start_ms": start, "end_ms": end,
                          "words": excerpt, "picker_version": report["rules"], "suggestion": hit,
                          "rewrite": speaking_patterns.saved_rewrite(clip),
                          "cue_directions": deviations.get(str(clip["id"]), {})})
    candidates = sorted(found, key=lambda n: (-n["suggestion"]["score"], n["start_ms"], n["id"]))[:3]
    if evidence is not None:
        evidence["windows"] = [{"snippet_id": str(clip["id"]), "start_ms": window[0], "end_ms": window[1]}
                               for clip in snippets if (window := _snippet_window(clip))]
        evidence["nominations"] = [candidate["id"] for candidate in candidates]
    return candidates


def _better_takes(database, take):
    return _eligible(database, _rows(_take_query(database).eq("arc_id", take["arc_id"])
                     .eq("user_id", take["user_id"]).gt("created_at", take["created_at"])
                     .order("created_at", desc=True).limit(PAGE)))


def _resolve_review_history(database, take, review, eligible_links):
    # A saved link can point outside the current list of subsequent Takes.
    for version in review["versions"]:
        link = version["better_take_id"]
        if link:
            try:
                linked = eligible_links.get(str(link)) or _better_take(database, take, str(link))
                if str(linked["recording_id"]) != str(version["better_recording_id"]):
                    raise _unavailable()
                eligible_links[str(link)] = linked
            except Refusal:
                version["better_take_id"] = None
        version.pop("better_recording_id", None)
    if review["versions"] and (link := review["versions"][-1]["better_take_id"]):
        try:
            _, _, clip = _source(database, eligible_links[str(link)])
        except Refusal:
            clip = None
        review["better_take"] = clip


def open_take(database, curator, take_id, *, guided=False):
    take = _take(database, take_id)
    snippets, words, playback = _source(database, take)
    events = _events(database, curator, [take])
    reviews = sorted(_review_rows(events), key=lambda row: (row["start_ms"], row["end_ms"]))
    moments = _review_moments(snippets, words)
    guided = guided or any(_guided_observation(row) or "coaching_text_stamp" in (row.get("approved") or {}) for row in events)
    if guided and not blind_pass_complete(moments, events):
        return {"take": _summary(take), "playback": playback, "words": words, "review_moments": moments,
                "blind_pass_complete": False, "better_takes": [], "reviews": [
                    {**review, "nomination": None, "proposal": None, "coaching": None, "versions": []} for review in reviews
                ]}
    coverage = current_coverage(events)
    legacy = any(review["proposal"] is None for review in reviews)
    nominations = _nominations(database, curator, snippets, words, vv_baseline.baseline_before(database, str(take["user_id"]), str(take["id"]))) if legacy else []
    better = _better_takes(database, take) if reviews else []
    eligible_links = {str(row["id"]): row for row in better}
    for review in reviews:
        if _voxtral_snippet(snippets, review["start_ms"], review["end_ms"], within=guided):
            review["voxtral_example"] = True
        if review["proposal"] is None:
            # Older reviews retain their original nomination and approved text.
            # Render their first structured draft from that saved evidence.
            _fill_legacy_proposal(review, words, nominations)
        if guided and review["observation"]["kind"] in COACHING_JUDGMENTS and not review.get("coaching"):
            selection = real_take_interventions.selected_words(words, review["start_ms"], review["end_ms"])
            review["coaching"] = real_take_interventions.draft_coaching(
                None, take, selection, review["proposal"], review["observation"],
            )
        _resolve_review_history(database, take, review, eligible_links)
    targets = voice_feedback_features.targets_for_review(database, str(take["user_id"]), take["granted_at"]) if reviews else {}
    return {"take": _summary(take), "playback": playback, "words": words,
            "review_moments": moments, **({"blind_pass_complete": True} if guided else {}),
            "reviews": reviews, "better_takes": [_summary(row) for row in eligible_links.values()],
            "coverage": {"review_set": _review_set(events),
                         "review_id": str(coverage["review_id"]) if coverage else None},
            "matched_feedback": {"version": voice_feedback_features.VERSION, "targets": targets}}


def _better_take(database, source, better_id):
    better = _take(database, better_id)
    recorded, original = _take_time(better["created_at"]), _take_time(source["created_at"])
    if (better["user_id"] != source["user_id"] or better["arc_id"] != source["arc_id"]
            or recorded is None or original is None or recorded <= original):
        raise _unavailable()
    return better


def _uuid(value):
    try:
        if isinstance(value, str) and str(uuid.UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise _invalid()


def _text(value, required=False):
    if not isinstance(value, str) or len(value.strip()) > 2000 or (required and not value.strip()):
        raise _invalid()
    return value.strip()


def _observation(body, words, playback):
    start, end = body.get("start_ms"), body.get("end_ms")
    kind = body.get("kind")
    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= playback["duration_ms"]
            or kind not in speaking_patterns.KINDS or not (excerpt := _excerpt(words, start, end))):
        raise _invalid()
    description = _text(body.get("description", ""), required=body.get("guided") is not True)
    return start, end, {"kind": kind, "description": description, "words": excerpt}


def _review_mode(body, events):
    if body.get("blind") is not True or body.get("nomination_id"):
        return "legacy"
    return "follow_up" if any(row["version"] == 0 for row in events) else "blind"


def workbench_builds(body):
    frontend = body.get("frontend_build")
    return {"frontend": frontend if isinstance(frontend, str) and _FRONTEND_BUILD.fullmatch(frontend) else None,
            "backend": code_commit()}


def _snapshot(nominations, selected, start, end):
    if selected:
        nomination = next((n for n in nominations if n["id"] == selected), None)
        if not nomination or not nomination["start_ms"] <= start < end <= nomination["end_ms"]:
            raise _conflict()
    else:
        nomination = next((n for n in nominations if n["start_ms"] < end and n["end_ms"] > start), None)
    if not nomination:
        return None
    a, b = nomination["start_ms"], nomination["end_ms"]
    relation = "exact" if (start, end) == (a, b) else "narrowed" if a <= start < end <= b else "overlap"
    return {**nomination, "relation": relation}


def _legacy_cues(nomination, nominations):
    if not nomination:
        return {}
    current = next((row for row in nominations if row["id"] == nomination["id"]
                    and row["suggestion"] == nomination.get("suggestion")), None)
    return (current or {}).get("cue_directions", {})


def _fill_legacy_proposal(review, words, nominations):
    selection = real_take_interventions.selected_words(words, review["start_ms"], review["end_ms"])
    nomination = review["nomination"]
    review["proposal"] = real_take_interventions.propose(selection, nomination, _legacy_cues(nomination, nominations))


def _saved_reviews(events, review_id):
    rows = [r for r in events if str(r["review_id"]) == review_id]
    original = next((r for r in rows if r["version"] == 0), None)
    if not original:
        raise _unavailable()
    return original, rows


def _example_scope(take, curator, review_id, version):
    return [curator, str(take["id"]), str(take["recording_id"]), take["grant"], review_id, str(version)]


def _voxtral_snippet(snippets, start, end, *, within=False):
    exact = [snippet for snippet in snippets if snippet.get("id") and _snippet_window(snippet) == (start, end)]
    if within and not exact and end - start >= 2000:
        exact = [snippet for snippet in snippets if snippet.get("id") and (window := _snippet_window(snippet))
                 and window[0] <= start < end <= window[1]]
    return exact[0] if len(exact) == 1 and end - start >= 2000 else None


def _shared_voxtral_preview(database, take, snippet, body, words, start, end, *, delivery=None):
    from services import ai_voice_voxtral

    mode = body.get("voxtral")
    if not snippet or mode not in ("original", "corrected") or body.get("example") is not None:
        raise _invalid()
    if mode == "original" and _snippet_window(snippet) != (start, end):
        raise _unavailable()
    plan = real_take_interventions.exercise(body.get("exercise"), len(words)) if mode == "corrected" else None
    if plan and (plan["tool"] not in ("rehearse", "sniper", "pause") or plan["direction"] == "shorten"
                 or (plan["tool"] == "pause" and plan["line"] != " ".join(word["text"] for word in words))):
        raise _unavailable()
    user, arc, take_id, snippet_id = map(str, (take["user_id"], take["arc_id"], take["id"], snippet["id"]))
    ready = ai_voice_voxtral.prepare(database, user, arc, take_id, snippet_id)
    if ready.get("state") != "ready":
        raise _unavailable()
    practice = database.get_confident_voice_practice_by_moment(take_id, snippet_id, user)
    if not practice:
        raise _unavailable()
    saved = ai_voice_voxtral.original(database, str(practice["id"]), audio=True)
    if not saved or saved.get("state") != "ready":
        raise _unavailable()
    if mode == "original":
        return {"audio": saved["audio"], "content_type": "audio/mpeg", "source": ai_voice_voxtral.SOURCE}
    try:
        _, _, source = ai_voice_voxtral._scope(database, user, arc, take_id, snippet_id)
        # A word-aligned selection may trim silence from one authorized
        # snippet. The permit remains tied to that snippet's exact source.
        if not source["start_ms"] <= start < end <= source["end_ms"]:
            raise _unavailable()
        rendered = ai_voice_voxtral.render(database, take, {**source, "start_ms": start, "end_ms": end}, plan["line"], exercise=plan,
                                           practice_id=str(practice["id"]), claim_id=saved["claim_id"],
                                           **({"delivery": delivery} if delivery is not None else {}))
        ai_voice_voxtral._scope(database, user, arc, take_id, snippet_id)
        _take(database, take_id)
        return {**rendered, "source_claim_id": saved["claim_id"]}
    except Refusal:
        raise
    except (ValueError, KeyError, httpx.HTTPError, ProcessingAuthorizationError) as error:
        raise _unavailable() from error


def approved_voxtral_example(
    database, take_id: str, recording_id: str, start: int, end: int, claim_id: str,
) -> dict | None:
    """The latest eligible workbench revision for this exact source window."""
    try:
        take = _take(database, take_id)
    except Refusal:
        return None
    if str(take["recording_id"]) != recording_id:
        return None
    intervention = _latest_intervention(database, take, [(start, end)])
    example = intervention.get("example") or {}
    if (intervention.get("decision") == "approve" and example.get("source") == "voxtral_fragment"
            and example.get("source_claim_id") == claim_id):
        return example
    return None


def _latest_intervention(database, take, windows):
    query = (_table(database, TABLE).select("approved").eq("take_id", take["id"])
             .eq("recording_id", take["recording_id"]).eq("grant_id", take["grant"])
             .is_("withdrawn_at", "null").gt("version", 0))
    if len(windows) == 1:
        start, end = windows[0]
        query = query.eq("start_ms", start).eq("end_ms", end)
    else:
        query = query.or_(",".join(f"and(start_ms.eq.{start},end_ms.eq.{end})" for start, end in windows))
    rows = _rows(query.order("created_at", desc=True).limit(1))
    return ((rows[0].get("approved") or {}).get("intervention") or {}) if rows else {}


def approved_coach_example(database, take_id, source, snippet):
    from services import coach_feedforward

    try:
        take = _take(database, take_id)
    except Refusal:
        return None
    if str(take["recording_id"]) != source["recording_id"]:
        return None
    window = (source["start_ms"], source["end_ms"])
    windows = [window]
    words = _words([snippet])
    if words:
        aligned = (words[0]["start_ms"], max(word["end_ms"] for word in words))
        if window[0] <= aligned[0] < aligned[1] <= window[1] and aligned != window:
            windows.append(aligned)
    intervention = _latest_intervention(database, take, windows)
    example = intervention.get("example") or {}
    if (intervention.get("decision") == "approve" and example.get("source") == coach_feedforward.SOURCE
            and coach_feedforward.current(database, take, source["audio_object_id"], example)):
        return example
    return None


def _coach_voice_preview(database, take, curator, body, versions, words, scope):
    from services import coach_feedforward

    plan = real_take_interventions.exercise(body.get("exercise"), len(words))
    line = " ".join(word["text"] for word in words)
    if plan["tool"] != "none" and plan["line"] != line:
        raise Refusal("COACH_WORDS_CHANGED", "Use the selected words for a delivery example in the speaker’s voice.", 422)
    direction = _text(body.get("delivery_direction", ""))
    if len(direction) > 500:
        raise _invalid()
    if body.get("example") is not None and body.get("version") is None:
        example = real_take_interventions.checked_example(body["example"], scope, plan)
    else:
        version = body.get("version")
        if body.get("example") is not None or type(version) is not int or version <= 0:
            raise _invalid()
        saved = next((row.get("approved") for row in versions if row["version"] == version), None) or {}
        previous = saved.get("intervention") or {}
        if (previous.get("decision") != "approve" or not previous.get("example")
                or real_take_interventions.audio_key(previous["exercise"]) != real_take_interventions.audio_key(plan)):
            raise _unavailable()
        example = previous["example"]
    demo = real_take_interventions.coach_demo(example.get("coach_demo", example))
    audio_object_id = retained_audio_id(database, take)
    audio = coach_feedforward.render(database, curator, take, audio_object_id, words, demo, direction)
    _verify_coach_voice(database, _take(database, str(take["id"])), audio)
    return real_take_interventions.signed_example(audio, scope, plan)


def _verify_coach_voice(database, take, example):
    from services import coach_feedforward

    if not coach_feedforward.current(database, take, retained_audio_id(database, take), example):
        raise Refusal("SPEAKER_VOICE_UNAVAILABLE", "The speaker’s AI voice or source recording is unavailable.", 409)


def _example_action(database, body, take, curator, snippets, words, playback, events):
    review_id = _uuid(body.get("review_id"))
    original, versions = _saved_reviews(events, review_id)
    start, end = original["start_ms"], original["end_ms"]
    guided = body.get("guided") is True or _guided_observation(original)
    coaching = guided and original["observation"]["kind"] in COACHING_JUDGMENTS
    require_complete_pass(snippets, words, events, guided)
    if body["action"] in ("preview_example", "preview_coach_voice"):
        if guided and not coaching:
            raise _invalid()
        scope = _example_scope(take, curator, review_id, max(r["version"] for r in versions) + 1)
        selected = real_take_interventions.selected_words(words, start, end)
        if body["action"] == "preview_coach_voice":
            if not _guided_observation(original) or not coaching:
                raise _invalid()
            return _coach_voice_preview(database, take, curator, body, versions, selected, scope)
        media = None
        if body.get("voxtral"):
            snippet = _voxtral_snippet(snippets, start, end, within=coaching)
            media = _shared_voxtral_preview(database, take, snippet, body, selected, start, end)
            if body["voxtral"] == "original":
                return media
        return real_take_interventions.preview(body, scope, playback, start, end, selected, voxtral=media,
                                               standalone_demo=coaching)
    requested = body.get("version")
    if type(requested) is not int or requested <= 0:
        raise _invalid()
    revision = next((row for row in versions if row["version"] == requested), None)
    approval = (revision or {}).get("approved", {})
    if body["action"] == "read_video":
        if not approval.get("coach_video"):
            raise _unavailable()
        return approval["coach_video"]
    example = (approval.get("intervention") or {}).get("example")
    if not example:
        raise _unavailable()
    if example.get("source") == "voxtral_fragment":
        _verify_voxtral_revision(database, take, _voxtral_snippet(snippets, start, end, within=coaching), example)
    elif example.get("source") == real_take_interventions.COACH_FEEDFORWARD:
        _verify_coach_voice(database, take, example)
    return example


def _verify_voxtral_revision(database, take, snippet, example):
    from services import ai_voice_voxtral

    if not snippet:
        raise _unavailable()
    user, arc, take_id, snippet_id = map(str, (take["user_id"], take["arc_id"], take["id"], snippet["id"]))
    ai_voice_voxtral._scope(database, user, arc, take_id, snippet_id)
    practice = database.get_confident_voice_practice_by_moment(take_id, snippet_id, user)
    original = ai_voice_voxtral.original(database, str(practice["id"])) if practice else None
    if not original or original.get("claim_id") != example.get("source_claim_id"):
        raise _unavailable()


def _keep_example(new, previous):
    """An edit to text or its exercise goal keeps the exact reviewed audio."""
    old = (previous or {}).get("intervention") or {}
    if (new["decision"] == "approve" and "example" not in new and old.get("example")
            and real_take_interventions.audio_key(new["exercise"]) == real_take_interventions.audio_key(old["exercise"])):
        new["example"] = old["example"]


def _observe(database, curator, take, events, source, body):
    snippets, words, playback = source
    start, end, observation = _observation(body, words, playback)
    review = str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:willpowerlab:real-take-review:{curator}:{take['id']}:{start}:{end}"))
    existing = next((row for row in events if str(row["review_id"]) == review and row["version"] == 0), None)
    if existing:
        nomination = existing["nomination"]
    else:
        baseline = vv_baseline.baseline_before(database, str(take["user_id"]), str(take["id"]))
        picker_evidence: dict = {}
        nominations = _nominations(database, curator, snippets, words, baseline, picker_evidence)
        snapshot = _snapshot(nominations, body.get("nomination_id"), start, end) or {}
        selection = real_take_interventions.selected_words(words, start, end)
        proposal = real_take_interventions.propose(selection, snapshot, snapshot.get("cue_directions"))
        guided = body.get("guided") is True
        mode = _review_mode(body, events)
        if guided:
            if body.get("blind") is not True or body.get("nomination_id"):
                raise _invalid()
            # Earlier single-passage work or an approval proves this Take
            # has crossed the reveal boundary, even if its timings change.
            if any(not guided_blind_observation(row) for row in events) or blind_pass_complete(
                _review_moments(snippets, words), events,
            ):
                mode = "follow_up"
            else:
                mode = "blind"
            if observation["kind"] in COACHING_JUDGMENTS:
                draft = real_take_interventions.draft_instruction(database, take, selection, proposal) if observation["kind"] == "error" else proposal
                coaching = real_take_interventions.draft_coaching(database, take, selection, draft, observation)
            else:
                coaching = None
        else:
            proposal = real_take_interventions.draft_instruction(database, take, selection, proposal)
        # Keep the independent observation and machine snapshot in the same guard.
        # The coach's note informs only the coaching draft, not the Picker snapshot.
        nomination = {**{key: value for key, value in snapshot.items() if key != "cue_directions"},
                      "proposal": proposal, "picker_evidence": picker_evidence,
                      "word_tokens": [word["text"] for word in selection],
                      "review_mode": mode}
        if guided:
            nomination.update(guided=True, coaching=coaching, rubric_version=GUIDED_RUBRIC_VERSION,
                              observation_builds=workbench_builds(body))
    if not observation["description"]:
        # Storage requires a non-empty description. Mark the judgment label
        # explicitly so the note stays empty when reopening or exporting.
        observation = {**observation, "description": _JUDGMENT_LABELS[observation["kind"]], "note_provided": False}
    return {"p_review": review, "p_version": 0, "p_start": start, "p_end": end,
            "p_observation": observation, "p_nomination": nomination, "p_approved": None,
            "p_better_take": None, "p_better_recording": None}


def _approved_stamps(stamps):
    if (not isinstance(stamps, dict) or set(stamps) != set(STAMP_FIELDS)
            or any(stamps[key] not in STAMP_CHOICES for key in STAMP_FIELDS)):
        raise _invalid()
    return stamps


def _approved_intervention(database, take, curator, original, versions, source, version, intervention, *,
                           guided=False, skip_feedforward=False):
    snippets, words, _ = source
    start, end = original["start_ms"], original["end_ms"]
    scope = _example_scope(take, curator, str(original["review_id"]), version)
    selection = real_take_interventions.selected_words(words, start, end)
    correction = real_take_interventions.approved(intervention, scope, len(selection))
    if correction["decision"] == "approve":
        tool = correction["exercise"]["tool"]
        saved_words = (original["nomination"] or {}).get("word_tokens")
        if tool == "pause" and saved_words is not None and saved_words != [word["text"] for word in selection]:
            raise _conflict()
        kind = original["observation"]["kind"]
        if tool != "none" and (kind in NO_EXERCISE_JUDGMENTS or (kind == "praise" and not guided)):
            raise _invalid()
    previous = next((row["approved"] for row in versions if row["version"] == version - 1), None)
    if skip_feedforward and "example" in correction:
        raise _invalid()
    if not skip_feedforward:
        _keep_example(correction, previous)
    example = correction.get("example") or {}
    if example.get("source") == "voxtral_fragment":
        snippet = _voxtral_snippet(snippets, start, end, within=guided)
        _verify_voxtral_revision(database, take, snippet, example)
    elif example.get("source") == real_take_interventions.COACH_FEEDFORWARD:
        _verify_coach_voice(database, take, example)
    return correction


def _approve(database, curator, take, events, source, body):
    review = _uuid(body.get("review_id"))
    original, versions = _saved_reviews(events, review)
    guided = body.get("guided") is True or _guided_observation(original)
    require_complete_pass(*source[:2], events, guided)
    if guided and original["observation"]["kind"] not in COACHING_JUDGMENTS:
        raise _invalid()
    version = body.get("version")
    if type(version) is not int or not 1 <= version <= 2_147_483_647:
        raise _invalid()
    approved = {name: _text(body.get(name, "")) for name in APPROVED_FIELDS}
    skip_feedforward = body.get("feedforward_skipped", False)
    if guided and type(skip_feedforward) is not bool:
        raise _invalid()
    if "stamps" in body:
        approved["stamps"] = _approved_stamps(body["stamps"])
    if "intervention" in body:
        approved["intervention"] = _approved_intervention(
            database, take, curator, original, versions, source, version, body["intervention"], guided=guided,
            skip_feedforward=guided and skip_feedforward,
        )
    elif not any(approved.values()) and original["observation"]["kind"] == "error":
        raise _invalid()
    if guided and not _rejected({"approved": approved}):
        _approve_coaching(body, approved, versions, version)
    if "coverage_fingerprint" in body:
        fingerprint = body["coverage_fingerprint"]
        if _rejected({"approved": approved}):
            raise _invalid()
        if fingerprint is not None and fingerprint != _review_set(events):
            raise _conflict()
        snippets, words, playback = source
        approved["coverage"] = None if fingerprint is None else {
            "review_set": fingerprint, "windows": _unmarked_windows(snippets, words, events, playback["duration_ms"]),
        }
    better = better_recording = None
    if body.get("better_take_id"):
        better = _uuid(body["better_take_id"])
        linked = _better_take(database, take, better)
        _source(database, linked)
        better_recording = str(linked["recording_id"])
    return {"p_review": review, "p_version": version, "p_start": original["start_ms"], "p_end": original["end_ms"],
            "p_observation": None, "p_nomination": None, "p_approved": approved,
            "p_better_take": better, "p_better_recording": better_recording}


def _approve_coaching(body, approved, versions, version):
    intervention = approved.get("intervention")
    text_stamp = body.get("coaching_text_stamp")
    if not intervention or "stamps" not in approved or text_stamp not in STAMP_CHOICES:
        raise _invalid()
    approved["coaching_text_stamp"] = text_stamp
    approved["coaching_text"] = _text(body.get("coaching_text", ""), required=text_stamp != "skip")
    if "rewrite_stamp" in body:
        rewrite_stamp = body["rewrite_stamp"]
        if rewrite_stamp not in REWRITE_STAMPS or bool(approved["rewrite"]) != (rewrite_stamp in ("yes", "changed")):
            raise _invalid()
        approved["rewrite_stamp"] = rewrite_stamp
    if "feedforward_skipped" in body:
        approved["feedforward_skipped"] = body["feedforward_skipped"]
    if approved.get("feedforward_skipped"):
        if body.get("coach_video") is not None:
            raise _invalid()
        return
    if intervention["exercise"]["tool"] != "none":
        if body.get("coach_video") is not None:
            raise _invalid()
        return
    if "coach_video" in body:
        if body["coach_video"] is not None:
            approved["coach_video"] = real_take_interventions.coach_video(body["coach_video"])
    else:
        previous = next((row["approved"] for row in versions if row["version"] == version - 1), None)
        if previous and "coach_video" in previous:
            approved["coach_video"] = previous["coach_video"]


def _feedforward_action(database, curator, take, source, events, body):
    from services import feedforward_experiment

    snippets, words, _ = source
    review_id = _uuid(body.get("review_id"))
    original, versions = _saved_reviews(events, review_id)
    if not _guided_observation(original) or original["observation"]["kind"] not in COACHING_JUDGMENTS:
        raise _invalid()
    require_complete_pass(snippets, words, events, True)
    start, end = original["start_ms"], original["end_ms"]
    selected = real_take_interventions.selected_words(words, start, end)
    last = max(versions, key=lambda row: row["version"])
    scope = _example_scope(take, curator, review_id, last["version"] + 1)
    previous = (last.get("approved") or {}).get("intervention") or {}
    approval_exercise = previous.get("exercise") or real_take_interventions.empty_exercise()
    audio_id = retained_audio_id(database, take)

    def voxtral(delivery):
        snippet = _voxtral_snippet(snippets, start, end, within=True)
        if not snippet:
            raise Refusal("VOXTRAL_PASSAGE_UNAVAILABLE", "Choose a fragment within one original Chat passage for Voxtral.", 422)
        plan = {**real_take_interventions.empty_exercise(), "tool": "rehearse", "direction": "say_it",
                "line": " ".join(word["text"] for word in selected), "instruction": "Read the selected words.",
                "goal": "Keep the original words."}
        return _shared_voxtral_preview(database, take, snippet, {"voxtral": "corrected", "exercise": plan},
                                       selected, start, end, delivery=delivery)

    def current():
        latest = _take(database, str(take["id"]))
        if (latest["grant"] != take["grant"] or latest["recording_id"] != take["recording_id"]
                or retained_audio_id(database, latest) != audio_id):
            raise _unavailable()
        _, rows = _saved_reviews(_events(database, curator, [latest]), review_id)
        if max(row["version"] for row in rows) != last["version"]:
            raise _conflict()

    return feedforward_experiment.handle(
        database, curator, take, audio_id, scope, selected, (end - start) / 1000,
        original["observation"], body, store_voxtral=voxtral, require_current=current, approval_exercise=approval_exercise,
    )


def save(database: Any, curator: str, take_id: str, body: dict) -> dict:
    take = _take(database, take_id)
    source = _source(database, take)
    events = _events(database, curator, [take])
    action = body.get("action")
    if action in ("preview_example", "preview_coach_voice", "read_example", "read_video"):
        snippets, words, playback = source
        return _example_action(database, body, take, curator, snippets, words, playback, events)
    if action in ("prepare_feedforward", "render_feedforward", "reveal_feedforward"):
        return _feedforward_action(database, curator, take, source, events, body)
    command = _uuid(body.get("command_id"))
    if action == "observe":
        snippets, words, _ = source
        if any(_guided_observation(row) for row in events) and not blind_pass_complete(_review_moments(snippets, words), events):
            body = {**body, "guided": True}
        values = _observe(database, curator, take, events, source, body)
    elif action == "approve":
        values = _approve(database, curator, take, events, source, body)
    else:
        raise _invalid()
    result = database.client.rpc("save_real_take_review", {
        "p_curator": curator, "p_principal": take["principal"], "p_grant": take["grant"],
        "p_take": take_id, "p_recording": take["recording_id"], "p_command": command, **values,
    }).execute().data
    if not result:
        raise _conflict()
    return {"review_id": values["p_review"], "version": values["p_version"]}
