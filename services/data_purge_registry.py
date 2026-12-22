"""Reviewed allowlist for Phase-1 subject-data deletion.

The registry is deliberately code, not mutable database configuration.  A
deployment therefore cannot silently teach the purge worker how to delete a
new relation.  Source and database-catalog audits compare every discovered
subject-bearing relation with this manifest; an unknown relation becomes a
``review_required`` target.

``delete`` dependencies contain product/content state. ``retain`` entries are
minimal legal/security evidence and require an active retention rule at purge
time. A ``tombstone`` entry is a row retained evidence still points at: its
user content is wiped and the bare row is kept, under the same rule. ``external_review`` entries belong to a separately governed lineage
(currently the dark MLC-2 foundation) and fail closed if any matching rows
exist. ``non_subject`` relations are global configuration or actor/admin data,
not data belonging to the acquisition principal being purged.

A RULED dependency (``ruled_by`` set) is one retention schedule v1.4 decided
(legal/phase1-2026.1/20-retention-schedule-v1.4-product-records-and-job-evidence-DRAFT.md;
founder 2026-10-05, decisions log N48.4 Q15 A): product records are deleted
with the account or the project, job evidence is kept 12 months. It acts on
its ``disposition`` only while the signed rule it names is ACTIVE in
``data_retention_rules``; until the founder runs
``scripts/phase1_retention_rules_v1_4.sql`` it acts exactly as
``before_rule`` says, which is what it did before v1.4 (fail closed).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from typing import Literal

Disposition = Literal["delete", "retain", "tombstone", "external_review"]
LocatorKind = Literal[
    "principal", "user", "project", "take", "recording", "snippet",
    "permit", "job", "speaker", "practice", "practice_attempt",
    "exercise_audio_lineage", "exercise_blind_packet", "delivery_job"
]


@dataclass(frozen=True)
class PurgeDependency:
    code: str
    relation: str
    selector_column: str
    locator_kind: LocatorKind
    disposition: Disposition
    target_kind: str = "database_row"
    delete_order: int = 100
    retention_category: str | None = None
    #: The rule_code of the signed retention row that decided this
    #: dependency (retention schedule v1.4). Until a row with this rule_code
    #: and this `retention_category` is active, the dependency acts exactly
    #: as `before_rule` says; once it is, `disposition` applies.
    ruled_by: str | None = None
    before_rule: Disposition = "external_review"
    #: A "delete" that removes the person from a row someone else still
    #: needs: the purge sets `selector_column` to NULL on the subject's rows
    #: instead of deleting them, and counts what is left exactly as for a
    #: delete (rows whose selector still names the subject). For an actor
    #: column on shared content, e.g. who first named a coach-named error.
    clears_selector: bool = False


#: Retention schedule v1.4's two rules (founder 2026-10-05, N48.4 Q15 A),
#: seeded by scripts/phase1_retention_rules_v1_4.sql once the PDF is signed.
#: A product record goes with the account or the project; job evidence is
#: kept 12 months from when it was recorded, then the scheduled clean-up
#: deletes it.
PRODUCT_RECORDS = "product_records"
PRODUCT_RECORDS_RULE = "product-records-v1"
JOB_EVIDENCE = "job_evidence"
JOB_EVIDENCE_RULE = "job-evidence-v1"
RULE_CATEGORY: dict[str, str] = {
    PRODUCT_RECORDS_RULE: PRODUCT_RECORDS,
    JOB_EVIDENCE_RULE: JOB_EVIDENCE,
}


def _product_record(code: str, relation: str, selector_column: str,
                    locator_kind: LocatorKind, target_kind: str,
                    delete_order: int = 300) -> PurgeDependency:
    """Deleted with the account or the project, once product-records-v1 is
    active; until then it stops the erasure for review, as before v1.4."""
    return PurgeDependency(code, relation, selector_column, locator_kind,
                           "delete", target_kind, delete_order,
                           PRODUCT_RECORDS, ruled_by=PRODUCT_RECORDS_RULE)


def _job_evidence(code: str, relation: str, selector_column: str,
                  locator_kind: LocatorKind, target_kind: str,
                  delete_order: int = 300,
                  before_rule: Disposition = "external_review",
                  ) -> PurgeDependency:
    """Kept through an erasure under job-evidence-v1 (12 months from when it
    was recorded), once that rule is active; until then as before v1.4."""
    return PurgeDependency(code, relation, selector_column, locator_kind,
                           "retain", target_kind, delete_order, JOB_EVIDENCE,
                           ruled_by=JOB_EVIDENCE_RULE, before_rule=before_rule)


def before_its_rule(dependency: PurgeDependency) -> PurgeDependency:
    """The dependency as it acts while its v1.4 rule is not active: exactly
    the registry entry it had before v1.4 (same disposition, no category)."""
    if not dependency.ruled_by:
        return dependency
    return replace(dependency, disposition=dependency.before_rule,
                   retention_category=None, ruled_by=None)


DEPENDENCIES: tuple[PurgeDependency, ...] = (
    # Durable delivery state is cancelled before deletion and contains no
    # evidence that must survive the request.
    PurgeDependency("phase1_outbox", "phase1_processing_outbox",
                    "processing_job_id", "job", "delete",
                    "processing_queue", 10),
    # Job evidence (retention schedule v1.4): kept 12 months, then the
    # scheduled clean-up deletes it. Each event points at its job ON DELETE
    # RESTRICT, so the job row is kept with its events, for the same
    # period; before v1.4 is active the job row is deleted as it always was
    # (an event stops the erasure for review first).
    _job_evidence("phase1_job_events", "phase1_processing_job_events",
                  "processing_job_id", "job", "processing_queue", 300),
    _job_evidence("phase1_jobs", "phase1_processing_jobs",
                  "acquisition_principal_id", "principal", "processing_queue",
                  20, before_rule="delete"),
    PurgeDependency("policy_carryovers", "processing_job_carryovers",
                    "acquisition_principal_id", "principal", "delete",
                    "processing_queue", 20),
    PurgeDependency("runtime_jobs", "processing_jobs", "user_id", "user",
                    "delete", "processing_queue", 20),
    PurgeDependency("provider_operations", "processing_provider_operations",
                    "permit_id", "permit", "retain",
                    "provider_operation", 200, "processor_evidence"),
    PurgeDependency("orphan_metadata", "processing_orphan_objects",
                    "acquisition_principal_id", "principal", "delete",
                    "database_row", 15),
    PurgeDependency("coach_delivery", "coach_review_delivery_outbox",
                    "session_id", "take", "delete", "coach_packet", 25),
    PurgeDependency("coach_drafts", "coach_snippet_drafts", "session_id",
                    "take", "delete", "coach_packet", 25),
    PurgeDependency("coach_revisions", "coach_review_revisions", "session_id",
                    "take", "delete", "coach_packet", 30),

    # Exact user-facing evidence and derived state. What a Take showed and
    # the speaker's own answers are product records (retention schedule
    # v1.4): deleted with the account or the project. Both tables are
    # append-only; their trigger lets a running purge delete exactly the rows
    # its frozen inventory names, under the active rule (0424).
    _product_record("feedback_exposure", "take_feedback_exposure",
                    "take_session_id", "take", "derived_feedback"),
    _product_record("feedback_self_report", "take_feedback_self_report",
                    "take_session_id", "take", "derived_feedback"),
    # A changed judgement kept beside the first (0440, D-FW-9): deleted with
    # the Take. Its foreign key also cascades from the first answer's row,
    # which stays under the v1.4 product-records rule; until that rule is
    # active the first answer stops the erasure for review, so this never
    # deletes ahead of it. (Not a ruled entry: the signed schedule does not
    # name it yet.)
    PurgeDependency("feedback_self_report_revision",
                    "take_feedback_self_report_revision", "take_session_id",
                    "take", "delete", "derived_feedback", 59),
    PurgeDependency("suggestion_feedback", "user_suggestion_feedback",
                    "session_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("moment_suggestions", "moment_suggestions",
                    "owner_principal_id", "principal", "delete",
                    "derived_feedback", 35),
    PurgeDependency("feedback_sets", "ideal_text_feedback_sets",
                    "take_session_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("star_verdicts", "star_verdicts", "session_id", "take",
                    "delete", "derived_feedback", 35),
    PurgeDependency("snippet_reviews", "snippet_confidence_reviews",
                    "snippet_id", "snippet", "delete", "derived_feedback", 35),
    PurgeDependency("peer_labels", "snippet_peer_labels", "snippet_id",
                    "snippet", "delete", "derived_feedback", 35),
    PurgeDependency("speaking_patterns_by_take", "speaking_pattern_examples",
                    "session_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("speaking_patterns_by_snippet", "speaking_pattern_examples",
                    "snippet_id", "snippet", "delete", "derived_feedback", 35),
    PurgeDependency("speaking_patterns_by_curator", "speaking_pattern_examples",
                    "curator_id", "user", "delete", "derived_feedback", 35),
    # N729. Real-Take reviews contain aligned text and founder coaching.
    # Withdrawal erases the versions in the ledger transaction.
    PurgeDependency("real_take_reviews_by_take", "real_take_reviews",
                    "take_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("real_take_reviews_by_better_take", "real_take_reviews",
                    "better_take_id", "take", "delete", "derived_feedback", 35, clears_selector=True),
    PurgeDependency("real_take_reviews_by_principal", "real_take_reviews",
                    "principal_id", "principal", "delete", "derived_feedback", 35),
    PurgeDependency("real_take_reviews_by_curator", "real_take_reviews",
                    "curator_id", "user", "delete", "derived_feedback", 35),
    # The founder's label on a trembling moment. Erasing the Take removes it.
    PurgeDependency("ai_page_labels_by_take", "ai_page_labels",
                    "take_id", "take", "delete", "derived_feedback", 35),
    # The moments the AI page showed for that Take. Erasing the Take removes them.
    PurgeDependency("ai_page_moments_by_take", "ai_page_moments",
                    "take_id", "take", "delete", "derived_feedback", 35),
    # N781. The cause picker's suggestion, and the steady reference's
    # measures. Erasing the Take removes them. Nothing here reaches a speaker.
    PurgeDependency("ai_page_cause_picks_by_take", "ai_page_cause_picks",
                    "take_id", "take", "delete", "derived_feedback", 35),
    # N782. The one written support for a trembling spot, its check, and the
    # hold. Erasing the Take removes them. Nothing here reaches a speaker.
    PurgeDependency("tremble_ladder_rows_by_take", "tremble_ladder_rows",
                    "take_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("tremble_drafts_by_take", "tremble_drafts",
                    "take_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("tremble_writer_accepts_by_take", "tremble_writer_accepts",
                    "take_id", "take", "delete", "derived_feedback", 35),
    # N780. The Take's voice contribution, spot lists and steady offer.
    # Deleting the contribution subtracts it from the voice reference, so
    # these go before that reference is removed.
    PurgeDependency("take_voice_contributions_by_take", "take_voice_contributions",
                    "take_id", "take", "delete", "derived_feedback", 34),
    PurgeDependency("take_voice_contributions_by_user", "take_voice_contributions",
                    "user_id", "user", "delete", "derived_feedback", 34),
    PurgeDependency("take_spot_lists_by_take", "take_spot_lists",
                    "take_id", "take", "delete", "derived_feedback", 34),
    PurgeDependency("take_spot_lists_by_user", "take_spot_lists",
                    "user_id", "user", "delete", "derived_feedback", 34),
    PurgeDependency("take_steady_picks_by_take", "take_steady_picks",
                    "take_id", "take", "delete", "derived_feedback", 34),
    PurgeDependency("take_steady_picks_by_user", "take_steady_picks",
                    "user_id", "user", "delete", "derived_feedback", 34),
    PurgeDependency("slide_corrections", "snippet_slide_corrections",
                    "session_id", "take", "delete", "derived_feedback", 35),
    PurgeDependency("transcript_edits", "user_transcript_edits", "session_id",
                    "take", "delete", "transcript", 40),
    PurgeDependency("snippets", "snippets", "session_id", "take", "delete",
                    "transcript", 45),
    # The pre-rename physical table contains rows from multiple producers.
    # The Phase-1 resolver cannot safely delete it without the exact producer
    # ownership predicate, so any match is routed to explicit review.
    PurgeDependency("legacy_snippets_table_review", "charisma_snippets",
                    "session_id", "take", "external_review", "transcript", 300),
    PurgeDependency("recordings", "recordings", "session_v2_id", "take",
                    "delete", "database_row", 50),
    PurgeDependency("recordings_v1", "recordings", "session_id", "take",
                    "delete", "database_row", 50),
    PurgeDependency("recording_feelings", "recording_feelings", "recording_id",
                    "recording", "delete", "database_row", 45),
    PurgeDependency("read_alignments", "read_alignments", "session_id",
                    "take", "delete", "database_row", 45),
    PurgeDependency("candidate_windows", "candidate_windows", "recording_id",
                    "recording", "delete", "derived_feedback", 45),
    # N12: canonical evidence is kept as an empty receipt (identifiers and
    # timestamps; the words erased), never deleted. See LINEAGE_TOMBSTONES.
    PurgeDependency("evidence_spans", "evidence_spans", "owner_principal_id",
                    "principal", "tombstone", "derived_feedback", 200,
                    "deletion_evidence"),
    PurgeDependency("retired_stress_corpus", "stress_snippets", "recording_id",
                    "recording", "external_review", "dataset_lineage", 300),

    # Ideal Text/project data. Arc identifiers are the canonical project IDs.
    PurgeDependency("ideal_blocks", "ideal_text_blocks", "arc_id", "project",
                    "delete", "derived_feedback", 55),
    PurgeDependency("ideal_saves", "ideal_text_saves", "arc_id", "project",
                    "delete", "derived_feedback", 55),
    PurgeDependency("ideal_versions", "ideal_text_versions", "arc_id", "project",
                    "delete", "derived_feedback", 55),
    PurgeDependency("ideal_decisions", "ideal_decision_ledger", "arc_id",
                    "project", "delete", "derived_feedback", 55),
    PurgeDependency("ideal_compositions", "ideal_text_compositions", "arc_id",
                    "project", "delete", "derived_feedback", 55),
    PurgeDependency("ideal_composition_head", "ideal_text_composition_head",
                    "arc_id", "project", "delete", "derived_feedback", 55),
    PurgeDependency("ideal_part", "ideal_text_part", "arc_id", "project",
                    "delete", "derived_feedback", 55),
    PurgeDependency("ideal_slide_helper_words", "ideal_text_slide_helper_words",
                    "arc_id", "project", "delete", "derived_feedback", 55),
    PurgeDependency("ideal_slide_helper_words_log",
                    "ideal_text_slide_helper_words_log",
                    "arc_id", "project", "delete", "derived_feedback", 55),
    PurgeDependency("ideal_practice_adoptions",
                    "ideal_text_practice_adoptions",
                    "arc_id", "project", "delete", "derived_feedback", 55),
    # Every version of a Paragraph: a product record (v1.4), deleted with
    # the account or the project, through the same governed trigger (0424).
    _product_record("ideal_part_revision", "ideal_text_part_revision",
                    "arc_id", "project", "derived_feedback"),
    # Immutable cold-open read model. Heads go first because their restrictive
    # FK points at snapshots; generations are only durable publication work.
    # None is legal/training evidence, so all three follow product deletion.
    PurgeDependency("ideal_document_head", "ideal_text_document_heads",
                    "arc_id", "project", "delete", "cache", 53),
    PurgeDependency("ideal_document_snapshot",
                    "ideal_text_document_snapshots",
                    "acquisition_principal_id", "principal", "delete",
                    "cache", 54),
    PurgeDependency("ideal_document_generation",
                    "ideal_text_document_generations", "arc_id", "project",
                    "delete", "processing_queue", 55),
    # The Manager's block, materialised at the publish boundary so the
    # bookmarks arrive with the words (founder 2026-09-20). It holds this
    # speaker's own feedback over their own transcript, so it is subject data
    # and it deletes with the project like the snapshot it points at — BEFORE
    # that snapshot (53.5), because its FK is restrictive in the same way the
    # head's is. Derived, never evidence: it is one stored copy of a
    # computation the pipeline can make again from the snapshot, which is why
    # it is a `cache` kind and losing it costs only one recomputation.
    PurgeDependency("ideal_feedback_bake", "ideal_text_feedback_bakes",
                    "arc_id", "project", "delete", "cache", 53),
    PurgeDependency("ideal_block_variants", "ideal_text_block_variants", "arc_id",
                    "project", "delete", "derived_feedback", 55),
    PurgeDependency("coach_ideal", "coach_arc_ideal_text", "arc_id", "project",
                    "delete", "coach_packet", 55),
    PurgeDependency("user_ideal_notes", "user_arc_ideal_notes", "arc_id",
                    "project", "delete", "derived_feedback", 55),
    PurgeDependency("best_cache", "best_presentation_cache", "arc_id", "project",
                    "delete", "cache", 55),
    PurgeDependency("best_edits", "best_presentation_edits", "arc_id", "project",
                    "delete", "derived_feedback", 55),
    PurgeDependency("coach_best_edits", "coach_best_presentation_edits", "arc_id",
                    "project", "delete", "coach_packet", 55),
    PurgeDependency("arc_context", "arc_context_documents", "arc_id", "project",
                    "delete", "database_row", 55),
    PurgeDependency("arc_acoustics", "arc_part_acoustics", "arc_id", "project",
                    "delete", "database_row", 55),

    # Account/profile and conversational product state.
    PurgeDependency("lounge", "lounge_messages", "user_id", "user", "delete",
                    "database_row", 60),
    # A person's own chats (N700, migration 0535): their names and projects.
    PurgeDependency("own_chats", "own_chats", "user_id", "user", "delete",
                    "database_row", 60),
    # A coach's card about this person's goal (WIL-74) lives in the coach's
    # Lounge; it goes with the person it is about.
    PurgeDependency("lounge_about", "lounge_messages", "about_user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("goal_history", "user_goal_history", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("feedback_checks", "take_feedback_checks", "user_id", "user",
                    "delete", "database_row", 60),
    # Speaker memory (WIL-74): Will's private note and its raw events.
    PurgeDependency("speaker_memory", "speaker_memory", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("speaker_memory_events", "speaker_memory_events", "user_id",
                    "user", "delete", "database_row", 60),
    # The voice notebook (Will learning plan, step 1, migration 0481): the
    # recordings first (they point at their note), then the notes and the
    # answer to "Keep a voice notebook?".
    PurgeDependency("voice_notebook_audio", "voice_notebook_audio", "user_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("voice_notebook_notes", "voice_notebook_notes", "user_id",
                    "user", "delete", "database_row", 60),
    PurgeDependency("voice_notebook_consent", "voice_notebook_consent", "user_id",
                    "user", "delete", "database_row", 60),
    PurgeDependency("voice_consents", "voice_consents", "user_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("student_voice", "student_voice", "user_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("voice_sessions", "voice_sessions", "user_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("voice_recordings", "voice_recordings", "user_id",
                    "user", "delete", "database_row", 57),
    PurgeDependency("voice_jobs", "voice_jobs", "user_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("voice_clips", "voice_clips", "user_id",
                    "user", "delete", "database_row", 57),
    PurgeDependency("student_profile", "student_profile", "user_id",
                    "user", "delete", "database_row", 58),
    # The coach's practice loop (a_coach_answers_a_students_take): a
    # student's takes go with the student, and with the coach they were sent
    # to; the coach's room, prompts, list and videos go with the coach. The
    # files go by folder (services/practice_media.py).
    PurgeDependency("coach_takes_by_student", "coach_takes", "student_id",
                    "user", "delete", "database_row", 57),
    PurgeDependency("coach_takes_by_coach", "coach_takes", "coach_id",
                    "user", "delete", "database_row", 57),
    PurgeDependency("coach_videos", "coach_videos", "coach_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("coach_fixes", "coach_fixes", "coach_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("coach_prompts", "coach_prompts", "coach_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("coach_rooms", "coach_rooms", "user_id",
                    "user", "delete", "database_row", 60),
    # Life goals (Will learning plan, step 3, N172, migration 0492): a goal's
    # dated versions before the goal they point at, then the record of the
    # Lounge's ask.
    PurgeDependency("life_goal_versions", "life_goal_versions", "user_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("life_goals", "life_goals", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("life_goal_asks", "life_goal_asks", "user_id", "user",
                    "delete", "database_row", 60),
    # Your why and strengths (N255, N241, signed N258): a line's dated
    # versions and a strength's notes before what they point at, then the
    # talk dates a note named.
    PurgeDependency("your_why_versions", "your_why_versions", "user_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("your_why", "your_why", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("strength_notes", "strength_notes", "user_id", "user",
                    "delete", "database_row", 59),
    PurgeDependency("strengths", "strengths", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("talk_dates", "talk_dates", "user_id", "user", "delete",
                    "database_row", 60),
    # The walk quotes your notebook (N268, migration 0501): the Take's quote
    # and the person's "Not here".
    PurgeDependency("walk_quotes", "walk_quotes", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("walk_quote_settings", "walk_quote_settings", "user_id",
                    "user", "delete", "database_row", 60),
    # The chats between people (N298 to N316, migration 0503): the voice
    # notes the person recorded first (0504, N321 item 2: they point at
    # their message), then the demo chats made for the person, then their
    # place in every other chat. The messages go with the chat or the member
    # they belong to (chat_messages, ON DELETE CASCADE).
    PurgeDependency("chat_message_audio", "chat_message_audio", "user_id",
                    "user", "delete", "database_row", 58),
    # The photos and files the person sent from the "+" (N351, migration
    # a_chat_keeps_its_photos_and_files): they point at their message too.
    PurgeDependency("chat_message_files", "chat_message_files", "user_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("chat_demo_threads", "chat_threads", "demo_user_id",
                    "user", "delete", "database_row", 59),
    # A person's website chats (N567, migration
    # a_person_s_chat_opens_on_a_website): each visitor's chat with them;
    # its messages, its visitor's seat and its guest row go with it.
    PurgeDependency("chat_widget_threads", "chat_threads", "widget_owner_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("chat_widget_guests", "chat_widget_guests", "owner_user_id",
                    "user", "delete", "database_row", 59),
    # One recording answers everyone who asked the same thing (N584,
    # migration a_question_joins_its_bundle): the person's questions in
    # anyone's bundles, then the bundles of the questions asked of them.
    PurgeDependency("question_bundle_askers", "question_bundle_askers", "asker_id",
                    "user", "delete", "database_row", 57),
    PurgeDependency("question_bundles", "question_bundles", "host_id",
                    "user", "delete", "database_row", 58),
    PurgeDependency("chat_members", "chat_members", "user_id", "user",
                    "delete", "database_row", 60),
    # The join link (migration a_person_has_a_link_to_join_them, N308): a
    # person's links. A chat made through one keeps its place (link_id is
    # set to NULL); the person's membership of it goes above.
    PurgeDependency("chat_links", "chat_links", "user_id", "user",
                    "delete", "database_row", 60),
    # A person's profile (migration a_person_has_a_profile, N366): their
    # name, who they are, their About and their photo.
    PurgeDependency("people_profiles", "people_profiles", "user_id", "user",
                    "delete", "database_row", 60),
    # The private experiments area (a_volunteer_keeps_their_experiments).
    # Only the key row names the account. Sessions, takes, prompts and
    # interventions cascade from it. Stored audio is removed by
    # DELETE /v2/experiments/me; this row delete does not reach the bucket.
    PurgeDependency("experiment_volunteer_keys", "experiment_volunteer_keys",
                    "user_id", "user", "delete", "database_row", 60),
    # Taught question-and-answer pairs and unsent drafts from the chat
    # builder's visitor try (migration a_host_keeps_taught_replies).
    PurgeDependency("chat_reply_examples", "chat_reply_examples", "host_id",
                    "user", "delete", "database_row", 60),
    PurgeDependency("chat_reply_drafts", "chat_reply_drafts", "host_id",
                    "user", "delete", "database_row", 60),
    PurgeDependency("owner_chat_section_turns", "owner_chat_section_turns", "user_id",
                    "user", "delete", "database_row", 59),
    PurgeDependency("owner_chat_structures", "owner_chat_structures", "user_id",
                    "user", "delete", "database_row", 60),
    # A Take's suggestion of someone new after it (migration
    # a_take_can_reach_someone_new_after_it, N477, N478): it goes with
    # either account, the speaker's and the one suggested.
    PurgeDependency("take_matches", "take_matches", "speaker_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("take_matches_suggested", "take_matches", "candidate_id", "user",
                    "delete", "database_row", 60),
    # A business's community (migration a_business_has_a_community_people_join,
    # N559 item 1): the person's place in it and their one offer go with
    # the account. A community outlives its owner: the owner's id is cleared,
    # the community and its members stay. The table's foreign keys to
    # auth.users keep the same rule in the database.
    PurgeDependency("business_community_members", "business_community_members", "user_id",
                    "user", "delete", "database_row", 55),
    PurgeDependency("business_community_offers", "business_community_offers", "user_id",
                    "user", "delete", "database_row", 55),
    PurgeDependency("business_communities", "business_communities", "owner_id", "user",
                    "delete", "database_row", 60, clears_selector=True),
    # Whose link a newcomer's offer came by: the inviter's id on the
    # newcomer's row, cleared with the inviter's account (the offer and its
    # answer stay the newcomer's).
    PurgeDependency("business_community_offers_inviter", "business_community_offers",
                    "inviter_id", "user", "delete", "database_row", 54,
                    clears_selector=True),
    # Where Apple's push service reaches the person's iPhone (migration
    # an_iphone_keeps_its_push_address, N385).
    PurgeDependency("push_devices", "push_devices", "user_id", "user",
                    "delete", "database_row", 60),
    # The model launchpad (migration a_person_can_teach_and_start_ai_models,
    # N528 item 11): a person's answers, teaching rows and invites go; the
    # examples from their Takes or that they added go; a model they started
    # stays for its other teachers, with no owner.
    PurgeDependency("ai_model_answers", "ai_model_answers", "teacher_id", "user",
                    "delete", "database_row", 55),
    PurgeDependency("ai_model_examples_speaker", "ai_model_examples", "speaker_id", "user",
                    "delete", "database_row", 56),
    PurgeDependency("ai_model_examples_added_by", "ai_model_examples", "added_by", "user",
                    "delete", "database_row", 56),
    # A deleted Take leaves every model it taught (migration
    # a_model_keeps_its_setup; MOD-02): its moments go, with the answers on
    # them.
    PurgeDependency("ai_model_examples_take", "ai_model_examples", "take_id", "take",
                    "delete", "database_row", 56),
    PurgeDependency("ai_model_teachers", "ai_model_teachers", "user_id", "user",
                    "delete", "database_row", 57),
    PurgeDependency("ai_model_invites_invitee", "ai_model_invites", "invitee_id", "user",
                    "delete", "database_row", 57),
    PurgeDependency("ai_model_invites_inviter", "ai_model_invites", "inviter_id", "user",
                    "delete", "database_row", 57),
    PurgeDependency("ai_models_owner", "ai_models", "owner_id", "user",
                    "delete", "database_row", 58, clears_selector=True),
    # A model's API and its money (migration a_business_can_buy_a_model_s_answers,
    # N528 item 11, N531, N583): a buyer's keys, a teacher's shares and payouts
    # go with the account; the answers a buyer paid for stay, with no buyer,
    # because they are what the model's teachers earned; a version keeps no
    # founder once theirs is erased (their part then goes to the teachers).
    PurgeDependency("ai_model_calls_buyer", "ai_model_calls", "buyer_id", "user",
                    "delete", "database_row", 54, clears_selector=True),
    PurgeDependency("ai_model_api_keys", "ai_model_api_keys", "buyer_id", "user",
                    "delete", "database_row", 55),
    PurgeDependency("ai_model_shares", "ai_model_shares", "user_id", "user",
                    "delete", "database_row", 55),
    PurgeDependency("ai_model_payouts", "ai_model_payouts", "user_id", "user",
                    "delete", "database_row", 55),
    PurgeDependency("ai_model_versions_founder", "ai_model_versions", "founder_id", "user",
                    "delete", "database_row", 58, clears_selector=True),
    # Email and password on Data & consent (WIL-95, N190, migration 0493):
    # the person's own security log goes with the account.
    PurgeDependency("account_security_events", "account_security_events",
                    "user_id", "user", "delete", "database_row", 60),
    # The plan (N203, N204, migration 0495): a voice answer's recording
    # first (it points at its answer), then the answers and the level
    # history (they point at their plan), then the plan.
    PurgeDependency("plan_answer_audio", "plan_answer_audio", "user_id", "user",
                    "delete", "database_row", 58),
    PurgeDependency("plan_answers", "plan_answers", "user_id", "user", "delete",
                    "database_row", 59),
    PurgeDependency("plan_level_events", "plan_level_events", "user_id", "user",
                    "delete", "database_row", 59),
    PurgeDependency("speaker_plans", "speaker_plans", "user_id", "user", "delete",
                    "database_row", 60),
    # The plan's own yes (N211, migration 0496): the record of each answer
    # goes with the account.
    PurgeDependency("plan_consent_events", "plan_consent_events", "user_id", "user",
                    "delete", "database_row", 60),
    # The Sunday note (Will learning plan, step 2, migration 0485).
    PurgeDependency("sunday_notes", "sunday_notes", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("settings", "user_settings", "user_id", "user", "delete",
                    "database_row", 60),
    # Lesson bookings (founder 2026-10-15, fix 6). The termination request
    # already wiped a paid lesson down to its accounting record and detached
    # it (services.booking.erase_for_user); whatever still names the account
    # is deleted here.
    PurgeDependency("bookings", "bookings", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("student_details", "v2_student_details", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("speaker_profile", "v2_speaker_profiles", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("sniper_profile", "user_sniper_profile", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("sniper_metrics", "session_sniper_metrics", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("acoustic_baseline", "user_acoustic_baseline", "user_id",
                    "user", "delete", "database_row", 60),
    PurgeDependency("vv_baseline", "user_vv_baseline", "user_id",
                    "user", "delete", "database_row", 60),
    # voice_album has no user column (add_voice_album.sql: arc_id, snippet_id);
    # its rows belong to a project. Until 2026-09-26 this selected `user_id`,
    # which no migration creates, so the inventory would fail for every
    # account that had any Voice Album row.
    PurgeDependency("voice_album", "voice_album", "arc_id", "project", "delete",
                    "derived_feedback", 60),
    PurgeDependency("voice_album_practice", "voice_album_practice",
                    "practice_attempt_id", "practice_attempt", "delete",
                    "derived_feedback", 60),
    PurgeDependency("voice_album_routing", "owner_voice_album_routing",
                    "owner_user_id", "user", "delete", "derived_feedback", 60),
    # The owner's own notes on a moment. Authored by the subject, about their
    # own recording, read by nobody else — so erasure is a plain delete on the
    # user key, with no evidence to retain on anyone's behalf.
    PurgeDependency("voice_album_notes", "voice_album_notes", "owner_user_id",
                    "user", "delete", "derived_feedback", 60),
    # A coach's naming of an error on a speaker's moment is a judgement about
    # THAT recording, so it goes with it. Ordered ahead of the practice row;
    # the table's ON DELETE CASCADE from the practice is only the backstop.
    PurgeDependency("coach_moment_error_events", "coach_moment_error_event",
                    "practice_id", "practice", "delete", "derived_feedback",
                    58),
    # What attaching an exercise from a speaker's moment taught the library.
    # The rows made from their moment go with it. The tag a teaching added
    # stays on the exercise: that is a claim about the EXERCISE, like any the
    # CMS makes, and carries nothing about the speaker. The table's ON DELETE
    # SET NULL from the practice is the backstop for any other path.
    PurgeDependency("library_teachings", "diagnostic_exercise_teaching",
                    "practice_id", "practice", "delete", "derived_feedback",
                    58),
    # The client's confirmation that the chosen exercise rendered, migration
    # 0387. Goes with the Take, ahead of the assignment it confirms.
    PurgeDependency("practice_exercise_exposure",
                    "confident_voice_exercise_exposures", "take_session_id",
                    "take", "delete", "derived_feedback", 59),
    # Whether the coach-judged practice attempt sounded more confident than
    # the original, migration 0388. About one speaker's practice: it goes
    # with it, ahead of the practice and attempt it reads.
    PurgeDependency("practice_more_confident_outcome",
                    "practice_more_confident_outcomes", "practice_id",
                    "practice", "delete", "derived_feedback", 59),
    # Whether a practised exercise held into the next Take, migration 0476
    # (founder 2026-10-18, WIL-29). About one speaker's practice: it goes
    # with it, ahead of the practice it reads; the cascades on the practice
    # and on the next Take are only the backstop.
    PurgeDependency("exercise_held_next_take_outcome",
                    "exercise_held_next_take_outcomes", "practice_id",
                    "practice", "delete", "derived_feedback", 59),
    # Why that choice was made, migration 0384. Goes with the Take, ahead of
    # the assignment it explains; its ON DELETE CASCADE is only the backstop.
    PurgeDependency("practice_exercise_match_trace",
                    "confident_voice_exercise_match_traces", "take_session_id",
                    "take", "delete", "derived_feedback", 59),
    # Silent verdicts of the shadow-stage spoken-word cues on a Take's clips,
    # migration 0386. About one speaker's Take: they go with it.
    PurgeDependency("verbal_cue_shadow_observations",
                    "verbal_cue_shadow_observations", "take_session_id",
                    "take", "delete", "derived_feedback", 59),
    # The coach request for a moment no exercise fitted, and the coach's
    # resolution of it, migration 0385. About one speaker's Take: it goes
    # with it.
    PurgeDependency("practice_exercise_coach_request",
                    "exercise_coach_requests", "take_session_id",
                    "take", "delete", "derived_feedback", 59),
    # The answers a request had and no longer has (0446, Q-B12 A): the
    # coach's words about the speaker's Take, so they go with the Take,
    # before the request (whose cascade would take them too).
    PurgeDependency("exercise_coach_request_answer_versions",
                    "exercise_coach_request_answer_versions", "take_session_id",
                    "take", "delete", "derived_feedback", 58),
    # The speaker's opens and skips of their bookmarks (0408). About one
    # speaker's Take: they go with it.
    PurgeDependency("moment_events", "moment_events", "take_session_id",
                    "take", "delete", "derived_feedback", 59),
    # Which after-practice steps a Take showed, and the Bold voices plays
    # the speaker heard (0409). About one speaker's Take: they go with it.
    PurgeDependency("after_practice_steps", "after_practice_steps",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("bold_voices_plays", "bold_voices_plays",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    # A coach's own model readings (0409): their voice, under the coach
    # agreement; they go with the coach. coach_id, and the 0410 listener and
    # rater ids and the 0411 coach ids below, hold the signed-in user's id
    # (request.user_id), never an owner principal's: they are addressed by
    # the `user` locator. Under `principal` they matched nothing and outlived
    # a deleted account (found 2026-10-06 while building 0432).
    PurgeDependency("coach_readings", "coach_readings", "coach_id",
                    "user", "delete", "derived_feedback", 35),
    # Phase 4 and 5 (0410). The share of a moment and the measure's pair
    # are about the speaker's Take: they go with it. A set is the listener's
    # Take's; the answers and the votes are the rater's own words about
    # someone else's clip: they go with the rater.
    PurgeDependency("voice_album_shares", "voice_album_shares",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("delayed_measure_pairs", "delayed_measure_pairs",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("lend_your_ear_sets", "lend_your_ear_sets",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("lend_your_ear_answers", "lend_your_ear_answers",
                    "listener_user_id", "user", "delete", "derived_feedback", 35),
    # The clip's soft-label counts (0442, V4 brief 1.7): a derived row per
    # clip, rebuilt from confidence_labels, with no words and no user id; it
    # goes with the clip, before the labels it was built from.
    PurgeDependency("clip_answer_counts", "clip_answer_counts",
                    "snippet_id", "snippet", "delete", "derived_feedback", 35),
    PurgeDependency("delayed_measure_votes", "delayed_measure_votes",
                    "rater_id", "user", "delete", "derived_feedback", 35),
    # Communities (0432, N52.4). A share is the speaker's consent about one
    # Take: it goes with the Take, and with its owner (a share whose Take is
    # already gone). An answer is the listener's own words: it goes with the
    # listener, like the 0410 answers; a community answer is also about the
    # speaker's Take, so it goes with that Take too, as the label it wrote
    # goes with the snippet. A membership is the member's. A private
    # community, its name and its pass-code digest are its creator's: it
    # goes with them, after their own shares and memberships (order 60);
    # its cascade then withdraws other speakers' shares to it, the safe
    # direction (less shared, never more). The user_id columns are user
    # ids, so they are addressed by the `user` locator.
    PurgeDependency("take_shares", "take_shares",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("take_shares_by_owner", "take_shares",
                    "owner_user_id", "user", "delete", "derived_feedback", 59),
    PurgeDependency("community_answers", "community_answers",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("community_answers_by_listener", "community_answers",
                    "listener_user_id", "user", "delete", "derived_feedback", 35),
    # A speaker's answer on an imported corpus clip (N119): the listener's
    # own words, so it goes with the listener; it is also about the import's
    # clip, so it goes with that import (a training import is a Take row).
    PurgeDependency("import_clip_answers", "import_clip_answers",
                    "import_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("import_clip_answers_by_listener", "import_clip_answers",
                    "listener_user_id", "user", "delete", "derived_feedback", 35),
    PurgeDependency("community_members", "community_members",
                    "user_id", "user", "delete", "database_row", 35),
    PurgeDependency("communities_created", "communities",
                    "created_by", "user", "delete", "database_row", 60),
    # When the walk last showed a speaker a coach item (0439, D-FW-5): about
    # one of their Takes; it goes with the Take, and with the speaker.
    PurgeDependency("coach_feedback_seen", "coach_feedback_seen",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("coach_feedback_seen_by_owner", "coach_feedback_seen",
                    "owner_user_id", "user", "delete", "derived_feedback", 59),
    # The signed line last shown per bank (0438, D-FW-3): indexes into the
    # signed bank, about one speaker; it goes with the account.
    PurgeDependency("line_bank_memory", "line_bank_memory",
                    "user_id", "user", "delete", "database_row", 35),
    # A served Take's coverage and lane outcomes (0437, D-ML-5): counts,
    # Slide indexes and type names about one Take; it goes with the Take.
    PurgeDependency("take_feedback_coverage", "take_feedback_coverage",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    # The coach panel's learning additions (0411). The preference, the
    # audit and the block pick are about one speaker's Take (they go with
    # it) AND are one coach's own words (they go with the coach too). The
    # exposure record is the coach's alone.
    PurgeDependency("coach_exercise_preference", "coach_exercise_preference",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("coach_exercise_preference_by_coach", "coach_exercise_preference",
                    "coach_id", "user", "delete", "derived_feedback", 35),
    PurgeDependency("error_presence_audit", "error_presence_audit",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("error_presence_audit_by_coach", "error_presence_audit",
                    "coach_id", "user", "delete", "derived_feedback", 35),
    PurgeDependency("coach_block_pick", "coach_block_pick",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("coach_block_pick_by_coach", "coach_block_pick",
                    "coach_id", "user", "delete", "derived_feedback", 35),
    PurgeDependency("coach_clip_exposures", "coach_clip_exposures",
                    "coach_id", "user", "delete", "derived_feedback", 35),
    # The (draft, final) pairs a coach's answer about one speaker's moment
    # made (0402). The words are about that passage: they go with the Take.
    # Pairs from the exercise library (no take) are about the library.
    # The coach's one word for a speaker's Take (0403): about that Take, it
    # goes with it.
    # The founder's golden judgement names a speaker's moment (0404): it
    # goes with the moment, like a coach's blind label does.
    # A release names whose passages it carries (0405): the row goes with the
    # person, and the weekly refresh voids the release for the object sweep.
    PurgeDependency("pair_release_owners", "pair_release_owners",
                    "owner_principal_id", "principal", "delete",
                    "derived_feedback", 35),
    PurgeDependency("golden_judgements", "golden_judgements", "snippet_id",
                    "snippet", "delete", "derived_feedback", 35),
    # A text golden moment (0406) keeps the speaker's passage with the
    # judgement, so it goes with the person; the evaluation then refuses
    # the changed set until the founder re-seals it.
    PurgeDependency("golden_judgements_by_owner", "golden_judgements",
                    "owner_principal_id", "principal", "delete",
                    "derived_feedback", 35),
    # A fine-tune run names whose passages it learned from (0406): the row
    # goes with the person, and the weekly sweep deletes the provider's
    # files for a run with a withdrawn owner.
    PurgeDependency("fine_tune_run_owners", "fine_tune_run_owners",
                    "owner_principal_id", "principal", "delete",
                    "derived_feedback", 35),
    PurgeDependency("coach_take_words", "coach_take_words",
                    "take_session_id", "take", "delete", "derived_feedback", 58),
    # A coach asked to listen to a moment again (0444): about the speaker's
    # Take, so it goes with the Take; the coach_id is the coach's user id,
    # so it goes with the coach too.
    PurgeDependency("coach_listen_again_requests", "coach_listen_again_requests",
                    "take_session_id", "take", "delete", "derived_feedback", 58),
    PurgeDependency("coach_listen_again_requests_by_coach", "coach_listen_again_requests",
                    "coach_id", "user", "delete", "derived_feedback", 35),
    # A coach's diagnosis of a moment (0445): about the speaker's Take, so it
    # goes with the Take; the coach_id is the coach's user id, so with the
    # coach too. The coach-named errors it may point at are library content
    # that other coaches' diagnoses share, so the row stays; only who named
    # it first (named_by, the coach's user id) is cleared with the coach.
    PurgeDependency("coach_moment_diagnoses", "coach_moment_diagnoses",
                    "take_session_id", "take", "delete", "derived_feedback", 58),
    PurgeDependency("coach_moment_diagnoses_by_coach", "coach_moment_diagnoses",
                    "coach_id", "user", "delete", "derived_feedback", 35),
    PurgeDependency("coach_named_errors_named_by", "coach_named_errors",
                    "named_by", "user", "delete", "database_row", 36,
                    clears_selector=True),
    PurgeDependency("feedback_pairs_by_take", "feedback_pairs",
                    "take_session_id", "take", "delete", "derived_feedback", 58),
    # A pattern the coach named on the moment itself rather than on a
    # practice row (0402): same judgement about that recording, same fate.
    PurgeDependency("coach_moment_error_events_by_take",
                    "coach_moment_error_event", "take_session_id",
                    "take", "delete", "derived_feedback", 58),
    # The frozen 80/20 exercise choice per (Take, moment), migration 0372.
    # Product state about one speaker's Take, not evidence: it goes with it.
    PurgeDependency("practice_exercise_assignment",
                    "confident_voice_exercise_assignments", "take_session_id",
                    "take", "delete", "derived_feedback", 60),
    PurgeDependency("practice", "confident_voice_practice", "id", "practice",
                    "delete", "derived_feedback", 60),
    # V4 B1.4 (0450): a practise try's fast read and its times. It goes with
    # the try (and its FK cascades with it as the backstop).
    PurgeDependency("v4_practice_reads", "v4_practice_reads", "attempt_id",
                    "practice_attempt", "delete", "derived_feedback", 59),
    PurgeDependency("practice_attempt", "confident_voice_practice_attempt",
                    "id", "practice_attempt", "delete", "derived_feedback", 60),
    # Where a practice recording lives in the bucket. `delete`, not `retain`
    # like its sibling processing_audio_objects: the row has an ON DELETE
    # CASCADE to confident_voice_practice_attempt, so declaring it retained
    # would be a claim the schema silently overrules at order 60. Ordered just
    # ahead of that family so the explicit delete is the mechanism and the
    # cascade is only the backstop. The BYTES are erased separately and first
    # — resolve_targets runs every storage target before any dependency row.
    PurgeDependency("practice_object_metadata", "processing_practice_objects",
                    "acquisition_principal_id", "principal", "delete",
                    "database_row", 55),
    PurgeDependency("user_audits", "user_audits", "user_id", "user", "delete",
                    "database_row", 60),
    PurgeDependency("uploaded_files", "user_uploaded_files", "user_id", "user",
                    "delete", "database_row", 60),
    PurgeDependency("product_discoveries", "user_product_discoveries", "user_id",
                    "user", "delete", "database_row", 60),
    PurgeDependency("coaching_sessions", "coaching_sessions", "user_id", "user",
                    "delete", "database_row", 65),
    PurgeDependency("coaching_attempts", "coaching_attempts", "user_id", "user",
                    "delete", "database_row", 65),
    # N12, "keep an empty receipt": the take session, its recording attempt,
    # the take and its transitions are pointed at ON DELETE RESTRICT by the
    # permanent record, so they stay as identifiers and times and everything
    # said is erased (migration 0379, tombstone_phase1_purge_lineage_v1).
    PurgeDependency("v2_sessions", "v2_sessions", "owner_principal_id",
                    "principal", "tombstone", "database_row", 200,
                    "deletion_evidence"),
    PurgeDependency("legacy_attempts", "recording_attempts", "owner_principal_id",
                    "principal", "tombstone", "database_row", 200,
                    "deletion_evidence"),
    PurgeDependency("canonical_takes", "takes", "owner_principal_id",
                    "principal", "tombstone", "database_row", 200,
                    "deletion_evidence"),
    PurgeDependency("canonical_transition_events_review",
                    "processing_transition_events", "owner_principal_id",
                    "principal", "tombstone", "database_row", 200,
                    "deletion_evidence"),
    PurgeDependency("rejected_takes", "rejected_takes", "owner_principal_id",
                    "principal", "delete", "database_row", 80),
    # Founder 2026-09-25 (decisions log N9): a TOMBSTONE, not a delete.
    # Every accepted recording attempt is retained as evidence
    # (recording_boundary) and points at its project ON DELETE RESTRICT, so
    # deleting the row was refused for anyone who had recorded a take and no
    # erasure could finish (tests/test_take_purge_postgres.py). The row's user
    # content — name, setup, deck link — is wiped; the bare row (id, owner,
    # dates) is kept under the deletion-evidence rule.
    PurgeDependency("projects", "projects", "owner_principal_id", "principal",
                    "tombstone", "database_row", 90, "deletion_evidence"),

    # Canonical intake coordinates are minimal immutable deletion evidence;
    # the bytes themselves are a separate storage target and are erased first.
    PurgeDependency("audio_metadata", "processing_audio_objects",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "deletion_evidence"),
    PurgeDependency("audio_deletion_evidence",
                    "processing_audio_object_deletion_events",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "deletion_evidence"),
    PurgeDependency("recording_boundary", "processing_recording_attempts",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "deletion_evidence"),

    # Minimal proof is retained only under an active exact retention rule.
    PurgeDependency("authorization_receipts", "processing_authorization_receipts",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "authorization_evidence"),
    # A choice changed after accepting (0361) qualifies the receipt it names,
    # so it is kept as the same evidence, under the same rule, as the receipt:
    # proof of what the person agreed to and later withdrew.
    PurgeDependency("consent_choice_events", "processing_consent_choice_events",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "authorization_evidence"),
    # An objection to the coach's blind check (0454, Privacy 3.4): it stops
    # the sampling of this person's clips, and with the account erased there
    # is nothing left to sample, so it goes with the person.
    PurgeDependency("blind_check_objections", "blind_check_objections",
                    "acquisition_principal_id", "principal", "delete",
                    "database_row", 100),
    PurgeDependency("authorization_snapshots", "processing_authorization_snapshots",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "authorization_evidence"),
    PurgeDependency("service_blocks", "processing_service_blocks",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "deletion_evidence"),
    PurgeDependency("provider_permits", "processing_provider_permits",
                    "acquisition_principal_id", "principal", "retain",
                    "provider_operation", 200, "processor_evidence"),
    PurgeDependency("ai_exposures", "ai_transparency_exposures",
                    "acquisition_principal_id", "principal", "retain",
                    "database_row", 200, "transparency_evidence"),
    PurgeDependency("legacy_terms", "user_consents", "user_id", "user",
                    "retain", "database_row", 200, "authorization_evidence"),
    PurgeDependency("legacy_terms_events", "user_consent_events", "user_id",
                    "user", "retain", "database_row", 200,
                    "authorization_evidence"),
    PurgeDependency("owner_identity", "owner_principals", "id", "principal",
                    "retain", "database_row", 200, "deletion_evidence"),
    # Rings (0394): the person's ring, attributes (region, plan, language,
    # role, bucket), their answers to announcements, and the append-only
    # history of their ring. Personal, not evidence: all deleted. The service
    # key holds DELETE on exactly these three tables for this path.
    PurgeDependency("principal_ring", "principal_rings", "principal_id",
                    "principal", "delete", "database_row", 80),
    PurgeDependency("principal_ring_history", "principal_ring_changes",
                    "principal_id", "principal", "delete", "database_row", 80),
    PurgeDependency("ring_announcement_decisions",
                    "ring_announcement_decisions", "principal_id",
                    "principal", "delete", "database_row", 80),
    PurgeDependency("owner_claim_source", "owner_claim_events",
                    "source_owner_principal_id", "principal", "retain",
                    "database_row", 200, "deletion_evidence"),
    PurgeDependency("owner_claim_target", "owner_claim_events",
                    "target_owner_principal_id", "principal", "retain",
                    "database_row", 200, "deletion_evidence"),

    # Legacy product tables (retention schedule v1.4). Each is a record of
    # the speaker's own use of the product: what was shown, their own
    # answers, a coach's or an operator's work on their sessions, or a
    # judgement about their own recording. Deleted with the account (or with
    # the project where a column names it: data_purge_project_scope) once
    # product-records-v1 is active; until then a matching row stops the
    # erasure for review, exactly as before.
    #
    # Six tables here predate migrations/ (no CREATE in this repository; see
    # tests/test_purge_registry_selectors_exist.py LEGACY_TABLES). v1.4
    # decides the five product tables among them too, but the purge deletes
    # nothing whose production shape this repository cannot show: they stay
    # external_review until one read-only check and a reviewed change say so.
    # The sixth, few_shot_retrievals, is job evidence: kept, only counted.
    PurgeDependency("v1_sessions_review", "recording_sessions", "user_id",
                    "user", "external_review", "database_row", 300),
    _product_record("moment_unlocks_review", "moment_unlocks", "user_id",
                    "user", "database_row"),
    _product_record("student_profile_review", "student_profile", "user_id",
                    "user", "database_row"),
    _product_record("student_overrides_review", "v2_student_overrides",
                    "user_id", "user", "database_row"),
    _product_record("student_memory_review", "v2_student_coaching_memory",
                    "user_id", "user", "database_row"),
    _product_record("student_post_questions_review",
                    "v2_student_post_recording_questions", "user_id", "user",
                    "database_row"),
    _product_record("admin_session_override_review", "admin_session_overrides",
                    "user_id", "user", "database_row"),
    _product_record("admin_student_draft_review", "admin_student_send_drafts",
                    "user_id", "user", "coach_packet"),
    _product_record("admin_annotation_review", "admin_annotation_events",
                    "user_id", "user", "coach_packet"),
    _product_record("content_exposure_review", "content_exposures", "user_id",
                    "user", "derived_feedback"),
    # Which examples served one of the speaker's requests: operational
    # evidence of how the feedback was made, kept 12 months (v1.4). A kept
    # row is only counted, never touched, so its pre-migrations shape needs
    # no check before the rule acts.
    _job_evidence("few_shot_review", "few_shot_retrievals", "user_id",
                  "user", "dataset_lineage"),
    _product_record("dimension_evaluation_review", "dimension_evaluations",
                    "user_id", "user", "dataset_lineage"),
    _product_record("intervention_arm_review", "intervention_arms", "user_id",
                    "user", "dataset_lineage"),
    _product_record("confidence_labels_review", "confidence_labels",
                    "snippet_id", "snippet", "dataset_lineage"),
    _product_record("confidence_rereview", "confidence_rereview_queue",
                    "owner_user_id", "user", "coach_packet"),
    _product_record("label_revision_review", "label_revision", "snippet_id",
                    "snippet", "dataset_lineage"),
    _product_record("intervention_decisions_review", "intervention_decisions",
                    "arc_id", "project", "derived_feedback"),
    PurgeDependency("performance_scores_review", "performance_scores",
                    "recording_id", "recording", "external_review",
                    "derived_feedback", 300),
    PurgeDependency("pre_answers_review", "pre_recording_answers",
                    "recording_session_id", "take", "external_review",
                    "database_row", 300),
    PurgeDependency("post_answers_review", "post_recording_answers",
                    "session_id", "take", "external_review",
                    "database_row", 300),
    _product_record("session_commands_review", "session_command_options",
                    "session_id", "take", "database_row"),
    # After the take session's wipe (200): v2_sessions points at a report ON
    # DELETE SET NULL, and the wipe has already emptied that pointer.
    _product_record("v2_reports_review", "v2_reports", "session_v2_id", "take",
                    "database_row"),
    _product_record("admin_annotation_log_review", "admin_annotations_log",
                    "user_id", "user", "dataset_lineage"),
    # Not decided by v1.4 (proposed to the founder): a reference video made
    # for this speaker may since have become library content (is_universal),
    # and its stored file has no storage target in this purge.
    PurgeDependency("admin_uploaded_reference_review",
                    "admin_uploaded_reference_videos", "user_id", "user",
                    "external_review", "dataset_lineage", 300),
    _job_evidence("copilot_upload_jobs_review",
                  "copilot_reference_upload_jobs", "student_user_id", "user",
                  "processing_queue"),
    _product_record("arc_deliveries_review", "arc_batch_deliveries", "user_id",
                    "user", "database_row"),
    # Not decided by v1.4 (proposed to the founder): a purchase is a
    # financial record, which v1.3's financial-evidence-v1 keeps five years.
    PurgeDependency("arc_purchases_review", "arc_purchases", "user_id", "user",
                    "external_review", "database_row", 300),
    PurgeDependency("student_tasks_review", "tasks", "user_id", "user",
                    "external_review", "database_row", 300),
    _product_record("coaching_directives_review", "coaching_directives_queue",
                    "user_id", "user", "database_row"),
    _product_record("coach_ai_review", "coach_ai_conversations", "user_id",
                    "user", "database_row"),
    _product_record("admin_archive_review", "admin_copilot_queue_archives",
                    "user_id", "user", "database_row"),
    PurgeDependency("token_ledger_review", "token_ledger", "user_id", "user",
                    "retain", "database_row", 300, "financial_evidence"),
    PurgeDependency("llm_usage_review", "llm_usage", "user_id", "user",
                    "retain", "database_row", 300, "financial_evidence"),

    # The Life Panel: the person's own use of it, so product records (v1.4),
    # deleted with the account once product-records-v1 is active, in the
    # order its own hard delete uses (services/life_store.py _DELETE_ORDER:
    # leaves first, consent last, "the record that the rest was ever allowed
    # to exist"). No foreign key joins these tables; the order is the Life
    # Panel's, kept so a partial failure never strands a child row. Until the
    # rule is active, a matching row stops the erasure as before.
    _product_record("life_consent_review", "life_consent", "user_id", "user",
                    "database_row", 299),
    _product_record("life_setup_review", "life_setup", "user_id", "user",
                    "database_row", 291),
    _product_record("life_notes_review", "life_notes", "user_id", "user",
                    "database_row", 289),
    _product_record("life_cases_review", "life_cases", "user_id", "user",
                    "database_row", 284),
    _product_record("life_items_review", "life_items", "user_id", "user",
                    "database_row", 283),
    _product_record("life_strategy_review", "life_strategy", "user_id",
                    "user", "database_row", 288),
    _product_record("life_proposals_review", "life_proposals", "user_id",
                    "user", "database_row", 282),
    _product_record("life_applications_review", "life_applications",
                    "user_id", "user", "database_row", 281),
    _product_record("life_days_review", "life_days", "user_id", "user",
                    "database_row", 285),
    _product_record("life_weeks_review", "life_weeks", "user_id", "user",
                    "database_row", 286),
    _product_record("life_period_reviews_review", "life_period_reviews",
                    "user_id", "user", "database_row", 287),
    _product_record("life_setup_documents_review", "life_setup_documents",
                    "user_id", "user", "database_row", 290),
    _product_record("life_push_subscriptions_review",
                    "life_push_subscriptions", "user_id", "user",
                    "database_row", 292),
    _product_record("life_reminder_settings_review", "life_reminder_settings",
                    "user_id", "user", "database_row", 293),
    _product_record("life_reminder_log_review", "life_reminder_log",
                    "user_id", "user", "database_row", 294),
    _product_record("life_user_copy_review", "life_user_copy", "user_id",
                    "user", "database_row", 295),

    # MLC-2 is dark, but any lineage already attached to this principal must
    # enter its separately reviewed exceptional-purge traversal.
    PurgeDependency("ml_speaker_binding", "ml_speaker_principals",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("ml_purge", "ml_purge_requests",
                    "acquisition_principal_id", "principal", "external_review",
                    "model_lineage", 300),
    PurgeDependency("v3_shadow", "take_feedback_policy_v3_shadow_frames",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    # V4 B1.2 (0448): a Take's random moments. Derived from the frame, no
    # words, nothing trained on them: they go with the Take, while the
    # frame itself waits on its review.
    PurgeDependency("v4_random_moments", "v4_random_moments",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    # V4 B1.3 (0449): the machine's willfidence reads, per moment and per
    # Take. Derived, internal, nothing trained on them: they go with the Take.
    PurgeDependency("v4_willfidence_reads", "v4_willfidence_reads",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("v4_willfidence_takes", "v4_willfidence_takes",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    # V4 B1.5 (0451): the moment-to-paragraph map and each moment's outcome.
    # Derived, internal: they go with the Take (an outcome also goes with
    # the next Take it was measured against).
    PurgeDependency("v4_moment_paragraphs", "v4_moment_paragraphs",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("v4_pick_outcomes", "v4_pick_outcomes",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("v4_pick_outcomes_next", "v4_pick_outcomes",
                    "next_take_session_id", "take", "delete", "derived_feedback", 59),
    # V4 B1.6 (0452): V4's dark picks per block and per Take. Derived,
    # internal: they go with the Take.
    PurgeDependency("v4_picks", "v4_picks",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    PurgeDependency("v4_pick_takes", "v4_pick_takes",
                    "take_session_id", "take", "delete", "derived_feedback", 59),
    # V4 B1.8/B1.9 (0453): a blind sheet goes with the Take it asks about
    # and with the rater who answered it (their own answers).
    PurgeDependency("v4_moment_pick_sheets", "v4_moment_pick_sheets",
                    "take_session_id", "take", "delete", "derived_feedback", 58),
    PurgeDependency("v4_moment_pick_sheets_by_rater", "v4_moment_pick_sheets",
                    "rater_id", "user", "delete", "derived_feedback", 58),
    PurgeDependency("v4_surer_sheets", "v4_surer_sheets",
                    "take_session_id", "take", "delete", "derived_feedback", 58),
    PurgeDependency("v4_surer_sheets_by_rater", "v4_surer_sheets",
                    "rater_id", "user", "delete", "derived_feedback", 58),
    PurgeDependency("v3_detector_reconciliation",
                    "take_feedback_detector_reconciliation",
                    "take_session_id", "take", "external_review",
                    "dataset_lineage", 300),

    # Canonical feedback/learning ledgers are append-only by design. Their
    # subject paths are fully classified here, but they enter the separately
    # reviewed exceptional-purge traversal instead of ordinary DELETE calls.
    PurgeDependency("canonical_transcript_versions", "transcript_versions",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_slides", "slides", "owner_principal_id",
                    "principal", "tombstone", "derived_feedback", 200,
                    "deletion_evidence"),
    PurgeDependency("canonical_paragraphs", "paragraphs",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_acoustics", "acoustic_feature_snapshots",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_candidate_sets", "candidate_sets",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_machine_predictions", "machine_predictions",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_generation_runs", "generation_runs",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_processing_stage_runs", "processing_stage_runs",
                    "owner_principal_id", "principal", "tombstone",
                    "derived_feedback", 200, "deletion_evidence"),
    PurgeDependency("canonical_split_assignments", "dataset_split_assignments",
                    "owner_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("canonical_release_items", "dataset_release_items",
                    "owner_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("canonical_dataset_exclusions", "dataset_exclusions",
                    "owner_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("learning_surface_presentations",
                    "learning_surface_presentations", "owner_principal_id",
                    "principal", "external_review", "dataset_lineage", 300),
    PurgeDependency("learning_surface_exposure_receipts",
                    "learning_surface_exposure_receipts", "owner_principal_id",
                    "principal", "external_review", "dataset_lineage", 300),
    PurgeDependency("ml_canonical_events", "ml_canonical_events",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("ml_object_artifacts", "ml_object_artifacts",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("ml_evidence_spans", "ml_evidence_spans",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    # The record of a person's yes and no to training (founder 2026-09-26:
    # N10 counsel answer 9, N11 answer 1) is kept after an account erasure
    # as consent evidence, under the signed `consent_evidence` rule
    # (retention schedule v1.1). Until that rule is seeded the erasure still
    # stops for review (RETENTION_RULE_UNRESOLVED), as it did before.
    PurgeDependency("ml_consent_events", "ml_consent_events",
                    "acquisition_principal_id", "principal", "retain",
                    "dataset_lineage", 300, "consent_evidence"),
    PurgeDependency("ml_consent_snapshots", "ml_consent_snapshots",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    # Training copies (P3 0375, P4 0376). Account erasure always deletes them
    # (C3): their audio first, as storage targets (_corpus_targets), then the
    # rows here. Keeping them through a PROJECT delete for someone with an
    # active training yes (`retain_while_training_consented`) arrives with the
    # project-scoped purge; every purge that exists today is principal-wide.
    PurgeDependency("training_corpus_items", "training_corpus_items",
                    "acquisition_principal_id", "principal", "delete",
                    "dataset_lineage", 57),
    PurgeDependency("ml_product_actions", "ml_product_actions",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("ml_candidate_sets", "ml_candidate_sets",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("ml_confidence_producer_receipts",
                    "ml_confidence_producer_receipts",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_authorization_checks",
                    "exercise_authorization_checks",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_learning_profiles", "learning_profiles",
                    "speaker_id", "speaker", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_audio_lineages", "exercise_audio_lineages",
                    "id", "exercise_audio_lineage", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_blind_packets", "exercise_blind_packets",
                    "id", "exercise_blind_packet", "external_review",
                    "coach_packet", 300),
    PurgeDependency("exercise_blind_packet_events",
                    "exercise_blind_packet_events", "blind_packet_id",
                    "exercise_blind_packet", "external_review",
                    "coach_packet", 300),
    # M3-3 dark frames carry direct, RPC-derived acquisition ownership. They
    # are inventoried even though serving/learning is disabled. Matching rows
    # block purge completion pending the separate canonical retention review.
    # Observations/history (including exclusion IDs) cannot cross principals;
    # the deferred finalizer enforces this. Shared profile identity is already
    # inventoried above by speaker. Any future cross-principal feature reuse
    # needs explicit authorization AND a new dependency traversal before use.
    PurgeDependency("exercise_profile_observations", "learning_profile_observations",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_feature_snapshots", "exercise_selection_feature_snapshots",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_candidate_sets", "exercise_candidate_sets",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_candidates", "exercise_candidates",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_assignments", "exercise_assignments",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_randomization", "exercise_randomization_assignments",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_requests", "exercise_requests",
                    "acquisition_principal_id", "principal", "external_review",
                    "coach_packet", 300),
    # N1 pattern results and frozen companion inventories are exact-clip ML
    # provenance. They remain non-serving/non-dataset, but any matching row
    # must block ordinary deletion until its canonical purge path is reviewed.
    PurgeDependency("exercise_n1_source_patterns",
                    "exercise_n1_source_pattern_results",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_n1_pattern_snapshots",
                    "exercise_n1_pattern_snapshots",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_n1_pattern_candidates",
                    "exercise_n1_pattern_candidates",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),

    # Restored MLC-3 P1/P2 and RPQ ledgers are synthetic and non-serving, but
    # they still contain exact subject/audio provenance.  Every acquisition-
    # owned row therefore fails closed through the canonical purge review.
    PurgeDependency("exercise_practice_sessions", "exercise_practice_sessions",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_practice_upload_recoveries",
                    "exercise_practice_upload_recoveries",
                    "acquisition_principal_id", "principal", "external_review",
                    "storage_object", 300),
    PurgeDependency("exercise_practice_attempts", "exercise_practice_attempts",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_practice_measurements",
                    "exercise_practice_measurement_revisions",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_practice_validity",
                    "exercise_practice_validity_assessments",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_practice_selections",
                    "exercise_practice_selection_revisions",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_practice_events", "exercise_practice_events",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_service_offers", "exercise_service_offers",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_service_offer_candidates",
                    "exercise_service_offer_candidates",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_service_offer_events",
                    "exercise_service_offer_events",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_pair_revisions", "exercise_pair_revisions",
                    "acquisition_principal_id", "principal", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("exercise_pair_assignments", "exercise_pair_assignments",
                    "acquisition_principal_id", "principal", "external_review",
                    "coach_packet", 300),
    PurgeDependency("exercise_pair_assignment_reviewers",
                    "exercise_pair_assignments", "reviewer_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("exercise_pair_judgments", "exercise_pair_judgments",
                    "acquisition_principal_id", "principal", "external_review",
                    "coach_packet", 300),
    PurgeDependency("exercise_pair_judgment_reviewers",
                    "exercise_pair_judgments", "reviewer_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("exercise_reviewer_context",
                    "exercise_reviewer_context_events", "reviewer_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_requests", "exercise_service_requests",
                    "acquisition_principal_id", "principal", "external_review",
                    "coach_packet", 300),
    PurgeDependency("exercise_authoring_drafts", "exercise_authoring_drafts",
                    "acquisition_principal_id", "principal", "external_review",
                    "coach_packet", 300),
    PurgeDependency("exercise_authoring_draft_authors",
                    "exercise_authoring_drafts", "author_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("feedback_v3_memberships", "feedback_v3_memberships",
                    "acquisition_principal_id", "principal", "external_review",
                    "derived_feedback", 300),
    PurgeDependency("feedback_v3_membership_items",
                    "feedback_v3_membership_items", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_v3_owner_responses",
                    "feedback_v3_owner_responses", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_v3_service_render_receipts",
                    "feedback_v3_service_render_receipts",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_v3_service_response_bindings",
                    "feedback_v3_service_response_bindings",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("confident_moment_bundle_attachments",
                    "confident_moment_bundle_attachments",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("confident_moment_owner_decision_bindings",
                    "confident_moment_owner_decision_bindings",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("root_phrase_coverage_frames",
                    "root_phrase_coverage_frames", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("root_phrase_coverage_items",
                    "root_phrase_coverage_items", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_language_revision_deliveries",
                    "feedback_language_revision_deliveries",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_language_delivery_recipients",
                    "feedback_language_revision_deliveries",
                    "recipient_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_language_delivery_reviewers",
                    "feedback_language_revision_deliveries",
                    "reviewer_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_revision_subjects", "feedback_revisions",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("feedback_revision_reviewers", "feedback_revisions",
                    "rater_id", "principal", "external_review",
                    "derived_feedback", 300),
    # rater_id is mixed. A coach row names the coach's owner principal (the
    # entry above); an owner row names the speaker's USER id
    # (record_root_phrase_skip_v1: a "no helper words" skip, its
    # acquisition_principal_id NULL), which neither entry above reaches.
    # N12 (founder 2026-10-08, Q3/Q4 YES: "empty receipt"): an owner row is
    # kept as an empty receipt, its payload erased by the lineage wipe as a
    # child of its evidence span (the guard 0448 gives the table lets that
    # one UPDATE through). Every row counted here hangs off its speaker's own
    # Take's span, inside the wipe's scope; one that did not would be
    # counted by the wipe as not blank (0448) and fail the target, never
    # pass as retained. Coach rows still stop the inventory (entries above).
    PurgeDependency("feedback_revision_owner_raters", "feedback_revisions",
                    "rater_id", "user", "tombstone", "derived_feedback", 200,
                    "deletion_evidence"),
    PurgeDependency("confident_moment_bundle_projections",
                    "confident_moment_bundle_projections",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("confident_moment_bundle_projection_items",
                    "confident_moment_bundle_projection_items",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("ideal_text_user_edit_cas_operations",
                    "ideal_text_user_edit_cas_operations",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("confident_moment_bundle_text_update_bindings",
                    "confident_moment_bundle_text_update_bindings",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("confident_moment_text_update_capabilities",
                    "confident_moment_text_update_capabilities",
                    "acquisition_principal_id", "principal",
                    "external_review", "derived_feedback", 300),
    PurgeDependency("confident_moment_coach_authorability_inventories",
                    "confident_moment_coach_authorability_inventories",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("confident_moment_coach_authorability_items",
                    "confident_moment_coach_authorability_items",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("confident_moment_blind_assignment_bindings",
                    "confident_moment_blind_assignment_bindings",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("confident_moment_coach_wording_subjects",
                    "confident_moment_coach_wording_authority_bindings",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("confident_moment_coach_wording_reviewers",
                    "confident_moment_coach_wording_authority_bindings",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    # The delivery jobs, their events and claims are job evidence (v1.4):
    # kept 12 months, only counted, never touched. The bundle lineage they
    # deliver stays external_review above.
    _job_evidence("feedback_language_delivery_materialization_jobs",
                  "feedback_language_delivery_materialization_jobs",
                  "acquisition_principal_id", "principal",
                  "processing_queue"),
    _job_evidence("feedback_language_delivery_job_events",
                  "feedback_language_delivery_materialization_job_events",
                  "job_id", "delivery_job", "processing_queue"),
    _job_evidence("feedback_language_delivery_job_claim_attempts",
                  "feedback_language_delivery_job_claim_attempts",
                  "job_id", "delivery_job", "processing_queue"),
    _job_evidence("feedback_language_delivery_job_claim_heads",
                  "feedback_language_delivery_job_claim_heads",
                  "job_id", "delivery_job", "processing_queue"),
    _job_evidence("feedback_language_delivery_job_due_heads",
                  "feedback_language_delivery_job_due_heads",
                  "job_id", "delivery_job", "processing_queue"),
    PurgeDependency("exercise_service_acquisition_receipts",
                    "exercise_service_acquisition_receipts",
                    "acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("exercise_practice_transcription_runs",
                    "exercise_practice_transcription_runs",
                    "acquisition_principal_id", "principal",
                    "external_review", "provider_artifact", 300),
    PurgeDependency("mlc3_service_principal_allowlist_subjects",
                    "mlc3_service_principal_allowlist",
                    "acquisition_principal_id", "principal",
                    "external_review", "authorization_receipt", 300),
    PurgeDependency("mlc3_service_principal_allowlist_approvers",
                    "mlc3_service_principal_allowlist",
                    "approved_by_principal_id", "principal",
                    "external_review", "authorization_receipt", 300),
    # D4 rollout access and speaker-routing provenance. Global rollout/risk
    # configuration is classified separately below; these rows are bound to
    # one exact acquisition principal and must participate in purge review.
    PurgeDependency("mlc3_service_cohort_members",
                    "mlc3_service_cohort_members",
                    "acquisition_principal_id", "principal",
                    "external_review", "authorization_receipt", 300),
    PurgeDependency("mlc3_service_enrollment_revisions",
                    "mlc3_service_enrollment_revisions",
                    "acquisition_principal_id", "principal",
                    "external_review", "authorization_receipt", 300),
    PurgeDependency("mlc3_service_access_events",
                    "mlc3_service_access_events",
                    "acquisition_principal_id", "principal",
                    "external_review", "authorization_receipt", 300),
    PurgeDependency("mlc3_speaker_acquisition_revisions",
                    "mlc3_speaker_acquisition_revisions",
                    "acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("mlc3_self_speaker_assertions",
                    "mlc3_self_speaker_assertions",
                    "acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("mlc3_target_speaker_bindings",
                    "mlc3_target_speaker_bindings",
                    "acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("mlc3_comparison_speaker_eligibility_revisions",
                    "mlc3_comparison_speaker_eligibility_revisions",
                    "acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("exercise_service_confidence_assignments",
                    "exercise_service_confidence_assignments",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_confidence_assignment_reviewers",
                    "exercise_service_confidence_assignments",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_confidence_render_receipts",
                    "exercise_service_confidence_render_receipts",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_confidence_render_reviewers",
                    "exercise_service_confidence_render_receipts",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_confidence_judgments",
                    "exercise_service_confidence_judgments",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_confidence_judgment_reviewers",
                    "exercise_service_confidence_judgments",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_blind_review_sets",
                    "exercise_service_blind_review_sets",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_blind_review_set_reviewers",
                    "exercise_service_blind_review_sets",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_blind_reveal_grants",
                    "exercise_service_blind_reveal_grants",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_blind_reveal_grant_reviewers",
                    "exercise_service_blind_reveal_grants",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_blind_reveal_accesses",
                    "exercise_service_blind_reveal_accesses",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("exercise_service_blind_reveal_access_reviewers",
                    "exercise_service_blind_reveal_accesses",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    # D3 coach-guidance records remain product evidence, not labels. They are
    # still subject-linked and therefore block ordinary purge completion until
    # the reviewed adapter resolves or invalidates their exact lineage.
    PurgeDependency("coach_guidance_review_frames",
                    "coach_guidance_review_frames", "acquisition_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_review_frame_items",
                    "coach_guidance_review_frame_items", "acquisition_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_review_batches",
                    "coach_guidance_review_batches", "acquisition_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_reveal_grants",
                    "coach_guidance_reveal_grants", "acquisition_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_reveal_grant_judgments",
                    "coach_guidance_reveal_grant_judgments",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_reveal_accesses",
                    "coach_guidance_reveal_accesses",
                    "acquisition_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_media_bindings",
                    "coach_guidance_media_bindings", "acquisition_principal_id",
                    "principal", "external_review", "storage_object", 300),
    PurgeDependency("coach_guidance_upload_permits",
                    "coach_guidance_upload_permits", "acquisition_principal_id",
                    "principal", "external_review", "storage_object", 300),
    PurgeDependency("coach_guidance_upload_recoveries",
                    "coach_guidance_upload_recoveries",
                    "acquisition_principal_id", "principal", "external_review",
                    "storage_object", 300),
    PurgeDependency("coach_guidance_upload_events",
                    "coach_guidance_upload_events", "acquisition_principal_id",
                    "principal", "external_review", "storage_object", 300),
    PurgeDependency("coach_guidance_media_validity_events",
                    "coach_guidance_media_validity_events",
                    "acquisition_principal_id", "principal",
                    "external_review", "storage_object", 300),
    PurgeDependency("coach_guidance_independent_media_reviews",
                    "coach_guidance_independent_media_reviews",
                    "acquisition_principal_id", "principal",
                    "external_review", "storage_object", 300),
    PurgeDependency("coach_guidance_independent_media_reviewers",
                    "coach_guidance_independent_media_reviews",
                    "reviewer_principal_id", "principal",
                    "external_review", "coach_packet", 300),
    PurgeDependency("coach_guidance_media_source_dependencies",
                    "coach_guidance_media_bindings",
                    "source_acquisition_principal_id", "principal",
                    "external_review", "storage_object", 300),
    PurgeDependency("coach_guidance_attachments",
                    "coach_guidance_attachments", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("coach_guidance_attachment_versions",
                    "coach_guidance_attachment_versions",
                    "acquisition_principal_id", "principal", "external_review",
                    "derived_feedback", 300),
    PurgeDependency("coach_guidance_lifecycle_events",
                    "coach_guidance_lifecycle_events", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("coach_guidance_publications",
                    "coach_guidance_publications",
                    "source_acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("coach_guidance_publication_invalidations",
                    "coach_guidance_publication_invalidations",
                    "source_acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    # D5 inline authoring remains product-only, but every row is tied to the
    # exact acquisition principal and must participate in deletion traversal.
    PurgeDependency("coach_inline_source_roles",
                    "coach_inline_source_roles", "acquisition_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_inline_source_role_reviewers",
                    "coach_inline_source_roles", "reviewer_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_inline_exercise_drafts",
                    "coach_inline_exercise_drafts", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("coach_inline_exercise_draft_authors",
                    "coach_inline_exercise_drafts", "author_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("coach_inline_context_assessments",
                    "coach_inline_context_assessments",
                    "acquisition_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_inline_context_assessment_reviewers",
                    "coach_inline_context_assessments", "reviewer_principal_id",
                    "principal", "external_review", "coach_packet", 300),
    PurgeDependency("coach_inline_exercise_eligibility_reviews",
                    "coach_inline_exercise_eligibility_reviews",
                    "acquisition_principal_id", "principal",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("root_phrase_content_versions",
                    "root_phrase_content_versions", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("root_phrase_semantic_input_snapshots",
                    "root_phrase_semantic_input_snapshots",
                    "acquisition_principal_id", "principal", "external_review",
                    "derived_feedback", 300),
    PurgeDependency("root_phrase_semantic_results",
                    "root_phrase_semantic_results", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("root_phrase_owner_alignment_actions",
                    "root_phrase_owner_alignment_actions",
                    "acquisition_principal_id", "principal", "external_review",
                    "derived_feedback", 300),
    PurgeDependency("root_phrase_qualification_revisions",
                    "root_phrase_qualification_revisions",
                    "acquisition_principal_id", "principal", "external_review",
                    "derived_feedback", 300),
    PurgeDependency("root_phrase_product_actions",
                    "root_phrase_product_actions", "acquisition_principal_id",
                    "principal", "external_review", "derived_feedback", 300),
    PurgeDependency("root_phrase_block_heads", "root_phrase_block_heads",
                    "acquisition_principal_id", "principal", "external_review",
                    "derived_feedback", 300),

    # Historical corpora and review stores are frozen or mixed-purpose. They
    # are named explicitly so catalog audit is complete, while their matches
    # block until a dedicated retention/purge decision exists.
    PurgeDependency("legacy_acoustic_labels", "acoustic_labels",
                    "recording_id", "recording", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("legacy_recording_review_annotations",
                    "recording_review_annotations", "session_id", "take",
                    "external_review", "dataset_lineage", 300),
    PurgeDependency("legacy_recording_reviews", "recording_reviews",
                    "session_id", "take", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("legacy_reflection_clips", "reflection_clips", "user_id",
                    "user", "external_review", "dataset_lineage", 300),
    PurgeDependency("legacy_shadow_predictions", "shadow_predictions",
                    "session_id", "take", "external_review",
                    "dataset_lineage", 300),
    PurgeDependency("legacy_snippet_labels", "snippet_labels", "snippet_id",
                    "snippet", "external_review", "dataset_lineage", 300),
    PurgeDependency("legacy_strong_sides", "strong_sides_library", "user_id",
                    "user", "external_review", "dataset_lineage", 300),
    PurgeDependency("legacy_training_labels", "training_labels", "session_id",
                    "take", "external_review", "dataset_lineage", 300),

    # Legacy practice/game state is ordinary user-owned product data where the
    # physical schema exposes an exact account coordinate.
    PurgeDependency("legacy_game_saves", "game_saves", "user_id", "user",
                    "delete", "database_row", 70),
    PurgeDependency("legacy_focus_questions", "v2_focus_questions", "user_id",
                    "user", "delete", "database_row", 70),
    PurgeDependency("legacy_focus_tasks", "v2_focus_tasks", "user_id", "user",
                    "delete", "database_row", 70),
    PurgeDependency("legacy_warm_up_tasks", "v2_warm_up_tasks", "user_id",
                    "user", "delete", "database_row", 70),
)


# Relations used by runtime code but not owned by the student/acquisition
# principal being purged. Keeping them here makes the source audit explicit.
NON_SUBJECT_RELATIONS: frozenset[str] = frozenset({
    # The licensed corpus (0410): clips licensed from elsewhere, not about
    # any speaker; the live view of shares reads tables purged on their own.
    "corpus_clips", "shared_clips_live",
    # The communities' live view (0432): no row of its own; its rows are
    # take_shares, communities and snippets, each purged on its own.
    "community_clips_live",
    # The corpus's speaker splits (0433, N56.4): a digest of a licensed
    # corpus speaker's key and its learn/test side. No user id, no name, no
    # recording; the import sessions it groups are purged on their own.
    "corpus_speaker_splits",
    # The founder's corpus processing basis and what was permitted under it
    # (0435, N58): the basis row, each import's registration by the coach
    # import route, and the import's provider permits and their events. No
    # principal, no user id, no content; the import sessions they name are
    # corpus audio, not an account's, and are purged on their own.
    "corpus_processing_bases", "corpus_import_registrations",
    "corpus_provider_permits", "corpus_provider_operations",
    "pilot_allowlist",
    "admin_users", "coach_users", "admin_annotation_export_runs",
    "admin_notifications", "arc_invite_codes", "casual_voice_benchmarks",
    "chat_question_pool", "coach_video_assets",
    "dad_jokes", "diagnostic_exercise",
    # Its version rows (0399): the coach's texts, the AI draft and the video's
    # transcript, product vocabulary like the row they mirror. Coach content,
    # never a speaker's recording.
    "diagnostic_exercise_version",
    # The speaking error LIBRARY — names and written definitions of speech
    # patterns, beside diagnostic_exercise for the same reason: it is product
    # vocabulary, not anybody's recording. A row never says that a pattern
    # occurred in a particular take, so there is nothing here to purge when a
    # person asks to be deleted.
    "speaking_error",
    # The catalogue of signed lines (0401): one sentence per pattern, written
    # by the founder or a coach. Copy, never a speaker's words or recording;
    # nothing here names a person.
    "feedback_catalogue",
    # Will's questions as the founder changed them (0488, N83): copy, one row
    # per question, no row names a person.
    "will_question_bank",
    # A dataset release manifest: counts, rules and a checksum, no subject
    # column (its items are the subject rows, classified above).
    "dataset_releases",
    # The ledger's weekly snapshots hold counts about the machine (0404).
    "ledger_snapshots",
    # A pair release's manifest and hashes (0405); whose passages it holds is
    # pair_release_owners, a dependency below, and the refresh voids the
    # release itself when an owner withdraws.
    "pair_releases",
    # The checks of a release's file and manifest (0430, F-8): hashes, sizes
    # and verdicts keyed by the release, never a person.
    "pair_release_verifications",
    # The research role, like admin_users and coach_users (0404).
    "research_users",
    # A surface's sealed golden set: a count and a hash (0404).
    "golden_sets",
    # Door 3 and 4 ledgers (0406): a run's file hashes, job and candidate
    # ids; a report about a model; a promotion's history. Whose passages a
    # run learned from is fine_tune_run_owners, a dependency above.
    "fine_tune_runs", "evaluation_reports", "model_promotions",
    # The view over fine_tune_runs and its owners that the withdrawal sweep
    # reads (0406): no row of its own.
    "fine_tune_runs_with_withdrawn_owner",
    # The view of the training yes in force now (0405), which the weekly
    # refresh, the release-time decision and the promotion's freshness check
    # read (PLF-P5, DOOR-4-WITHDRAWN): no row of its own; its rows are
    # ml_consent_events, classified with the account.
    "training_consent_active_grants",
    "model_training_runs", "post_recording_questions",
    "pre_recording_questions", "professional_notes_specific_questions",
    "reference_distribution", "runtime_config", "slide_ab_verdicts",
    "tasks_pool", "v2_metric_definitions", "v2_metric_questions",
    "v2_universal_questions",
    "ceo_admin_view_state", "ceo_analysis_runs", "ceo_artifact_comments",
    "ceo_artifact_revisions", "ceo_artifacts", "ceo_bugs", "ceo_features",
    "ceo_projects", "ceo_reevaluation_requests", "ceo_source_snapshots",
    "ceo_tasks", "ceo_timeline_events", "dev_bugs", "dev_tasks",
    "data_purge_requests", "data_purge_targets", "data_purge_events",
    # A project deletion REQUEST (0364) is the deletion's own paperwork, like
    # data_purge_requests beside it: it names what to delete and is never the
    # content being deleted.
    "project_deletion_requests",
    # An account deletion REQUEST with its seven-day window (0422), the same
    # paperwork for a whole account: ids, times, a state and the evidence
    # hash of the purge that finished it.
    "account_deletion_requests",
    # The scheduled clean-up's own paperwork (0423), like the purge's above:
    # a run's counts and times, and the ids of the objects a live run claimed
    # with how each ended. No column names a person; what a run deleted is
    # recorded where every deletion is (processing_audio_object_deletion_
    # events, data_purge_requests).
    "retention_cleaner_runs", "retention_cleaner_audio_claims",
    "data_rights_requests", "data_retention_rules",
    "processing_policy_versions", "processing_policy_purposes",
    "processing_purpose_registry", "processing_legal_artifacts",
    # MLC-2 consent POLICIES and their approvals (0302, 0373): the wording a
    # yes was given against and who approved it. No speaker's data; the
    # per-person yes and no live in ml_consent_events.
    "ml_consent_policies", "ml_product_legal_approvals",
    # The public Journal (marketing posts written by WillpowerLab) and the
    # Stripe webhook's idempotency ledger (a checkout session id and a time,
    # no user). Neither has a column naming a person; both were listed under a
    # `user_id` that no migration creates (2026-09-26).
    "journal_post", "journal_community_post", "stripe_checkout_credit_grants",
    "processing_authorization_receipt_purposes",
    "exercise_need_contracts", "exercise_media_objects",
    "exercise_definitions", "exercise_versions",
    "exercise_catalog_snapshots", "exercise_catalog_snapshot_items",
    "exercise_media_availability_checks",
    "exercise_n1_version_compatibility_profiles",
    "mlc3_service_cohort_sets", "mlc3_service_activation_risk_decisions",
    "mlc3_service_rollout_revisions", "mlc3_service_backpressure_events",
    "feedback_language_delivery_scan_runs",
    "feedback_language_delivery_stalled_scan_halt_receipts",
    "data_purge_inventory_manifests", "processing_provider_deletion_contracts",
    "processing_provider_deletion_contract_events", "detector_version",
    # Rings (0394): which ring gets a feature, the default ring, the
    # founder-held announcement copy, and the append-only history of those
    # three. Rollout configuration; no row names a person. A person's own
    # ring row, decisions and history are `delete` dependencies above.
    "feature_rings", "ring_settings", "ring_announcements",
    "feature_ring_changes", "ring_setting_changes",
})

# Child relations whose reviewed foreign key deletes with an allowlisted
# parent. They are not queried independently by the resolver, but they remain
# explicit so the dependency audit cannot mistake them for global data.
CASCADE_RELATIONS: frozenset[str] = frozenset({
    "coaching_attempt_annotations", "journal_post_image",
    # A chat's messages: with their chat (chat_demo_threads) or their
    # author's membership (chat_members).
    "chat_messages",
    # A report in a chat (N466): with either member's row (chat_members).
    "chat_reports",
})

# Child relations the lineage tombstone empties through their parent
# (tombstone_phase1_purge_lineage_v1, migration a_take_keeps_an_empty_receipt:
# `feedback_candidates` follows `candidate_sets`, its `rank_evidence` and
# `generated_output` erased). Read at runtime since F1 Repair Plan Phase 4,
# where an accepted rewrite takes its words from the candidate that served
# it; no resolver step of its own, like CASCADE_RELATIONS.
TOMBSTONE_CHILD_RELATIONS: frozenset[str] = frozenset({
    "feedback_candidates",
})

# Runtime-selected relation names that a literal-only source scan cannot see.
# Tests bind these values to the defining modules so a new dynamic path fails
# closed until the registry is deliberately updated.
DYNAMIC_RUNTIME_RELATIONS: frozenset[str] = frozenset({
    "charisma_snippets", "snippets", "student_profile",
    "user_sniper_profile", "v2_student_details", "token_ledger", "llm_usage",
    "life_consent", "life_setup", "life_notes", "life_cases", "life_items",
    "life_strategy", "life_proposals", "life_applications", "life_days",
    "life_weeks", "life_period_reviews", "life_setup_documents",
    "life_push_subscriptions", "life_reminder_settings", "life_reminder_log",
    "life_user_copy", "life_goals", "life_goal_versions", "life_goal_asks",
    "your_why", "your_why_versions", "strengths", "strength_notes", "talk_dates",
    "walk_quotes", "walk_quote_settings",
    "dev_bugs", "dev_tasks", "account_security_events",
    # The scheduled clean-up (services/retention_cleaner.py) removes rows
    # from the relations its reviewed lists name: the four logs, the
    # voice-measurement stores and, once their five years end, the financial
    # records (token_ledger and llm_usage, above; N50 P7). life_reminder_log
    # is above too. dev_bugs is the founder's own bug list and is not the
    # clean-up's (N50 C4 B).
    "processing_jobs", "admin_annotations_log",
    "mlc3_service_backpressure_events", "dimension_evaluations",
    "session_sniper_metrics", "arc_part_acoustics", "user_acoustic_baseline",
})


def classified_relations() -> frozenset[str]:
    return (
        frozenset(item.relation for item in DEPENDENCIES)
        | NON_SUBJECT_RELATIONS
        | CASCADE_RELATIONS
        | TOMBSTONE_CHILD_RELATIONS
    )


def dependency_manifest_sha256() -> str:
    payload = [asdict(item) for item in DEPENDENCIES]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def dependency_by_code(code: str) -> PurgeDependency | None:
    return next((item for item in DEPENDENCIES if item.code == code), None)

#: Relations kept as an empty receipt by tombstone_phase1_purge_lineage_v1
#: (migration 0379, founder N12). The only other tombstone is the project row.
LINEAGE_TOMBSTONES: frozenset[str] = frozenset({
    "v2_sessions", "recording_attempts", "takes",
    "processing_transition_events", "transcript_versions", "slides",
    "paragraphs", "evidence_spans", "acoustic_feature_snapshots",
    "candidate_sets", "machine_predictions", "generation_runs",
    "processing_stage_runs", "feedback_revisions",
})
