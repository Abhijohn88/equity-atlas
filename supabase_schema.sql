-- Equity Atlas — Supabase (PostgreSQL) Schema with Phase 0/1 Validation & Quarantine
-- Run this once in Supabase Dashboard -> SQL Editor

CREATE TABLE IF NOT EXISTS companies (
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    lei TEXT,
    isin TEXT,
    name TEXT NOT NULL,
    sector TEXT,
    currency TEXT NOT NULL DEFAULT 'EUR',
    shares_millions DOUBLE PRECISION DEFAULT 0,
    incorporation_date DATE,
    ipo_listing_date DATE,
    history_status TEXT NOT NULL DEFAULT 'PENDING',       -- COMPLETE_FULL | COMPLETE_YOUNG | INCOMPLETE_BACKFILL | GAP_DETECTED
    validation_status TEXT NOT NULL DEFAULT 'PENDING',    -- VERIFIED | QUARANTINED | STALE
    last_verified_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (country_code, ticker)
);

CREATE TABLE IF NOT EXISTS filings_log (
    filing_id TEXT PRIMARY KEY,
    country_code TEXT NOT NULL,
    lei TEXT,
    company_name TEXT,
    period_end DATE NOT NULL,
    source_url TEXT,
    status TEXT NOT NULL, -- 'ingested' | 'quarantined' | 'skipped' | 'error'
    notes TEXT,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_filings_log_country_period
    ON filings_log (country_code, period_end DESC);

CREATE TABLE IF NOT EXISTS financials (
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    period_label TEXT NOT NULL,
    period_type TEXT NOT NULL, -- 'annual' | 'quarterly'
    end_date DATE NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    facts_json JSONB NOT NULL,
    source_filing_id TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (country_code, ticker, period_label)
);

CREATE TABLE IF NOT EXISTS computed_ratios (
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    ratios_json JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (country_code, ticker)
);

CREATE TABLE IF NOT EXISTS quarantine_queue (
    id BIGSERIAL PRIMARY KEY,
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    filing_id TEXT,
    gate_name TEXT NOT NULL,
    reasons JSONB NOT NULL,
    raw_payload JSONB,
    resolved BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS backfill_queue (
    country_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    missing_years JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | resolved
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (country_code, ticker)
);

CREATE TABLE IF NOT EXISTS ingestion_audit (
    run_id TEXT PRIMARY KEY,
    country_code TEXT NOT NULL,
    tickers_checked INTEGER NOT NULL DEFAULT 0,
    tickers_promoted INTEGER NOT NULL DEFAULT 0,
    tickers_quarantined INTEGER NOT NULL DEFAULT 0,
    tickers_incomplete_history INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
