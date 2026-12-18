"""Phase-1 processing agreement, AI transparency and data-rights routes."""
from __future__ import annotations

from functools import wraps
from flask import jsonify, request

import auth
from auth import optional_auth
from routes.v2.blueprint import v2_bp
from services.create_take import CreateTakeError, resolve_owner_principal
from services.db import db
from services.rate_limits import guest_identity_limit
from services.processing_authorization import (
    ProcessingAuthorizationError,
    ProcessingAuthorizationService,
    gate_cache_generation,
    gate_cache_key,
    gate_recently_passed,
    remember_gate_passed,
)
from services.project_ownership import GUEST_OWNER_HEADER
from services.project_ownership import (
    issue_guest_owner,
    parse_guest_owner_token,
    verify_guest_owner,
)
from services.project_repository import ProjectOwnershipError, ProjectRepository


_CORE_SERVICE_PREFIXES = (
    "/v2/lab/", "/v2/projects", "/v2/chat/", "/v2/mvp/", "/v2/coaching/",
    "/v2/explore/", "/v2/arc/", "/v2/voice-album",
    "/v2/user/sessions/", "/v2/user/snippets/",
)


def _request_user_id() -> str | None:
    """The bearer's user, whether or not a view decorator has run yet.

    FOUNDER'S EVENING, 2026-09-21. `request.user_id` is set by the view's own
    `@optional_auth` / `@require_auth` decorator — and a `before_request` hook
    runs BEFORE the view, decorators included. So the gate below read
    `request.user_id` as None on every request, treated every signed-in user
    as an anonymous caller with no guest token, and the moment
    PLF1_PROCESSING_AUTHORIZATION_MODE=enforce was set, every core route
    (/v2/projects, /v2/explore/…/ideal-text/core, /v2/chat/session-state, …)
    answered 401 "A verified owner is required." to a perfectly signed-in
    founder. The same blind spot hits `phase1_provider_route` when it wraps a
    view from outside its auth decorator (/chat/query).

    Reading the token here is the same verification `optional_auth` does,
    through the same function, so the two can never disagree about who is
    calling. An already-decorated view keeps its own answer.
    """
    already = getattr(request, "user_id", None)
    if already:
        return str(already)
    header = request.headers.get("Authorization") or ""
    if not header.startswith("Bearer "):
        return None
    token = header[len("Bearer "):].strip()
    if not token:
        return None
    try:
        # Looked up on the module at call time, not bound at import: the
        # test seam swaps `auth.verify_supabase_token`, and so must this.
        payload = auth.verify_supabase_token(token)
    except Exception:
        return None
    return str(payload.get("sub") or "") or None


def _principal_id() -> str:
    user_id = _request_user_id()
    principal = resolve_owner_principal(
        ProjectRepository(db),
        user_id=user_id,
        guest_token=request.headers.get(GUEST_OWNER_HEADER),
    )
    return ProcessingAuthorizationService(db).resolve_acquisition_principal(
        principal.id,
        user_id=user_id,
    )


def _principal_error(error: Exception):
    status = error.status if isinstance(error, CreateTakeError) else 403
    code = error.code if isinstance(error, CreateTakeError) else "OWNER_REQUIRED"
    return jsonify({"code": code, "error": "A verified owner is required."}), status


def phase1_provider_route(function):
    """Bind a non-recording AI request to the caller's current authority.

    Recording work supplies exact Take coordinates in the worker. Lounge text
    has no Take/audio lineage, so its provider snapshot deliberately stores
    null source coordinates while retaining the acquisition principal.
    By invitation (N471), a waiting account or a guest is refused first.
    """
    @wraps(function)
    def wrapped(*args, **kwargs):
        from services.membership import refusal
        refused = refusal(db, _request_user_id())
        if refused is not None:  # members only
            return jsonify(refused[0]), refused[1]
        service = ProcessingAuthorizationService(db)
        if not service.enforced:
            return function(*args, **kwargs)
        try:
            principal_id = _principal_id()
        except (CreateTakeError, ProjectOwnershipError) as error:
            return _principal_error(error)
        from services.authorized_provider import (
            AuthorizedProviderAdapter,
            ProviderCoordinates,
            protected_provider_scope,
        )
        import uuid

        try:
            service.require_current(principal_id, operation="ai_conversation")
        except ProcessingAuthorizationError as error:
            return jsonify({"code": error.code, "error": error.message}), error.status
        adapter = AuthorizedProviderAdapter(
            db,
            ProviderCoordinates(principal_id, None, None),
            authorization=service,
        )
        with protected_provider_scope(
            adapter,
            idempotency_prefix=f"ai-conversation:{uuid.uuid4()}",
        ):
            return function(*args, **kwargs)
    raw = function
    while getattr(raw, "__wrapped__", None) is not None:
        raw = raw.__wrapped__
    wrapped.__wrapped__ = raw
    return wrapped


def user_provider_scope(user_id: str, *, operation: str, prefix: str):
    """The same authority ``phase1_provider_route`` binds, for a person the
    request names some other way than a sign-in: a model's API key names its
    buyer (N583). Their membership, their current processing agreement and a
    permit for every provider call, exactly as for their own requests.

    A context manager. Raises ProcessingAuthorizationError (or a membership
    refusal as one) when the person may not be processed for; inert while
    the gate is off, as the route decorator is."""
    from contextlib import contextmanager

    @contextmanager
    def scope():
        from services.membership import refusal
        refused = refusal(db, user_id)
        if refused is not None:
            raise ProcessingAuthorizationError(
                str(refused[0].get("code") or "WAITLIST"), str(refused[0].get("error") or ""),
                int(refused[1]))
        service = ProcessingAuthorizationService(db)
        if not service.enforced:
            yield
            return
        try:
            principal = resolve_owner_principal(ProjectRepository(db), user_id=user_id,
                                                guest_token=None)
            principal_id = service.resolve_acquisition_principal(principal.id, user_id=user_id)
        except (CreateTakeError, ProjectOwnershipError) as error:
            raise ProcessingAuthorizationError(
                "OWNER_REQUIRED", "A verified owner is required.", 403) from error
        service.require_current(principal_id, operation=operation)
        from services.authorized_provider import (
            AuthorizedProviderAdapter,
            ProviderCoordinates,
            protected_provider_scope,
        )
        import uuid
        adapter = AuthorizedProviderAdapter(
            db, ProviderCoordinates(principal_id, None, None), authorization=service)
        with protected_provider_scope(adapter, idempotency_prefix=f"{prefix}:{uuid.uuid4()}"):
            yield
    return scope()


def speaker_provider_route(function):
    """Bind a coach's AI draft to the SPEAKER's current authority.

    Second plan, Phase 1 (founder "go", 2026-10-05). The coach's drafts (a
    request answer, the Take word, a moment line) send the speaker's own
    transcript to the provider. Those routes live under /v2/coach/, outside
    the core gate, so the call went out with no permit, no snapshot and no
    provider record even in enforce mode. The permit is the speaker's: it is
    their words, their Take, their acceptance. A speaker without current
    authority gets no draft; the coach writes by hand.

    Wraps a view taking ``session_id`` (the speaker's Take). Inert while the
    gate is off, exactly as ``phase1_provider_route``.
    """
    @wraps(function)
    def wrapped(*args, **kwargs):
        service = ProcessingAuthorizationService(db)
        if not service.enforced:
            return function(*args, **kwargs)
        session_id = str(kwargs.get("session_id") or "")
        session = db.v2_get_session_by_id(session_id) or {}
        principal_id = service.resolve_acquisition_principal(
            str(session.get("owner_principal_id") or ""),
            user_id=str(session.get("user_id") or "") or None,
        )
        if not principal_id:
            return jsonify({
                "code": "PROCESSING_PRINCIPAL_UNRESOLVED",
                "error": "The speaker of this Take could not be resolved.",
            }), 403
        from services.authorized_provider import (
            AuthorizedProviderAdapter,
            ProviderCoordinates,
            protected_provider_scope,
        )
        import uuid

        try:
            service.require_current(principal_id, operation="coach_draft")
        except ProcessingAuthorizationError as error:
            return jsonify({"code": error.code, "error": error.message}), error.status
        adapter = AuthorizedProviderAdapter(
            db,
            ProviderCoordinates(principal_id, session_id or None, None),
            authorization=service,
        )
        try:
            with protected_provider_scope(
                adapter,
                idempotency_prefix=f"coach-draft:{session_id}:{uuid.uuid4()}",
            ):
                return function(*args, **kwargs)
        except ProcessingAuthorizationError as error:
            return jsonify({"code": error.code, "error": error.message}), error.status
    raw = function
    while getattr(raw, "__wrapped__", None) is not None:
        raw = raw.__wrapped__
    wrapped.__wrapped__ = raw
    return wrapped


@v2_bp.before_request
def enforce_phase1_processing_gate():
    """One route-independent core-service gate.

    The gate is inert until the explicit deployment mode is enabled. Once
    enabled, protected product routes cannot reproduce or bypass policy rules;
    they receive the database's typed decision from the central service.
    """
    if request.method == "OPTIONS":
        return None
    path = request.path
    if not any(path.startswith(prefix) for prefix in _CORE_SERVICE_PREFIXES):
        return None
    # Identity claim and authority/data-rights routes remain reachable. The
    # claim changes identity binding only and cannot create acceptance.
    if path == "/v2/projects/claim" or path.startswith(
        "/v2/processing-authorization"
    ):
        return None
    service = ProcessingAuthorizationService(db)
    if not service.enforced:
        return None
    cache_key = _gate_cache_key(service, path)
    if gate_recently_passed(cache_key):
        return None
    generation = gate_cache_generation()
    # Named in Server-Timing (founder 2026-10-18: a 5.9 s Ideal Text open
    # spent 2 s before its route started, with nothing to say where).
    from services.request_context import timed
    with timed("gate"):
        refusal = _ask_the_gate(service)
    if refusal is not None:
        return refusal
    remember_gate_passed(cache_key, generation)
    return None


def _ask_the_gate(service: ProcessingAuthorizationService):
    """The database's decision for this caller: None for a YES, else the
    refusal response."""
    try:
        # Founder 2026-10-18: this gate ran before every core read and paid
        # the same three round trips the status route paid before 0473
        # (owner principal, resolver, status), so GET /v2/chat/session-state
        # made four database calls to answer with one row. The one-trip read
        # answers the first three; when it cannot vouch (no owner principal
        # yet, migration missing, a raise) the old path runs unchanged.
        fast = _status_in_one_trip(service)
        if fast is not None:
            principal_id, status = fast
            service.require_current(
                principal_id, operation="core_service", status=status)
        else:
            principal_id = _principal_id()
            service.require_current(principal_id, operation="core_service")
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status
    return None


#: The reads whose gate YES may be remembered for a few seconds (S1). Only
#: GET and HEAD, so a write always asks the database.
_CACHED_GATE_PREFIXES = ("/v2/explore/", "/v2/user/sessions/",
                         "/v2/user/snippets/",
                         # The /chat boot read (read-only, GET only).
                         "/v2/chat/session-state")


def _gate_cache_key(service, path: str):
    """The key a read-only core request's YES is remembered under, or None
    when this request must always ask (any write, any other path)."""
    if request.method not in ("GET", "HEAD") or not path.startswith(
            _CACHED_GATE_PREFIXES):
        return None
    return gate_cache_key(service.mode, _request_user_id(),
                          request.headers.get(GUEST_OWNER_HEADER))


@v2_bp.route("/processing-authorization/principal", methods=["POST"])
@guest_identity_limit
@optional_auth
def v2_processing_principal():
    """Resolve an account principal or mint one signed guest principal.

    Minting identity is not acceptance. It writes no policy receipt and grants
    no processing authority; it merely gives a pre-signup user the durable
    acquisition identity required to make an explicit server-backed choice.
    """
    repository = ProjectRepository(db)
    user_id = getattr(request, "user_id", None)
    from services.membership import on as invite_only
    if not user_id and invite_only():
        # By invitation (N471): no new guest identity; the guest path is off.
        return jsonify({"code": "INVITE_ONLY",
                        "error": "WillpowerLab is by invitation. Sign in to continue."}), 401
    try:
        if user_id:
            principal = repository.owner_for_user(str(user_id))
            return jsonify({
                "owner_principal_id": principal.id,
                "is_guest": False,
            }), 200
        supplied = request.headers.get(GUEST_OWNER_HEADER)
        parsed = parse_guest_owner_token(supplied)
        if parsed:
            principal_id, _ = parsed
            if verify_guest_owner(supplied, repository.get_principal(principal_id)):
                return jsonify({
                    "owner_principal_id": principal_id,
                    "is_guest": True,
                }), 200
        issued = issue_guest_owner()
        principal = repository.create_guest_owner(
            issued.principal_id, issued.secret_hash
        )
        return jsonify({
            "owner_principal_id": principal.id,
            "is_guest": True,
            "guest_owner_token": issued.token,
        }), 201
    except ProjectOwnershipError:
        return jsonify({
            "code": "OWNER_CREATE_FAILED",
            "error": "The processing owner could not be established.",
        }), 503


def _status_in_one_trip(service: ProcessingAuthorizationService):
    """The status read in one round trip (0473), or None for the old path.

    Founder 2026-10-16: this read runs on every app open and paid three
    sequential round trips. The guest token is verified HERE, in Python,
    against the stored secret before its principal id reaches the database
    function; the function never trusts an id it was not handed by this
    code. A guest whose token does not parse or verify gets None, and the
    old path refuses them exactly as before.
    """
    user_id = _request_user_id()
    if user_id:
        return service.status_in_one_trip(user_id, None)
    token = request.headers.get(GUEST_OWNER_HEADER)
    parsed = parse_guest_owner_token(token)
    if not parsed:
        return None
    principal_id, _ = parsed
    stored = ProjectRepository(db).get_principal(principal_id)
    if not verify_guest_owner(token, stored):
        return None
    return service.status_in_one_trip(None, principal_id)


def _remember_status_as_gate_yes(
    service: ProcessingAuthorizationService, principal_id: str,
    status: dict, generation: int,
) -> None:
    """The app-open status read answers the core gate's next question too.

    Founder 2026-10-18: the app opens with GET /v2/processing-authorization
    (one round trip, 0473), and the core reads that follow within the same
    second (/v2/chat/session-state, the Ideal Text) each ran the gate, which
    asked the database the very same question again. The status just read IS
    the gate's answer: the gate computes its YES from the same one-trip read
    and the same `require_current`, so a YES is remembered here under the
    same key, for the same few seconds, under the same rules (S1). A refusal
    is never remembered; `generation` was read before the database was
    asked, so a YES computed while an authority write ran is not kept; and
    nothing here can turn a readable status into an unreadable one.
    """
    if not service.enforced:
        return
    try:
        key = gate_cache_key(
            service.mode, _request_user_id(),
            request.headers.get(GUEST_OWNER_HEADER))
        service.require_current(
            principal_id, operation="core_service", status=status)
    except ProcessingAuthorizationError:
        return
    except Exception:  # noqa: BLE001 -- a memory that fails is only slower
        return
    remember_gate_passed(key, generation)


@v2_bp.route("/processing-authorization", methods=["GET", "POST"])
@optional_auth
def v2_processing_authorization():
    service = ProcessingAuthorizationService(db)
    if request.method == "GET":
        # Q19 A: a person who asked to leave is shown that, not asked to
        # accept again. Read here only: require_current stays one read.
        generation = gate_cache_generation()
        fast = _status_in_one_trip(service)
        if fast is not None:
            principal_id, status = fast
            _remember_status_as_gate_yes(
                service, principal_id, status, generation)
            return jsonify(service.status_with_deletions(
                principal_id, status=status)), 200
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    if request.method == "GET":
        return jsonify(service.status_with_deletions(principal_id)), 200
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"code": "INVALID_INPUT", "error": "JSON object required"}), 400
    try:
        return jsonify(service.accept(principal_id, payload)), 201
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status


@v2_bp.route("/processing-authorization/policy-text", methods=["GET"])
def v2_processing_policy_text():
    """The published Terms and Privacy Policy, for anyone (founder 2026-09-25,
    decisions 2 and 3). No owner is resolved: the legal pages must read for a
    first-time visitor, a crawler, and a browser with no JavaScript alike."""
    policy = ProcessingAuthorizationService(db).published_policy_text()
    if policy is None:
        return jsonify({"code": "PROCESSING_POLICY_INACTIVE",
                        "error": "No policy is in force."}), 404
    response = jsonify(policy)
    response.headers["Cache-Control"] = "public, max-age=300"
    return response, 200


@v2_bp.route("/processing-authorization/choices", methods=["GET", "POST"])
@optional_auth
def v2_processing_choices():
    """Read or change a choice made at acceptance (founder 2026-09-25, F1/E5).

    GET returns the choices in force. POST
    ``{"choice", "enabled", "idempotency_key", "client_version"}`` changes one:
    ``personalised_practice`` (the optional tick) or ``sensitive_information``
    (withdrawing stops new recording; reads are untouched). Under
    /processing-authorization, so the core gate never locks a person out of
    the place where they change their mind.
    """
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    service = ProcessingAuthorizationService(db)
    if request.method == "GET":
        choices = service.consent_choices(principal_id)
        if choices is None:
            return jsonify({"code": "CONSENT_CHOICES_UNAVAILABLE",
                            "error": "Your choices could not be read."}), 503
        return jsonify(choices), 200
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"code": "INVALID_INPUT", "error": "JSON object required"}), 400
    try:
        return jsonify(service.change_consent_choice(
            principal_id,
            choice=str(payload.get("choice") or ""),
            enabled=payload.get("enabled"),
            idempotency_key=str(payload.get("idempotency_key") or ""),
            client_version=str(payload.get("client_version") or "") or None,
        )), 200
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status


@v2_bp.route("/processing-authorization/ai-rendered", methods=["POST"])
@optional_auth
def v2_processing_ai_rendered():
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    payload = request.get_json(silent=True) or {}
    required = (
        "ai_notice_version", "surface", "client_render_id", "rendered_at",
        "client_version",
    )
    if not isinstance(payload, dict) or not all(payload.get(k) for k in required):
        return jsonify({"code": "INVALID_INPUT",
                        "error": "Rendered-exposure evidence is incomplete"}), 422
    try:
        row = ProcessingAuthorizationService(db).record_transparency_render(
            acquisition_principal_id=principal_id,
            ai_notice_version=str(payload["ai_notice_version"]),
            surface=str(payload["surface"]),
            client_render_id=str(payload["client_render_id"]),
            rendered_at=str(payload["rendered_at"]),
            client_version=str(payload["client_version"]),
            authenticated_actor_id=(
                str(getattr(request, "user_id", "")) or None
            ),
        )
        return jsonify(row), 201
    except Exception:
        return jsonify({"code": "TRANSPARENCY_RECEIPT_FAILED",
                        "error": "The AI notice receipt could not be recorded"}), 503


@v2_bp.route("/processing-authorization/data-export", methods=["GET"])
@optional_auth
def v2_processing_data_export():
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    try:
        data = ProcessingAuthorizationService(db).export_authorization_evidence(
            principal_id
        )
        return jsonify(data), 200
    except Exception:
        return jsonify({"code": "DATA_EXPORT_FAILED",
                        "error": "The data export could not be prepared"}), 503


@v2_bp.route("/processing-authorization/data-rights", methods=["POST"])
@optional_auth
def v2_processing_data_rights():
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    payload = request.get_json(silent=True) or {}
    kind = str(payload.get("request_kind") or "")
    allowed = {"access", "export", "correction", "restriction", "objection"}
    if kind not in allowed:
        return jsonify({"code": "INVALID_INPUT",
                        "error": "Unsupported data-rights request"}), 422
    key = str(payload.get("idempotency_key") or "")
    if not key:
        return jsonify({"code": "IDEMPOTENCY_KEY_REQUIRED",
                        "error": "A request idempotency key is required"}), 422
    subject = payload.get("subject") or {}
    if not isinstance(subject, dict):
        return jsonify({"code": "INVALID_INPUT",
                        "error": "The request subject must be an object"}), 422
    # Raw user text is bounded before it reaches immutable orchestration.
    safe_subject = {
        str(name)[:80]: str(value)[:2000]
        for name, value in subject.items()
        if value is not None
    }
    try:
        row = ProcessingAuthorizationService(db).request_data_right(
            acquisition_principal_id=principal_id,
            request_kind=kind,
            idempotency_key=key,
            subject_payload=safe_subject,
        )
        return jsonify(row), 202
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status


@v2_bp.route("/processing-authorization/terminate", methods=["POST"])
@optional_auth
def v2_processing_terminate():
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    payload = request.get_json(silent=True) or {}
    trigger = str(payload.get("trigger_kind") or "service_termination")
    if trigger not in ("service_termination", "account_deletion"):
        return jsonify({"code": "INVALID_INPUT",
                        "error": "Unsupported termination kind"}), 422
    key = str(payload.get("idempotency_key") or "")
    if not key:
        return jsonify({"code": "IDEMPOTENCY_KEY_REQUIRED",
                        "error": "A request idempotency key is required"}), 422
    service = ProcessingAuthorizationService(db)
    reason = str(payload.get("reason_code") or trigger.upper())
    # The AI version of your voice goes now, at ElevenLabs too (N71), and
    # FIRST: once the request below blocks the principal, the provider
    # permit for the delete would be refused and the voice would stay.
    from services.ai_voice_clone import erase_on_termination
    erase_on_termination(db, getattr(request, "user_id", None), principal_id)
    # The coach's answer videos kept for this speaker go with the account
    # (Privacy 3.6 §7; founder 2026-10-15, fix 5).
    from services.coach_answer_video import erase_for_user
    erase_for_user(getattr(request, "user_id", None))
    from services.booking import erase_for_user as erase_bookings
    erase_bookings(getattr(request, "user_id", None))
    try:
        if trigger == "account_deletion":
            # N48.4 Q14 A: blocked now, deleted after seven days unless the
            # requester cancels first (0422).
            row = service.request_account_deletion(
                principal_id, idempotency_key=key, reason_code=reason)
        else:
            row = service.request_purge(
                acquisition_principal_id=principal_id,
                trigger_kind=trigger, idempotency_key=key, reason_code=reason)
        return jsonify(row), 202
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status


@v2_bp.route("/processing-authorization/deletion/<purge_id>", methods=["GET"])
@optional_auth
def v2_processing_deletion_status(purge_id: str):
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    row = ProcessingAuthorizationService(db).deletion_status(principal_id, purge_id)
    if not row:
        return jsonify({"code": "DATA_REQUEST_NOT_FOUND",
                        "error": "Data request not found"}), 404
    return jsonify(row), 200


@v2_bp.route("/processing-authorization/deletion/<purge_id>/cancel",
             methods=["POST"])
@optional_auth
def v2_processing_deletion_cancel(purge_id: str):
    """Cancel one's own account deletion inside its seven days (0422,
    N48.4 Q14 A); the block it set lifts. Under /processing-authorization,
    so the core gate never keeps a person from it.
    200 the deletion (state "cancelled") · 404 not this person's · 409
    ACCOUNT_DELETION_WINDOW_CLOSED or ACCOUNT_DELETION_ALREADY_STARTED."""
    try:
        principal_id = _principal_id()
    except (CreateTakeError, ProjectOwnershipError) as error:
        return _principal_error(error)
    try:
        row = ProcessingAuthorizationService(db).cancel_account_deletion(
            principal_id, purge_id)
    except ProcessingAuthorizationError as error:
        return jsonify({"code": error.code, "error": error.message}), error.status
    return jsonify(row), 200
