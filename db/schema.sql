-- ETF-API database schema (PostgreSQL / Aiven)
--
-- The API assumes these tables already exist: it never creates tables or
-- indexes itself. Apply this file once, before first deploying the API
-- (and again after pulling schema changes), e.g.:
--
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/schema.sql
--
-- Every statement uses IF NOT EXISTS, so re-running this file is a no-op
-- on a database that already has the schema. Note that IF NOT EXISTS does
-- not add columns to existing tables, so schema evolution beyond this
-- bootstrap belongs in explicit ALTER migrations.

CREATE TABLE IF NOT EXISTS etfs (
    isin              TEXT NOT NULL,
    language          TEXT NOT NULL,
    name              TEXT,
    ticker            TEXT,
    num_holdings      INTEGER,
    top10_weight_pct  DOUBLE PRECISION,
    index_name        TEXT,
    investment_focus  TEXT,
    fund_size         TEXT,
    ter               TEXT,
    replication       TEXT,
    legal_structure   TEXT,
    strategy_risk     TEXT,
    sustainable       TEXT,
    fund_currency     TEXT,
    currency_hedged   TEXT,
    volatility_1y     TEXT,
    launch_date       TEXT,
    distribution_policy TEXT,
    fund_domicile     TEXT,
    fund_provider     TEXT,
    scraped_at        TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS etf_holdings (
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    holding_name  TEXT NOT NULL,
    weight_pct    DOUBLE PRECISION,
    scraped_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language, rank)
);

CREATE TABLE IF NOT EXISTS etf_countries (
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    country_name  TEXT NOT NULL,
    weight_pct    DOUBLE PRECISION,
    scraped_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language, rank)
);

CREATE TABLE IF NOT EXISTS etf_sectors (
    isin          TEXT NOT NULL,
    language      TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    sector_name   TEXT NOT NULL,
    weight_pct    DOUBLE PRECISION,
    scraped_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language, rank)
);

CREATE TABLE IF NOT EXISTS scrape_history (
    id               TEXT PRIMARY KEY,
    isin             TEXT NOT NULL,
    language         TEXT NOT NULL,
    scraped_at       TIMESTAMPTZ NOT NULL,
    num_holdings     INTEGER,
    top10_weight_pct DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS amundi_snapshots (
    isin        TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS blackrock_snapshots (
    isin        TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS invesco_snapshots (
    isin        TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS jpmorgan_snapshots (
    isin        TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS xtrackers_snapshots (
    isin        TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS wisdomtree_snapshots (
    isin        TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, language)
);

CREATE TABLE IF NOT EXISTS bitwiseinvestments_snapshots (
    isin        TEXT NOT NULL,
    crypto      TEXT NOT NULL,
    language    TEXT NOT NULL,
    data        JSONB NOT NULL,
    scraped_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, crypto, language)
);

CREATE INDEX IF NOT EXISTS idx_etfs_scraped_at
    ON etfs (scraped_at);

CREATE INDEX IF NOT EXISTS idx_history_isin_lang_scraped
    ON scrape_history (isin, language, scraped_at DESC);

CREATE INDEX IF NOT EXISTS idx_amundi_snapshots_scraped_at
    ON amundi_snapshots (scraped_at);

CREATE INDEX IF NOT EXISTS idx_blackrock_snapshots_scraped_at
    ON blackrock_snapshots (scraped_at);

CREATE INDEX IF NOT EXISTS idx_invesco_snapshots_scraped_at
    ON invesco_snapshots (scraped_at);

CREATE INDEX IF NOT EXISTS idx_jpmorgan_snapshots_scraped_at
    ON jpmorgan_snapshots (scraped_at);

CREATE INDEX IF NOT EXISTS idx_xtrackers_snapshots_scraped_at
    ON xtrackers_snapshots (scraped_at);

CREATE INDEX IF NOT EXISTS idx_wisdomtree_snapshots_scraped_at
    ON wisdomtree_snapshots (scraped_at);

CREATE INDEX IF NOT EXISTS idx_bitwiseinvestments_snapshots_scraped_at
    ON bitwiseinvestments_snapshots (scraped_at);
