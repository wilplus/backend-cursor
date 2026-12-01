BEGIN;
SET LOCAL lock_timeout = '5s';

-- Personal conversation deletion intake. Requests stay scoped to the chat
-- until a reviewer can verify the exact conversation and its attachments.
ALTER TABLE public.own_chats
    ADD COLUMN IF NOT EXISTS deletion_requested_at TIMESTAMPTZ
    CHECK (deletion_requested_at IS NULL OR (archived_at IS NOT NULL AND arc_id IS NULL));

COMMIT;
