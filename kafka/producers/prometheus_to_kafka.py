"""
Prometheus Alertmanager → Kafka producer.
Bridges Prometheus alerts to the agent's event stream.
Also runs as a FastAPI webhook receiver for Alertmanager.
"""
import json
import logging
import os
from datetime import datetime

from dotenv import load_dotenv
from fastapi import FastAPI, Request

from kafka import KafkaProducer

load_dotenv()
logger = logging.getLogger(__name__)

KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
KAFKA_TOPIC_ALERTS = os.getenv("KAFKA_TOPIC_ALERTS", "infra.alerts")

app = FastAPI(title="Prometheus-to-Kafka Bridge")

_producer: KafkaProducer | None = None


def get_producer() -> KafkaProducer:
    global _producer
    if _producer is None:
        _producer = KafkaProducer(
            bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            retries=3,
        )
    return _producer


@app.post("/webhook/alertmanager")
async def alertmanager_webhook(request: Request):
    """Receive Alertmanager webhook and publish to Kafka."""
    payload = await request.json()
    producer = get_producer()

    for alert in payload.get("alerts", []):
        labels = alert.get("labels", {})
        annotations = alert.get("annotations", {})

        event = {
            "event_type": "prometheus_alert",
            "alert_name": labels.get("alertname"),
            "severity": labels.get("severity", "warning"),
            "status": alert.get("status"),  # firing or resolved
            "model_name": labels.get("model_name", "fraud_detection"),
            "namespace": labels.get("namespace", "ml-platform"),
            "summary": annotations.get("summary", ""),
            "description": annotations.get("description", ""),
            "labels": labels,
            "starts_at": alert.get("startsAt"),
            "ends_at": alert.get("endsAt"),
            "timestamp": datetime.utcnow().isoformat(),
        }

        # Map alert names to specific event types for the agent
        alert_name = labels.get("alertname", "")
        if "Drift" in alert_name:
            event["event_type"] = (
                "model_drift_critical"
                if labels.get("severity") == "critical"
                else "model_drift_warning"
            )
        elif "CrashLoop" in alert_name:
            event["event_type"] = "pod_crash_loop"
        elif "Latency" in alert_name:
            event["event_type"] = "high_latency"
        elif "FeatureStore" in alert_name:
            event["event_type"] = "feature_store_error"

        if alert.get("status") == "firing":
            producer.send(KAFKA_TOPIC_ALERTS, value=event)
            logger.info(f"Published alert: {event['alert_name']} ({event['severity']})")

    producer.flush()
    return {"status": "ok", "processed": len(payload.get("alerts", []))}


@app.get("/health")
async def health():
    return {"status": "healthy"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=9095)
