"""
Prometheus metrics tool for the self-healing agent.
Queries Prometheus for model performance and infrastructure metrics.
"""
import logging
import os
from datetime import datetime, timedelta
from typing import Any

import requests

logger = logging.getLogger(__name__)

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")


def _query_prometheus(query: str, time_window_minutes: int = 60) -> list[dict]:
    """Execute a PromQL instant query."""
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={"query": query},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        if data["status"] == "success":
            return data["data"]["result"]
        return []
    except Exception as e:
        logger.warning(f"Prometheus query failed: {query!r} — {e}")
        return []


def _query_range(query: str, minutes: int = 60) -> list[dict]:
    """Execute a PromQL range query."""
    end = datetime.utcnow()
    start = end - timedelta(minutes=minutes)
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query_range",
            params={
                "query": query,
                "start": start.isoformat() + "Z",
                "end": end.isoformat() + "Z",
                "step": "60s",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data["status"] == "success":
            return data["data"]["result"]
        return []
    except Exception as e:
        logger.warning(f"Prometheus range query failed: {query!r} — {e}")
        return []


def get_model_metrics(model_name: str, time_window_minutes: int = 60) -> dict[str, Any]:
    """
    Query Prometheus for model performance metrics.

    Args:
        model_name: Name of the ML model (e.g., 'fraud_detection')
        time_window_minutes: Time window to analyze (default: 60 minutes)

    Returns:
        Dictionary with current metrics including drift score, latency, error rate, etc.
    """
    metrics = {
        "model_name": model_name,
        "time_window_minutes": time_window_minutes,
        "timestamp": datetime.utcnow().isoformat(),
    }

    # Drift score
    drift_results = _query_prometheus(
        f'model_prediction_drift_score{{model_name="{model_name}"}}'
    )
    if drift_results:
        metrics["drift_score"] = float(drift_results[0]["value"][1])
        metrics["drift_status"] = (
            "critical" if metrics["drift_score"] > 0.25
            else "warning" if metrics["drift_score"] > 0.2
            else "healthy"
        )
    else:
        metrics["drift_score"] = None
        metrics["drift_status"] = "unknown"

    # Request rate (requests per second)
    rps_results = _query_prometheus(
        f'rate(model_predictions_total{{model_name="{model_name}"}}[5m])'
    )
    if rps_results:
        metrics["request_rate_per_second"] = round(
            sum(float(r["value"][1]) for r in rps_results), 4
        )

    # Error rate
    error_results = _query_prometheus(
        'rate(http_requests_total{status=~"5.."}[5m])'
    )
    total_results = _query_prometheus(
        'rate(http_requests_total[5m])'
    )
    if error_results and total_results:
        total_rps = sum(float(r["value"][1]) for r in total_results)
        error_rps = sum(float(r["value"][1]) for r in error_results)
        metrics["error_rate"] = round(error_rps / max(total_rps, 0.001), 4)
    else:
        metrics["error_rate"] = 0.0

    # Latency percentiles
    for percentile, pct_label in [(0.5, "p50"), (0.95, "p95"), (0.99, "p99")]:
        lat_results = _query_prometheus(
            f'histogram_quantile({percentile}, '
            f'rate(model_prediction_latency_seconds_bucket{{model_name="{model_name}"}}[5m]))'
        )
        if lat_results:
            val = float(lat_results[0]["value"][1])
            metrics[f"latency_{pct_label}_ms"] = round(val * 1000, 2)

    # Fraud rate (recent predictions)
    fraud_results = _query_prometheus(
        f'rate(model_predictions_total{{model_name="{model_name}",result="fraud"}}[{time_window_minutes}m])'
    )
    legit_results = _query_prometheus(
        f'rate(model_predictions_total{{model_name="{model_name}",result="legitimate"}}[{time_window_minutes}m])'
    )
    if fraud_results and legit_results:
        fraud_rate_val = sum(float(r["value"][1]) for r in fraud_results)
        legit_rate_val = sum(float(r["value"][1]) for r in legit_results)
        total = fraud_rate_val + legit_rate_val
        if total > 0:
            metrics["current_fraud_rate"] = round(fraud_rate_val / total, 4)

    # Feature store errors
    fs_error_results = _query_prometheus(
        'rate(feature_store_errors_total[5m])'
    )
    if fs_error_results:
        metrics["feature_store_error_rate"] = round(
            sum(float(r["value"][1]) for r in fs_error_results), 4
        )

    # Pod health (from kube-state-metrics)
    ready_pods = _query_prometheus(
        'kube_deployment_status_replicas_ready{deployment="fraud-detection-model-server"}'
    )
    desired_pods = _query_prometheus(
        'kube_deployment_spec_replicas{deployment="fraud-detection-model-server"}'
    )
    if ready_pods and desired_pods:
        metrics["pods_ready"] = int(float(ready_pods[0]["value"][1]))
        metrics["pods_desired"] = int(float(desired_pods[0]["value"][1]))
        metrics["pod_health"] = (
            "healthy" if metrics["pods_ready"] == metrics["pods_desired"]
            else "degraded"
        )

    logger.info(f"Metrics retrieved for {model_name}: drift={metrics.get('drift_score')}")
    return metrics
