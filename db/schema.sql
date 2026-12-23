-- National Telecom Operator - CDR Mediation & Billing Engine Schema
-- Target: PostgreSQL 15+ (Local or Amazon RDS)

-- 1. Tariff Plans (Voice, SMS, 5G Data + Roaming Multiplier + Monthly Bundles)
CREATE TABLE IF NOT EXISTS tariff_plans (
    plan_id             SERIAL PRIMARY KEY,
    plan_name           VARCHAR(80) NOT NULL UNIQUE,
    monthly_fee         NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    voice_rate_per_min  NUMERIC(10, 4) NOT NULL,  -- Local voice rate per minute
    sms_rate_per_msg    NUMERIC(10, 4) NOT NULL,  -- Local SMS rate
    data_rate_per_mb    NUMERIC(10, 4) NOT NULL,  -- Overage 5G data rate per MB
    roaming_multiplier  NUMERIC(6, 2)  NOT NULL DEFAULT 3.00,
    included_voice_mins INT            NOT NULL DEFAULT 0,
    included_sms_count  INT            NOT NULL DEFAULT 0,
    included_data_mb    NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    created_at          TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

-- 2. Subscribers
CREATE TABLE IF NOT EXISTS subscribers (
    subscriber_id       SERIAL PRIMARY KEY,
    msisdn              VARCHAR(20) NOT NULL UNIQUE, -- Phone number e.g. +201000000001
    full_name           VARCHAR(120) NOT NULL,
    home_country        VARCHAR(3) NOT NULL DEFAULT 'EGY',
    plan_id             INT NOT NULL REFERENCES tariff_plans(plan_id),
    rem_voice_mins      INT NOT NULL DEFAULT 0,
    rem_sms_count       INT NOT NULL DEFAULT 0,
    rem_data_mb         NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    status              VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Mediation Batches (Tracks every 5-minute MSC ingestion run)
CREATE TABLE IF NOT EXISTS cdr_batches (
    batch_id            VARCHAR(64) PRIMARY KEY,
    msc_node            VARCHAR(40) NOT NULL,
    source_file         TEXT NOT NULL,
    s3_archive_uri      TEXT,
    total_records       INT NOT NULL DEFAULT 0,
    valid_records       INT NOT NULL DEFAULT 0,
    duplicate_records   INT NOT NULL DEFAULT 0,
    malformed_records   INT NOT NULL DEFAULT 0,
    ingested_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Rated CDRs (Deduplicated via UNIQUE cdr_id, indexed for fast month-end invoicing)
CREATE TABLE IF NOT EXISTS rated_cdrs (
    id                  BIGSERIAL PRIMARY KEY,
    cdr_id              VARCHAR(64) NOT NULL UNIQUE, -- Guarantees idempotency / deduplication
    batch_id            VARCHAR(64) NOT NULL REFERENCES cdr_batches(batch_id),
    subscriber_id       INT NOT NULL REFERENCES subscribers(subscriber_id),
    caller_msisdn       VARCHAR(20) NOT NULL,
    callee_msisdn       VARCHAR(20),                 -- NULL for 5G data sessions
    service_type        VARCHAR(10) NOT NULL CHECK (service_type IN ('VOICE', 'SMS', 'DATA_5G')),
    event_timestamp     TIMESTAMPTZ NOT NULL,
    duration_sec        INT NOT NULL DEFAULT 0,      -- Voice duration
    data_volume_mb      NUMERIC(12, 3) NOT NULL DEFAULT 0.000, -- 5G data volume
    origin_country      VARCHAR(3) NOT NULL DEFAULT 'EGY',
    is_roaming          BOOLEAN NOT NULL DEFAULT FALSE,
    bundle_deducted     NUMERIC(12, 3) NOT NULL DEFAULT 0.000,
    rated_amount        NUMERIC(10, 4) NOT NULL DEFAULT 0.0000,
    rated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- High-IOPS performance indexes for month-end invoice generation & lawful intercept lookups
CREATE INDEX IF NOT EXISTS idx_rated_cdrs_sub_time ON rated_cdrs (subscriber_id, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_rated_cdrs_caller_time ON rated_cdrs (caller_msisdn, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_rated_cdrs_batch ON rated_cdrs (batch_id);

-- 5. Month-End Invoices
CREATE TABLE IF NOT EXISTS invoices (
    invoice_id          SERIAL PRIMARY KEY,
    subscriber_id       INT NOT NULL REFERENCES subscribers(subscriber_id),
    billing_month       VARCHAR(7) NOT NULL, -- Format: YYYY-MM
    monthly_fee         NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    voice_charges       NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    sms_charges         NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    data_charges        NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    roaming_charges     NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    total_amount        NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    cdr_count           INT NOT NULL DEFAULT 0,
    status              VARCHAR(20) NOT NULL DEFAULT 'GENERATED',
    generated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (subscriber_id, billing_month)
);

-- 6. Telecom Security: Lawful Intercept & Sensitive Access Audit Log
CREATE TABLE IF NOT EXISTS lawful_intercept_audit_logs (
    audit_id            BIGSERIAL PRIMARY KEY,
    actor_role          VARCHAR(40) NOT NULL,
    target_msisdn       VARCHAR(20) NOT NULL,
    warrant_id          VARCHAR(64),
    action              VARCHAR(60) NOT NULL,
    client_ip           VARCHAR(45),
    records_returned    INT NOT NULL DEFAULT 0,
    accessed_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
