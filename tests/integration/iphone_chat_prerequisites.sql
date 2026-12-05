-- Disposable fixture for the iPhone draft and message-search migrations.
-- These roles are shared by all databases in the rehearsal cluster.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN CREATE ROLE anon; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'service_role') THEN CREATE ROLE service_role; END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS auth;
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE TABLE auth.users (id uuid PRIMARY KEY, email text);
CREATE TABLE public.own_chats (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES auth.users(id),
    title text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    deletion_requested_at timestamptz,
    arc_id uuid,
    legacy_place text
);
CREATE TABLE public.lounge_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    client_id uuid NOT NULL,
    client_created_at timestamptz NOT NULL,
    body text NOT NULL,
    kind text NOT NULL,
    role text NOT NULL,
    metadata jsonb,
    chat_erased boolean NOT NULL DEFAULT false,
    UNIQUE (user_id, client_id)
);
CREATE INDEX lounge_created ON public.lounge_messages (user_id, client_created_at);
CREATE TABLE public.chat_members (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL,
    user_id uuid,
    blocked_spans jsonb NOT NULL DEFAULT '[]'
);
CREATE UNIQUE INDEX chat_me ON public.chat_members (thread_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX chat_member_user ON public.chat_members (user_id);
CREATE TABLE public.chat_messages (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL,
    author_member_id uuid NOT NULL,
    kind text NOT NULL,
    body text NOT NULL,
    meta jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL
);
CREATE INDEX chat_thread_created ON public.chat_messages (thread_id, created_at);
CREATE TABLE public.chat_message_audio (
    message_id uuid PRIMARY KEY,
    thread_id uuid NOT NULL,
    user_id uuid,
    words text
);
CREATE TABLE public.v2_sessions (
    id uuid PRIMARY KEY,
    user_id uuid,
    slide_transcripts jsonb
);
CREATE INDEX sessions_user ON public.v2_sessions (user_id);
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO service_role;
