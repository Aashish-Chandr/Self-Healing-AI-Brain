"""
Prediction summary producer.
Publishes aggregate prediction statistics to Kafka every minute.
"""
import json
import logging
import os
import time
from datetime import datetime

import requests
from dotenv import load_dotenv

from kafka import KafkaProducer

load_dotenv()
logger = logging.getLogger(__name__)

KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
KAFKA_TOPIC_PREDICTIONS = os.getenv("KAFKA_TOPIC_PREDICTIONS", "ml.predictions.summary")
MODEL_SERVER_URL = os.getenv("MODEL_SERVER_URL", "http://localhost:8000")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
PUBLISH_INTERVAL_SECONDS = 60


def get_model_info() -> dict:
    try:
        resp = requests.get(f"{MODEL_SERVER_URL}/model-info", timeout=5)
        return resp.json()
    except Exception:
        return {}


def get_drift_score(model_name: str) -> float | None:
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={"query": f'model_prediction_drift_score{{model_name="{model_name}"}}'},
            timeout=5,
        )
        data = resp.json()
        results = data.get("data", {}).get("result", [])
        if results:
            return float(results[0]["value"][1])
    except Exception:
        pass
    return None


def run():
    producer = KafkaProducer(
        bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
    )

    logger.info("Prediction summary producer started")

    while True:
        try:
            model_info = get_model_info()
            model_name = model_info.get("model_name", "fraud_detection")
            drift_score = get_drift_score(model_name)

            event = {
                "event_type": "prediction_summary",
                "model_name": model_name,
                "model_version": model_info.get("version"),
                "drift_score": drift_score,
                "recent_prediction_count": model_info.get("recent_prediction_count"),
                "current_drift_score": model_info.get("current_drift_score"),
                "timestamp": datetime.utcnow().isoformat(),
            }

            # Emit drift alerts if thresholds exceeded
            if drift_score is not None:
                if drift_score > 0.25:
                    alert_event = {
                        "event_type": "model_drift_critical",
                        "model_name": model_name,
                        "drift_score": drift_score,
                        "threshold": 0.25,
                        "severity": "critical",
                        "timestamp": datetime.utcnow().isoformat(),
                    }
                    producer.send(
                        os.getenv("KAFKA_TOPIC_ALERTS", "infra.alerts"),
                        value=alert_event,
                    )
                    logger.warning(f"CRITICAL drift alert: PSI={drift_score:.3f}")
                elif drift_score > 0.2:
                    alert_event = {
                        "event_type": "model_drift_warning",
                        "model_name": model_name,
                        "drift_score": drift_score,
                        "threshold": 0.2,
                        "severity": "warning",
                        "timestamp": datetime.utcnow().isoformat(),
                    }
                    producer.send(
                        os.getenv("KAFKA_TOPIC_ALERTS", "infra.alerts"),
                        value=alert_event,
                    )

            producer.send(KAFKA_TOPIC_PREDICTIONS, value=event)
            producer.flush()

        except Exception as e:
            logger.error(f"Summary producer error: {e}")

        time.sleep(PUBLISH_INTERVAL_SECONDS)


if __name__ == "__main__":
    run()
