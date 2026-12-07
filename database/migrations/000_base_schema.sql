-- Portable base schema for fresh PostgreSQL 16 Docker initialization
CREATE TABLE IF NOT EXISTS public.tracks (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    artist TEXT,
    url TEXT UNIQUE NOT NULL,
    bpm DOUBLE PRECISION,
    duration DOUBLE PRECISION,
    source TEXT DEFAULT 'soundcloud',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_tracks_bpm ON public.tracks (bpm);

CREATE TABLE IF NOT EXISTS public.user_subscriptions (
    user_id BIGINT PRIMARY KEY,
    tier TEXT NOT NULL DEFAULT 'free',
    stripe_customer_id TEXT,
    stripe_subscription_id TEXT,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.user_usage (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    command_type TEXT NOT NULL,
    used_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_user_usage_user_time ON public.user_usage (user_id, used_at);

CREATE TABLE IF NOT EXISTS public.user_votes (
    user_id BIGINT PRIMARY KEY,
    last_voted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    vote_count INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS public.tracked_servers (
    id BIGINT PRIMARY KEY,
    name TEXT NOT NULL,
    member_count INTEGER NOT NULL DEFAULT 0,
    joined_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.premium_cache_refresh (
    id INTEGER PRIMARY KEY DEFAULT 1,
    last_refresh TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.progress_updates (
    job_id TEXT PRIMARY KEY,
    session_id TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
