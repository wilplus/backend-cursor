"""Founder-only blind reviews of exact, training-authorized Take ranges (N729)."""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from services import acted_examples, moment_picker_vv, real_take_interventions, speaking_patterns, voice_feedback_features, vv_baseline
from services.account_deletion import learning_stopped
from services.chats import _rows, _table
from services.pair_consent import consent_for_principal
from services.project_deletion import ProjectDeletionService
from services.refusal import Refusal
from services.audio_ref_resolver import resolve_playable_ref
from services.processing_authorization import ProcessingAuthorizationError, ProcessingAuthorizationService

TABLE = "real_take_reviews"
PAGE = 24
COUNT_PAGE = 100
FIRST_PICKER_FRAGMENT_TARGET = 200
_COUNTED_JUDGMENTS = frozenset({"error", "praise", "control"})
TAKE_FIELDS = "id,user_id,arc_id,project_id,owner_principal_id,recording_id,analysis_state,source,take_index,created_at"
INTERVENTION_PAIR = "delivery-demo-or-split-v1"
APPROVED_FIELDS = ("rewrite", "delivery", "appraisal")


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


def _eligible(database, rows):
    """The same source and current authority checks on lists, reads and writes."""
    projects = ProjectDeletionService(database)
    arcs = _project_ids(rows)
    if not arcs:
        return []
    excluded = projects.erased_projects(arcs) | projects.archived_projects(arcs) | set(projects.open_for_projects(arcs))
    users = sorted({str(t["user_id"]) for t in rows if t.get("user_id")})
    principals = _principal_ids(database, users)
    erasing = _pending_erasure(database, set(principals.values()))
    auth = ProcessingAuthorizationService(database, mode="enforce")
    authorities = {}
    grants, owners, allowed = {}, {}, []
    for take in rows:
        arc = str(take.get("arc_id") or "")
        if not arc or arc in excluded or not take.get("user_id") or not take.get("recording_id"):
            continue
        if arc not in owners:
            owners[arc] = database.get_project_owner_principal(arc)
        principal = str(owners[arc] or "")
        if (principals.get(str(take["user_id"])) != principal or principal in erasing
                or not _owned_project(take, principal, arc)):
            continue
        if principal not in grants:
            consent = consent_for_principal(database, principal)
            grants[principal] = consent if consent.get("active") is True and not learning_stopped(database, principal) else {}
        grant = grants[principal]
        if not grant.get("grant_event_id") or not _at_or_after_grant(take["created_at"], grant.get("granted_at")):
            continue
        try:
            acquirer = auth.resolve_acquisition_principal(principal, user_id=str(take["user_id"]),
                                                          recording_id=str(take["recording_id"]))
            if acquirer != principal:
                continue
            if principal not in authorities:
                authorities[principal] = auth.status(principal)
            auth.require_current(principal, operation="ai_conversation", status=authorities[principal])
        except ProcessingAuthorizationError:
            continue
        allowed.append({**take, "principal": principal, "grant": str(grant["grant_event_id"]),
                        "granted_at": str(grant["granted_at"])})
    return allowed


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


def _scope_events(database, curator, take_ids):
    return (_table(database, TABLE).select("*").eq("curator_id", curator)
            .in_("take_id", take_ids).order("version").order("review_id"))


def _events(database, curator, takes):
    if not takes:
        return []
    sources = {str(t["id"]): (t["grant"], str(t["recording_id"])) for t in takes}
    query = _scope_events(database, curator, list(sources))
    return [r for r in _rows(query) if not r.get("withdrawn_at")
            and sources.get(str(r["take_id"])) == (str(r["grant_id"]), str(r["recording_id"]))]


def _review_rows(events):
    reviews = {}
    for row in events:
        key = str(row["review_id"])
        if row["version"] == 0:
            snapshot = row["nomination"] or {}
            nomination = {k: v for k, v in snapshot.items() if k not in ("proposal", "cue_directions")} if snapshot.get("id") else None
            reviews[key] = {"id": key, "start_ms": row["start_ms"], "end_ms": row["end_ms"],
                            "observation": row["observation"], "nomination": nomination,
                            "proposal": snapshot.get("proposal"), "versions": []}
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
        reviews = {r["id"]: r for r in _review_rows(_events(database, curator, takes))}
        items = []
        for original in originals:
            review = reviews.get(str(original["review_id"]))
            if review and review["versions"] and not _rejected(review["versions"][-1]):
                items.append({"take": _summary(by_id[str(original["take_id"])]),
                              "review_id": review["id"], "words": review["observation"]["words"],
                              "kind": review["observation"]["kind"]})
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
    for snippet in snippets:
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
                unique[(start_ms, end_ms, text.strip())] = None
    return [{"text": text, "start_ms": start, "end_ms": end} for start, end, text in sorted(unique)]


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


def _nominations(database, curator, snippets, words, baseline):
    # Reuse the current VV Picker and acted Library. This read never calls a
    # provider or creates a new proposal. Its score and stored rewrite stay
    # private until the observation on that exact selection has been saved.
    from services.take_error_match import _suites
    suites = _suites(snippets)
    if not suites:
        return []
    examples = acted_examples.listing(database, curator)["recordings"]
    if not examples:
        return []
    report = moment_picker_vv.for_recording(suites, examples, baseline)
    deviations = (moment_picker_vv.deviations(suites, baseline)
                  or moment_picker_vv._from_library(suites, examples))
    found = []
    for clip in snippets:
        hit = report["suggestions"].get(str(clip["id"]))
        start, duration = clip.get("start_offset_ms"), clip.get("duration_ms")
        if not hit or type(start) is not int or type(duration) is not int or start < 0 or duration <= 0:
            continue
        end = start + duration
        excerpt = _excerpt(words, start, end)
        if excerpt:
            found.append({"id": str(clip["id"]), "start_ms": start, "end_ms": end,
                          "words": excerpt, "picker_version": report["rules"], "suggestion": hit,
                          "rewrite": speaking_patterns.saved_rewrite(clip),
                          "cue_directions": deviations.get(str(clip["id"]), {})})
    return sorted(found, key=lambda n: (-n["suggestion"]["score"], n["start_ms"], n["id"]))[:3]


def _better_takes(database, take):
    return _eligible(database, _rows(_take_query(database).eq("arc_id", take["arc_id"])
                     .eq("user_id", take["user_id"]).gt("created_at", take["created_at"])
                     .order("created_at", desc=True).limit(PAGE)))


def open_take(database, curator, take_id):
    take = _take(database, take_id)
    snippets, words, playback = _source(database, take)
    baseline = vv_baseline.load(database, str(take["user_id"]))
    nominations = _nominations(database, curator, snippets, words, baseline)
    reviews = _review_rows(_events(database, curator, [take]))
    better = _better_takes(database, take) if reviews else []
    eligible_links = {str(row["id"]): row for row in better}
    # Recheck saved links outside the suggested page too.
    for review in reviews:
        if _exact_voxtral_snippet(snippets, review["start_ms"], review["end_ms"]):
            review["voxtral_example"] = True
        if review["observation"]["kind"] == "error":
            review["intervention_pair"] = INTERVENTION_PAIR
        if review["proposal"] is None:
            # Older reviews retain their original nomination and approved text.
            # Render their first structured draft from that saved evidence.
            _fill_legacy_proposal(review, words, nominations)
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
    targets = voice_feedback_features.targets_for_review(database, str(take["user_id"]), take["granted_at"]) if reviews else {}
    return {"take": _summary(take), "playback": playback, "words": words,
            "nominations": [{k: n[k] for k in ("id", "start_ms", "end_ms")} for n in nominations],
            "reviews": reviews, "better_takes": [_summary(row) for row in eligible_links.values()],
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
    return start, end, {"kind": kind, "description": _text(body.get("description"), required=True), "words": excerpt}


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


def _exact_voxtral_snippet(snippets, start, end):
    exact = [snippet for snippet in snippets if snippet.get("id") and snippet.get("start_offset_ms") == start
             and snippet.get("duration_ms") == end - start >= 2000]
    return exact[0] if len(exact) == 1 else None


def _shared_voxtral_preview(database, take, snippet, body, words):
    from services import ai_voice_voxtral

    mode = body.get("voxtral")
    if not snippet or mode not in ("original", "corrected") or body.get("example") is not None:
        raise _invalid()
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
    plan = real_take_interventions.exercise(body.get("exercise"), len(words))
    if plan["tool"] not in ("rehearse", "sniper", "pause") or plan["direction"] == "shorten":
        raise _invalid()
    try:
        _, _, source = ai_voice_voxtral._scope(database, user, arc, take_id, snippet_id)
        rendered = ai_voice_voxtral.render(database, take, source, plan["line"], exercise=plan,
                                           practice_id=str(practice["id"]), claim_id=saved["claim_id"])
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
    rows = _rows(_table(database, TABLE).select("approved").eq("take_id", take_id)
                 .eq("recording_id", recording_id).eq("grant_id", take["grant"])
                 .eq("start_ms", start).eq("end_ms", end).is_("withdrawn_at", "null")
                 .gt("version", 0).order("created_at", desc=True).limit(1))
    intervention = ((rows[0].get("approved") or {}).get("intervention") or {}) if rows else {}
    example = intervention.get("example") or {}
    if (intervention.get("decision") == "approve" and example.get("source") == "voxtral_fragment"
            and example.get("source_claim_id") == claim_id):
        return example
    return None


def _example_action(database, body, take, curator, snippets, words, playback, events):
    review_id = _uuid(body.get("review_id"))
    original, versions = _saved_reviews(events, review_id)
    start, end = original["start_ms"], original["end_ms"]
    if body["action"] == "preview_example":
        scope = _example_scope(take, curator, review_id, max(r["version"] for r in versions) + 1)
        selected = real_take_interventions.selected_words(words, start, end)
        media = None
        if body.get("voxtral"):
            media = _shared_voxtral_preview(database, take, _exact_voxtral_snippet(snippets, start, end), body, selected)
            if body["voxtral"] == "original":
                return media
        return real_take_interventions.preview(body, scope, playback, start, end, selected, voxtral=media)
    requested = body.get("version")
    if type(requested) is not int or requested <= 0:
        raise _invalid()
    revision = next((row for row in versions if row["version"] == requested), None)
    example = ((revision or {}).get("approved", {}).get("intervention") or {}).get("example")
    if not example:
        raise _unavailable()
    if example.get("source") == "voxtral_fragment":
        _verify_voxtral_revision(database, take, _exact_voxtral_snippet(snippets, start, end), example)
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


def save(database: Any, curator: str, take_id: str, body: dict) -> dict:
    take = _take(database, take_id)
    snippets, words, playback = _source(database, take)
    events = _events(database, curator, [take])
    if body.get("action") in ("preview_example", "read_example"):
        return _example_action(database, body, take, curator, snippets, words, playback, events)
    command = _uuid(body.get("command_id"))
    nomination = observation = better = better_recording = None
    approved: dict[str, Any] | None = None
    if body.get("action") == "observe":
        start, end, observation = _observation(body, words, playback)
        review_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:willpowerlab:real-take-review:{curator}:{take_id}:{start}:{end}"))
        version = 0
        existing = next((r for r in events if str(r["review_id"]) == review_id and r["version"] == 0), None)
        if existing:
            nomination = existing["nomination"]
        else:
            baseline = vv_baseline.load(database, str(take["user_id"]))
            snapshot = _snapshot(_nominations(database, curator, snippets, words, baseline), body.get("nomination_id"),
                                 start, end) or {}
            selection = real_take_interventions.selected_words(words, start, end)
            proposal = real_take_interventions.propose(selection, snapshot, snapshot.get("cue_directions"))
            proposal = real_take_interventions.draft_instruction(database, take, selection, proposal)
            # Save the independent observation and the machine snapshot in the
            # same guarded transaction. The proposal never reads the coach's answer.
            nomination = {**{k: v for k, v in snapshot.items() if k != "cue_directions"}, "proposal": proposal}
    elif body.get("action") == "approve":
        review_id = _uuid(body.get("review_id"))
        original, versions = _saved_reviews(events, review_id)
        start, end = original["start_ms"], original["end_ms"]
        requested_version = body.get("version")
        if type(requested_version) is not int or not 1 <= requested_version <= 2_147_483_647:
            raise _invalid()
        version = requested_version
        approved = {name: _text(body.get(name, "")) for name in APPROVED_FIELDS}
        preference = body.get("intervention_preference")
        if preference is not None:
            if (original["observation"]["kind"] != "error" or not isinstance(preference, dict)
                    or preference.get("pair") != INTERVENTION_PAIR
                    or preference.get("choice") not in ("delivery_demo", "split_sentence", "either", "neither")):
                raise _invalid()
            approved["intervention_preference"] = {"pair": INTERVENTION_PAIR, "choice": preference["choice"]}
        if "intervention" in body:
            scope = _example_scope(take, curator, review_id, version)
            selection = real_take_interventions.selected_words(words, start, end)
            correction = real_take_interventions.approved(body["intervention"], scope, len(selection))
            previous = next((r["approved"] for r in versions if r["version"] == version - 1), None)
            _keep_example(correction, previous)
            example = correction.get("example") or {}
            if example.get("source") == "voxtral_fragment":
                snippet = _exact_voxtral_snippet(snippets, start, end)
                _verify_voxtral_revision(database, take, snippet, example)
            approved["intervention"] = correction
        elif not any(approved.values()) and original["observation"]["kind"] == "error":
            raise _invalid()
        if body.get("better_take_id"):
            better = _uuid(body["better_take_id"])
            linked = _better_take(database, take, better)
            _source(database, linked)
            better_recording = str(linked["recording_id"])
    else:
        raise _invalid()
    result = database.client.rpc("save_real_take_review", {
        "p_curator": curator, "p_principal": take["principal"], "p_grant": take["grant"],
        "p_take": take_id, "p_recording": take["recording_id"], "p_review": review_id, "p_command": command, "p_version": version,
        "p_start": start, "p_end": end, "p_observation": observation, "p_nomination": nomination,
        "p_approved": approved, "p_better_take": better, "p_better_recording": better_recording,
    }).execute().data
    if not result:
        raise _conflict()
    return {"review_id": review_id, "version": version}
