"""
STORY    As a speaker, I want the app to check my permission quickly every
         time I open it, and to show a deletion I asked for when my account
         is blocked, so that opening the app is fast and I always see my
         pending deletion.
OUTCOME
  O1  An ordinary open reads only the status; a blocked person also gets
      both deletion lists.
  O2  The status comes back in one database call, keeping the gate mode
      and country; when that call cannot answer, it steps aside, and with
      nothing to look up it asks nothing.
  O3  Opening the app uses the one-call read when it can and the old steps
      when it cannot; a guest's secret is checked before either.
  O4  Every core read is gated the same way, and a person without
      permission is refused (403) exactly as before.
PROVES   O1 -> test_an_ordinary_open_reads_the_status_alone,
               test_a_blocked_person_gets_both_deletions
         O2 -> test_the_fast_path_answers_the_status_with_gate_mode_in_one_call,
               test_a_reacceptance_keeps_its_country_after_gate_mode,
               test_the_fast_path_steps_aside_when_it_cannot_vouch,
               test_nothing_to_read_by_asks_nothing
         O3 -> test_an_open_that_the_one_trip_read_answers_skips_the_steps,
               test_an_open_the_one_trip_read_cannot_answer_takes_the_old_path,
               test_a_guest_is_verified_in_python_before_the_one_trip_read
         O4 -> test_a_core_read_is_gated_in_one_trip,
               test_a_core_read_the_one_trip_read_cannot_answer_is_gated_in_steps,
               test_the_one_trip_status_refuses_like_the_old_path
WHY      Founder 2026-10-16: the status read on every open took ~600 ms
         (migration 0473).
"""
from __future__ import annotations

import pytest

from services.canonical_product import OwnerPrincipal
from services.processing_authorization import ProcessingAuthorizationService
from services.project_repository import ProjectRepository


class _Service(ProcessingAuthorizationService):
    def __init__(self, status):
        self._status, self.reads = status, []

    def status(self, principal_id):
        return dict(self._status)

    def pending_deletion(self, principal_id):
        self.reads.append("deletion")
        return {"kind": "account"}

    def pending_project_deletions(self, principal_id):
        self.reads.append("projects")
        return [{"id": "p1"}]


def test_an_ordinary_open_reads_the_status_alone():
    service = _Service({"authorized": True, "code": "OK"})
    out = service.status_with_deletions("principal-1")
    assert service.reads == []
    assert out["pending_deletion"] is None
    assert out["pending_project_deletions"] == []
    assert out["authorized"] is True


def test_a_blocked_person_gets_both_deletions():
    service = _Service({"authorized": False,
                        "code": "PROCESSING_SERVICE_BLOCKED"})
    out = service.status_with_deletions("principal-1")
    assert sorted(service.reads) == ["deletion", "projects"]
    assert out["pending_deletion"] == {"kind": "account"}
    assert out["pending_project_deletions"] == [{"id": "p1"}]


# ── One round trip (0473) ──────────────────────────────────────────────────

ACQUIRER = "22222222-2222-2222-2222-222222222222"
USER = "33333333-3333-3333-3333-333333333333"


class _Result:
    def __init__(self, data):
        self.data = data


class _Rpc:
    def __init__(self, client, name, params):
        self.client, self.name, self.params = client, name, params

    def execute(self):
        self.client.calls.append((self.name, self.params))
        if isinstance(self.client.answer, Exception):
            raise self.client.answer
        return _Result(self.client.answer)


class _Client:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def rpc(self, name, params=None):
        return _Rpc(self, name, params)


class _Database:
    def __init__(self, answer):
        self.client = _Client(answer)


def _service(answer, mode="off"):
    return ProcessingAuthorizationService(_Database(answer), mode=mode)


def test_the_fast_path_answers_the_status_with_gate_mode_in_one_call():
    service = _service({"acquisition_principal_id": ACQUIRER,
                        "status": {"authorized": True,
                                   "code": "PROCESSING_AUTHORIZED"}},
                       mode="enforce")
    out = service.status_in_one_trip(USER, None)
    assert out == (ACQUIRER, {"authorized": True,
                              "code": "PROCESSING_AUTHORIZED",
                              "gate_mode": "enforce"})
    assert service.database.client.calls == [(
        "read_phase1_processing_status_v2",
        {"p_user_id": USER, "p_product_owner_principal_id": None,
         # 0479: the policy text rides along only when a screen shows it.
         "p_always_with_copy": False})]


def test_a_reacceptance_keeps_its_country_after_gate_mode():
    service = _service({"acquisition_principal_id": ACQUIRER,
                        "status": {"authorized": False,
                                   "code": "PROCESSING_AUTHORIZATION_REQUIRED",
                                   "reacceptance_required": True,
                                   "country_of_residence": "pl"}})
    _, status = service.status_in_one_trip(None, ACQUIRER)
    assert list(status)[-2:] == ["gate_mode", "country_of_residence"]
    assert status["country_of_residence"] == "pl"
    assert status["gate_mode"] == "off"


@pytest.mark.parametrize("answer", [
    RuntimeError("function read_phase1_processing_status_v2 does not exist"),
    {"acquisition_principal_id": None, "status": None},
    None,
    [],
])
def test_the_fast_path_steps_aside_when_it_cannot_vouch(answer):
    assert _service(answer).status_in_one_trip(USER, None) is None


def test_nothing_to_read_by_asks_nothing():
    service = _service({"acquisition_principal_id": ACQUIRER, "status": {}})
    assert service.status_in_one_trip(None, None) is None
    assert service.database.client.calls == []


# ── The route (the real app, through routing) ─────────────────────────────

@pytest.fixture
def old_path(monkeypatch):
    """Today's three-step read, stubbed so a test can see whether it ran."""
    seen: list = []

    def owner_for_user(self, user_id):
        seen.append("owner")
        return OwnerPrincipal("owner-1", str(user_id), False)

    def resolve(self, principal_id, *, user_id=None, recording_id=None):
        seen.append("resolve")
        return ACQUIRER

    def status(self, principal_id):
        seen.append("status")
        return {"authorized": True, "code": "PROCESSING_AUTHORIZED",
                "gate_mode": "off", "read": "in steps"}

    monkeypatch.setattr(ProjectRepository, "owner_for_user", owner_for_user)
    monkeypatch.setattr(ProcessingAuthorizationService,
                        "resolve_acquisition_principal", resolve)
    monkeypatch.setattr(ProcessingAuthorizationService, "status", status)
    return seen


def test_an_open_that_the_one_trip_read_answers_skips_the_steps(
        app_client, stub_verified_user, monkeypatch, old_path):
    stub_verified_user(USER)
    asked: list = []

    def one_trip(self, user_id, product_owner_principal_id):
        asked.append((user_id, product_owner_principal_id))
        return ACQUIRER, {"authorized": True, "code": "PROCESSING_AUTHORIZED",
                          "gate_mode": "off", "read": "in one trip"}

    monkeypatch.setattr(ProcessingAuthorizationService, "status_in_one_trip",
                        one_trip)
    response = app_client.get("/v2/processing-authorization",
                              headers={"Authorization": "Bearer t"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["read"] == "in one trip"
    assert body["pending_deletion"] is None
    assert body["pending_project_deletions"] == []
    assert asked == [(USER, None)]
    assert old_path == []


def test_an_open_the_one_trip_read_cannot_answer_takes_the_old_path(
        app_client, stub_verified_user, monkeypatch, old_path):
    stub_verified_user(USER)
    monkeypatch.setattr(ProcessingAuthorizationService, "status_in_one_trip",
                        lambda self, user_id, principal_id: None)
    response = app_client.get("/v2/processing-authorization",
                              headers={"Authorization": "Bearer t"})
    assert response.status_code == 200
    assert response.get_json()["read"] == "in steps"
    assert old_path == ["owner", "resolve", "status"]


def test_a_guest_is_verified_in_python_before_the_one_trip_read(
        app_client, monkeypatch, old_path):
    """The function never sees a token: a guest id reaches it only after
    the stored secret matched. A token that does not verify is refused by
    the old path, as before, and the one-trip read is never asked."""
    asked: list = []
    monkeypatch.setattr(
        ProcessingAuthorizationService, "status_in_one_trip",
        lambda self, user_id, principal_id: asked.append(principal_id))
    monkeypatch.setattr(ProjectRepository, "get_principal",
                        lambda self, principal_id: {
                            "id": principal_id, "user_id": None,
                            "guest_secret_hash": "not-the-hash"})
    response = app_client.get(
        "/v2/processing-authorization",
        headers={"X-Willab-Guest-Owner": f"{ACQUIRER}.{'s' * 40}"})
    assert response.status_code == 403
    assert response.get_json()["code"] == "INVALID_GUEST_OWNER"
    assert asked == []


# ── The gate before every core read (2026-10-18) ───────────────────────────
#
# `enforce_phase1_processing_gate` runs before every core read and paid the
# same three round trips; GET /v2/chat/session-state made four database
# calls to answer with one row. The gate now asks in one trip and decides
# from that status; when the one-trip read cannot vouch, the old path runs.

@pytest.fixture
def enforced(monkeypatch):
    monkeypatch.setenv("PLF1_PROCESSING_AUTHORIZATION_MODE", "enforce")


def test_a_core_read_is_gated_in_one_trip(
        app_client, stub_verified_user, monkeypatch, enforced, old_path):
    stub_verified_user(USER)
    decided: list = []
    monkeypatch.setattr(
        ProcessingAuthorizationService, "status_in_one_trip",
        lambda self, user_id, principal_id: (
            ACQUIRER, {"authorized": True, "code": "PROCESSING_AUTHORIZED",
                       "pooled_learning_eligible": False,
                       "gate_mode": "enforce"}))
    real = ProcessingAuthorizationService.require_current

    def require_current(self, principal_id, *, operation, status=None):
        decided.append((principal_id, operation, status is not None))
        return real(self, principal_id, operation=operation, status=status)

    monkeypatch.setattr(ProcessingAuthorizationService, "require_current",
                        require_current)
    response = app_client.post("/v2/chat/query",
                               headers={"Authorization": "Bearer t"},
                               json={"question": "hello"})
    assert response.status_code != 403
    assert (ACQUIRER, "core_service", True) in decided


def test_a_core_read_the_one_trip_read_cannot_answer_is_gated_in_steps(
        app_client, stub_verified_user, monkeypatch, enforced, old_path):
    stub_verified_user(USER)
    monkeypatch.setattr(ProcessingAuthorizationService, "status_in_one_trip",
                        lambda self, user_id, principal_id: None)
    response = app_client.post("/v2/chat/query",
                               headers={"Authorization": "Bearer t"},
                               json={"question": "hello"})
    assert response.status_code != 403
    assert old_path[:3] == ["owner", "resolve", "status"]


def test_the_one_trip_status_refuses_like_the_old_path(
        app_client, stub_verified_user, monkeypatch, enforced, old_path):
    stub_verified_user(USER)
    monkeypatch.setattr(
        ProcessingAuthorizationService, "status_in_one_trip",
        lambda self, user_id, principal_id: (
            ACQUIRER, {"authorized": False,
                       "code": "PROCESSING_AUTHORIZATION_REQUIRED",
                       "gate_mode": "enforce"}))
    response = app_client.post("/v2/chat/query",
                               headers={"Authorization": "Bearer t"},
                               json={"question": "hello"})
    assert response.status_code == 403
    assert response.get_json()["code"] == "PROCESSING_AUTHORIZATION_REQUIRED"
    assert old_path == []
