-- Phase 1 schema. See CLAUDE.md for the authoritative spec and the
-- rationale behind sector_source_index/sector_classified_at and the
-- deferral of shares_outstanding ingest.

CREATE TABLE IF NOT EXISTS symbols (
  symbol TEXT PRIMARY KEY,
  name TEXT,
  isin TEXT,
  sector TEXT,
  industry TEXT,
  sector_source_index TEXT,
  sector_classified_at DATE,
  corporate_actions_checked_at DATE,  -- NULL = unknown coverage, NOT "no actions occurred". See CLAUDE.md Phase 1 open items.
  listing_date DATE,
  is_active BOOLEAN,
  updated_at TIMESTAMPTZ
);

-- Additive migration for databases created before this column existed.
ALTER TABLE symbols ADD COLUMN IF NOT EXISTS corporate_actions_checked_at DATE;

CREATE TABLE IF NOT EXISTS prices_raw (
  symbol TEXT,
  date DATE,
  open NUMERIC,
  high NUMERIC,
  low NUMERIC,
  close NUMERIC,
  volume BIGINT,
  series TEXT NOT NULL,  -- NSE series of this bar: EQ | BE | BZ. A symbol has one bar per date, so it is never in two series on the same date.
  PRIMARY KEY (symbol, date)
);

-- Additive migration for databases created before this column existed. Every
-- pre-existing row was ingested EQ-only, so 'EQ' is true by construction. A
-- constant default is a metadata-only change (no rewrite, no row updates, so
-- prices_raw stays append-only); the default is then dropped so every future
-- insert must state its series.
ALTER TABLE prices_raw ADD COLUMN IF NOT EXISTS series TEXT NOT NULL DEFAULT 'EQ';
ALTER TABLE prices_raw ALTER COLUMN series DROP DEFAULT;

-- Append-only: the application role may read and insert, never rewrite. The role
-- owns the table so it could grant these back; this stops accidents, not intent.
REVOKE UPDATE, DELETE, TRUNCATE ON prices_raw FROM nse_app;

CREATE TABLE IF NOT EXISTS corporate_actions (
  symbol TEXT,
  ex_date DATE,
  action_type TEXT,  -- split | bonus | split+bonus (one event, one combined factor) | demerger (price factor only) | rights (price factor only) | dividend | consolidation
  ratio_from NUMERIC,
  ratio_to NUMERIC,
  dividend_amount NUMERIC,
  PRIMARY KEY (symbol, ex_date, action_type)
);

CREATE TABLE IF NOT EXISTS shares_outstanding (
  symbol TEXT,
  as_of DATE,
  shares BIGINT,
  PRIMARY KEY (symbol, as_of)
);

-- Sessions NSE held on a Saturday or Sunday (budget day, Muhurat, DR drills, ...).
-- Their bars sit in prices_raw like any other; this table lets Phase 2 tell them
-- apart. reason_verified is false where the label is inferred, not sourced.
CREATE TABLE IF NOT EXISTS special_sessions (
  date DATE PRIMARY KEY,
  reason TEXT NOT NULL,
  reason_verified BOOLEAN NOT NULL DEFAULT false
);

CREATE INDEX IF NOT EXISTS idx_prices_raw_date ON prices_raw (date);
CREATE INDEX IF NOT EXISTS idx_corporate_actions_symbol ON corporate_actions (symbol);
