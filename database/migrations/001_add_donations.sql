-- Adds the donations table referenced by backend/stripe_handler.py
CREATE TABLE IF NOT EXISTS public.donations (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    amount_cents INTEGER NOT NULL,
    stripe_session_id TEXT UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_donations_user_id ON public.donations (user_id);
