-- Feature Store Schema
-- PostgreSQL schema for the fraud detection feature store

CREATE SCHEMA IF NOT EXISTS features;

-- Transaction features table
CREATE TABLE IF NOT EXISTS transaction_features (
    transaction_id      VARCHAR(64) PRIMARY KEY,
    transaction_amount  DECIMAL(12, 2) NOT NULL,
    hour_of_day         SMALLINT NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    day_of_week         SMALLINT NOT NULL CHECK (day_of_week BETWEEN 0 AND 6),
    tx_count_last_1h    INTEGER NOT NULL DEFAULT 0,
    tx_count_last_24h   INTEGER NOT NULL DEFAULT 0,
    card_age_days       INTEGER NOT NULL DEFAULT 365,
    account_age_days    INTEGER NOT NULL DEFAULT 365,
    merchant_category   SMALLINT NOT NULL DEFAULT 0,
    distance_from_home_km DECIMAL(10, 2) NOT NULL DEFAULT 0,
    is_online_transaction SMALLINT NOT NULL DEFAULT 0,
    is_foreign_transaction SMALLINT NOT NULL DEFAULT 0,
    feature_v1          DECIMAL(10, 6) NOT NULL DEFAULT 0,
    feature_v2          DECIMAL(10, 6) NOT NULL DEFAULT 0,
    feature_v3          DECIMAL(10, 6) NOT NULL DEFAULT 0,
    feature_v4          DECIMAL(10, 6) NOT NULL DEFAULT 0,
    feature_v5          DECIMAL(10, 6) NOT NULL DEFAULT 0,
    created_at          TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at          TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Index for fast lookups
CREATE INDEX IF NOT EXISTS idx_transaction_features_created_at
    ON transaction_features (created_at DESC);

-- Model baseline stats table (used for drift detection)
CREATE TABLE IF NOT EXISTS model_baselines (
    id              SERIAL PRIMARY KEY,
    model_name      VARCHAR(128) NOT NULL,
    model_version   VARCHAR(32) NOT NULL,
    run_id          VARCHAR(64) NOT NULL,
    baseline_mean   DECIMAL(10, 6) NOT NULL,
    baseline_std    DECIMAL(10, 6) NOT NULL,
    baseline_p25    DECIMAL(10, 6) NOT NULL,
    baseline_p50    DECIMAL(10, 6) NOT NULL,
    baseline_p75    DECIMAL(10, 6) NOT NULL,
    baseline_p95    DECIMAL(10, 6) NOT NULL,
    created_at      TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    UNIQUE (model_name, model_version)
);

-- Prediction log table (for audit and drift analysis)
CREATE TABLE IF NOT EXISTS prediction_log (
    id                  BIGSERIAL PRIMARY KEY,
    transaction_id      VARCHAR(64),
    model_name          VARCHAR(128) NOT NULL,
    model_version       VARCHAR(32) NOT NULL,
    fraud_probability   DECIMAL(10, 6) NOT NULL,
    is_fraud            BOOLEAN NOT NULL,
    latency_ms          DECIMAL(10, 2),
    created_at          TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_prediction_log_created_at
    ON prediction_log (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_prediction_log_model
    ON prediction_log (model_name, model_version, created_at DESC);

-- Incident log table
CREATE TABLE IF NOT EXISTS incident_log (
    id              SERIAL PRIMARY KEY,
    incident_type   VARCHAR(128) NOT NULL,
    severity        VARCHAR(32) NOT NULL,
    description     TEXT,
    root_cause      TEXT,
    action_taken    TEXT,
    outcome         TEXT,
    resolved_at     TIMESTAMP WITH TIME ZONE,
    created_at      TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Trigger to update updated_at
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql';

CREATE TRIGGER update_transaction_features_updated_at
    BEFORE UPDATE ON transaction_features
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Seed some sample data
INSERT INTO transaction_features (
    transaction_id, transaction_amount, hour_of_day, day_of_week,
    tx_count_last_1h, tx_count_last_24h, card_age_days, account_age_days,
    merchant_category, distance_from_home_km, is_online_transaction,
    is_foreign_transaction, feature_v1, feature_v2, feature_v3, feature_v4, feature_v5
) VALUES
    ('txn_001', 125.50, 14, 2, 1, 5, 730, 1095, 3, 2.5, 0, 0, 0.12, -0.34, 0.56, 0.78, -0.90),
    ('txn_002', 2500.00, 2, 6, 5, 12, 30, 45, 7, 850.0, 1, 1, 1.23, 0.45, -0.67, 0.89, 0.11),
    ('txn_003', 45.99, 10, 1, 0, 3, 1825, 2190, 1, 0.5, 0, 0, -0.22, 0.33, -0.44, 0.55, -0.66)
ON CONFLICT (transaction_id) DO NOTHING;
