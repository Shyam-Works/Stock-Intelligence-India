BEGIN;
CREATE TABLE IF NOT EXISTS public.si_login_limit (
    id integer PRIMARY KEY CHECK (id = 1),
    window_start timestamptz NOT NULL,
    attempts integer NOT NULL CHECK (attempts >= 0)
);
ALTER TABLE public.si_login_limit ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.si_login_limit FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.si_login_limit TO service_role;
CREATE OR REPLACE FUNCTION public.si_login_attempt()
RETURNS boolean
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    current_attempts integer;
BEGIN
    INSERT INTO public.si_login_limit AS limiter (id, window_start, attempts)
    VALUES (1, pg_catalog.statement_timestamp(), 1)
    ON CONFLICT (id) DO UPDATE
    SET attempts = CASE WHEN limiter.window_start <= pg_catalog.statement_timestamp() - interval '5 minutes'
                        THEN 1 ELSE LEAST(limiter.attempts + 1, 9) END,
        window_start = CASE WHEN limiter.window_start <= pg_catalog.statement_timestamp() - interval '5 minutes'
                            THEN pg_catalog.statement_timestamp() ELSE limiter.window_start END
    RETURNING attempts INTO current_attempts;
    RETURN current_attempts <= 8;
END;
$$;
REVOKE ALL ON FUNCTION public.si_login_attempt() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.si_login_attempt() TO service_role;
COMMIT;
