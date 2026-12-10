-- recordings_are_found_by_their_take (0554)
--
-- recordings.session_v2_id references v2_sessions(id) ON DELETE SET NULL
-- (v2_schema_unified.sql, add_recordings_v2_columns.sql), and nothing
-- indexes it. So every deleted v2 session makes PostgreSQL read the whole
-- of recordings to find the rows to unlink. The incomplete-session cleanup
-- (DatabaseService.v2_cleanup_incomplete_sessions) deletes stale sessions
-- one statement each, so one run scans recordings once per session. The
-- coach-review recording lookup (services/human_coach_reviews.py) and the
-- training-import erase (services/training_import_erase.py) also filter
-- recordings on session_v2_id.
--
-- The table statistics on production (pg_stat_user_tables, read
-- 2026-12-10) showed 377 sequential scans and 0 index scans on recordings.
-- This index lets those deletes and lookups go straight to the rows. It is
-- housekeeping: the same reading showed only a few MiB of reads in total,
-- so it is not expected to change the Supabase disk budget on its own.
--
-- recordings.session_id (the v1 flow) is deliberately not indexed: only the
-- v1 incomplete-session cleanup filters on it.
--
-- Plain CREATE INDEX, not CONCURRENTLY: the runner sends a file as one
-- transaction, where CONCURRENTLY is refused (see claim_owner_indexes.sql,
-- 0474). No BEGIN/COMMIT here: the runner owns the transaction, so the
-- index and its schema_migrations row commit together.
--
-- The build holds a SHARE lock on recordings until the transaction
-- commits: reads continue, a new recording's INSERT waits. While the lock
-- is being waited for, later INSERTs queue behind it too. lock_timeout
-- caps that wait at 5 s and statement_timeout caps the CREATE INDEX,
-- wait included, at 10 s. The lock is then held only for the runner's
-- ledger insert and commit, a few milliseconds. If either timeout
-- fires, this migration fails, nothing changes, and it is retried at the
-- next boot. A table of tens of thousands of rows builds in well under a
-- second. Both settings are LOCAL, so they end with this transaction.
--
-- Idempotent + additive, per the standing constraint: safe to re-run.
-- IF NOT EXISTS matches on the name only; the production index list read
-- on 2026-12-10 had no index on session_v2_id under any name. Nothing
-- dropped; no env var.

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '10s';

CREATE INDEX IF NOT EXISTS recordings_session_v2_id_idx
    ON public.recordings (session_v2_id);
