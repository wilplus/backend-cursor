"""The founder's one pattern library for owned Takes and blind corpus clips."""
from flask import request

from routes.admin import require_founder
from routes.v2.blueprint import v2_bp
from routes.v2.common import _is_valid_uuid
from routes.v2.processing_authorization import phase1_provider_route
from routes.v2.speaking_calibration import _json, _moment
from services import acted_after, acted_examples, speaking_patterns
from services.rate_limits import whisper_limit
from services.corpus_coach_queue import queued_corpus_clip
from services.db import db
from services.refusal import Refusal

_ROOT = "/user/speaking-patterns"


def _unavailable():
    return Refusal("NOT_FOUND", "This moment is unavailable.", 404)


def _source_moment(source, session, snippet):
    if source == "take":
        return _moment(session, snippet)[1]
    if source != "corpus" or not all(map(_is_valid_uuid, (session, snippet))):
        raise _unavailable()
    clip, imported = queued_corpus_clip(db, snippet)
    # The founder's own acted recording (N708): labelled as a corpus clip.
    if not clip and (acted := acted_examples.acted_clip(db, str(request.user_id), session, snippet)):
        return acted
    if (not clip or str(imported["id"]) != session or
            (imported.get("intake_context") or {}).get("archived_at") or
            type(clip.get("duration_ms")) is not int or clip["duration_ms"] <= 0):
        raise _unavailable()

    from routes.v2.coach import _rater_language_outcome
    outcome, _ = _rater_language_outcome(imported, [clip])
    if outcome != "matched":
        raise _unavailable()
    return clip


@v2_bp.route(_ROOT, methods=["GET"])
@require_founder
def v2_speaking_pattern_library():
    offset = min(1_000_000, max(0, request.args.get("offset", 0, type=int)))
    rows = speaking_patterns.page(
        db, str(request.user_id), offset,
        kind=request.args.get("kind"), source=request.args.get("source"),
        search=request.args.get("q", "").strip()[:100],
    )
    eligibility = {}
    for row in rows:
        key = (row["source"], row["session_id"], row["snippet_id"])
        if key not in eligibility:
            try:
                _source_moment(*key)
                eligibility[key] = True
            except Refusal:
                eligibility[key] = False
    return _json({
        "examples": [row for row in rows if eligibility[row["source"], row["session_id"], row["snippet_id"]]],
        "next_offset": offset + len(rows) if len(rows) == speaking_patterns.PAGE_SIZE else None,
    })


@v2_bp.route(_ROOT + "/acted", methods=["GET"])
@require_founder
def v2_speaking_pattern_acted_list():
    """Act it (N708): the founder's acted recordings, and the names used."""
    return _json(acted_examples.listing(db, str(request.user_id)))


@v2_bp.route(_ROOT + "/acted/choice", methods=["POST"])
@require_founder
def v2_speaking_pattern_acted_choice():
    """The moment kept from a longer acted take (N711)."""
    body = request.get_json(silent=True) or {}
    try:
        return _json(acted_examples.choose(
            db, str(request.user_id), body.get("session_id"), body.get("snippet_id")))
    except Refusal as error:
        return _json(error.body, error.status)


@v2_bp.route(_ROOT + "/acted/<session_id>", methods=["GET"])
@require_founder
def v2_speaking_pattern_acted_one(session_id):
    """The writing-out screen asks after this one recording (the mistake or
    the right way). The full acted list is not what ends that wait."""
    if not _is_valid_uuid(str(session_id)):
        return _json({"code": "NOT_FOUND", "error": "Couldn’t open that recording. Try again."}, 404)
    try:
        return _json(acted_examples.one(db, str(request.user_id), session_id))
    except Refusal as error:
        return _json(error.body, error.status)


@v2_bp.route(_ROOT + "/acted", methods=["POST"])
@require_founder
@whisper_limit
def v2_speaking_pattern_acted_record():
    """Act it (N708): one acted recording (multipart: audio_file, state,
    pattern, language). The corpus import lane writes it out (202) through
    the processing-authorization path; GET shows it once ready."""
    try:
        return _json(*acted_examples.start(
            db, str(request.user_id), request.files.get("audio_file"), request.form))
    except Refusal as error:
        return _json(error.body, error.status)


def _acted_delivery(direction, owner: str, session_id: str) -> dict[str, float] | None:
    from services.intervention_vv import DELIVERY_PROMPT, parse_delivery
    from services.llm import chat_complete
    from services.llm_config import SPEC_TRAINING_DELIVERY

    if not isinstance(direction, str) or not direction.strip():
        return None
    interpreted = chat_complete(
        spec=SPEC_TRAINING_DELIVERY, system=DELIVERY_PROMPT,
        user=direction.strip()[:500], surface="intervention_delivery", user_id=owner, session_id=session_id,
    )
    delivery = parse_delivery(interpreted.text if interpreted else None)
    if not delivery:
        raise Refusal("INVALID_ACTED", "Couldn’t open or save the pattern library. Try again.", 422)
    return delivery


def _acted_after(session_id: str, owner: str, body: dict) -> dict:
    """The generated after for one acted moment: the rewrite and the guided voice."""
    from services import intervention_vv, moment_picker_vv, vv_suite
    from services.llm import chat_complete
    from services.llm_config import SPEC_SAY_IT_STRONGER
    snippet_id = str(body.get("snippet_id") or "")
    clip = acted_examples.acted_clip(db, owner, session_id, snippet_id)
    if clip is None:
        opened = acted_examples.one(db, owner, session_id)
        snippet_id = str(opened.get("snippet_id") or "")
        clip = acted_examples.acted_clip(db, owner, session_id, snippet_id)
    if clip is None:
        raise Refusal("NOT_FOUND", "Couldn’t open that recording. Try again.", 404)
    snippet_id = str(clip["id"])
    if body.get("use_saved") is True and (saved := acted_after.read(db, owner, session_id, snippet_id)):
        return saved
    revision = acted_after.revision(db, owner, session_id)
    imported = db.v2_get_session_by_id(session_id) or {}
    language = str((imported.get("intake_context") or {}).get("language") or "pl")
    pattern = str((acted_examples.acted_of(imported) or {}).get("pattern") or "")
    snippets = [s for s in db.get_snippets_by_session(session_id) or []
                if type(s.get("duration_ms")) is int and s["duration_ms"] > 0]
    recordings = _pairs(owner, str(clip.get("id") or ""))
    suites = _stored_suites(snippets)
    devs = moment_picker_vv.deviations(suites) or moment_picker_vv._from_library(suites, recordings)
    delivery = _acted_delivery(body.get("direction"), owner, session_id)
    raw_line = body.get("line")
    forced = raw_line if isinstance(raw_line, str) else None

    def complete(messages):
        system = next((item["content"] for item in messages if item.get("role") == "system"), "")
        user = next((item["content"] for item in messages if item.get("role") == "user"), "")
        result = chat_complete(spec=SPEC_SAY_IT_STRONGER, system=system, user=user, surface="intervention_rewrite")
        return result.text if result is not None else None

    made = intervention_vv.for_clip(
        vv_suite._clip_pcm(clip), speaking_patterns.clip_words(clip), pattern,
        devs.get(str(clip.get("id") or ""), {}), 1.0, recordings, language,
        clip.get("words") if isinstance(clip.get("words"), list) else None, complete,
        delivery=delivery, forced_line=forced if not delivery else None)
    if delivery:
        made["audio"] = acted_after.revoice(db, owner, session_id, imported.get("recording_id"), made.get("audio"))
    made["session_id"] = session_id
    return acted_after.preview(made, owner, session_id, snippet_id, revision) if made.get("audio") else made


@v2_bp.route(_ROOT + "/acted/<session_id>/moment", methods=["POST"])
@require_founder
@phase1_provider_route
def v2_speaking_pattern_acted_moment(session_id):
    """Measure, accept, remove, or build the after of one acted moment (N722)."""
    body = request.get_json(silent=True) or {}
    action = body.get("action") if isinstance(body.get("action"), str) else ""
    owner = str(request.user_id)
    try:
        if action in ("measure", "accept", "remove"):
            return _json(acted_examples.moment(db, owner, session_id, action, body))
        if action == "after":
            return _json(_acted_after(session_id, owner, body))
    except Refusal as error:
        return _json(error.body, error.status)
    return _json({"code": "INVALID_ACTED", "error": "Choose what to do with this moment."}, 400)


def _stored_suites(snippets: list) -> dict:
    suites = {}
    for snippet in snippets:
        metrics = snippet.get("metrics") if isinstance(snippet.get("metrics"), dict) else {}
        suite = metrics.get("vv") if isinstance(metrics, dict) else None
        if isinstance(suite, dict):
            suites[str(snippet["id"])] = suite
    return suites


@v2_bp.route(_ROOT + "/corpus/<session>/<snippet>/right-way", methods=["POST"])
@require_founder
@phase1_provider_route
def v2_speaking_pattern_right_way(session, snippet):
    """The right way for one labelled corpus clip (N712). Nothing is stored."""
    from services import intervention_vv, moment_picker_vv, vv_suite
    from services.llm import chat_complete
    from services.llm_config import SPEC_SAY_IT_STRONGER
    body = request.get_json(silent=True) or {}
    pattern = body.get("pattern") if isinstance(body.get("pattern"), str) else ""
    if not pattern.strip():
        return _json({"code": "INVALID_PATTERN", "error": "Choose what you heard."}, 400)
    try:
        clip = _source_moment("corpus", session, snippet)
    except Refusal as error:
        return _json(error.body, error.status)
    imported = db.v2_get_session_by_id(session)
    language = str((imported or {}).get("intake_context", {}).get("language") or "pl")
    snippets = [s for s in db.get_snippets_by_session(session) or []
                if type(s.get("duration_ms")) is int and s["duration_ms"] > 0]
    deviation = moment_picker_vv.deviations(_stored_suites(snippets)).get(str(clip.get("id") or snippet), {})
    score = body.get("score") if isinstance(body.get("score"), (int, float)) else 1.0

    def complete(messages):
        system = next((m["content"] for m in messages if m.get("role") == "system"), "")
        user = next((m["content"] for m in messages if m.get("role") == "user"), "")
        result = chat_complete(spec=SPEC_SAY_IT_STRONGER, system=system, user=user, surface="intervention_rewrite")
        return result.text if result is not None else None

    return _json(intervention_vv.for_clip(
        vv_suite._clip_pcm(clip), speaking_patterns.clip_words(clip), pattern.strip(),
        deviation, float(score), _pairs(str(request.user_id), str(clip.get("id") or snippet)),
        language, clip.get("words") if isinstance(clip.get("words"), list) else None, complete))


def _pairs(owner: str, skip: str = "") -> list:
    from services import intervention_review
    rows = acted_examples.listing(db, owner)["recordings"]
    return rows + intervention_review.evidence(db, owner, skip=skip)


def _voice_refused(made: dict):
    """The provider's own refusal, unchanged. Nothing else is played instead."""
    if not made.get("voice_error"):
        return None
    status = made.get("voice_status")
    http = status if isinstance(status, int) and 400 <= status <= 599 else 502
    exact = made.get("voice_message") or " ".join(
        str(part) for part in (status, made.get("voice_code") or made.get("voice_error")) if part)
    return _json({"code": made.get("voice_code") or made.get("voice_error"),
                  "error": exact, "provider_status": status,
                  "provider_code": made.get("voice_code"),
                  "line": made.get("line"), "line_changed": made.get("line_changed"),
                  "generated": None, "voice": None}, http)


@v2_bp.route(_ROOT + "/corpus/<session>/<snippet>/in-their-voice", methods=["POST"])
@require_founder
@phase1_provider_route
def v2_speaking_pattern_in_their_voice(session, snippet):
    """One click: this clip's speaker says the corrected version (N712).
    Nothing is cloned until this request, and nothing is stored."""
    from services import intervention_vv, moment_picker_vv, vv_suite
    from services.authorized_provider import ProviderCoordinates
    from services.authorized_voice_provider import AuthorizedVoiceProvider
    from services.llm import chat_complete
    from services.llm_config import SPEC_SAY_IT_STRONGER
    body = request.get_json(silent=True) or {}
    pattern = body.get("pattern") if isinstance(body.get("pattern"), str) else ""
    if not pattern.strip():
        return _json({"code": "INVALID_PATTERN", "error": "Choose what you heard."}, 400)
    try:
        clip = _source_moment("corpus", session, snippet)
    except Refusal as error:
        return _json(error.body, error.status)
    imported = db.v2_get_session_by_id(session)
    language = str((imported or {}).get("intake_context", {}).get("language") or "pl")
    snippets = [s for s in db.get_snippets_by_session(session) or []
                if type(s.get("duration_ms")) is int and s["duration_ms"] > 0]
    deviation = moment_picker_vv.deviations(_stored_suites(snippets)).get(str(clip.get("id") or snippet), {})
    score = body.get("score") if isinstance(body.get("score"), (int, float)) else 1.0

    def complete(messages):
        system = next((m["content"] for m in messages if m.get("role") == "system"), "")
        user = next((m["content"] for m in messages if m.get("role") == "user"), "")
        result = chat_complete(spec=SPEC_SAY_IT_STRONGER, system=system, user=user, surface="intervention_rewrite")
        return result.text if result is not None else None

    owner = str(request.user_id)
    made = intervention_vv.voice_for_clip(
        vv_suite._clip_pcm(clip), speaking_patterns.clip_words(clip), pattern.strip(),
        deviation, float(score), _pairs(owner, str(clip.get("id") or snippet)),
        language, clip.get("words") if isinstance(clip.get("words"), list) else None, complete,
        AuthorizedVoiceProvider(db, ProviderCoordinates(owner, session, None)), owner)
    refused = _voice_refused(made)
    return refused if refused is not None else _json(made)


def _review_audio(body: dict) -> tuple:
    import base64
    import binascii
    raw = body.get("audio")
    if not isinstance(raw, str) or not raw.strip():
        return None, ""
    try:
        data = base64.b64decode(raw)
    except (binascii.Error, ValueError):
        raise Refusal("INVALID_PATTERN", "Couldn’t open or save the pattern library. Try again.", 400)
    kind = body.get("content_type") if isinstance(body.get("content_type"), str) else "audio/wav"
    return data, kind


@v2_bp.route(_ROOT + "/corpus/<session>/<snippet>/intervention", methods=["POST"])
@require_founder
@phase1_provider_route
def v2_speaking_pattern_intervention(session, snippet):
    """Approve, reject or correct this clip's intervention (N713)."""
    from services import intervention_review, moment_picker_vv
    body = request.get_json(silent=True) or {}
    pattern = body.get("pattern") if isinstance(body.get("pattern"), str) else ""
    if not pattern.strip():
        return _json({"code": "INVALID_PATTERN", "error": "Choose what you heard."}, 400)
    try:
        clip = _source_moment("corpus", session, snippet)
        audio, content_type = _review_audio(body)
    except Refusal as error:
        return _json(error.body, error.status)
    imported = db.v2_get_session_by_id(session)
    language = str((imported or {}).get("intake_context", {}).get("language") or "pl")
    snippets = [s for s in db.get_snippets_by_session(session) or []
                if type(s.get("duration_ms")) is int and s["duration_ms"] > 0]
    deviation = moment_picker_vv.deviations(_stored_suites(snippets)).get(str(clip.get("id") or snippet), {})
    owner = str(request.user_id)
    reason = body.get("reason") if isinstance(body.get("reason"), str) else ""
    line = body.get("line") if isinstance(body.get("line"), str) else speaking_patterns.clip_words(clip)
    kept_by = body.get("kept_by") if body.get("kept_by") in ("generated", "voice", "corrected") else "generated"
    try:
        made = intervention_review.keep(
            db, clip, session=session, pattern=pattern.strip(), deviation=deviation,
            recordings=_pairs(owner, str(clip.get("id") or snippet)), language=language,
            decision=str(body.get("decision") or ""), line=line, reason=reason,
            audio=audio, content_type=content_type, kept_by=kept_by)
    except Refusal as error:
        return _json(error.body, error.status)
    return _json(made)


@v2_bp.route(_ROOT + "/golden", methods=["GET"])
@require_founder
def v2_speaking_pattern_golden():
    """Your labels against what both pickers served (N702): a report only."""
    from services import picker_golden
    return _json(picker_golden.report(db, str(request.user_id)))


@v2_bp.route(_ROOT + "/<source>/<session>/<snippet>/words", methods=["GET"])
@require_founder
def v2_speaking_pattern_words(source, session, snippet):
    """The clip's own words, for Sniper's pause places (N705)."""
    try:
        clip = _source_moment(source, session, snippet)
    except Refusal as error:
        return _json(error.body, error.status)
    return _json({"words": speaking_patterns.clip_words(clip)})


@v2_bp.route(_ROOT + "/<source>/<session>/<snippet>/rewrite", methods=["GET"])
@require_founder
@phase1_provider_route
def v2_speaking_pattern_rewrite(source, session, snippet):
    """The clip's words and the app's better wording (N705): the one kept
    with the clip, else one made now (one provider call, nothing stored)."""
    try:
        clip = _source_moment(source, session, snippet)
    except Refusal as error:
        return _json(error.body, error.status)
    return _json({"words": speaking_patterns.clip_words(clip),
                  "rewrite": speaking_patterns.rewrite_for(clip)})


@v2_bp.route(_ROOT + "/<source>/<session>/<snippet>", methods=["GET", "POST", "PUT", "DELETE"])
@require_founder
def v2_speaking_pattern_examples(source, session, snippet):
    curator = str(request.user_id)
    try:
        clip = _source_moment(source, session, snippet)
        if request.method == "POST":
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                raise Refusal("INVALID_PATTERN", "Choose what you heard.", 400)
            speaking_patterns.save_observation(db, curator, source, session, clip, body)
        if request.method in ("PUT", "DELETE"):
            _change_match(curator, source, session, snippet)
        return _json(speaking_patterns.clip_examples(db, curator, source, session, clip))
    except Refusal as error:
        return _json(error.body, error.status)


def _change_match(curator, source, session, snippet):
    body = request.get_json(silent=True)
    example_id = body.get("example_id") if isinstance(body, dict) else None
    if not isinstance(example_id, str) or not _is_valid_uuid(example_id):
        raise _unavailable()
    fields = (curator, source, session, snippet, example_id)
    table = db.client.table(speaking_patterns.TABLE)
    rows = speaking_patterns.example_query(table.select("kind"), *fields).limit(1).execute().data
    if not rows:
        raise _unavailable()
    change = table.delete() if request.method == "DELETE" else table.update({
        "intervention": speaking_patterns.intervention(body, rows[0]["kind"]),
    })
    speaking_patterns.example_query(change, *fields).execute()
