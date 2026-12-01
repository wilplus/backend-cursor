-- N732. Archive one conversation independently of its messages and Takes.
ALTER TABLE public.own_chats
    ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;
