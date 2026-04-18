"""
Chaos injector — intentionally breaks things to test the self-healing agent.
Simulates: drift, pod kills, schema changes, feature store failures.
"""
import argparse
import json
import logging
import os
import subprocess
import time
from datetime import datetime

import psycopg2
import requests
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

POSTGRES_HOST = os.getenv("POSTGRES_HOST", "localhost")
POSTGRES_PORT = int(os.getenv("POSTGRES_PORT", 5432))
POSTGRES_DB = os.getenv("POSTGRES_DB", "feature_store")
POSTGRES_USER = os.getenv("POSTGRES_USER", "mlops")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "mlops_secret")
K8S_NAMESPACE = os.getenv("K8S_NAMESPACE", "ml-platform")
KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")


def inject_schema_change():
    """Rename a column in the feature store to simulate schema drift."""
    logger.warning("💥 CHAOS: Injecting schema change — renaming feature_v1 to feature_v1_renamed")
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            dbname=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
        )
        with conn.cursor() as cur:
            cur.execute(
                "ALTER TABLE transaction_features RENAME COLUMN feature_v1 TO feature_v1_renamed"
            )
        conn.commit()
        conn.close()
        logger.warning("Schema change injected: feature_v1 → feature_v1_renamed")
        return True
    except Exception as e:
        logger.error(f"Schema change failed: {e}")
        return False


def revert_schema_change():
    """Revert the schema change."""
    logger.info("🔧 Reverting schema change")
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            dbname=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
        )
        with conn.cursor() as cur:
            cur.execute(
                "ALTER TABLE transaction_features RENAME COLUMN feature_v1_renamed TO feature_v1"
            )
        conn.commit()
        conn.close()
        logger.info("Schema change reverted")
        return True
    except Exception as e:
        logger.error(f"Schema revert failed: {e}")
        return False


def kill_model_server_pod():
    """Kill a model server pod to test recovery."""
    logger.warning("💥 CHAOS: Killing model server pod")
    try:
        result = subprocess.run(
            [
                "kubectl", "delete", "pod",
                "-l", "app=fraud-detection-model-server",
                "-n", K8S_NAMESPACE,
                "--grace-period=0",
                "--force",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            logger.warning(f"Pod killed: {result.stdout.strip()}")
            return True
        else:
            logger.warning(f"kubectl returned: {result.stderr}")
            return False
    except Exception as e:
        logger.error(f"Pod kill failed: {e}")
        return False


def inject_high_load():
    """Send a burst of requests to spike latency."""
    logger.warning("💥 CHAOS: Injecting high load burst")
    model_server_url = os.getenv("MODEL_SERVER_URL", "http://localhost:8000")
    import threading

    import numpy as np

    rng = np.random.default_rng(99)
    errors = [0]

    def send_burst():
        for _ in range(50):
            try:
                tx = {
                    "transaction_amount": float(rng.lognormal(4.0, 1.0)),
                    "hour_of_day": 14,
                    "day_of_week": 2,
                    "tx_count_last_1h": 5,
                    "tx_count_last_24h": 20,
                    "card_age_days": 365,
                    "account_age_days": 730,
                    "merchant_category": 3,
                    "distance_from_home_km": 10.0,
                    "is_online_transaction": 1,
                    "is_foreign_transaction": 0,
                    "feature_v1": float(rng.normal()),
                    "feature_v2": float(rng.normal()),
                    "feature_v3": float(rng.normal()),
                    "feature_v4": float(rng.normal()),
                    "feature_v5": float(rng.normal()),
                }
                requests.post(f"{model_server_url}/predict", json=tx, timeout=2)
            except Exception:
                errors[0] += 1

    threads = [threading.Thread(target=send_burst) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    logger.warning(f"High load burst complete: {20 * 50} requests, {errors[0]} errors")


def publish_fake_alert(alert_type: str = "model_drift_critical"):
    """Publish a fake alert directly to Kafka for testing."""
    try:
        from kafka import KafkaProducer

        producer = KafkaProducer(
            bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
        )

        event = {
            "event_type": alert_type,
            "model_name": "fraud_detection",
            "drift_score": 0.28,
            "threshold": 0.25,
            "severity": "critical",
            "timestamp": datetime.utcnow().isoformat(),
            "source": "chaos_injector",
        }

        producer.send("infra.alerts", value=event)
        producer.flush()
        producer.close()
        logger.warning(f"Published fake alert: {alert_type}")
        return True
    except Exception as e:
        logger.error(f"Failed to publish fake alert: {e}")
        return False


def run_full_chaos_scenario():
    """
    Run the full demo chaos scenario:
    1. Start sending drifted traffic
    2. Kill a pod
    3. Change the schema
    All simultaneously, then watch the agent heal everything.
    """
    import threading

    logger.warning("=" * 60)
    logger.warning("🔥 STARTING FULL CHAOS SCENARIO")
    logger.warning("=" * 60)

    # Step 1: Publish drift alert
    logger.warning("Step 1: Publishing drift alert...")
    publish_fake_alert("model_drift_critical")
    time.sleep(2)

    # Step 2: Kill a pod (in parallel)
    logger.warning("Step 2: Killing model server pod...")
    pod_thread = threading.Thread(target=kill_model_server_pod)
    pod_thread.start()

    # Step 3: Schema change (in parallel)
    logger.warning("Step 3: Injecting schema change...")
    schema_thread = threading.Thread(target=inject_schema_change)
    schema_thread.start()

    pod_thread.join()
    schema_thread.join()

    logger.warning("=" * 60)
    logger.warning("💥 CHAOS INJECTED — Watch the agent heal the system!")
    logger.warning("Open Grafana: http://localhost:3000")
    logger.warning("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Chaos injector for self-healing demo")
    parser.add_argument(
        "scenario",
        choices=["drift", "pod-kill", "schema-change", "high-load", "full", "revert-schema"],
        help="Chaos scenario to inject",
    )
    args = parser.parse_args()

    scenarios = {
        "drift": lambda: publish_fake_alert("model_drift_critical"),
        "pod-kill": kill_model_server_pod,
        "schema-change": inject_schema_change,
        "high-load": inject_high_load,
        "full": run_full_chaos_scenario,
        "revert-schema": revert_schema_change,
    }

    scenarios[args.scenario]()
