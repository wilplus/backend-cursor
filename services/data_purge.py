"""Durable, fail-closed Phase-1 data-purge orchestration.

The worker freezes an attributable subject graph and a complete target
manifest before deleting anything. Unknown relations, legacy storage without
exact byte lineage, missing retention rules, missing provider contracts, and
shared objects stop the run before the first destructive call.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from services.data_purge_registry import (
    DEPENDENCIES, LINEAGE_TOMBSTONES,
    PurgeDependency,
    before_its_rule,
    classified_relations,
    dependency_by_code,
    dependency_manifest_sha256,
)
from services.lab_audio_storage import (
    delete_verified_lab_audio_object,
    verify_lab_audio_object_absent,
)
from services.provider_deletion import resolve_provider_operation

logger = logging.getLogger(__name__)


def _audio_object_target(row, attempt_recording, deleted_audio_ids, canonical_recordings, canonical_coordinates):
    canonical_recordings.add(attempt_recording.get(str(row.get("recording_attempt_id")), ""))
    provider = str(row.get("storage_provider") or "")
    bucket = str(row.get("bucket") or "")
    key = str(row.get("object_key") or "")
    canonical_coordinates.add((provider, bucket, key))
    already_purged = row.get("deleted_at") is not None or str(row.get("id") or "") in deleted_audio_ids
    return PurgeTarget(
        "r2_object" if provider == "r2" else "supabase_object",
        f"audio-object:{row.get('id')}",
        0 if already_purged else 1, {
            "provider": provider, "bucket": bucket, "key": key,
            "sha256": str(row.get("exact_bytes_sha256") or ""),
            "source_relation": "processing_audio_objects",
            "source_id": str(row.get("id") or ""),
            "already_purged": already_purged,
        })


def _orphan_target(row, canonical_coordinates):
    provider = str(row.get("storage_provider") or "")
    bucket = str(row.get("bucket") or "")
    key = str(row.get("object_key") or "")
    status = str(row.get("status") or "")
    if status == "referenced":
        return _referenced_orphan(row, (provider, bucket, key), canonical_coordinates)
    already_purged = status == "deleted"
    return PurgeTarget(
        "r2_object" if provider == "r2" else "supabase_object",
        f"orphan-object:{row.get('id')}",
        0 if already_purged else 1, {
            "provider": provider, "bucket": bucket, "key": key,
            "sha256": str(row.get("exact_bytes_sha256") or ""),
            "source_relation": "processing_orphan_objects",
            "source_id": str(row.get("id") or ""),
            "already_purged": already_purged,
        })


def _referenced_orphan(row, coordinates, canonical_coordinates):
    if coordinates in canonical_coordinates:
        return None
    return PurgeTarget(
        "unknown", f"orphan-object:{row.get('id')}", 1,
        {"reason_code": "REFERENCED_ORPHAN_LINEAGE_MISSING"},
    )


_GRAPH_KEYS = (
    "principal_ids", "user_ids", "project_ids", "take_ids",
    "recording_ids", "snippet_ids", "permit_ids", "job_ids",
    "speaker_ids", "practice_ids", "practice_attempt_ids",
    "exercise_audio_lineage_ids", "exercise_blind_packet_ids",
    "delivery_job_ids", "unresolved_legacy_take_ids",
)


def _graph_from_manifest(manifest) -> SubjectGraph:
    raw_graph = manifest.get("subject_graph") or {}
    return SubjectGraph(**{
        key: tuple(str(item) for item in raw_graph.get(key, []))
        for key in _GRAPH_KEYS
    })


def _pending(targets, matches):
    return [row for row in targets if row.get("state") == "pending" and matches(row)]


def _delete_order(row) -> int:
    return int((row.get("metadata") or {}).get("delete_order") or 0)


def _select_subject(query, selector, values):
    if not selector or not values:
        return query
    if len(values) == 1:
        return query.eq(selector, values[0])
    return query.in_(selector, list(values))


def _legacy_audio_targets(graph, canonical_recordings):
    legacy = set(graph.recording_ids) - {value for value in canonical_recordings if value}
    return [PurgeTarget(
        "unknown", f"legacy-audio:{recording_id}", 1,
        {"reason_code": "EXACT_AUDIO_OBJECT_LINEAGE_MISSING"},
    ) for recording_id in sorted(legacy)]

RESOLVER_VERSION = "phase1-purge-resolver-v4"
# N729 adds exactly one subject table and four dependency selectors. Only
# these exact predecessor/successor contracts can share a frozen inventory.
# The successor is the live registry, including the AI page tables, the
# speaker's normal (N780), the cause picker's stored suggestion (N781)
# and the tremble support (N782).
_REAL_TAKE_REVIEW_CONTRACTS = {
    "account": (
        "81f8f9407f68e12dadc6aa491666f58a37f1f70fe02bc89c5403731f161e37e6",
        "185a897412382bdffa43a40b090228a231bd047dca05c67d4dfb5ac634801909",
    ),
    "project": (
        "1880f99ec6fc023a6f491dea5f240094575bda03fd25dd1f493ba5db52a57f8e",
        "6c4ff4dfe3ae9aa2e7f85f4877779180755cf502e4a71e84c788113a67cf7b4c",
    ),
}
#: The hash that was current after the review table and before the AI page
#: tables. A purge already frozen on it can finish; a new seal on it cannot.
_AI_PAGE_LABEL_SEALS = {
    "account": "069c77414945be8a68b709a2e0a1c74f0f1979b54ba2d4867cef39ff0298b823",
    "project": "63b13e15f70897ce7d45ddc13001ed5eaf8f8937d753742b59a94ce753cfb93d",
}
#: The hash that was current after the AI page tables and before the speaker's
#: normal. A purge already frozen on it can finish; a new seal on it cannot.
_SPEAKER_NORMAL_SEALS = {
    "account": "8db07e805ebb325262434857d2d0867c72761990cd2b86a3f6c6163364b8ff95",
    "project": "acbc078d17ef592674196a3f4fdb6cdff0428991f0e60abbbe3d1cd1beb7897b",
}
#: The hash that was current after the speaker's normal and before the cause
#: picker. A purge already frozen on it can finish; a new seal on it cannot.
_CAUSE_PICK_SEALS = {
    "account": "e36c70cdcb9b746b7e96ec900ba40cce0efe1d641208c4938c1f9a95895c2192",
    "project": "a16c8086fc5e3d6564e7c0fecb693ee1fd4e4aa142ea00083a17b8145a80c541",
}
#: The hash that was current after the cause picker and before the tremble
#: support. A purge already frozen on it can finish; a new seal on it cannot.
_LADDER_SEALS = {
    "account": "e61d3b9c5f0dab8ea225a39a8e15b92aea4157972f6b1563ef4d35374bc4dbfc",
    "project": "9344fb2b4de078bc9d4bd1ccc99e7e800f033aee4d7d53c3803541d8770b76cb",
}
_LABELS_RELATION = "ai_page_labels"
_MOMENTS_RELATION = "ai_page_moments"
_CAUSE_RELATION = "ai_page_cause_picks"
_LADDER_RELATIONS = ("tremble_ladder_rows", "tremble_drafts", "tremble_writer_accepts")
_REVIEW_RELATION = "real_take_reviews"
_VOICE_RELATION = "take_voice_contributions"
_SPOTS_RELATION = "take_spot_lists"
_STEADY_RELATION = "take_steady_picks"
_SPEAKER_NORMAL_RELATIONS = (_VOICE_RELATION, _SPOTS_RELATION, _STEADY_RELATION)


def legacy_additions(scope: str, frozen_hash: str, current_hash: str) -> tuple[str, ...] | None:
    """Relations added since a frozen seal, or None when that seal cannot finish."""
    contract = _REAL_TAKE_REVIEW_CONTRACTS.get(scope)
    brought_forward = (*_SPEAKER_NORMAL_RELATIONS, _CAUSE_RELATION, *_LADDER_RELATIONS)
    if contract == (frozen_hash, current_hash):
        return (_MOMENTS_RELATION, _LABELS_RELATION, _REVIEW_RELATION, *brought_forward)
    if frozen_hash and (frozen_hash, current_hash) == (
        _AI_PAGE_LABEL_SEALS.get(scope), current_hash,
    ):
        return (_MOMENTS_RELATION, _LABELS_RELATION, *brought_forward)
    if frozen_hash and (frozen_hash, current_hash) == (
        _SPEAKER_NORMAL_SEALS.get(scope), current_hash,
    ):
        return brought_forward
    if frozen_hash and (frozen_hash, current_hash) == (
        _CAUSE_PICK_SEALS.get(scope), current_hash,
    ):
        return (_CAUSE_RELATION, *_LADDER_RELATIONS)
    if frozen_hash and (frozen_hash, current_hash) == (
        _LADDER_SEALS.get(scope), current_hash,
    ):
        return _LADDER_RELATIONS
    return None

#: The target kinds `freeze_phase1_purge_inventory_v4` accepts; it files any
#: other kind as `unknown`, which stops the whole erasure (0362).
FREEZE_TARGET_KINDS = frozenset({
    "database_row", "r2_object", "supabase_object", "transcript",
    "derived_feedback", "processing_queue", "provider_operation",
    "coach_packet", "cache", "dataset_lineage", "model_lineage",
})
_MISSING_RELATION_CODES = {"42P01", "PGRST205"}


def _one(value: Any) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0]
    return None


def _sha(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _error_code(error: BaseException) -> str:
    code = str(getattr(error, "code", "") or "")
    return code or type(error).__name__


def _missing_relation(error: BaseException) -> bool:
    return _error_code(error) in _MISSING_RELATION_CODES


@dataclass(frozen=True)
class SubjectGraph:
    principal_ids: tuple[str, ...]
    user_ids: tuple[str, ...] = ()
    project_ids: tuple[str, ...] = ()
    take_ids: tuple[str, ...] = ()
    recording_ids: tuple[str, ...] = ()
    snippet_ids: tuple[str, ...] = ()
    permit_ids: tuple[str, ...] = ()
    job_ids: tuple[str, ...] = ()
    speaker_ids: tuple[str, ...] = ()
    practice_ids: tuple[str, ...] = ()
    practice_attempt_ids: tuple[str, ...] = ()
    exercise_audio_lineage_ids: tuple[str, ...] = ()
    exercise_blind_packet_ids: tuple[str, ...] = ()
    delivery_job_ids: tuple[str, ...] = ()
    unresolved_legacy_take_ids: tuple[str, ...] = ()

    def values(self, locator_kind: str) -> tuple[str, ...]:
        return {
            "principal": self.principal_ids,
            "user": self.user_ids,
            "project": self.project_ids,
            "take": self.take_ids,
            "recording": self.recording_ids,
            "snippet": self.snippet_ids,
            "permit": self.permit_ids,
            "job": self.job_ids,
            "speaker": self.speaker_ids,
            "practice": self.practice_ids,
            "practice_attempt": self.practice_attempt_ids,
            "exercise_audio_lineage": self.exercise_audio_lineage_ids,
            "exercise_blind_packet": self.exercise_blind_packet_ids,
            "delivery_job": self.delivery_job_ids,
        }.get(locator_kind, ())

    def payload(self) -> dict[str, list[str]]:
        return {
            key: list(getattr(self, key))
            for key in (
                "principal_ids", "user_ids", "project_ids", "take_ids",
                "recording_ids", "snippet_ids", "permit_ids", "job_ids",
                "speaker_ids", "practice_ids", "practice_attempt_ids",
                "exercise_audio_lineage_ids", "exercise_blind_packet_ids",
                "delivery_job_ids",
                "unresolved_legacy_take_ids",
            )
        }


@dataclass(frozen=True)
class PurgeTarget:
    target_kind: str
    target_ref: str
    initial_match_count: int
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        return {
            "target_kind": self.target_kind,
            "target_ref": self.target_ref,
            "initial_match_count": self.initial_match_count,
            "metadata": dict(self.metadata),
        }


def _absence_proofs(added: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """The proof each newly listed relation must pass before an old seal finishes."""
    checks = (
        (_REVIEW_RELATION, "prove_real_take_reviews_absent_v1", "PURGE_REAL_TAKE_REVIEW_SCOPE_NOT_EMPTY"),
        (_LABELS_RELATION, "prove_ai_page_labels_absent_v1", "PURGE_AI_PAGE_LABEL_SCOPE_NOT_EMPTY"),
        (_MOMENTS_RELATION, "prove_ai_page_moments_absent_v1", "PURGE_AI_PAGE_MOMENT_SCOPE_NOT_EMPTY"),
        (_VOICE_RELATION, "prove_take_voice_contributions_absent_v1", "PURGE_TAKE_VOICE_CONTRIBUTION_SCOPE_NOT_EMPTY"),
        (_SPOTS_RELATION, "prove_take_spot_lists_absent_v1", "PURGE_TAKE_SPOT_LIST_SCOPE_NOT_EMPTY"),
        (_STEADY_RELATION, "prove_take_steady_picks_absent_v1", "PURGE_TAKE_STEADY_PICK_SCOPE_NOT_EMPTY"),
        (_CAUSE_RELATION, "prove_ai_page_cause_picks_absent_v1", "PURGE_CAUSE_PICK_SCOPE_NOT_EMPTY"),
    )
    due = [(rpc, error) for relation, rpc, error in checks if relation in added]
    if any(relation in added for relation in _LADDER_RELATIONS):
        due.append(("prove_tremble_support_absent_v1", "PURGE_TREMBLE_SUPPORT_SCOPE_NOT_EMPTY"))
    return tuple(due)


def _legacy_catalog_matches(manifest, catalog, candidates, added) -> bool:
    if (not isinstance(candidates, list) or manifest.get("catalog_unknown_relations") != []
            or any(candidates.count(relation) != 1 for relation in added)):
        return False
    audited = hashlib.sha256("\n".join(candidates).encode()).hexdigest()
    legacy = "\n".join(name for name in candidates if name not in added).encode()
    return (audited == catalog.get("catalog_sha256")
            and hashlib.sha256(legacy).hexdigest() == manifest.get("catalog_sha256"))


def _activated_contracts(contracts: list, events: list) -> list:
    latest: dict[str, dict] = {}
    for event in sorted(
        events, key=lambda row: int(row.get("event_sequence") or 0),
    ):
        latest[str(event.get("contract_id") or "")] = event
    return [
        row for row in contracts
        if (latest.get(str(row.get("id"))) or {}).get("event_kind")
        == "activated"
    ]


class DataPurgeOrchestrator:
    """Inventory, preflight, resolve, and verify one purge request."""

    def __init__(self, database: Any) -> None:
        self.database = database
        self.client = database.client
        # Active rows of each v1.4 rule_code, read once per inventory.
        self._rulings: dict[str, list[dict]] = {}

    def _request(self, purge_request_id: str) -> dict:
        row = _one(
            self.client.table("data_purge_requests")
            .select("id,acquisition_principal_id,trigger_kind,state")
            .eq("id", purge_request_id).limit(1).execute().data
        )
        if not row:
            raise ValueError("PURGE_REQUEST_NOT_FOUND")
        return row

    def _rows(
        self,
        relation: str,
        columns: str,
        *,
        selector: str | None = None,
        values: Sequence[str] = (),
        existing_relations: frozenset[str] | None = None,
    ) -> list[dict]:
        if existing_relations is not None and relation not in existing_relations:
            return []
        # A missing subject coordinate means "no rows", never "remove the
        # filter". Treating an empty IN-list as an unfiltered query would leak
        # another subject's rows into the frozen graph.
        if selector is not None and not values:
            return []
        return self._paged_rows(relation, columns, selector, values)

    def _paged_rows(self, relation, columns, selector, values) -> list[dict]:
        output: list[dict] = []
        offset = 0
        page_size = 500
        while True:
            page = self._row_page(relation, columns, selector, values, offset, page_size)
            if page is None:
                return []
            output.extend(page)
            if len(page) < page_size:
                return output
            offset += page_size

    def _row_page(self, relation, columns, selector, values, offset, page_size):
        query = self.client.table(relation).select(columns)
        query = _select_subject(query, selector, values)
        try:
            result = query.range(offset, offset + page_size - 1).execute()
        except Exception as error:
            if _missing_relation(error):
                return None
            raise RuntimeError(
                f"UNRESOLVED_DEPENDENCY:{relation}:{_error_code(error)}"
            ) from error
        return [row for row in (result.data or []) if isinstance(row, dict)]

    def _catalog(self) -> dict:
        result = self.client.rpc("audit_phase1_purge_catalog_v1", {
            "p_allowlisted_relations": sorted(classified_relations()),
        }).execute()
        row = _one(result.data)
        if not row or not str(row.get("catalog_sha256") or ""):
            raise RuntimeError("PURGE_CATALOG_AUDIT_FAILED")
        return row

    @staticmethod
    def _ids(rows: Iterable[Mapping[str, Any]], key: str) -> set[str]:
        return {
            str(row[key]) for row in rows
            if row.get(key) not in (None, "")
        }

    def build_subject_graph(
        self, principal_id: str, _existing_relations: frozenset[str],
    ) -> SubjectGraph:
        # The whole graph comes from SQL (0362). The freeze recomputes it and
        # requires an identical one, so a key added here and not there made
        # every account deletion fail PURGE_SUBJECT_GRAPH_MISMATCH.
        result = self.client.rpc("resolve_phase1_purge_subject_graph_v3", {
            "p_acquisition_principal_id": principal_id,
        }).execute()
        payload = _one(result.data)
        if not payload:
            raise RuntimeError("PURGE_SUBJECT_GRAPH_RESOLUTION_FAILED")
        keys: tuple[str, ...] = (
            "principal_ids", "user_ids", "project_ids", "take_ids",
            "recording_ids", "snippet_ids", "permit_ids", "job_ids",
            "speaker_ids", "practice_ids", "practice_attempt_ids",
            "exercise_audio_lineage_ids", "exercise_blind_packet_ids",
            "delivery_job_ids",
            "unresolved_legacy_take_ids",
        )
        if any(not isinstance(payload.get(key), list) for key in keys):
            raise RuntimeError("PURGE_SUBJECT_GRAPH_INVALID")
        graph = SubjectGraph(**{
            key: tuple(str(item) for item in payload[key]) for key in keys
        })
        if principal_id not in graph.principal_ids:
            raise RuntimeError("PURGE_SUBJECT_GRAPH_PRINCIPAL_MISMATCH")
        return graph

    def _retention_rule(
        self, category: str, existing_relations: frozenset[str],
    ) -> dict | None:
        rows = self._rows(
            "data_retention_rules", "id,rule_code,evidence_category,active",
            selector="evidence_category", values=(category,),
            existing_relations=existing_relations,
        )
        return next((row for row in rows if row.get("active") is True), None)

    def _ruling_rule(
        self, dependency: PurgeDependency, existing_relations: frozenset[str],
    ) -> dict | None:
        """The ACTIVE signed row that decides a ruled dependency (retention
        schedule v1.4): its rule_code AND its evidence category, or None."""
        code = str(dependency.ruled_by or "")
        if not code:
            return None
        if code not in self._rulings:
            rows = self._rows(
                "data_retention_rules", "id,rule_code,evidence_category,active",
                selector="rule_code", values=(code,),
                existing_relations=existing_relations,
            )
            self._rulings[code] = [
                row for row in rows
                if row.get("active") is True and row.get("rule_code") == code
            ]
        return next((
            row for row in self._rulings[code]
            if row.get("evidence_category") == dependency.retention_category
        ), None)

    def _decided(
        self, dependency: PurgeDependency, existing_relations: frozenset[str],
    ) -> tuple[PurgeDependency, dict | None]:
        """What a dependency does in THIS inventory, and the rule behind it.

        A ruled dependency acts on its disposition only while its v1.4 rule
        is active. Until the founder runs the v1.4 script it is exactly the
        registry entry it was before v1.4 (`before_its_rule`): an
        `external_review` row still stops the erasure, a job row is still
        deleted. Every other dependency is unchanged and has no ruling."""
        if not dependency.ruled_by:
            return dependency, None
        rule = self._ruling_rule(dependency, existing_relations)
        if rule is None:
            return before_its_rule(dependency), None
        return dependency, rule

    def _active_provider_contract(
        self, provider: str, operation_kind: str,
        existing_relations: frozenset[str],
    ) -> dict | None:
        contracts = self._rows(
            "processing_provider_deletion_contracts", "*", selector="provider",
            values=(provider,), existing_relations=existing_relations,
        )
        contracts = [
            row for row in contracts
            if str(row.get("operation_kind") or "") == operation_kind
        ]
        if not contracts:
            return None
        ids = tuple(sorted(self._ids(contracts, "id")))
        events = self._rows(
            "processing_provider_deletion_contract_events",
            "contract_id,event_kind,occurred_at,event_sequence",
            selector="contract_id",
            values=ids, existing_relations=existing_relations,
        )
        active = _activated_contracts(contracts, events)
        if len(active) != 1:
            return None
        return active[0]

    def _dependency_target(
        self,
        dependency: PurgeDependency,
        graph: SubjectGraph,
        existing_relations: frozenset[str],
    ) -> PurgeTarget | None:
        if dependency.relation not in existing_relations:
            return None
        dependency, ruling = self._decided(dependency, existing_relations)
        values = graph.values(dependency.locator_kind)
        count = self._count(dependency, values, existing_relations)
        metadata: dict[str, Any] = {
            "dependency_code": dependency.code,
            "relation": dependency.relation,
            "selector_column": dependency.selector_column,
            "locator_kind": dependency.locator_kind,
            "locator_values": list(values),
            "disposition": dependency.disposition,
            "delete_order": dependency.delete_order,
        }
        blocked = self._held_dependency(dependency, ruling, count, metadata, existing_relations)
        if blocked is not None:
            return blocked
        kind = dependency.target_kind
        if kind not in FREEZE_TARGET_KINDS:
            metadata["registry_target_kind"] = kind
            kind = "database_row"
        return PurgeTarget(
            kind, f"dependency:{dependency.code}", count, metadata,
        )

    def _held_dependency(
        self, dependency: PurgeDependency, ruling, count: int,
        metadata: dict, existing_relations: frozenset[str],
    ) -> PurgeTarget | None:
        if count and dependency.disposition == "external_review":
            return PurgeTarget(
                "unknown", f"dependency:{dependency.code}", count,
                {**metadata, "reason_code": "EXPLICIT_RESOLVER_REQUIRED"},
            )
        if count and dependency.disposition in ("retain", "tombstone"):
            category = str(dependency.retention_category or "")
            rule = ruling or self._retention_rule(category, existing_relations)
            if not rule:
                return PurgeTarget(
                    "unknown", f"dependency:{dependency.code}", count,
                    {**metadata, "reason_code": "RETENTION_RULE_UNRESOLVED"},
                )
            metadata["retention_rule_id"] = str(rule["id"])
        elif count and ruling is not None:
            metadata["retention_rule_id"] = str(ruling["id"])
        return None

    def _count(
        self,
        dependency: PurgeDependency,
        values: Sequence[str],
        existing_relations: frozenset[str] | None = None,
    ) -> int:
        """One subject's rows in one registry relation.

        Read as before where service_role may read. Where it may not — 0327
        revoked it from the coaching-bundle tables — the read failed and filed
        the dependency as unknown, which stops the whole erasure; those are
        counted in SQL as the function's owner instead (0362). Any other
        failure still raises, and still fails closed.
        """
        if not values:
            return 0
        try:
            return len(self._rows(
                dependency.relation, dependency.selector_column,
                selector=dependency.selector_column, values=values,
                existing_relations=existing_relations,
            ))
        except RuntimeError as error:
            if not str(error).startswith("UNRESOLVED_DEPENDENCY:"):
                raise
        result = self.client.rpc("count_phase1_purge_dependency_rows_v1", {
            "p_relation": dependency.relation,
            "p_selector_column": dependency.selector_column,
            "p_values": list(values),
        }).execute()
        count = result.data
        if isinstance(count, list):
            count = count[0] if count else None
        if isinstance(count, dict):
            count = next(iter(count.values()), None)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise RuntimeError(f"PURGE_COUNT_INVALID:{dependency.relation}")
        return count

    def _practice_targets(
        self,
        graph: SubjectGraph,
        existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        """Practice recordings (0334).

        Its own method because _storage_targets is grandfathered by the
        complexity ratchet and may only come down — but also because this is a
        third registry with its own reason to exist: processing_audio_objects
        requires a recording_attempt_id and a practice attempt is not a Take.

        Without this, a purged speaker's practice ROWS were deleted and their
        recordings stayed in the bucket with nothing pointing at them.
        """
        targets: list[PurgeTarget] = []
        rows = self._rows(
            "processing_practice_objects",
            "id,storage_provider,bucket,object_key,exact_bytes_sha256,deleted_at",
            selector="acquisition_principal_id", values=graph.principal_ids,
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

    def _corpus_targets(
        self,
        graph: SubjectGraph,
        existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        """Training copies' audio (0375, P4). Account erasure deletes every
        copy (C3), so each object is a storage target like a practice one;
        the rows follow as the `training_corpus_items` dependency."""
        targets: list[PurgeTarget] = []
        rows = self._rows(
            "training_corpus_items",
            "id,storage_provider,bucket,storage_key,object_sha256,state",
            selector="acquisition_principal_id", values=graph.principal_ids,
            existing_relations=existing_relations,
        )
        for row in rows:
            if not row.get("storage_key"):
                continue
            provider = str(row.get("storage_provider") or "")
            already_purged = row.get("state") == "purged"
            targets.append(PurgeTarget(
                "r2_object" if provider == "r2" else "supabase_object",
                f"training-copy:{row.get('id')}",
                0 if already_purged else 1, {
                    "provider": provider,
                    "bucket": str(row.get("bucket") or ""),
                    "key": str(row.get("storage_key") or ""),
                    "sha256": str(row.get("object_sha256") or ""),
                    "source_relation": "training_corpus_items",
                    "source_id": str(row.get("id") or ""),
                    "already_purged": already_purged,
                }))
        return targets

    def _storage_targets(
        self,
        graph: SubjectGraph,
        existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        targets: list[PurgeTarget] = []
        canonical_recordings: set[str] = set()
        objects = self._rows(
            "processing_audio_objects",
            "id,recording_attempt_id,storage_provider,bucket,object_key,"
            "exact_bytes_sha256,deleted_at",
            selector="acquisition_principal_id", values=graph.principal_ids,
            existing_relations=existing_relations,
        )
        deletion_events = self._rows(
            "processing_audio_object_deletion_events", "audio_object_id",
            selector="acquisition_principal_id", values=graph.principal_ids,
            existing_relations=existing_relations,
        )
        deleted_audio_ids = self._ids(deletion_events, "audio_object_id")
        attempt_rows = self._rows(
            "processing_recording_attempts", "id,recording_id",
            selector="acquisition_principal_id", values=graph.principal_ids,
            existing_relations=existing_relations,
        )
        attempt_recording = {
            str(row.get("id")): str(row.get("recording_id"))
            for row in attempt_rows if row.get("id") and row.get("recording_id")
        }
        canonical_coordinates: set[tuple[str, str, str]] = set()
        for row in objects:
            targets.append(_audio_object_target(
                row, attempt_recording, deleted_audio_ids,
                canonical_recordings, canonical_coordinates,
            ))
        targets.extend(self._practice_targets(graph, existing_relations))
        targets.extend(self._corpus_targets(graph, existing_relations))
        targets.extend(self._orphan_targets(graph, existing_relations, canonical_coordinates))
        targets.extend(_legacy_audio_targets(graph, canonical_recordings))
        targets.extend(self._upload_targets(graph, existing_relations))
        return targets

    def _orphan_targets(self, graph, existing_relations, canonical_coordinates):
        orphans = self._rows(
            "processing_orphan_objects",
            "id,storage_provider,bucket,object_key,exact_bytes_sha256,status",
            selector="acquisition_principal_id", values=graph.principal_ids,
            existing_relations=existing_relations,
        )
        targets = []
        for row in orphans:
            target = _orphan_target(row, canonical_coordinates)
            if target is not None:
                targets.append(target)
        return targets

    def _upload_targets(self, graph, existing_relations):
        uploads = self._rows(
            "user_uploaded_files", "id,r2_bucket,r2_key", selector="user_id",
            values=graph.user_ids, existing_relations=existing_relations,
        )
        return [PurgeTarget(
            "unknown", f"user-upload:{row.get('id')}", 1,
            {"reason_code": "UPLOAD_PROVIDER_AND_SHA256_UNRESOLVED"},
        ) for row in uploads]

    def _provider_targets(
        self,
        graph: SubjectGraph,
        existing_relations: frozenset[str],
    ) -> list[PurgeTarget]:
        permits = self._rows(
            "processing_provider_permits", "id,provider,operation_kind",
            selector="id", values=graph.permit_ids,
            existing_relations=existing_relations,
        )
        permit_map = {str(row.get("id")): row for row in permits}
        operations = self._rows(
            "processing_provider_operations",
            "id,permit_id,provider_operation_ref,event_kind",
            selector="permit_id", values=graph.permit_ids,
            existing_relations=existing_relations,
        )
        targets: list[PurgeTarget] = []
        for operation in operations:
            permit = permit_map.get(str(operation.get("permit_id") or ""), {})
            provider = str(permit.get("provider") or "")
            kind = str(permit.get("operation_kind") or "")
            contract = self._active_provider_contract(
                provider, kind, existing_relations,
            )
            if contract is None:
                targets.append(PurgeTarget(
                    "unknown", f"provider-operation:{operation.get('id')}", 1,
                    {"reason_code": "PROVIDER_DELETION_CONTRACT_UNRESOLVED",
                     "provider": provider, "operation_kind": kind},
                ))
                continue
            targets.append(PurgeTarget(
                "provider_operation", f"provider-operation:{operation.get('id')}",
                1, {
                    "provider": provider, "operation_kind": kind,
                    "provider_operation_id": str(operation.get("id") or ""),
                    "provider_operation_ref": operation.get("provider_operation_ref"),
                    "contract_id": str(contract.get("id") or ""),
                    "resolution_mode": contract.get("resolution_mode"),
                    "provider_object_prefix": contract.get("provider_object_prefix"),
                    "retention_rule_id": contract.get("retention_rule_id"),
                },
            ))
        return targets

    def build_inventory(self, purge_request_id: str) -> dict[str, Any]:
        self._rulings = {}
        request = self._request(purge_request_id)
        # A project request is never run account-wide, nor an account
        # request project-wide (0380; the manifest guard refuses it too).
        if (request.get("trigger_kind") == "project_deletion") != (
                self.scope == "project"):
            raise RuntimeError("PURGE_SCOPE_MISMATCH")
        catalog = self._catalog()
        existing = frozenset(
            str(item) for item in catalog.get("existing_allowlisted_relations", [])
        )
        if self.scope != "project" and "owner_chat_section_turns" in existing:
            # 0531 installs this column together with the guarded writers.
            # Wait before freezing an account inventory if the migration is pending.
            self.client.table("owner_chat_section_turns").select("artifact").limit(0).execute()
        graph = self.build_subject_graph(
            str(request["acquisition_principal_id"]), existing,
        )
        targets: list[PurgeTarget] = []
        if graph.unresolved_legacy_take_ids:
            targets.append(PurgeTarget(
                "unknown", "legacy-take-ownership:unresolved",
                len(graph.unresolved_legacy_take_ids), {
                    "reason_code": "LEGACY_TAKE_OWNER_PRINCIPAL_UNRESOLVED",
                    "take_ids": list(graph.unresolved_legacy_take_ids),
                },
            ))
        for dependency in DEPENDENCIES:
            try:
                target = self._dependency_target(dependency, graph, existing)
                if target:
                    targets.append(target)
            except Exception as error:  # noqa: BLE001 - fail-closed inventory
                targets.append(PurgeTarget(
                    "unknown", f"dependency:{dependency.code}", 0,
                    {"reason_code": "DEPENDENCY_INVENTORY_FAILED",
                     "error_code": _error_code(error)},
                ))
        targets.extend(self._storage_targets(graph, existing))
        targets.extend(self._provider_targets(graph, existing))
        targets.sort(key=lambda item: (item.target_kind, item.target_ref))
        return {
            "request": request, "catalog": catalog, "graph": graph,
            "targets": targets,
        }

    def freeze_inventory(self, purge_request_id: str) -> dict:
        existing = _one(
            self.client.table("data_purge_inventory_manifests").select("*")
            .eq("purge_request_id", purge_request_id).limit(1).execute().data
        )
        if existing:
            self._assert_frozen_contract(existing, purge_request_id)
            return {"purge_request_id": purge_request_id, "state": "frozen",
                    "inventory_sha256": existing.get("target_manifest_sha256")}
        self._resolve_legacy_take_owners(purge_request_id)
        inventory = self.build_inventory(purge_request_id)
        graph_payload = inventory["graph"].payload()
        target_payload = [item.payload() for item in inventory["targets"]]
        result = self.client.rpc(self.freeze_function, {
            "p_purge_request_id": purge_request_id,
            "p_resolver_version": self.resolver_version,
            "p_dependency_manifest_sha256": self._dependency_manifest_sha(),
            "p_subject_graph": graph_payload,
            "p_targets": target_payload,
            "p_catalog_sha256": inventory["catalog"]["catalog_sha256"],
            "p_catalog_unknown_relations": inventory["catalog"].get(
                "unknown_relations", []
            ),
        }).execute()
        return _one(result.data) or {}

    def _resolve_legacy_take_owners(self, purge_request_id: str) -> None:
        """Before the first freeze: an older Take linked to this account only
        by its user id takes the account's own owner principal (0485), so the
        graph holds it as resolved instead of stopping the erasure for review
        (LEGACY_TAKE_OWNER_PRINCIPAL_UNRESOLVED). A Take it cannot settle
        stays unresolved and still stops it: fail-closed. A database without
        0485, or any failure here, settles nothing and the run goes on as
        before. Runs only on a run's freeze, never in a preview."""
        try:
            request = self._request(purge_request_id)
            principal = str(request.get("acquisition_principal_id") or "")
            if not principal:
                return
            result = self.client.rpc("resolve_legacy_take_owners_v1", {
                "p_acquisition_principal_id": principal,
            }).execute()
            settled = (_one(result.data) or {}).get("resolved_take_ids") or []
            if settled:
                logger.info("purge %s: %d older Take(s) took their account's owner",
                            purge_request_id, len(settled))
        except Exception as error:  # noqa: BLE001 -- the graph still fails closed
            logger.warning("purge %s: older Takes' owners not settled: %s",
                           purge_request_id, error, exc_info=True)

    def _manifest(self, purge_request_id: str) -> dict:
        manifest = _one(
            self.client.table("data_purge_inventory_manifests").select("*")
            .eq("purge_request_id", purge_request_id).limit(1).execute().data
        )
        if not manifest:
            raise RuntimeError("PURGE_INVENTORY_NOT_FROZEN")
        return manifest

    def _assert_legacy_review_catalog(self, manifest: Mapping[str, Any],
                                      catalog: Mapping[str, Any], purge_request_id: str,
                                      added: tuple[str, ...] = (_REVIEW_RELATION,)) -> None:
        candidates = catalog.get("candidate_relations")
        if not _legacy_catalog_matches(manifest, catalog, candidates, added):
            raise RuntimeError("PURGE_CATALOG_CHANGED_AFTER_FREEZE")
        for rpc_name, error in _absence_proofs(added):
            proof = self.client.rpc(rpc_name, {
                "p_purge_request_id": purge_request_id,
            }).execute().data
            if proof is not True:
                raise RuntimeError(error)

    def _legacy_additions(self, manifest: Mapping[str, Any]):
        current_hash = self._dependency_manifest_sha()
        frozen_hash = manifest.get("dependency_manifest_sha256")
        legacy = current_hash != frozen_hash
        added = legacy_additions(self.scope, str(frozen_hash or ""), current_hash) if legacy else None
        if legacy and not added:
            raise RuntimeError("PURGE_DEPENDENCY_MANIFEST_CHANGED")
        return legacy, added or ()

    def _assert_frozen_contract(
        self, manifest: Mapping[str, Any], purge_request_id: str,
    ) -> None:
        """Refuse deletion if code or catalog changed after inventory freeze."""
        if str(manifest.get("resolver_version") or "") != self.resolver_version:
            raise RuntimeError("PURGE_RESOLVER_VERSION_CHANGED")
        legacy, added = self._legacy_additions(manifest)
        current_catalog = self._catalog()
        if current_catalog.get("unknown_relations"):
            raise RuntimeError("UNCLASSIFIED_SUBJECT_RELATION")
        self._assert_catalog_matches(
            manifest, current_catalog, purge_request_id, legacy, added or ())
        request = self._request(purge_request_id)
        current_graph = self.build_subject_graph(
            str(request["acquisition_principal_id"]),
            frozenset(str(item) for item in current_catalog.get(
                "existing_allowlisted_relations", []
            )),
        ).payload()
        if current_graph != (manifest.get("subject_graph") or {}):
            raise RuntimeError("PURGE_SUBJECT_GRAPH_CHANGED_AFTER_FREEZE")

    def _assert_catalog_matches(
        self, manifest: Mapping[str, Any], current_catalog: Mapping[str, Any],
        purge_request_id: str, legacy: bool, added,
    ) -> None:
        if legacy:
            self._assert_legacy_review_catalog(
                manifest, current_catalog, purge_request_id, added)
        elif current_catalog.get("catalog_sha256") != manifest.get("catalog_sha256"):
            raise RuntimeError("PURGE_CATALOG_CHANGED_AFTER_FREEZE")

    def _targets(self, purge_request_id: str) -> list[dict]:
        return self._rows(
            "data_purge_targets",
            "id,purge_request_id,target_kind,target_ref,state,"
            "initial_match_count,remaining_match_count,metadata",
            selector="purge_request_id", values=(purge_request_id,),
        )

    def _resolve(
        self,
        target: Mapping[str, Any],
        *,
        state: str,
        remaining: int,
        error_code: str | None = None,
        retention_rule_id: str | None = None,
        evidence_extra: Mapping[str, Any] | None = None,
    ) -> None:
        evidence = _sha({
            "target_id": str(target.get("id") or ""), "state": state,
            "remaining_match_count": remaining, "error_code": error_code,
            "retention_rule_id": retention_rule_id,
            **dict(evidence_extra or {}),
        })
        self.client.rpc("resolve_phase1_purge_target_v3", {
            "p_target_id": str(target["id"]), "p_state": state,
            "p_evidence_sha256": evidence,
            "p_remaining_match_count": remaining,
            "p_last_error_code": error_code,
            "p_retention_rule_id": retention_rule_id,
        }).execute()

    def _object_is_shared(
        self, provider: str, bucket: str, key: str, principal_ids: Sequence[str],
    ) -> bool:
        for relation in ("processing_audio_objects", "processing_orphan_objects"):
            try:
                rows = (
                    self.client.table(relation).select("acquisition_principal_id")
                    .eq("storage_provider", provider).eq("bucket", bucket)
                    .eq("object_key", key).execute().data or []
                )
            except Exception as error:
                if _missing_relation(error):
                    continue
                raise
            if any(
                str(row.get("acquisition_principal_id") or "")
                not in set(principal_ids) for row in rows if isinstance(row, dict)
            ):
                return True
        return False

    def _already_absent(self, target, metadata, provider, bucket, key) -> bool:
        if not (
            int(target.get("initial_match_count") or 0) == 0
            and metadata.get("already_purged") is True
            and verify_lab_audio_object_absent(
                key, bucket=bucket, storage_provider=provider,
            )
        ):
            return False
        self._resolve(
            target, state="not_found", remaining=0,
            evidence_extra={"previously_verified_purge": True},
        )
        return True

    def _delete_owned_object(
        self, purge_request_id, target, graph, metadata,
        provider, bucket, key, expected_hash,
    ) -> None:
        if self._object_is_shared(
            provider, bucket, key, graph.principal_ids,
        ):
            raise RuntimeError("SHARED_OBJECT_REVIEW_REQUIRED")
        deleted = delete_verified_lab_audio_object(
            key, bucket=bucket, storage_provider=provider,
            expected_sha256=expected_hash,
        )
        if not deleted:
            raise RuntimeError("OBJECT_DELETION_NOT_VERIFIED")
        self.client.rpc("mark_phase1_storage_object_purged_v1", {
            "p_purge_request_id": purge_request_id,
            "p_source_relation": metadata.get("source_relation"),
            "p_source_id": metadata.get("source_id"),
            "p_storage_provider": provider, "p_bucket": bucket,
            "p_object_key": key,
            "p_exact_bytes_sha256": expected_hash,
        }).execute()
        self._resolve(target, state="deleted", remaining=0,
                      evidence_extra={"expected_sha256": expected_hash})

    def _resolve_object(
        self, purge_request_id: str, target: Mapping[str, Any], graph: SubjectGraph,
    ) -> None:
        metadata = target.get("metadata") or {}
        provider, bucket, key = (
            str(metadata.get(name) or "") for name in ("provider", "bucket", "key")
        )
        expected_hash = str(metadata.get("sha256") or "")
        try:
            if self._already_absent(target, metadata, provider, bucket, key):
                return
            self._delete_owned_object(
                purge_request_id, target, graph, metadata,
                provider, bucket, key, expected_hash)
        except Exception as error:  # noqa: BLE001 - provider boundary
            self._resolve(
                target, state="failed", remaining=1,
                error_code=_error_code(error),
                evidence_extra={"expected_sha256": expected_hash},
            )

    def _ruled_dependency(self, dependency, metadata):
        if not dependency.ruled_by:
            return dependency
        frozen = str(metadata.get("disposition") or "")
        if frozen != dependency.disposition:
            dependency = before_its_rule(dependency)
        if frozen != dependency.disposition:
            return None
        return dependency

    def _settle_without_delete(self, target, dependency, metadata, initial) -> bool:
        if initial == 0:
            self._resolve(target, state="not_found", remaining=0)
            return True
        if dependency.disposition == "retain":
            self._resolve(target, state="retained", remaining=initial,
                          retention_rule_id=str(metadata.get("retention_rule_id") or ""))
            return True
        if dependency.disposition == "tombstone":
            self._resolve_tombstone(target, dependency, initial)
            return True
        if dependency.disposition != "delete":
            self._resolve(target, state="unknown", remaining=initial,
                          error_code="EXPLICIT_RESOLVER_REQUIRED")
            return True
        delete_rule_id = str(metadata.get("retention_rule_id") or "") or None
        if dependency.ruled_by and not self._rule_still_active(delete_rule_id):
            self._resolve(target, state="failed", remaining=initial,
                          error_code="RETENTION_RULE_INACTIVE")
            return True
        return False

    def _delete_dependency_rows(self, dependency, values) -> None:
        table = self.client.table(dependency.relation)
        query = (table.update({dependency.selector_column: None})
                 if dependency.clears_selector else table.delete())
        if len(values) == 1:
            query = query.eq(dependency.selector_column, values[0])
        else:
            query = query.in_(dependency.selector_column, list(values))
        query.execute()

    def _delete_and_count(self, target, dependency, values, metadata, initial) -> None:
        delete_rule_id = str(metadata.get("retention_rule_id") or "") or None
        try:
            self._delete_dependency_rows(dependency, values)
            remaining = self._count(dependency, values)
            self._resolve(
                target,
                state="deleted" if remaining == 0 else "failed",
                remaining=remaining,
                error_code=None if remaining == 0 else "ROWS_REMAIN_AFTER_DELETE",
                retention_rule_id=delete_rule_id,
            )
        except Exception as error:  # noqa: BLE001 - database boundary
            self._resolve(target, state="failed", remaining=initial,
                          error_code=_error_code(error))

    def _resolve_dependency(
        self, target: Mapping[str, Any], graph: SubjectGraph,
    ) -> None:
        metadata = target.get("metadata") or {}
        dependency = self._dependency(str(metadata.get("dependency_code") or ""))
        if dependency is None:
            self._resolve(target, state="unknown", remaining=1,
                          error_code="DEPENDENCY_CONTRACT_MISSING")
            return
        dependency = self._ruled_dependency(dependency, metadata)
        if dependency is None:
            self._resolve(target, state="failed", remaining=1,
                          error_code="DEPENDENCY_CONTRACT_MISSING")
            return
        values = graph.values(dependency.locator_kind)
        initial = int(target.get("initial_match_count") or 0)
        if self._settle_without_delete(target, dependency, metadata, initial):
            return
        self._delete_and_count(target, dependency, values, metadata, initial)

    def _rule_still_active(self, rule_id: str | None) -> bool:
        """The rule a ruled delete was frozen under is still active now. A
        read that fails answers no: the delete waits rather than guesses."""
        if not rule_id:
            return False
        try:
            rows = self._rows(
                "data_retention_rules", "id,active", selector="id",
                values=(rule_id,),
            )
        except RuntimeError:
            return False
        return any(row.get("active") is True for row in rows)

    def _resolve_tombstone(
        self, target: Mapping[str, Any], dependency: PurgeDependency,
        initial: int,
    ) -> None:
        """Wipe the user content of rows retained evidence still points at,
        then keep the bare rows under the deletion-evidence rule (N9).

        Two kinds: the project row (0368) and a take's permanent record, its
        take session included (0379, founder N12). Each database function
        scrubs exactly the rows inside this request's frozen graph and reports
        how many are still not blank; anything but zero is a failure. Both
        are idempotent, so every target of the kind may call its own."""
        metadata = target.get("metadata") or {}
        rule_id = str(metadata.get("retention_rule_id") or "")
        try:
            if dependency.relation == "projects":
                function = "tombstone_phase1_purge_projects_v1"
            elif dependency.relation in LINEAGE_TOMBSTONES:
                function = "tombstone_phase1_purge_lineage_v1"
            else:
                raise RuntimeError("TOMBSTONE_RELATION_UNSUPPORTED")
            result = self.client.rpc(function, {
                "p_purge_request_id": str(target.get("purge_request_id") or ""),
            }).execute()
            outcome = _one(result.data) or {}
            if int(outcome.get("not_blank") or 0) != 0:
                raise RuntimeError("TOMBSTONE_CONTENT_REMAINS")
            self._resolve(target, state="retained", remaining=initial,
                          retention_rule_id=rule_id,
                          evidence_extra={"tombstoned": outcome.get("tombstoned")})
        except Exception as error:  # noqa: BLE001 - database boundary
            self._resolve(target, state="failed", remaining=initial,
                          error_code=_error_code(error))

    def _resolve_provider(self, target: Mapping[str, Any]) -> None:
        metadata = target.get("metadata") or {}
        result = resolve_provider_operation(
            contract={
                "provider": metadata.get("provider"),
                "resolution_mode": metadata.get("resolution_mode"),
                "provider_object_prefix": metadata.get("provider_object_prefix"),
                "retention_rule_id": metadata.get("retention_rule_id"),
            },
            provider=str(metadata.get("provider") or ""),
            provider_operation_ref=metadata.get("provider_operation_ref"),
        )
        self._resolve(
            target, state=result.state, remaining=result.remaining_match_count,
            error_code=result.error_code,
            retention_rule_id=result.retention_rule_id,
            evidence_extra={"contract_id": metadata.get("contract_id")},
        )

    def _resolve_pending(self, purge_request_id, targets, graph) -> None:
        for target in _pending(targets, lambda row: row.get("target_kind") in ("r2_object", "supabase_object")):
            self._resolve_object(purge_request_id, target, graph)
        for target in _pending(targets, lambda row: row.get("target_kind") == "provider_operation"):
            self._resolve_provider(target)
        dependencies = _pending(
            targets, lambda row: str(row.get("target_ref") or "").startswith("dependency:"))
        for target in sorted(dependencies, key=_delete_order):
            self._resolve_dependency(target, graph)

    def resolve_targets(self, purge_request_id: str) -> None:
        self._request(purge_request_id)
        targets = self._targets(purge_request_id)
        # Preflight is all-or-nothing. Unknown inventory means zero deletion.
        if any(str(row.get("state")) == "unknown" for row in targets):
            return
        manifest = self._manifest(purge_request_id)
        self._assert_frozen_contract(manifest, purge_request_id)
        graph = _graph_from_manifest(manifest)
        self._resolve_pending(purge_request_id, targets, graph)

    def finalize(self, purge_request_id: str) -> dict:
        targets = self._targets(purge_request_id)
        evidence = _sha({
            "purge_request_id": purge_request_id,
            "resolver_version": self.resolver_version,
            "targets": sorted(({
                "id": str(row.get("id") or ""),
                "state": str(row.get("state") or ""),
                "remaining_match_count": row.get("remaining_match_count"),
            } for row in targets), key=lambda item: item["id"]),
        })
        result = self.client.rpc("finalize_phase1_purge_v3", {
            "p_purge_request_id": purge_request_id,
            "p_evidence_sha256": evidence,
        }).execute()
        return _one(result.data) or {}

    def run(self, purge_request_id: str) -> dict:
        frozen = self.freeze_inventory(purge_request_id)
        self.resolve_targets(purge_request_id)
        final = self.finalize(purge_request_id)
        return {"inventory": frozen, "result": final}

    # The account scope. `ProjectPurgeOrchestrator`
    # (services/data_purge_project_scope.py) narrows it to one project.
    scope = "account"
    resolver_version = RESOLVER_VERSION
    freeze_function = "freeze_phase1_purge_inventory_v4"

    def _dependency(self, code: str) -> PurgeDependency | None:
        return dependency_by_code(code)

    def _dependency_manifest_sha(self) -> str:
        return dependency_manifest_sha256()
