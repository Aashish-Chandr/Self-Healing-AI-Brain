"""
Traffic simulator — sends realistic and drifted transactions to the model server.
Simulates 10 req/s, then introduces drift after 30 minutes.
"""
import argparse
import logging
import os
import time

import numpy as np
import requests
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

MODEL_SERVER_URL = os.getenv("MODEL_SERVER_URL", "http://localhost:8000")
REQUESTS_PER_SECOND = 10
DRIFT_START_MINUTES = 30


def generate_normal_transaction(rng: np.random.Generator) -> dict:
    """Generate a realistic normal transaction."""
    return {
        "transaction_amount": float(rng.lognormal(mean=3.8, sigma=0.9)),
        "hour_of_day": int(rng.integers(0, 24)),
        "day_of_week": int(rng.integers(0, 7)),
        "tx_count_last_1h": int(rng.poisson(1.2)),
        "tx_count_last_24h": int(rng.poisson(8.5)),
        "card_age_days": int(rng.integers(30, 3650)),
        "account_age_days": int(rng.integers(90, 5000)),
        "merchant_category": int(rng.integers(0, 10)),
        "distance_from_home_km": float(rng.exponential(50)),
        "is_online_transaction": int(rng.integers(0, 2)),
        "is_foreign_transaction": int(rng.integers(0, 2)),
        "feature_v1": float(rng.normal(0, 1)),
        "feature_v2": float(rng.normal(0, 1)),
        "feature_v3": float(rng.normal(0, 1)),
        "feature_v4": float(rng.normal(0, 1)),
        "feature_v5": float(rng.normal(0, 1)),
        "transaction_id": f"txn_{int(time.time() * 1000)}_{rng.integers(1000, 9999)}",
    }


def generate_drifted_transaction(rng: np.random.Generator, drift_factor: float = 0.5) -> dict:
    """Generate a drifted transaction simulating concept drift."""
    tx = generate_normal_transaction(rng)

    # Shift transaction amounts upward (new fraud pattern)
    tx["transaction_amount"] *= (1 + drift_factor * rng.random())

    # More online transactions
    tx["is_online_transaction"] = 1 if rng.random() < 0.7 else 0

    # Higher velocity
    tx["tx_count_last_1h"] = int(tx["tx_count_last_1h"] * 2)
    tx["tx_count_last_24h"] = int(tx["tx_count_last_24h"] * 1.5)

    # Shift feature distributions
    tx["feature_v1"] = float(rng.normal(1.5, 1.2))  # Shifted mean
    tx["feature_v2"] = float(rng.normal(-1.0, 0.8))

    return tx


def run_simulator(
    requests_per_second: int = REQUESTS_PER_SECOND,
    drift_start_minutes: int = DRIFT_START_MINUTES,
    run_forever: bool = True,
    total_requests: int | None = None,
):
    rng = np.random.default_rng(42)
    start_time = time.time()
    request_count = 0
    error_count = 0
    drift_active = False

    logger.info(
        f"Traffic simulator starting: {requests_per_second} req/s, "
        f"drift starts at {drift_start_minutes} minutes"
    )
    logger.info(f"Target: {MODEL_SERVER_URL}/predict")

    interval = 1.0 / requests_per_second

    while run_forever or (total_requests and request_count < total_requests):
        loop_start = time.time()

        # Check if drift should start
        elapsed_minutes = (time.time() - start_time) / 60
        if elapsed_minutes >= drift_start_minutes and not drift_active:
            drift_active = True
            logger.warning(
                f"🌊 DRIFT ACTIVATED at {elapsed_minutes:.1f} minutes — "
                f"sending drifted transactions"
            )

        # Generate transaction
        if drift_active:
            # Gradually increase drift factor
            drift_factor = min(0.8, (elapsed_minutes - drift_start_minutes) / 10)
            tx = generate_drifted_transaction(rng, drift_factor=drift_factor)
        else:
            tx = generate_normal_transaction(rng)

        # Send request
        try:
            resp = requests.post(
                f"{MODEL_SERVER_URL}/predict",
                json=tx,
                timeout=5,
            )
            resp.raise_for_status()
            result = resp.json()
            request_count += 1

            if request_count % 100 == 0:
                logger.info(
                    f"Sent {request_count} requests | "
                    f"Errors: {error_count} | "
                    f"Drift: {'ACTIVE' if drift_active else 'inactive'} | "
                    f"Last fraud_prob: {result.get('fraud_probability', 'N/A')}"
                )

        except requests.exceptions.ConnectionError:
            error_count += 1
            if error_count % 10 == 1:
                logger.warning(f"Cannot connect to model server at {MODEL_SERVER_URL}")
            time.sleep(1)
            continue
        except Exception as e:
            error_count += 1
            if error_count % 50 == 1:
                logger.error(f"Request error: {e}")

        # Rate limiting
        elapsed = time.time() - loop_start
        sleep_time = max(0, interval - elapsed)
        if sleep_time > 0:
            time.sleep(sleep_time)

    logger.info(f"Simulator finished: {request_count} requests, {error_count} errors")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Traffic simulator for fraud detection model")
    parser.add_argument("--rps", type=int, default=REQUESTS_PER_SECOND, help="Requests per second")
    parser.add_argument(
        "--drift-start",
        type=int,
        default=DRIFT_START_MINUTES,
        help="Minutes before drift starts",
    )
    parser.add_argument("--total", type=int, default=None, help="Total requests (None = forever)")
    args = parser.parse_args()

    run_simulator(
        requests_per_second=args.rps,
        drift_start_minutes=args.drift_start,
        run_forever=args.total is None,
        total_requests=args.total,
    )
