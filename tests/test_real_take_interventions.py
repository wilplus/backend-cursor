"""
STORY: The coach audits a prefilled intervention on the exact reviewed fragment (N736).
OUTCOME: Pick one supported cue, keep the coach's exact example, and retain a decision to reject.
PROVES: test_exact_proposal_uses_one_supported_picker_cue,
    test_narrowed_or_missed_clip_starts_from_its_own_words,
    test_signed_exact_pause_preview_cannot_be_substituted_and_survives_text_edit,
    test_rejection_requires_reason_and_keeps_example_out_of_active_revision.
"""
import base64
import json
from types import SimpleNamespace
import uuid

import numpy as np
import pytest

from config import Config
from services import real_take_interventions as interventions, real_take_reviews, voice_feedback_features, vv_suite
from services.processing_authorization import ProcessingAuthorizationError, ProcessingAuthorizationService
from services.refusal import Refusal
from tests.fakes import FakeSupabaseClient

WORDS = [
    {"text": "Here's", "start_ms": 1000, "end_ms": 1280},
    {"text": "the", "start_ms": 1300, "end_ms": 1400},
    {"text": "decision.", "start_ms": 1800, "end_ms": 2300},
]
SCOPE = ["curator", "take", "recording", "grant", "review", "1"]


def test_real_take_preview_targets_are_scoped_to_ready_cues_after_observation(monkeypatch):
    update = []
    saved = []
    granted_at = "2026-12-01"
    expected = {"version": voice_feedback_features.VERSION, "targets": {}}
    take = {"id": "take", "user_id": "speaker", "created_at": "2026-12-02", "take_index": 1, "granted_at": granted_at}

    def notes(query):
        assert ("eq", ("lounge_messages.user_id", "speaker"), {}) in query.calls
        assert ("gte", ("lounge_messages.created_at", granted_at), {}) in query.calls
        assert ("eq", ("lounge_messages.chat_erased", False), {}) in query.calls
        return saved

    database = SimpleNamespace(client=FakeSupabaseClient({"lounge_voice_replies": notes}))
    monkeypatch.setattr(real_take_reviews, "_take", lambda *_: take)
    monkeypatch.setattr(real_take_reviews, "_source", lambda *_: ([], WORDS, {}))
    monkeypatch.setattr(real_take_reviews, "_events", lambda *_: update)
    monkeypatch.setattr(real_take_reviews, "_better_takes", lambda *_: [])
    for pace in (3.4, 4.0, 4.6):
        saved.append({"sha256": str(pace), "feedback": {"version": voice_feedback_features.VERSION, "windows": {
            "sniper": [pace, pace], "pause": [0.18, 0.18], "pitch": [2.4, 2.4],
            "loudness": [-3, -3],
        }}})
    first = real_take_reviews.open_take(database, "coach", "take")
    assert first["matched_feedback"] == expected
    assert "nominations" not in first
    assert first["reviews"] == []

    update.append({
        "review_id": "review", "version": 0, "start_ms": 1000, "end_ms": 2300,
        "observation": {"words": "Here's the decision."},
        "nomination": {"proposal": interventions.propose(WORDS, None)},
    })
    targets = real_take_reviews.open_take(database, "coach", "take")["matched_feedback"]["targets"]
    assert targets == {
        "sniper": {"reference": 4.0, "tolerance": 0.49},
        "pause": {"reference": 0.18, "tolerance": 0.04},
        "pitch": {"reference": 2.4, "tolerance": 0.5},
        "loudness": {"reference": -3, "tolerance": 1.5},
    }
    saved.pop()
    saved.append(saved[0])
    assert real_take_reviews.open_take(database, "coach", "take")["matched_feedback"] == expected


def test_saved_feedback_pcm_fixture_matches_the_browser_contract():
    rate = 16000
    time = np.arange(3 * rate) / rate
    gain = (0.12 + 0.075 * np.sin(2 * np.pi * 4 * time)) * np.where(time >= 2.4, 0.65, 1)
    phase = np.where(time < 1.6, 2 * np.pi * 200 * time, 2 * np.pi * 250 * time)
    pcm = np.where((time >= 1) & (time < 1.22), 0, gain * np.sin(phase)).astype(np.float32)
    assert voice_feedback_features.measure_window(pcm, rate) == pytest.approx({
        "sniper": 10 / 3, "pause": 11 / 150, "pitch": 1.93024, "loudness": -3.0776,
    }, abs=0.005)

def test_counts_use_saved_fragment_judgments_across_all_currently_eligible_takes(monkeypatch):
    takes = [{"id": name, "recording_id": f"recording-{name}", "grant": "current",
              "created_at": "2026-12-02", "take_index": 1} for name in ("a", "b", "c", "withdrawn")]

    def review(review_id, take_id, kind, grant="current"):
        return {"review_id": review_id, "take_id": take_id, "kind": kind, "grant_id": grant,
                "recording_id": f"recording-{take_id}"}

    saved = [review("one", "a", "error"), review("two", "a", "control"),
             review("unknown", "b", "unsure"), review("old-consent", "c", "praise", "past"),
             review("withdrawn", "withdrawn", "praise")]

    def slice_page(query, rows):
        start, end = next(args for method, args, _ in reversed(query.calls) if method == "range")
        return rows[start:end + 1]

    def reviewed(query):
        assert ("eq", ("version", 0), {}) in query.calls
        assert ("eq", ("curator_id", "coach"), {}) in query.calls
        assert ("is_", ("withdrawn_at", "null"), {}) in query.calls
        (ids,) = next(args[1:] for method, args, _ in reversed(query.calls) if method == "in_")
        return slice_page(query, [row for row in saved if row["take_id"] in ids])

    client = FakeSupabaseClient({"v2_sessions": lambda query: slice_page(query, takes),
                                 "real_take_reviews": reviewed})
    database = SimpleNamespace(client=client)
    monkeypatch.setattr(real_take_reviews, "COUNT_PAGE", 2)
    monkeypatch.setattr(real_take_reviews, "_eligible",
                        lambda _database, rows: [row for row in rows if row["id"] != "withdrawn"])
    assert real_take_reviews.progress(database, "coach") == {
        "takes_reviewed": 1, "takes_to_review": 2, "reviewed_fragments": 2, "first_picker_target": 200,
    }
    assert [item["reviewed"] for item in real_take_reviews.page(database, "coach", "waiting", 0)["items"]] == [
        True, False, False,
    ]


def test_waiting_room_compares_legacy_take_times_to_the_current_grant():
    grant = {"active": True, "grant_event_id": "grant", "granted_at": "2026-01-02T13:00:00+01:00"}
    takes = [
        {"id": name, "created_at": created_at, "arc_id": "project", "user_id": "speaker",
         "recording_id": f"recording-{name}", "take_index": 1}
        for name, created_at in (
            ("after", "2026-01-02T12:01:00.123456"),
            ("at-grant", "2026-01-02T12:00:00"),
            ("before", "2026-01-02T11:59:59.999999"),
            ("earlier-offset", "2026-01-02T13:59:59+02:00"),
            ("date-only", "2026-01-03"),
        )
    ]
    client = FakeSupabaseClient({
        "v2_sessions": takes,
        "projects": [{"id": "project", "owner_principal_id": "owner"}],
        "owner_principals": [{"id": "owner", "user_id": "speaker"}],
        "processing_recording_attempts": [{"acquisition_principal_id": "owner"}],
    }, rpc_rows={"get_phase1_processing_authorization_v1": [
        {"authorized": True, "pooled_learning_eligible": False},
    ]})
    database = SimpleNamespace(client=client,
                               get_mlc2_training_consent_status=lambda _: grant)

    page = real_take_reviews.page(database, "coach", "waiting", 0)
    assert [item["take"]["id"] for item in page["items"]] == ["after", "at-grant"]
    assert real_take_reviews.progress(database, "coach")["takes_to_review"] == 2

    grant["granted_at"] = "2026-01-02T12:00:00"
    assert real_take_reviews.page(database, "coach", "waiting", 0)["items"] == []


@pytest.mark.parametrize(("cue", "delta", "tool", "direction"), [
    ("speech_rate_wpm", 2, "sniper", "slower"),
    ("pause_share", 2, "pause", "shorten"),
    ("loudness_end_drop_db", -2, "loudness", "hold_ending"),
    ("pitch_range_st", -2, "pitch", "more_variation"),
])
def test_exact_proposal_uses_one_supported_picker_cue(cue, delta, tool, direction):
    nomination = {"relation": "exact", "suggestion": {"cues": ["not_supported", cue]}}
    draft = interventions.propose(WORDS, nomination, {cue: delta})
    plan = draft["exercise"]
    assert draft["cue"] == cue
    assert (plan["tool"], plan["direction"]) == (tool, direction)
    assert plan["line"] == "Here's the decision."
    assert plan["instruction"] and plan["goal"] and draft["appraisal"]
    assert draft["delivery"] == ""
    assert plan["pause_after"] == (2 if tool == "pause" else None)


def test_narrowed_or_missed_clip_starts_from_its_own_words():
    nomination = {"relation": "narrowed", "rewrite": "This was written for the wider clip.",
                  "suggestion": {"cues": ["speech_rate_wpm"]}}
    for source in (nomination, None):
        draft = interventions.propose(WORDS[1:], source, {"speech_rate_wpm": 2})
        assert draft["rewrite"] == ""
        assert draft["cue"] is None
        assert draft["exercise"]["tool"] == "rehearse"
        assert draft["exercise"]["line"] == "the decision."


def test_mistral_writes_the_exact_retry_instruction_after_the_source_permit(monkeypatch):
    monkeypatch.setattr(Config, "MISTRAL_TEXT_SURFACES", frozenset())
    monkeypatch.setattr(Config, "MISTRAL_API_KEY", "synthetic-provider-key")
    monkeypatch.setattr(Config, "MISTRAL_MODEL", "mistral-small")
    take = {"id": "take", "principal": "speaker-principal", "recording_id": "recording",
            "user_id": "speaker", "arc_id": "project"}
    database = SimpleNamespace(client=None)
    sequence = []
    deny = False

    def permit(_service, **kwargs):
        assert _service.enforced
        assert kwargs["acquisition_principal_id"] == take["principal"]
        assert (kwargs["take_id"], kwargs["recording_id"]) == ("take", "recording")
        assert (kwargs["provider"], kwargs["operation_kind"]) == ("mistral", "feedback_generation")
        if deny:
            raise ProcessingAuthorizationError("DENIED", "Not authorized", 403)
        sequence.append("permit")
        return {"permit_id": "preview-permit"}

    monkeypatch.setattr(ProcessingAuthorizationService, "issue_provider_permit", permit)
    monkeypatch.setattr(ProcessingAuthorizationService, "record_provider_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("services.llm_usage.record_chat_usage", lambda **_kwargs: None)
    suggested = "Connect ‘the’ to ‘decision’ so the takeaway stays in one phrase."

    def completions(**kwargs):
        sequence.append("mistral")
        payload = json.loads(kwargs["messages"][1]["content"])
        assert payload["fragment"] == "the decision."
        assert (payload["exercise"], payload["direction"]) == ("pause", "shorten")
        assert (payload["pause_after"], payload["pause_before"]) == ("the", "decision.")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=suggested))])

    def build(target):
        assert (target.provider, target.model) == ("mistral", "mistral-small")
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completions)))

    monkeypatch.setattr("services.chat_provider.build_chat_client", build)
    words = WORDS[1:]
    proposal = interventions.propose(
        words, {"relation": "exact", "suggestion": {"cues": ["pause_share"]}}, {"pause_share": 2},
    )
    saved = interventions.draft_instruction(database, take, words, proposal)
    assert sequence == ["permit", "mistral"]
    assert saved["exercise"] == {**proposal["exercise"], "instruction": suggested}
    assert saved["delivery"] == ""
    assert saved["instruction_draft"]["provider"] == "mistral"
    assert saved["instruction_draft"]["model"] == "mistral-small"
    assert saved["instruction_draft"]["prompt_version"] == "real-take-instruction-v1"

    deny = True
    fallback = interventions.draft_instruction(database, take, words, proposal)
    assert sequence == ["permit", "mistral"]
    assert fallback == {**proposal, "instruction_draft": {"provider": "rules"}}


def test_waiting_room_saves_the_original_instruction_separately_from_the_coach_edit(monkeypatch):
    take_id = str(uuid.uuid4())
    take = {"id": take_id, "user_id": "speaker-account", "principal": "speaker",
            "grant": "training-grant", "recording_id": "recording"}
    rows = []
    calls = []

    def draft(_database, _take, words, proposal):
        calls.append([word["text"] for word in words])
        return {**proposal, "instruction_draft": {"provider": "mistral", "model": "mistral-small"},
                "exercise": {**proposal["exercise"], "instruction": "Keep the decision together."}}

    def rpc(name, payload):
        assert name == "save_real_take_review"
        row = {
            "review_id": payload["p_review"], "version": payload["p_version"],
            "observation": payload["p_observation"], "nomination": payload["p_nomination"],
            "approved": payload["p_approved"], "better_take_id": payload["p_better_take"],
            "better_recording_id": payload["p_better_recording"], "start_ms": payload["p_start"],
            "end_ms": payload["p_end"],
        }
        if row not in rows:
            rows.append(row)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=row))

    database = SimpleNamespace(client=SimpleNamespace(rpc=rpc))
    monkeypatch.setattr(real_take_reviews, "_take", lambda *_args: take)
    clips = [{"id": "unmarked", "start_offset_ms": 1000, "duration_ms": 200},
             {"id": "marked", "start_offset_ms": 1300, "duration_ms": 1000}]
    monkeypatch.setattr(real_take_reviews, "_source", lambda *_args: (clips, WORDS, {"duration_ms": 4000}))
    monkeypatch.setattr(real_take_reviews, "_events", lambda *_args: rows)
    monkeypatch.setattr(interventions, "draft_instruction", draft)
    selection = {
        "action": "observe", "kind": "error", "description": "My blind observation.", "blind": True,
        "start_ms": 1300, "end_ms": 2300, "command_id": str(uuid.uuid4()),
    }
    original = real_take_reviews.save(database, "coach", take_id, selection)
    assert real_take_reviews.save(database, "coach", take_id, selection) == original
    assert calls == [["the", "decision."]]
    original_exercise = rows[0]["nomination"]["proposal"]["exercise"]
    corrected = {**original_exercise, "instruction": "Lean on the word ‘decision’."}
    stamp = {"spot": "yes", "exercise": "yes", "note": "changed"}
    approval = {
        "action": "approve", "review_id": original["review_id"], "version": 1, "command_id": str(uuid.uuid4()),
        "intervention": {"exercise": corrected, "decision": "approve"}, "stamps": stamp,
    }
    with pytest.raises(Refusal, match="REVIEW_CHANGED"):
        real_take_reviews.save(database, "coach", take_id, {**approval, "coverage_fingerprint": "stale"})
    real_take_reviews.save(database, "coach", take_id, {
        **approval, "coverage_fingerprint": real_take_reviews._review_set(rows),
    })
    [review] = real_take_reviews._review_rows(rows)
    assert review["proposal"]["exercise"]["instruction"] == "Keep the decision together."
    assert "picker_evidence" not in review
    assert rows[0]["nomination"]["picker_evidence"]["source"] == "review_time_picker"
    assert rows[0]["nomination"]["review_mode"] == "blind"
    assert review["versions"][0]["approved"]["intervention"]["exercise"] == corrected
    assert review["versions"][0]["approved"]["stamps"] == stamp
    assert real_take_reviews.current_coverage(rows)["approved"]["coverage"]["windows"] == [{
        "snippet_id": "unmarked", "start_ms": 1000, "end_ms": 1200, "fragment": "Here's",
    }]

    follow_up = {**selection, "start_ms": 1000, "end_ms": 1200, "kind": "praise", "command_id": str(uuid.uuid4())}
    praise = real_take_reviews.save(database, "coach", take_id, follow_up)
    assert rows[-1]["nomination"]["review_mode"] == "follow_up"
    assert real_take_reviews.current_coverage(rows) is None
    with pytest.raises(Refusal, match="INVALID_REAL_TAKE_REVIEW"):
        real_take_reviews.save(database, "coach", take_id, {
            **approval, "review_id": praise["review_id"], "command_id": str(uuid.uuid4()),
        })


def test_real_take_words_keep_spoken_repetition_and_remove_duplicate_snippet_boundary():
    snippets = [
        {"words": [{"word": "say", "start": 1.0, "end": 1.2}, {"word": "no,", "start": 1.2, "end": 1.42}]},
        {"words": [{"word": "no", "start": 1.21, "end": 1.43}, {"word": "no.", "start": 1.43, "end": 1.65}]},
    ]
    assert real_take_reviews._words(snippets) == [
        {"text": "say", "start_ms": 1000, "end_ms": 1200},
        {"text": "no,", "start_ms": 1200, "end_ms": 1420},
        {"text": "no.", "start_ms": 1430, "end_ms": 1650},
    ]


def test_real_take_opens_neutral_moments_in_spoken_order(monkeypatch):
    take = {"id": "take", "user_id": "speaker", "recording_id": "recording", "take_index": 1,
            "created_at": "2026-12-05", "granted_at": "2026-12-01"}
    recording = {"user_id": "speaker", "session_v2_id": "take", "recording_origin": "willab_lab",
                 "audio_url": "https://example.test/take.wav", "duration": 4}
    windows = [
        (2000, 1000, [("Keep", 1.76, 2.26), ("going.", 2.5, 2.75)]),
        (3000, 1000, [("Done.", 3, 3.5)]),
        (250, 1750, [("No,", 0.25, 0.5), ("no.", 0.5, 0.75), ("Keep", 1.75, 2.25)]),
    ]
    snippets = [
        {"user_id": "speaker", "recording_id": "recording", "session_id": "take",
         "start_offset_ms": start, "duration_ms": duration,
         "words": [{"word": word, "start": a, "end": b} for word, a, b in tokens]}
        for start, duration, tokens in windows
    ]
    database = SimpleNamespace(get_recording=lambda *_args, **_kwargs: recording,
                               get_snippets_by_session=lambda *_args, **_kwargs: snippets)
    monkeypatch.setattr(real_take_reviews, "_take", lambda *_args: take)
    monkeypatch.setattr(real_take_reviews, "_events", lambda *_args: [])

    opened = real_take_reviews.open_take(database, "coach", "take")

    assert opened["reviews"] == []
    assert "nominations" not in opened
    assert opened["review_moments"] == [
        {"start_ms": 250, "end_ms": 2250},
        {"start_ms": 2500, "end_ms": 2750},
        {"start_ms": 3000, "end_ms": 3500},
    ]
    assert [real_take_reviews._excerpt(opened["words"], span["start_ms"], span["end_ms"])
            for span in opened["review_moments"]] == ["No, no. Keep", "going.", "Done."]


def test_signed_exact_pause_preview_cannot_be_substituted_and_survives_text_edit(monkeypatch):
    monkeypatch.setattr(Config, "SUPABASE_JWT_SECRET", "synthetic-test-secret")
    rate = vv_suite.SAMPLE_RATE
    monkeypatch.setattr(vv_suite, "_recording_pcm", lambda _: np.full(3 * rate, 0.1, dtype=np.float32))
    nomination = {"relation": "exact", "suggestion": {"cues": ["pause_share"]}}
    plan = interventions.propose(WORDS, nomination, {"pause_share": -2})["exercise"]
    media = interventions.preview({"exercise": plan}, SCOPE, {"url": "https://example.test/clip"}, 1000, 2300, WORDS)
    assert media["content_type"] == "audio/wav"
    assert len(base64.b64decode(media["audio"])) == 44 + 2 * (13 * rate // 10 + rate // 3)

    admission = {"exercise": plan, "decision": "approve", "reason": "", "example": media}
    saved = interventions.approved(admission, SCOPE, len(WORDS))
    assert saved["example"]["audio"] == media["audio"]
    assert "receipt" not in saved["example"]
    assert interventions.public_approved({"intervention": saved})["intervention"] == {
        "decision": "approve", "reason": "", "exercise": plan, "has_example": True,
    }

    for scope, change in [(SCOPE[:-1] + ["2"], plan), (SCOPE, {**plan, "line": "Different words."})]:
        with pytest.raises(Refusal) as failure:
            interventions.approved({**admission, "exercise": change}, scope, len(WORDS))
        assert failure.value.status == 409

    correction = {**saved, "exercise": {**plan, "goal": "Finish the thought before moving on."}}
    correction.pop("example")
    real_take_reviews._keep_example(correction, {"intervention": saved})
    assert correction["example"] == saved["example"]


def test_voxtral_correction_is_signed_for_this_review_and_these_bytes(monkeypatch):
    monkeypatch.setattr(Config, "SUPABASE_JWT_SECRET", "synthetic-test-secret")
    plan = interventions.propose(WORDS, None)["exercise"]
    rendered = {"content_type": "audio/mpeg", "source": "voxtral_fragment",
                "source_claim_id": "10000000-0000-0000-0000-000000000001",
                "audio": base64.b64encode(b"ID3 corrected").decode()}
    media = interventions.preview({"exercise": plan}, SCOPE, {}, 1000, 2300, WORDS, voxtral=rendered)
    signed = {"decision": "approve", "reason": "", "exercise": plan, "example": media}
    assert interventions.approved(signed, SCOPE, len(WORDS))["example"] == rendered
    with pytest.raises(Refusal):
        interventions.approved(signed, [*SCOPE[:-1], "2"], len(WORDS))
    different_source = {**media, "source_claim_id": "10000000-0000-0000-0000-000000000002"}
    with pytest.raises(Refusal):
        interventions.approved({**signed, "example": different_source}, SCOPE, len(WORDS))
    with pytest.raises(Refusal):
        interventions.preview({"exercise": plan, "example": rendered}, SCOPE, {}, 1000, 2300, WORDS)


def test_rejection_requires_reason_and_keeps_example_out_of_active_revision():
    plan = interventions.propose(WORDS, None)["exercise"]
    admission = {"exercise": plan, "decision": "reject", "reason": ""}
    with pytest.raises(Refusal):
        interventions.approved(admission, SCOPE, len(WORDS))
    rejected = interventions.approved({**admission, "reason": "The original already works."}, SCOPE, len(WORDS))
    assert real_take_reviews._rejected({"approved": {"intervention": rejected}})
    assert "example" not in rejected


def test_guided_pass_keeps_drafts_private_and_praise_has_no_exercise(monkeypatch):
    take = {"id": str(uuid.uuid4()), "recording_id": str(uuid.uuid4()), "user_id": "speaker",
            "created_at": "2026-12-05", "take_index": 1, "granted_at": "2026-12-01", "grant": "grant"}
    clips = [{"id": "first", "start_offset_ms": 1000, "duration_ms": 300},
             {"id": "second", "start_offset_ms": 1300, "duration_ms": 1000}]
    source = (clips, WORDS, {"duration_ms": 2300})
    rows = []
    monkeypatch.setattr(real_take_reviews, "_take", lambda *_: take)
    monkeypatch.setattr(real_take_reviews, "_source", lambda *_: source)
    monkeypatch.setattr(real_take_reviews, "_events", lambda *_: rows)
    monkeypatch.setattr(real_take_reviews, "_better_takes", lambda *_: [])
    monkeypatch.setattr(real_take_reviews.vv_baseline, "load", lambda *_: None)
    monkeypatch.setattr(voice_feedback_features, "targets_for_review", lambda *_: {})
    monkeypatch.setattr(Config, "MISTRAL_API_KEY", None)

    def mark(start, end, kind, description):
        values = real_take_reviews._observe(None, "coach", take, rows, source, {
            "start_ms": start, "end_ms": end, "kind": kind, "description": description, "guided": True, "blind": True,
        })
        rows.append({**{key.removeprefix("p_"): value for key, value in values.items()},
                     "review_id": values["p_review"], "start_ms": start, "end_ms": end})
        return values["p_review"]

    review_id = mark(1000, 1280, "praise", "The opening draws me in.")
    [original] = rows
    assert original["observation"]["description"] == "The opening draws me in."
    assert original["nomination"]["proposal"]["exercise"]["tool"] == "rehearse"
    incomplete = real_take_reviews.open_take(None, "coach", take["id"])
    assert incomplete["blind_pass_complete"] is False
    assert incomplete["reviews"][0]["proposal"] is incomplete["reviews"][0]["coaching"] is None
    with pytest.raises(Refusal, match="BLIND_PASS_INCOMPLETE"):
        real_take_reviews.save(None, "coach", take["id"], {"action": "preview_example", "review_id": review_id})
    with pytest.raises(Refusal, match="BLIND_PASS_INCOMPLETE"):
        real_take_reviews.save(None, "coach", take["id"], {
            "action": "approve", "review_id": review_id, "command_id": str(uuid.uuid4()), "version": 1,
        })

    control = mark(1300, 2300, "control", "")
    assert all(row["nomination"]["review_mode"] == "blind" for row in rows)
    complete = real_take_reviews.open_take(None, "coach", take["id"])
    assert complete["blind_pass_complete"] is True
    assert complete["reviews"][0]["coaching"]["exercise"]["tool"] == "none"
    assert complete["reviews"][0]["coaching"]["coaching_text"] == "The opening draws me in."
    assert complete["reviews"][1]["coaching"] is None
    with pytest.raises(Refusal, match="INVALID_REAL_TAKE_REVIEW"):
        real_take_reviews.save(None, "coach", take["id"], {"action": "preview_example", "review_id": control})

    video = {"content_type": "video/webm", "video": base64.b64encode(b"\x1a\x45\xdf\xa3fixture").decode()}
    approval = real_take_reviews._approve(None, "coach", take, rows, source, {
        "review_id": review_id, "version": 1, "coaching_text": "Keep the inviting start.", "coaching_text_stamp": "changed",
        "stamps": {"spot": "yes", "exercise": "yes", "note": "skip"},
        "intervention": {"decision": "approve", "exercise": interventions.empty_exercise()}, "coach_video": video,
    })["p_approved"]
    assert approval["coach_video"] == video
    summary = interventions.public_approved(approval)
    assert summary["has_coach_video"] and "coach_video" not in summary
    rows.append({"review_id": review_id, "version": 1, "approved": approval})
    assert real_take_reviews.save(None, "coach", take["id"], {
        "action": "read_video", "review_id": review_id, "version": 1,
    }) == video


def test_guided_voxtral_uses_the_reviewed_window_inside_the_authorized_snippet(monkeypatch):
    from services import ai_voice_voxtral as voxtral

    take = {"user_id": "speaker", "arc_id": "project", "id": "take"}
    snippet = {"id": "snippet", "start_offset_ms": 1000, "duration_ms": 3000}
    assert real_take_reviews._voxtral_snippet([snippet], 1200, 3600, within=True) == snippet
    assert real_take_reviews._voxtral_snippet([snippet], 800, 3600, within=True) is None
    source = {"start_ms": 1000, "end_ms": 4000, "audio_object_id": "source"}
    plan = interventions.propose(WORDS, None)["exercise"]
    calls = []
    monkeypatch.setattr(real_take_reviews, "_take", lambda *_: take)
    monkeypatch.setattr(voxtral, "prepare", lambda *_: {"state": "ready"})
    monkeypatch.setattr(voxtral, "original", lambda *_args, **_kwargs: {"state": "ready", "claim_id": "saved-claim"})
    monkeypatch.setattr(voxtral, "_scope", lambda *_: (take, snippet, source))

    def render(_database, actual_take, reference, line, **kwargs):
        calls.append((actual_take, reference, line, kwargs["claim_id"]))
        return {"audio": "preview"}

    monkeypatch.setattr(voxtral, "render", render)
    database = SimpleNamespace(get_confident_voice_practice_by_moment=lambda *_: {"id": "practice"})
    assert real_take_reviews._shared_voxtral_preview(database, take, snippet, {"voxtral": "corrected", "exercise": plan},
                                                    WORDS, 1200, 3600)["source_claim_id"] == "saved-claim"
    assert calls == [(take, {**source, "start_ms": 1200, "end_ms": 3600}, plan["line"], "saved-claim")]
