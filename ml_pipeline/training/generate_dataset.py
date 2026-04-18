"""
Synthetic fraud detection dataset generator.
Produces a realistic dataset without requiring Kaggle credentials.
"""
import os

import numpy as np
import pandas as pd
from sklearn.datasets import make_classification

RANDOM_STATE = 42
N_SAMPLES = 100_000
FRAUD_RATE = 0.035  # 3.5% fraud — realistic for card fraud


def generate_fraud_dataset(n_samples: int = N_SAMPLES, seed: int = RANDOM_STATE) -> pd.DataFrame:
    rng = np.random.default_rng(seed)

    # Core transaction features
    transaction_amounts = np.where(
        rng.random(n_samples) < FRAUD_RATE,
        rng.lognormal(mean=4.5, sigma=1.2, size=n_samples),   # fraud: unusual amounts
        rng.lognormal(mean=3.8, sigma=0.9, size=n_samples),   # legit: normal amounts
    )

    # Time features
    hours = rng.integers(0, 24, size=n_samples)
    days_of_week = rng.integers(0, 7, size=n_samples)

    # Velocity features (transactions in last N hours)
    tx_last_1h = rng.poisson(lam=1.2, size=n_samples)
    tx_last_24h = rng.poisson(lam=8.5, size=n_samples)

    # Card / account features
    card_age_days = rng.integers(1, 3650, size=n_samples)
    account_age_days = rng.integers(30, 5000, size=n_samples)

    # Merchant category (one-hot encoded as integer 0-9)
    merchant_category = rng.integers(0, 10, size=n_samples)

    # Distance from home (km)
    distance_from_home = rng.exponential(scale=50, size=n_samples)

    # Device / channel
    is_online = rng.integers(0, 2, size=n_samples)
    is_foreign = rng.integers(0, 2, size=n_samples)

    # Build feature matrix for sklearn
    X, y = make_classification(
        n_samples=n_samples,
        n_features=10,
        n_informative=7,
        n_redundant=2,
        n_clusters_per_class=2,
        weights=[1 - FRAUD_RATE, FRAUD_RATE],
        flip_y=0.01,
        random_state=seed,
    )

    df = pd.DataFrame({
        "transaction_amount": transaction_amounts,
        "hour_of_day": hours,
        "day_of_week": days_of_week,
        "tx_count_last_1h": tx_last_1h,
        "tx_count_last_24h": tx_last_24h,
        "card_age_days": card_age_days,
        "account_age_days": account_age_days,
        "merchant_category": merchant_category,
        "distance_from_home_km": distance_from_home,
        "is_online_transaction": is_online,
        "is_foreign_transaction": is_foreign,
        # sklearn synthetic features for richer signal
        "feature_v1": X[:, 0],
        "feature_v2": X[:, 1],
        "feature_v3": X[:, 2],
        "feature_v4": X[:, 3],
        "feature_v5": X[:, 4],
        "is_fraud": y,
    })

    return df


def generate_drifted_dataset(base_df: pd.DataFrame, drift_factor: float = 0.3) -> pd.DataFrame:
    """
    Produce a drifted version of the dataset simulating concept drift.
    Shifts transaction amounts and velocity features.
    """
    drifted = base_df.copy()
    rng = np.random.default_rng(99)

    # Shift transaction amounts upward (new fraud pattern)
    drifted["transaction_amount"] *= (1 + drift_factor * rng.random(len(drifted)))

    # Increase online transactions
    drifted["is_online_transaction"] = np.where(
        rng.random(len(drifted)) < 0.6, 1, drifted["is_online_transaction"]
    )

    # Shift velocity
    drifted["tx_count_last_1h"] = (drifted["tx_count_last_1h"] * 1.5).astype(int)

    return drifted


if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)

    print("Generating base fraud dataset...")
    df = generate_fraud_dataset()
    print(f"  Total samples: {len(df):,}")
    print(f"  Fraud rate: {df['is_fraud'].mean():.2%}")

    # Train / validation / test split
    train_end = int(0.7 * len(df))
    val_end = int(0.85 * len(df))

    train_df = df.iloc[:train_end]
    val_df = df.iloc[train_end:val_end]
    test_df = df.iloc[val_end:]

    train_df.to_parquet("data/train.parquet", index=False)
    val_df.to_parquet("data/val.parquet", index=False)
    test_df.to_parquet("data/test.parquet", index=False)

    print(f"  Train: {len(train_df):,} | Val: {len(val_df):,} | Test: {len(test_df):,}")

    # Drifted test set for simulation
    drifted_df = generate_drifted_dataset(test_df)
    drifted_df.to_parquet("data/test_drifted.parquet", index=False)
    print("  Drifted test set saved.")
    print("Done.")
