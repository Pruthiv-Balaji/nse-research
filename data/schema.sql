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
  PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS corporate_actions (
  symbol TEXT,
  ex_date DATE,
  action_type TEXT,  -- split | bonus | dividend | consolidation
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

CREATE INDEX IF NOT EXISTS idx_prices_raw_date ON prices_raw (date);
CREATE INDEX IF NOT EXISTS idx_corporate_actions_symbol ON corporate_actions (symbol);
