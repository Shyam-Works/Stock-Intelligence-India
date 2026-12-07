-- Stock Intelligence India: one-time Supabase setup (run in Supabase -> SQL Editor).
-- Then run web/sql/login_protection.sql.
BEGIN;

CREATE TABLE IF NOT EXISTS public.scan_runs (
    run_id                  text PRIMARY KEY,
    status                  text,
    progress_percent        integer,
    active_stage            text,
    total_stages            integer,
    completed_stages        integer,
    started_at              timestamptz,
    finished_at             timestamptz,
    updated_at              timestamptz DEFAULT now(),
    window_start            timestamptz,
    window_end              timestamptz,
    market_session          text,
    elapsed_seconds         numeric,
    universe_count          integer,
    swing_count             integer,
    unusual_activity_count  integer,
    long_term_count         integer,
    watchlist_count         integer,
    prompt_characters       integer,
    prompt_path             text,
    stages                  jsonb,
    warnings                jsonb,
    error                   text,
    summary                 jsonb
);
CREATE INDEX IF NOT EXISTS scan_runs_started_at_idx ON public.scan_runs (started_at DESC);

-- Only the server-side secret key (GitHub Actions + Vercel function) may read or write.
ALTER TABLE public.scan_runs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scan_runs FROM anon, authenticated;

-- Private storage bucket for prompts and persistent scanner state.
INSERT INTO storage.buckets (id, name, public)
VALUES ('stock-intelligence', 'stock-intelligence', false)
ON CONFLICT (id) DO UPDATE SET public = false;

COMMIT;
