CREATE SCHEMA IF NOT EXISTS service_a;
CREATE SCHEMA IF NOT EXISTS service_b;


-- ============================================
-- SERVICE A
-- ============================================

CREATE TABLE IF NOT EXISTS service_a.jobs (
    id UUID PRIMARY KEY,

    topic TEXT NOT NULL,

    status VARCHAR(30) NOT NULL
        CHECK (
            status IN (
                'ACCEPTED',
                'DONE',
                'COMPENSATING',
                'CANCELLED'
            )
        ),

    result TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    completed_at TIMESTAMPTZ
);


CREATE TABLE IF NOT EXISTS service_a.processed (
    event_id UUID PRIMARY KEY,

    job_id UUID NOT NULL,

    event_type VARCHAR(100) NOT NULL,

    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (job_id, event_type)
);


CREATE TABLE IF NOT EXISTS service_a.outbox (
    id UUID PRIMARY KEY,

    event_type VARCHAR(100) NOT NULL,

    routing_key VARCHAR(100) NOT NULL,

    payload JSONB NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    published_at TIMESTAMPTZ
);


CREATE INDEX IF NOT EXISTS idx_a_outbox_unpublished
ON service_a.outbox (created_at)
WHERE published_at IS NULL;


-- ============================================
-- SERVICE B
-- ============================================

CREATE TABLE IF NOT EXISTS service_b.reports (
    job_id UUID PRIMARY KEY,

    result TEXT NOT NULL,

    completed_at TIMESTAMPTZ NOT NULL
);


CREATE TABLE IF NOT EXISTS service_b.processed (
    event_id UUID PRIMARY KEY,

    job_id UUID NOT NULL,

    event_type VARCHAR(100) NOT NULL,

    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (job_id, event_type)
);


CREATE TABLE IF NOT EXISTS service_b.outbox (
    id UUID PRIMARY KEY,

    event_type VARCHAR(100) NOT NULL,

    routing_key VARCHAR(100) NOT NULL,

    payload JSONB NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    published_at TIMESTAMPTZ
);


CREATE INDEX IF NOT EXISTS idx_b_outbox_unpublished
ON service_b.outbox (created_at)
WHERE published_at IS NULL;