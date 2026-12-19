from supabase import create_client, Client
from config import Config
from typing import Any, List, Optional
from datetime import datetime, timezone
import logging
import re

import sentry_sdk
from services import db_transport
from services.secrets import supabase_key_headers

# A read on a dropped pooled connection is resent instead of failing the
# request (see services/db_transport.py).
db_transport.install()

config = Config()
logger = logging.getLogger(__name__)


def _auth_user_row(user: dict) -> dict:
    meta = user.get("user_metadata") or {}
    raw_name = meta.get("name") or meta.get("display_name")
    name = str(raw_name).strip() if raw_name is not None else ""
    return {
        "user_id": user.get("id"),
        "email": user.get("email") or meta.get("email"),
        "name": name or None,
        "created_at": user.get("created_at"),
        "last_sign_in_at": user.get("last_sign_in_at"),
        "email_confirmed_at": user.get("email_confirmed_at"),
        "deleted_at": user.get("deleted_at"),
    }


def _audio_upload_parts(file_data, path, bucket, content_type):
    if not isinstance(file_data, bytes):
        if isinstance(file_data, bool):
            raise ValueError(f"file_data cannot be a boolean. Got: {type(file_data)}, value: {file_data}")
        file_data = bytes(file_data)
    if not isinstance(path, str):
        if isinstance(path, bool):
            raise ValueError(f"path cannot be a boolean. Got: {type(path)}, value: {path}")
        path = str(path)
    if not isinstance(bucket, str):
        if isinstance(bucket, bool):
            raise ValueError(f"bucket cannot be a boolean. Got: {type(bucket)}, value: {bucket}")
        bucket = str(bucket)
    if not isinstance(content_type, str):
        if isinstance(content_type, bool):
            raise ValueError(f"content_type cannot be a boolean. Got: {type(content_type)}, value: {content_type}")
        content_type = str(content_type) if content_type else "audio/webm"
    return file_data, path, bucket, content_type


_PRACTICE_FIELDS = (
    "id,owner_user_id,project_id,take_session_id,snippet_id,exercise_id,exercise_version,exercise_snapshot,"
    "slide_index,paragraph_index,evidence_span,exact_passage,original_audio_ref,original_start_offset_ms,"
    "original_duration_ms,machine_assessment,acoustic_evidence,original_user_answer,status,selected_attempt_id,"
    "final_user_answer,professional_coach_decision,coach_selected_exercise_id,coach_custom_exercise,"
    "coach_explanation_video_url,coach_shared_exercise,coach_shared_by,coach_shared_at,chat_emitted_at,"
    "created_at,updated_at,closed_at,after_practice,kind,landed_attempt_index,retention_checked_at"
)



# Codes that genuinely mean "the object is not there", and nothing else.
#
#   42P01 undefined_table        42703 undefined_column
#   42883 undefined_function     42P10 is NOT here on purpose: an invalid
#                                column reference / bad ON CONFLICT arbiter
#                                means the object EXISTS and the statement is
#                                wrong, which is a different fix entirely.
#   PGRST205 table not found in the schema cache
#   PGRST204 column not found in the schema cache
#   PGRST202 function not found in the schema cache
#
# The three PGRST codes are cache misses, not absences — the object can be
# perfectly present and the API still cannot see it until
# `NOTIFY pgrst, 'reload schema'`. They belong here because the CALLER's next
# move is the same (make the object visible), but the hint must say so.
_MISSING_OBJECT_CODES = frozenset({
    "42P01", "42703", "42883", "PGRST205", "PGRST204", "PGRST202",
})

_PG_CODE_RE = re.compile(r"\b(PGRST\d{3}|[0-9A-Z]{5})\b")









#: K9 (decisions log K9; W6 2026-10-05): why a clip was in front of the
#: rater, stamped on the rating server-side and never shown before it.
SELECTION_COLUMNS = ("selection_policy_version", "selection_reason",
                     "sampling_probability")



class IdealTextCoreReadError(RuntimeError):
    """The cold-open Ideal Text read FAILED, as opposed to finding nothing.

    Founder 2026-09-26, from real use: a dropped database connection
    ("Server disconnected") made the core read return ``None``, the route
    answered ``404 IDEAL_TEXT_DOCUMENT_PENDING``, and the client showed a
    project that has an Ideal Text a screen saying it did not have one yet.
    "Could not read it" and "there is none" must never share an answer.
    """

_UUID_TEXT = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}")



class DatabaseService:
    def __init__(self):
        self.client: Client = self._build_supabase_client()
        # The F1 table access lives in repository modules that take THIS
        # service and read its client through a property, so a rebuilt
        # client (reset_connections) is seen everywhere. The methods below
        # that read `return self.<repo>.<name>(...)` are delegates kept so
        # every caller and every `patch.object(db, "<name>")` site is
        # unchanged (audit Q-A1 step 2 / Q-A2). Imported here, not at module
        # top, because the repositories never import this module.
        # (the repositories are lazy properties below, so an instance built
        # without __init__ — the test suites do that — still delegates)
        # Cache missing optional columns discovered at runtime on older schemas.
        self._v2_sessions_missing_columns: set[str] = set()
        self._student_profile_table = "student_profile"
        self._legacy_student_profile_table = "user_sniper_profile"

    @property
    def takes(self):
        repo = self.__dict__.get("_takes_repo")
        if repo is None:
            from services.take_repository import TakeRepository
            repo = self.__dict__["_takes_repo"] = TakeRepository(self)
        return repo


    def _build_supabase_client(self) -> Client:
        """Create the Supabase client.

        Earlier this method tried to force HTTP/1.1 transport via a
        custom httpx.Client passed through ClientOptions(http_client=…)
        — supabase-py 2.7.0+ accepts that kwarg, our pin is 2.6.0, so
        every boot raised TypeError and we fell through to the
        default client anyway. The noisy warning ("ClientOptions
        unexpected keyword argument 'http_client'") was the
        fallback firing on each worker boot — not an actual error.

        Application-level retry in ``_execute_with_retry`` /
        ``_is_transient_postgrest_disconnect`` already handles the
        transient HTTP/2 disconnects that motivated the HTTP/1.1
        transport tweak, so we drop the dead code and let the default
        transport do its thing.
        """
        # With DB_TRANSPORT=postgres, table() and rpc() go to Postgres
        # directly (services/db_postgres, N787); storage and auth, and any
        # call it cannot make exactly, stay on the REST client below.
        from services import db_postgres
        return db_postgres.wrap(self._build_rest_client())

    def _build_rest_client(self) -> Client:
        """The Supabase REST client itself."""
        # The PostgREST session is services/db_transport's pool of HTTP/1.1
        # connections, kept warm by services/warm_connections. Never rebuild
        # it here: 2026-10-20 a rebuild with a longer keep-alive brought back
        # the one shared HTTP/2 socket, and a dropped connection failed every
        # request in flight at once (tests/test_db_transport_pool.py).
        return create_client(
            config.SUPABASE_URL,
            config.SUPABASE_SERVICE_ROLE_KEY,
        )






    def upload_audio(self, bucket: str, path: str, file_data: bytes, content_type: str = "audio/webm"):
        """Upload audio file to Supabase Storage"""
        import logging
        logger = logging.getLogger(__name__)
        
        try:
            # Ensure file_data is bytes
            file_data, path, bucket, content_type = _audio_upload_parts(
                file_data, path, bucket, content_type)
            
            logger.debug("upload_audio bucket=%s path=%s size=%d content_type=%s", bucket, path, len(file_data), content_type)

            file_options = {"content-type": str(content_type)}

            result = self.client.storage.from_(bucket).upload(
                path=path,
                file=file_data,
                file_options=file_options
            )
            return result
        except Exception as e:
            logger.error("Upload failed for %s/%s: %s", bucket, path, type(e).__name__)
            sentry_sdk.capture_exception(e)
            raise Exception(f"Failed to upload to {bucket}/{path}: {e}") from e

    DEFAULT_STUDENT_TASK_TEXT = "Do you think you are a good communicator? Why?"

    def get_owner_principal(self, principal_id: str) -> Optional[dict]:
        try:
            result = (self.client.table("owner_principals")
                      .select("*").eq("id", str(principal_id))
                      .limit(1).execute())
            return result.data[0] if result.data else None
        except Exception as e:
            logger.warning("get_owner_principal failed id=%s: %s",
                           principal_id, e)
            return None

    def get_owner_principal_for_user(self, user_id: str) -> Optional[dict]:
        try:
            result = (self.client.table("owner_principals")
                      .select("*").eq("user_id", str(user_id))
                      .limit(1).execute())
            return result.data[0] if result.data else None
        except Exception as e:
            logger.warning("get_owner_principal_for_user failed user=%s: %s",
                           user_id, e)
            return None

    def create_user_owner_principal(self, user_id: str) -> Optional[dict]:
        try:
            result = (self.client.table("owner_principals")
                      .upsert({"user_id": str(user_id),
                               "guest_secret_hash": None},
                              on_conflict="user_id").execute())
            return result.data[0] if result.data else \
                self.get_owner_principal_for_user(user_id)
        except Exception as e:
            logger.warning("create_user_owner_principal failed user=%s: %s",
                           user_id, e)
            return None

    @staticmethod
    def _rpc_row(data: Any) -> Optional[dict]:
        """Normalize PostgREST composite/JSON RPC responses to one mapping."""
        if isinstance(data, dict):
            return data
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
        return None

    def create_guest_owner_principal(
        self, principal_id: str, secret_hash: str,
    ) -> Optional[dict]:
        try:
            result = self.client.table("owner_principals").insert({
                "id": str(principal_id),
                "user_id": None,
                "guest_secret_hash": str(secret_hash),
            }).execute()
            return result.data[0] if result.data else None
        except Exception as e:
            logger.warning("create_guest_owner_principal failed id=%s: %s",
                           principal_id, e)
            return None

    def create_project(self, payload: dict) -> Optional[dict]:
        try:
            result = self.client.table("projects").insert(payload).execute()
            return result.data[0] if result.data else None
        except Exception as e:
            logger.warning("create_project failed id=%s: %s",
                           payload.get("id"), e)
            return None


    _V2_OVERRIDES_COLUMNS = {
        "intended_emotion_prompt", "keywords_prompt", "emotion_check_question_text",
        "assigned_task_id",
        "pitch_variance_ideal",
        "pending_tutor_video_url",
        "pending_tutor_video_description",
        "pending_tutor_video_bucket",
        "pending_tutor_video_storage_path",
        "skip_metric_questions",
    }

    def v2_list_auth_users(self, limit: int = 50, offset: int = 0):
        """List all auth users (id, email) via Supabase Auth Admin API so new students appear in admin list.
        Returns list of dicts with user_id and email (email may be None if not present)."""
        try:
            import httpx
            base = f"{config.SUPABASE_URL.rstrip('/')}/auth/v1/admin/users"
            # GoTrue list users: per_page and page (1-based)
            page = (offset // limit) + 1
            resp = httpx.get(
                base,
                params={"per_page": min(limit, 1000), "page": page},
                headers=supabase_key_headers(config.SUPABASE_SERVICE_ROLE_KEY),
                timeout=10,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            users = data.get("users") or (data.get("data") or {}).get("users") or []
            return [_auth_user_row(u) for u in users if u.get("id")]
        except Exception:
            return None

    _ADMIN_JOB_FIELDS = (
        "id, kind, status, stage, percent, message, error, attempts, "
        "max_attempts, user_id, session_id, enqueued_at, started_at, "
        "finished_at, created_at"
    )







    _JOURNAL_COLUMNS = (
        "id, slug, title, excerpt, category, read_time_min, cover_kind, "
        "cover_image_url, cover_alt, media_url, media_duration_sec, body, "
        "author_name, author_avatar_url, status, published_at, sort_order, "
        "meta_title, meta_description, og_image_url, created_at, updated_at"
    )

    _COMMUNITY_COLUMNS = (
        "id, journal_post_id, kind, title, body, flags, pillar_id, "
        "pillar_name, theme, soft_cta_line, app_proof_line, model, "
        "generated_at, created_at, updated_at"
    )

    _POST_IMAGE_COLUMNS = (
        "id, journal_post_id, image_url, storage_key, alt_text, prompt, "
        "revised_prompt, notes, parent_image_id, flags, model, size, "
        "quality, created_at"
    )



    SUGGESTION_KINDS = ("emphasize", "replace", "structure", "delivery")

    _FINAL_UNSET = object()


    _CONSENT_FIELDS = (
        "mic_consent",
        "share_consent",
        "email_consent",
        "terms_consent",
    )

    def record_user_consent(
        self,
        user_id: str,
        terms_version: str = "1.0",
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> dict | None:
        """Insert a consent record into user_consents.

        Uses upsert with on-conflict-do-nothing so that calling this twice
        for the same (user_id, terms_version) pair is safe and idempotent —
        the original timestamp is preserved.

        Returns the stored row dict, or None on failure (non-fatal: the
        Supabase user has already been created by the time this is called,
        so a logging failure must not block registration).
        """
        try:
            from datetime import timezone, datetime
            now_utc = datetime.now(timezone.utc).isoformat()
            row = {
                "user_id": user_id,
                "terms_version": terms_version,
                "terms_accepted_at": now_utc,
                "ip_address": ip_address,
                "user_agent": user_agent,
            }
            result = (
                self.client.table("user_consents")
                .upsert(row, on_conflict="user_id,terms_version", ignore_duplicates=True)
                .execute()
            )
            return result.data[0] if result.data else row
        except Exception as e:
            logger.error(f"record_user_consent failed for user_id={user_id}: {e}")
            return None


    def get_mlc2_training_consent_status(
        self, acquisition_principal_id: str,
    ) -> Optional[dict]:
        """The one training-yes reader (0373). None when it cannot answer."""
        try:
            result = self.client.rpc("get_mlc2_training_consent_status_v2", {
                "p_acquisition_principal_id": str(acquisition_principal_id),
            }).execute()
            data = result.data
            return data if isinstance(data, dict) else self._rpc_row(data)
        except Exception as e:
            logger.warning("training consent status failed principal=%s: %s",
                           acquisition_principal_id, e)
            return None


    def list_due_training_corpus_items(
        self, acquisition_principal_id: str,
    ) -> list[dict]:
        """A person's copies a withdrawal or the account purge made due."""
        try:
            return (self.client.table("training_corpus_items")
                    .select("id,state,storage_provider,bucket,storage_key,"
                            "object_sha256")
                    .eq("acquisition_principal_id", str(acquisition_principal_id))
                    .in_("state", ["purge_pending", "purged"])
                    .execute().data or [])
        except Exception as e:
            logger.warning("due training copies read failed principal=%s: %s",
                           acquisition_principal_id, e)
            return []

    def get_active_training_consent_policy(self) -> Optional[dict]:
        """The training-only policy in force now, with its approved switch
        wording (0373). None when there is none, or when it cannot be read."""
        now = datetime.now(timezone.utc).isoformat()
        try:
            policies = (self.client.table("ml_consent_policies")
                        .select("version,product_legal_approval_id,"
                                "active_from,retired_at")
                        .eq("grant_scope", "training_only")
                        .lte("active_from", now)
                        .execute().data or [])
            live = [row for row in policies
                    if not row.get("retired_at") or row["retired_at"] > now]
            if len(live) != 1:
                return None
            approval = (self.client.table("ml_product_legal_approvals")
                        .select("onboarding_copy,approved_copy_sha256,"
                                "terms_version,privacy_policy_version")
                        .eq("id", str(live[0]["product_legal_approval_id"]))
                        .limit(1).execute().data or [])
            if not approval:
                return None
            return {"version": live[0]["version"], **approval[0]}
        except Exception as e:
            logger.warning("training consent policy read failed: %s", e)
            return None

    def record_mlc2_training_consent_grant(
        self, *, acquisition_principal_id: str, consent_policy_version: str,
        terms_version: str, privacy_policy_version: str, source_route: str,
        client_version: str, affirmative_action: dict, occurred_at: str,
        idempotency_key: str,
    ) -> Optional[dict]:
        """The training yes (0373). Raises when the database refuses it."""
        result = self.client.rpc("record_mlc2_training_consent_grant_v2", {
            "p_acquisition_principal_id": str(acquisition_principal_id),
            "p_consent_policy_version": str(consent_policy_version),
            "p_jurisdiction": "PL/EU",
            "p_terms_version": str(terms_version),
            "p_privacy_policy_version": str(privacy_policy_version),
            "p_source_route": str(source_route),
            "p_client_version": str(client_version),
            "p_affirmative_action": dict(affirmative_action),
            "p_occurred_at": str(occurred_at),
            "p_idempotency_key": str(idempotency_key),
        }).execute()
        return self._rpc_row(result.data)

    def record_mlc2_training_consent_withdrawal(
        self, *, acquisition_principal_id: str, grant_event_id: str,
        source_route: str, client_version: str, affirmative_action: dict,
        occurred_at: str, idempotency_key: str,
    ) -> Optional[dict]:
        """Turning training off (0373, 0376: the copies become due in the
        same transaction). Raises when the database refuses it."""
        result = self.client.rpc("record_mlc2_consent_withdrawal_v2", {
            "p_acquisition_principal_id": str(acquisition_principal_id),
            "p_grant_event_id": str(grant_event_id),
            "p_purpose": "pooled_model_improvement",
            "p_source_route": str(source_route),
            "p_client_version": str(client_version),
            "p_affirmative_action": dict(affirmative_action),
            "p_occurred_at": str(occurred_at),
            "p_idempotency_key": str(idempotency_key),
        }).execute()
        return self._rpc_row(result.data)

    def accept_mlc2_training_consent(
        self, *, acquisition_principal_id: str, consent_policy_version: str,
        terms_version: str, privacy_policy_version: str, source_route: str,
        client_version: str, affirmative_action: dict, occurred_at: str,
        idempotency_key: str, identity_hash: str, identity_version: str,
        binding_proof_hash: str, bound_by: str,
    ) -> Optional[dict]:
        """The training yes and the speaker binding in one transaction
        (0430, N48.5 Q27 A; F-3). Raises when the database refuses the yes;
        every refusal of record_mlc2_training_consent_grant_v2 stands."""
        result = self.client.rpc("accept_mlc2_training_consent_v1", {
            "p_acquisition_principal_id": str(acquisition_principal_id),
            "p_consent_policy_version": str(consent_policy_version),
            "p_jurisdiction": "PL/EU",
            "p_terms_version": str(terms_version),
            "p_privacy_policy_version": str(privacy_policy_version),
            "p_source_route": str(source_route),
            "p_client_version": str(client_version),
            "p_affirmative_action": dict(affirmative_action),
            "p_occurred_at": str(occurred_at),
            "p_idempotency_key": str(idempotency_key),
            "p_identity_hash": str(identity_hash),
            "p_identity_version": str(identity_version),
            "p_binding_proof_hash": str(binding_proof_hash),
            "p_bound_by": str(bound_by),
        }).execute()
        data = result.data
        return data if isinstance(data, dict) else self._rpc_row(data)



    def erase_training_corpus_item(self, item_id: str) -> bool:
        """Erase one DUE copy's row. The state filter is the guard: an active
        copy is never erased here, only one a withdrawal or purge moved."""
        try:
            rows = (self.client.table("training_corpus_items").delete()
                    .eq("id", str(item_id))
                    .in_("state", ["purge_pending", "purged"])
                    .execute().data or [])
            return bool(rows)
        except Exception as e:
            logger.warning("training copy erase failed item=%s: %s", item_id, e)
            return False









    def list_voided_unpurged_pair_releases(self) -> list[dict]:
        res = (self.client.table("pair_releases")
               .select("id,surface,storage_bucket,storage_key,voided_at")
               .not_.is_("voided_at", "null").is_("purged_at", "null").limit(500).execute())
        return list(res.data or [])

    def mark_pair_release_purged(self, release_id: str) -> None:
        (self.client.table("pair_releases").update({"purged_at": "now()"})
         .eq("id", str(release_id)).execute())

    def list_confident_voice_practice_attempts(
        self, practice_id: str,
    ) -> list[dict]:
        if not practice_id:
            return []
        try:
            res = (self.client.table("confident_voice_practice_attempt")
                   .select("*").eq("practice_id", str(practice_id))
                   .order("attempt_index").execute())
            return res.data or []
        except Exception as e:
            logger.warning("list_confident_voice_practice_attempts failed id=%s: %s",
                           practice_id, e)
            return []


    def list_closed_practices_before(
        self, cutoff_iso: str, limit: int = 50,
        checked_before: Optional[str] = None,
    ) -> list[dict]:
        """Practices that closed before `cutoff_iso` — the retention sweep's
        candidates. Open practices are never returned: the speaker is still
        using them.

        Keyed on `closed_at`, NOT `updated_at`: the promise is measured from
        when the practice ended, and `updated_at` moves whenever anything
        touches the row — a coach attaching an explanation video to a finished
        practice would otherwise restart the speaker's 30-day clock. A NULL
        `closed_at` simply does not match, which is the safe direction: a row
        whose clock we cannot read is kept, not guessed at.

        The ones the sweep has never looked at come first, oldest closed
        first; then, if there is room, the ones it last looked at before
        `checked_before`, longest ago first (0546). The sweep leaves the row
        in place, so without that order the same oldest `limit` rows matched
        for ever and a later practice was never read."""
        try:
            def closed():
                return (self.client.table("confident_voice_practice")
                        .select("id,status,selected_attempt_id,closed_at")
                        .neq("status", "open").lt("closed_at", str(cutoff_iso)))

            rows = (closed().is_("retention_checked_at", "null")
                    .order("closed_at").limit(int(limit)).execute().data or [])
            room = int(limit) - len(rows)
            if checked_before and room > 0:
                rows = rows + (
                    closed().lt("retention_checked_at", str(checked_before))
                    .order("retention_checked_at").limit(room)
                    .execute().data or [])
            return rows
        except Exception as e:
            logger.warning("list_closed_practices_before failed: %s", e)
            return []

    def mark_practice_retention_checked(
        self, practice_id: str, checked_at_iso: str,
    ) -> bool:
        """The retention sweep looked at this practice (0546). Only the
        stamp: `updated_at` is left alone, the sweep is not a change to the
        practice."""
        if not practice_id:
            return False
        try:
            (self.client.table("confident_voice_practice")
             .update({"retention_checked_at": str(checked_at_iso)})
             .eq("id", str(practice_id)).execute())
            return True
        except Exception as e:
            logger.warning(
                "mark_practice_retention_checked failed id=%s: %s",
                practice_id, e, exc_info=True)
            return False

    def list_album_practice_attempt_ids(
        self, attempt_ids: List[str],
    ) -> list[str]:
        """Which of THESE attempts the Voice Album admitted.

        Album membership is Machine Yes + User Yes + Coach Yes about THE EXACT
        recording; deleting the clip would leave the Album listing something
        that no longer exists.

        Asked about a bounded set of ids rather than read whole. voice_album_
        practice has no practice_id column, so the obvious query is an
        unfiltered select of the entire table — which a default row cap can
        silently truncate, and a truncated protected set UNDER-protects, which
        is the one direction this must never fail in. Restricting to the
        attempts the sweep is actually holding makes truncation impossible.

        RAISES on failure. The caller must not treat a failed read as "protect
        nothing": that would widen what gets deleted at the worst moment."""
        wanted = [str(item) for item in (attempt_ids or []) if item]
        if not wanted:
            return []
        try:
            res = (self.client.table("voice_album_practice")
                   .select("practice_attempt_id")
                   .in_("practice_attempt_id", wanted).execute())
            return [str(row.get("practice_attempt_id"))
                    for row in (res.data or [])
                    if row.get("practice_attempt_id")]
        except Exception as e:
            logger.warning("list_album_practice_attempt_ids failed n=%s: %s",
                           len(wanted), e)
            raise

    def _purge_practice_object(self, row: dict) -> bool:
        from services.lab_audio_storage import delete_verified_lab_audio_object
        if not delete_verified_lab_audio_object(
                str(row.get("object_key") or ""),
                bucket=str(row.get("bucket") or ""),
                storage_provider=str(row.get("storage_provider") or "r2"),
                expected_sha256=str(row.get("exact_bytes_sha256") or "")):
            return False
        from datetime import datetime, timezone
        (self.client.table("processing_practice_objects")
         .update({"deleted_at": datetime.now(timezone.utc).isoformat()})
         .eq("id", row["id"]).execute())
        return True

    def delete_practice_audio_object(self, attempt_id: str) -> bool:
        """Delete one practice recording from storage and stamp its registry
        row. Returns False when the object is still out there, so the caller
        keeps the attempt row rather than orphaning the file."""
        if not attempt_id:
            return False
        try:
            found = (self.client.table("processing_practice_objects")
                     .select("id,bucket,object_key,storage_provider,"
                             "exact_bytes_sha256,deleted_at")
                     .eq("practice_attempt_id", str(attempt_id))
                     .limit(1).execute())
            row = (found.data or [None])[0]
            if not row:
                return False
            if row.get("deleted_at") is None and not self._purge_practice_object(row):
                return False
            return True
        except Exception as e:
            logger.warning("delete_practice_audio_object failed a=%s: %s",
                           attempt_id, e)
            return False

    def delete_confident_voice_practice_attempt(self, attempt_id: str) -> bool:
        """Undo one attempt. Used only when its audio could not be registered
        (services/practice_audio_objects.py) — an attempt whose recording the
        purge cannot reach must not survive."""
        if not attempt_id:
            return False
        try:
            (self.client.table("confident_voice_practice_attempt")
             .delete().eq("id", str(attempt_id)).execute())
            return True
        except Exception as e:
            logger.warning(
                "delete_confident_voice_practice_attempt failed id=%s: %s",
                attempt_id, e)
            return False

    def delete_confident_voice_practice(self, practice_id: str) -> bool:
        """Delete one practice row, once its attempts are gone (0361, E2).

        Its children go by foreign key: coach_moment_error_event CASCADE,
        diagnostic_exercise_teaching.practice_id SET NULL. The caller removes
        every attempt (recording first) before this, so no file is orphaned.
        """
        if not practice_id:
            return False
        try:
            (self.client.table("confident_voice_practice")
             .delete().eq("id", str(practice_id)).execute())
            return True
        except Exception as e:
            logger.warning("delete_confident_voice_practice failed id=%s: %s",
                           practice_id, e)
            return False

    def practice_ids_for_principal(self, principal_id: str) -> list[str]:
        """Every practice belonging to one person, as the governed purge sees
        it (resolve_phase1_purge_subject_graph_v2), so a guest who later
        signed up is one person here exactly as there. Raises on failure: a
        caller erasing data must not read "none" into a failed read."""
        result = self.client.rpc("resolve_phase1_purge_subject_graph_v2", {
            "p_acquisition_principal_id": str(principal_id),
        }).execute()
        data = result.data
        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict) or not isinstance(
                data.get("practice_ids"), list):
            raise RuntimeError("subject graph unavailable")
        return [str(item) for item in data["practice_ids"] if item]

    LEARNING_SHEET_TABLES = ("v4_moment_pick_sheets", "v4_surer_sheets", "coach_block_pick")








    BLIND_LINES = {
        "error_audit": ("error_presence_audit", "coach_id", "answer"),
        "block_pick": ("coach_block_pick", "coach_id", "answered_at"),
        "v4_moment_pick": ("v4_moment_pick_sheets", "rater_id", "answered_at"),
        "v4_surer": ("v4_surer_sheets", "rater_id", "answered_at"),
    }





# Singleton instance
db = DatabaseService()


def new_client() -> Client:
    """A FRESH service-role client, for the few calls that must not share the
    singleton's session (the auth routes' password grant and admin user
    calls mutate the client's auth state). This is the only other place a
    client comes from; nothing outside this module calls create_client
    (audit Q-A2, tests/test_db_client_fence.py). Always the REST client: a
    sign-in changes whose rows its table() calls read, which the direct path
    (services/db_postgres) does not follow."""
    return db._build_rest_client()

# The first-client exercise surface has a dedicated persistence boundary.  It
# shares the already-configured Supabase client but does not enlarge the
# application-wide DatabaseService API.

