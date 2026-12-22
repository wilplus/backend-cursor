"""One project's purge (P1-B; decisions log N8, N12; founder 2026-09-26,
"make the delete work").

The account purge (`DataPurgeOrchestrator`) reaches everything a person owns.
A project purge must reach exactly one project and nothing beside it, with the
same fail-closed contract: an inventory frozen before the first destructive
call, every target resolved or the request stops for review.

How it narrows the account machinery:

  * the subject graph comes from `resolve_phase1_purge_project_graph_v1`. Its
    principal, user, speaker and permit lists are EMPTY on purpose, so any
    registry dependency keyed by the account reaches no row by itself;
  * each account-keyed dependency is placed in exactly one of three lists
    below. A dependency that holds project content is re-pointed at the
    project, take, snippet, job or practice column that says which project a
    row belongs to (`PROJECT_SELECTORS`). One that holds only the person's own
    settings or the account's legal evidence is left alone (`ACCOUNT_LEVEL`).
    One the lineage wipe reaches through its parent is left to it
    (`WIPED_WITH_PARENT`). Everything else - a separately governed lineage,
    or one nobody placed yet - stops the purge for review whenever the
    account has any row there, exactly as the account purge would;
  * storage is the project's audio, its practice recordings and nothing
    else. Orphan objects and provider operations belong to no project and are
    never frozen (the freeze refuses them too);
  * the finished purge marks the user's request done.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from services.data_purge import (
    DataPurgeOrchestrator,
    PurgeTarget,
    SubjectGraph,
    _one,
)


def _project_audio_target(row, principal_id, recording_of, deleted_audio_ids, canonical_recordings):
    if str(row.get("acquisition_principal_id") or "") != principal_id:
        return PurgeTarget(
            "unknown", f"audio-object:{row.get('id')}", 1,
            {"reason_code": "PROJECT_AUDIO_OWNER_MISMATCH"},
        )
    canonical_recordings.add(recording_of.get(str(row.get("recording_attempt_id")), ""))
    return _owned_audio_target(row, deleted_audio_ids)


def _owned_audio_target(row, deleted_audio_ids):
    provider = str(row.get("storage_provider") or "")
    already_purged = row.get("deleted_at") is not None or str(row.get("id") or "") in deleted_audio_ids
    return PurgeTarget(
        "r2_object" if provider == "r2" else "supabase_object",
        f"audio-object:{row.get('id')}", 0 if already_purged else 1, {
            "provider": provider,
            "bucket": str(row.get("bucket") or ""),
            "key": str(row.get("object_key") or ""),
            "sha256": str(row.get("exact_bytes_sha256") or ""),
            "source_relation": "processing_audio_objects",
            "source_id": str(row.get("id") or ""),
            "already_purged": already_purged,
        })


def _project_graph(payload) -> SubjectGraph:
    keys = tuple(SubjectGraph.__dataclass_fields__)
    if any(not isinstance(payload.get(key), list) for key in keys):
        raise RuntimeError("PURGE_SUBJECT_GRAPH_INVALID")
    return SubjectGraph(**{
        key: tuple(str(item) for item in payload[key]) for key in keys
    })


def _missing_lineage(recording_ids, canonical_recordings):
    legacy = set(recording_ids) - {v for v in canonical_recordings if v}
    return [PurgeTarget(
        "unknown", f"legacy-audio:{recording_id}", 1,
        {"reason_code": "EXACT_AUDIO_OBJECT_LINEAGE_MISSING"},
    ) for recording_id in sorted(legacy)]


from services.data_purge_registry import (
    DEPENDENCIES,
    PurgeDependency,
    dependency_manifest_sha256,
)

PROJECT_RESOLVER_VERSION = "phase1-project-purge-resolver-v1"

#: Account-keyed dependencies that hold project content, re-pointed at the
#: column that names the project: code -> (selector column, locator kind).
PROJECT_SELECTORS: Mapping[str, tuple[str, str]] = {
    # Processing queue for this project's recording attempts.
    "phase1_jobs": ("id", "job"),
    "policy_carryovers": ("processing_job_id", "job"),
    "runtime_jobs": ("session_id", "take"),
    # Takes, their words and everything built on them.
    "v2_sessions": ("id", "take"),
    "legacy_attempts": ("project_id", "project"),
    "canonical_takes": ("project_id", "project"),
    "canonical_transition_events_review": ("project_id", "project"),
    "canonical_transcript_versions": ("project_id", "project"),
    "canonical_slides": ("project_id", "project"),
    "canonical_paragraphs": ("project_id", "project"),
    "canonical_candidate_sets": ("project_id", "project"),
    "canonical_machine_predictions": ("project_id", "project"),
    "canonical_generation_runs": ("project_id", "project"),
    "canonical_processing_stage_runs": ("project_id", "project"),
    "evidence_spans": ("project_id", "project"),
    "recording_boundary": ("project_id", "project"),
    "rejected_takes": ("arc_id", "project"),
    "sniper_metrics": ("session_id", "take"),
    "uploaded_files": ("session_id", "take"),
    # The project's ideal text and moments.
    "projects": ("id", "project"),
    "ideal_document_snapshot": ("project_id", "project"),
    "moment_suggestions": ("arc_id", "project"),
    "voice_album_routing": ("arc_id", "project"),
    "voice_album_notes": ("arc_id", "project"),
    "legacy_game_saves": ("arc_id", "project"),
    # Practice recorded from this project's takes.
    "practice_object_metadata": ("practice_attempt_id", "practice_attempt"),
    "coaching_sessions": ("source_snippet_id", "snippet"),
    "coaching_attempts": ("snippet_id", "snippet"),
    # Retention schedule v1.4's product records whose rows name the project
    # (arc_id): deleted with it. Placed only while product-records-v1 is
    # active; until then they count as unplaced, exactly as before v1.4.
    "moment_unlocks_review": ("arc_id", "project"),
    "arc_deliveries_review": ("arc_id", "project"),
    # A share by its owner (0432): the shares of this project's Takes.
    "take_shares_by_owner": ("take_session_id", "take"),
    # What the walk showed of this project's Takes (0439).
    "coach_feedback_seen_by_owner": ("take_session_id", "take"),
    # WIL-74: the speaker's answer to "Did this help?" on this project's
    # Takes, and what Will recorded from them (each row names its Take).
    # PR #1186 moves speaker_memory_events to ACCOUNT_LEVEL when it adds its
    # own Take- and project-keyed registry codes (chat events have no Take).
    "feedback_checks": ("take_session_id", "take"),
    "speaker_memory_events": ("take_session_id", "take"),
}

#: Account-keyed dependencies that belong to the person, not to a project:
#: their settings and profile, and the account's legal, security and billing
#: evidence. A project purge leaves them exactly as they are.
ACCOUNT_LEVEL: frozenset[str] = frozenset({
    # The coach's practice loop and the voice chat: neither has a project.
    "coach_takes_by_student", "coach_takes_by_coach", "coach_videos",
    "coach_fixes", "coach_prompts", "coach_rooms",
    "voice_consents", "student_voice", "voice_sessions", "voice_recordings",
    "voice_jobs", "voice_clips", "student_profile",
    # Account sweeps by actor and principal. A project's graph deletes the
    # same rows through the Take and clears any retry link by Take ID.
    "real_take_reviews_by_principal", "real_take_reviews_by_curator",
    # N780. The voice contribution, spot lists and steady offer also have a
    # Take-keyed twin. A project purge uses that. The account keeps these.
    "take_voice_contributions_by_user", "take_spot_lists_by_user",
    "take_steady_picks_by_user",
    "lounge", "settings", "student_details", "speaker_profile",
    "sniper_profile", "acoustic_baseline", "user_audits",
    "product_discoveries", "legacy_focus_questions", "legacy_focus_tasks",
    "legacy_warm_up_tasks",
    # The curator can annotate several projects or imported clips. Project
    # deletion uses the exact Take and snippet selectors, not this account key.
    "speaking_patterns_by_curator",
    "orphan_metadata", "provider_operations", "audio_metadata",
    "audio_deletion_evidence", "authorization_receipts",
    "consent_choice_events", "blind_check_objections",
    "authorization_snapshots", "service_blocks",
    "provider_permits", "ai_exposures", "legacy_terms", "legacy_terms_events",
    "owner_identity", "owner_claim_source", "owner_claim_target",
    "token_ledger_review", "llm_usage_review", "ml_consent_events",
    # Rings (0394): a person's ring, its history and their announcement
    # answers belong to the account, not to any project.
    "principal_ring", "principal_ring_history", "ring_announcement_decisions",
    # A pair release names whose passages it holds (0405): the person's
    # membership in a weekly file belongs to the account, not to a project;
    # the weekly refresh voids the release for the object sweep.
    "pair_release_owners", "fine_tune_run_owners", "golden_judgements_by_owner",
    # A coach's own model readings (0409): their voice, under the coach
    # agreement; they belong to the coach's account, not to any project.
    "coach_readings",
    # A rater's own answers on others' clips (0410): the rater's account.
    "lend_your_ear_answers", "delayed_measure_votes",
    # Communities (0432): a listener's own answers, a membership, and a
    # private community its creator set up belong to the account; the
    # Take-keyed answers and shares go with the Take under their own codes.
    "community_answers_by_listener", "community_members", "communities_created",
    # A speaker's answers on imported corpus clips (N119): the listener's
    # account; the import-keyed twin goes with the import.
    "import_clip_answers_by_listener",
    # The signed line last shown per bank (0438): the speaker's, not a
    # project's.
    "line_bank_memory",
    # A coach's own choices, blind answers and exposures (0411): the
    # coach's account; the Take-keyed twins of three of them go with the
    # Take under their own codes.
    "coach_exercise_preference_by_coach", "error_presence_audit_by_coach",
    "coach_block_pick_by_coach", "coach_clip_exposures",
    # A rater's V4 blind sheets (0453): the rater's own answers belong to the
    # rater's account; the Take-keyed rows go with the Take.
    "v4_moment_pick_sheets_by_rater", "v4_surer_sheets_by_rater",
    # A coach asked to listen again (0444): the coach's own ask belongs to
    # the coach's account; the Take-keyed twin goes with the Take.
    "coach_listen_again_requests_by_coach",
    # A coach's diagnosis of a moment (0445): the coach's own judgement
    # belongs to the coach's account; the Take-keyed twin goes with the Take.
    "coach_moment_diagnoses_by_coach",
    # Who first named a coach-named error (0445): the coach's user id on
    # shared library content; cleared with the coach's account, never with
    # a project.
    "coach_named_errors_named_by",
    # Lesson bookings (founder 2026-10-19): keyed by the account, never by a
    # project, so a project purge leaves them and no longer stops for review.
    "bookings",
    # WIL-74 (founder 2026-10-20): the speaker's goal history, a coach's card
    # about that goal, and Will's private note belong to the account, never
    # to a project; the account purge deletes them.
    "goal_history", "lounge_about", "speaker_memory",
    # The founder's voice notebook (Will learning plan, step 1, 2026-10-20):
    # notes, their recordings and the answer to "Keep a voice notebook?"
    # belong to the person, never to a project.
    "voice_notebook_audio", "voice_notebook_notes", "voice_notebook_consent",
    "sunday_notes",
    # Life goals (Will learning plan, step 3, N172): the person's own.
    "life_goals", "life_goal_versions", "life_goal_asks",
    # Your why and strengths (N255, N241, signed N258): the person's own.
    "your_why", "your_why_versions", "strengths", "strength_notes", "talk_dates",
    # The security log of Email and password (WIL-95, N190): the account's.
    "account_security_events",
    # The chats between people (N298 to N316): a person's chats and the
    # voice notes they recorded in them (N321) and the photos and files they
    # sent (N351) belong to the account, never to a project.
    "chat_message_audio", "chat_message_files", "chat_demo_threads", "chat_members",
    # A person's website chats (N567): each visitor's chat with them and its
    # guest row belong to the account, never to a project.
    "chat_widget_threads", "chat_widget_guests",
    # A person's join link (N308): the account's, never a project's.
    "chat_links",
    # A person's profile (N366): the account's, never a project's.
    "people_profiles",
    # Taught replies from the chat builder's visitor try: the host's, never
    # a project's.
    "chat_reply_examples", "chat_reply_drafts",
    "owner_chat_section_turns", "owner_chat_structures",
    # A Take's suggestion of someone new (N477, N478): the account's, as
    # the chats are, whether the person recorded the Take or was suggested.
    "take_matches", "take_matches_suggested",
    # A business's community (N559 item 1): who joined, the one offer, the
    # community a person holds, and whose link an offer came by.
    "business_community_members", "business_community_offers",
    "business_communities", "business_community_offers_inviter",
    # Where the person's iPhone is reached (N385): the account's.
    "push_devices",
    # The plan (N203): one per person, across their projects; the account
    # purge deletes it, with its answers, their recordings and its levels.
    "speaker_plans", "plan_answers", "plan_answer_audio", "plan_level_events",
    # The plan's own yes (N211): the person's, across their projects.
    "plan_consent_events",
    # Retention schedule v1.4: product records and job evidence that name
    # only the person, never a project. Deleted with the account (or kept
    # 12 months as job evidence); a project purge leaves them. Placed only
    # while their rule is active; until then they count as unplaced and a
    # row there stops a project purge for review, exactly as before v1.4.
    "coach_ai_review", "content_exposure_review", "student_profile_review",
    "student_memory_review", "student_overrides_review",
    "student_post_questions_review", "admin_session_override_review",
    "admin_archive_review", "admin_student_draft_review",
    "admin_annotation_review", "admin_annotation_log_review",
    "confidence_rereview", "dimension_evaluation_review",
    "intervention_arm_review", "coaching_directives_review",
    "life_consent_review", "life_setup_review", "life_notes_review",
    "life_cases_review", "life_items_review", "life_strategy_review",
    "life_proposals_review", "life_applications_review", "life_days_review",
    "life_weeks_review", "life_period_reviews_review",
    "life_setup_documents_review", "life_push_subscriptions_review",
    "life_reminder_settings_review", "life_reminder_log_review",
    "life_user_copy_review",
    "few_shot_review", "copilot_upload_jobs_review",
    "feedback_language_delivery_materialization_jobs",
})

#: Rows with no project column of their own that the take-record wipe
#: (`tombstone_phase1_purge_lineage_v1`) reaches through their parent and
#: counts in its `not_blank` check: code -> the parent's code.
WIPED_WITH_PARENT: Mapping[str, str] = {
    "canonical_acoustics": "evidence_spans",
    # A speaker's skips (N12, 0448): the owner rows of feedback_revisions
    # hang off the project's own evidence spans.
    "feedback_revision_owner_raters": "evidence_spans",
}

#: Held by a project but outliving it under a rule that does not exist yet:
#: training copies stay while the training choice is on (draft policy 3.2,
#: section 4a). Any such row stops the purge for review.
PROJECT_HOLDS: Mapping[str, tuple[str, str]] = {
    "training_corpus_items": ("source_project_id", "project"),
}

_ACCOUNT_LOCATORS = frozenset({"principal", "user", "speaker", "permit"})


def account_keyed_codes() -> frozenset[str]:
    return frozenset(
        dependency.code for dependency in DEPENDENCIES
        if dependency.locator_kind in _ACCOUNT_LOCATORS
    )


def project_placement_sha256() -> str:
    """The registry's hash and this module's placement of it, together: a
    frozen project purge refuses to resume if either changed."""
    encoded = json.dumps({
        "registry": dependency_manifest_sha256(),
        "project_selectors": {k: list(v) for k, v in PROJECT_SELECTORS.items()},
        "account_level": sorted(ACCOUNT_LEVEL),
        "wiped_with_parent": dict(WIPED_WITH_PARENT),
        "project_holds": {k: list(v) for k, v in PROJECT_HOLDS.items()},
    }, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class ProjectPurgeOrchestrator(DataPurgeOrchestrator):
    """Freeze, resolve and verify one `project_deletion` purge request."""

    scope = "project"
    resolver_version = PROJECT_RESOLVER_VERSION
    freeze_function = "freeze_phase1_project_purge_inventory_v1"

    def __init__(self, database: Any) -> None:
        super().__init__(database)
        self._project_id = ""
        self._principal_id = ""
        self._account_graph: SubjectGraph | None = None

    def _request(self, purge_request_id: str) -> dict:
        row = _one(
            self.client.table("data_purge_requests")
            .select("id,acquisition_principal_id,trigger_kind,state,project_id")
            .eq("id", purge_request_id).limit(1).execute().data
        )
        if not row:
            raise ValueError("PURGE_REQUEST_NOT_FOUND")
        if row.get("trigger_kind") != "project_deletion" or not row.get("project_id"):
            raise RuntimeError("PURGE_NOT_A_PROJECT_DELETION")
        self._project_id = str(row["project_id"])
        self._principal_id = str(row["acquisition_principal_id"])
        return row

    def build_subject_graph(
        self, principal_id: str, _existing_relations: frozenset[str],
    ) -> SubjectGraph:
        if not self._project_id:
            raise RuntimeError("PURGE_PROJECT_UNKNOWN")
        result = self.client.rpc("resolve_phase1_purge_project_graph_v1", {
            "p_acquisition_principal_id": principal_id,
            "p_project_id": self._project_id,
        }).execute()
        payload = _one(result.data)
        if not payload:
            raise RuntimeError("PURGE_SUBJECT_GRAPH_RESOLUTION_FAILED")
        graph = _project_graph(payload)
        if graph.principal_ids or graph.user_ids or graph.permit_ids \
                or graph.speaker_ids or graph.project_ids != (self._project_id,):
            raise RuntimeError("PURGE_SUBJECT_GRAPH_NOT_ONE_PROJECT")
        return graph

    def _dependency_manifest_sha(self) -> str:
        return project_placement_sha256()

    def _account(self) -> SubjectGraph:
        """The whole account's coordinates, only ever to COUNT rows a
        project purge cannot place (never to delete anything)."""
        if self._account_graph is None:
            self._account_graph = super().build_subject_graph(
                self._principal_id, frozenset(),
            )
        return self._account_graph

    def _dependency(self, code: str) -> PurgeDependency | None:
        dependency = super()._dependency(code)
        if dependency is None or dependency.code not in PROJECT_SELECTORS:
            return dependency
        selector, locator = PROJECT_SELECTORS[dependency.code]
        return replace(
            dependency, selector_column=selector,
            locator_kind=locator,  # type: ignore[arg-type]
        )

    def _dependency_target(
        self,
        dependency: PurgeDependency,
        graph: SubjectGraph,
        existing_relations: frozenset[str],
    ) -> PurgeTarget | None:
        code = dependency.code
        if code in PROJECT_HOLDS:
            selector, locator = PROJECT_HOLDS[code]
            held = replace(
                dependency, selector_column=selector,
                locator_kind=locator,  # type: ignore[arg-type]
            )
            if dependency.relation in existing_relations and self._count(
                held, graph.values(locator), existing_relations,
            ):
                return PurgeTarget(
                    "unknown", f"dependency:{code}", 1,
                    {"reason_code": "PROJECT_ROWS_OUTLIVE_THE_PROJECT",
                     "dependency_code": code},
                )
            return None
        placed = self._placed_in_project(dependency, existing_relations)
        remapped = (self._dependency(code) or dependency) if placed else dependency
        held_target = self._held_by_account(dependency, placed, existing_relations)
        if held_target is not None:
            return held_target
        return super()._dependency_target(remapped, graph, existing_relations)

    def _placed_in_project(self, dependency: PurgeDependency, existing_relations: frozenset[str]) -> bool:
        code = dependency.code
        placed = (
            code in PROJECT_SELECTORS or code in ACCOUNT_LEVEL
            or code in WIPED_WITH_PARENT
        )
        decided, _rule = self._decided(dependency, existing_relations)
        if dependency.ruled_by and decided.disposition == "external_review":
            return False
        return placed

    def _held_by_account(
        self, dependency: PurgeDependency, placed: bool, existing_relations: frozenset[str],
    ) -> PurgeTarget | None:
        if (
            dependency.locator_kind not in _ACCOUNT_LOCATORS
            or placed
            or dependency.relation not in existing_relations
        ):
            return None
        held_by_account = self._count(
            dependency, self._account().values(dependency.locator_kind),
            existing_relations,
        )
        if not held_by_account:
            return None
        return PurgeTarget(
            "unknown", f"dependency:{dependency.code}", held_by_account,
            {"reason_code": "PROJECT_SCOPE_UNRESOLVED",
             "dependency_code": dependency.code,
             "relation": dependency.relation},
        )

    def _practice_targets(
        self, graph: SubjectGraph, existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        targets: list[PurgeTarget] = []
        rows = self._rows(
            "processing_practice_objects",
            "id,storage_provider,bucket,object_key,exact_bytes_sha256,deleted_at",
            selector="practice_attempt_id", values=graph.practice_attempt_ids,
            existing_relations=existing_relations,
        )
        for row in rows:
            provider = str(row.get("storage_provider") or "")
            already_purged = row.get("deleted_at") is not None
            targets.append(PurgeTarget(
                "r2_object" if provider == "r2" else "supabase_object",
                f"practice-object:{row.get('id')}",
                0 if already_purged else 1, {
                    "provider": provider,
                    "bucket": str(row.get("bucket") or ""),
                    "key": str(row.get("object_key") or ""),
                    "sha256": str(row.get("exact_bytes_sha256") or ""),
                    "source_relation": "processing_practice_objects",
                    "source_id": str(row.get("id") or ""),
                    "already_purged": already_purged,
                }))
        return targets

    def _storage_targets(
        self, graph: SubjectGraph, existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        targets: list[PurgeTarget] = []
        attempts = self._rows(
            "processing_recording_attempts", "id,recording_id",
            selector="project_id", values=graph.project_ids,
            existing_relations=existing_relations,
        )
        attempts = [
            row for row in attempts if row.get("id")
        ]
        attempt_ids = tuple(sorted(self._ids(attempts, "id")))
        objects = self._rows(
            "processing_audio_objects",
            "id,recording_attempt_id,acquisition_principal_id,storage_provider,"
            "bucket,object_key,exact_bytes_sha256,deleted_at",
            selector="recording_attempt_id", values=attempt_ids,
            existing_relations=existing_relations,
        )
        deleted_audio_ids = self._ids(self._rows(
            "processing_audio_object_deletion_events", "audio_object_id",
            selector="audio_object_id",
            values=tuple(sorted(self._ids(objects, "id"))),
            existing_relations=existing_relations,
        ), "audio_object_id")
        recording_of = {
            str(row["id"]): str(row.get("recording_id") or "") for row in attempts
        }
        canonical_recordings: set[str] = set()
        for row in objects:
            targets.append(_project_audio_target(
                row, self._principal_id, recording_of, deleted_audio_ids, canonical_recordings,
            ))
        targets.extend(self._practice_targets(graph, existing_relations))
        targets.extend(self._unknown_rows(
            "training_corpus_items", "source_project_id", graph.project_ids,
            existing_relations, "training-copy", "PROJECT_ROWS_OUTLIVE_THE_PROJECT",
        ))
        targets.extend(_missing_lineage(graph.recording_ids, canonical_recordings))
        targets.extend(self._unknown_rows(
            "user_uploaded_files", "session_id", graph.take_ids,
            existing_relations, "user-upload", "UPLOAD_PROVIDER_AND_SHA256_UNRESOLVED",
        ))
        return targets

    def _unknown_rows(self, relation, selector, values, existing_relations, prefix, reason):
        rows = self._rows(relation, "id", selector=selector, values=values,
                          existing_relations=existing_relations)
        return [PurgeTarget("unknown", f"{prefix}:{row.get('id')}", 1, {"reason_code": reason})
                for row in rows]

    def _provider_targets(
        self, graph: SubjectGraph, existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        # Provider copies are the account's processor evidence; the project
        # graph carries no permit, and the freeze refuses any operation.
        return []

    def _object_is_shared(
        self, provider: str, bucket: str, key: str, principal_ids: Any,
    ) -> bool:
        # The project graph lists no principal; the owner is the requester.
        return super()._object_is_shared(
            provider, bucket, key, (self._principal_id,),
        )

    def run(self, purge_request_id: str) -> dict:
        outcome = super().run(purge_request_id)
        if (outcome.get("result") or {}).get("state") == "done":
            completed = self.client.rpc("complete_project_deletion_v1", {
                "p_purge_request_id": purge_request_id,
            }).execute()
            outcome["project_deletion"] = _one(completed.data) or {}
        return outcome


def orchestrator_for(database: Any, purge_request_id: str) -> DataPurgeOrchestrator:
    """The orchestrator that owns this request's scope."""
    row = _one(
        database.client.table("data_purge_requests").select("trigger_kind")
        .eq("id", purge_request_id).limit(1).execute().data
    )
    if not row:
        raise ValueError("PURGE_REQUEST_NOT_FOUND")
    if row.get("trigger_kind") == "project_deletion":
        return ProjectPurgeOrchestrator(database)
    return DataPurgeOrchestrator(database)
