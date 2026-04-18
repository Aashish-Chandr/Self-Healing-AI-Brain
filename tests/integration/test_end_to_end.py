"""
Integration tests — require running services.
Marked with requires_* markers to skip in CI without those services.
"""
import os

import pytest
import requests

MODEL_SERVER_URL = os.getenv("MODEL_SERVER_URL", "http://localhost:8000")
MLFLOW_URL = os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")


def is_service_up(url: str, path: str = "/health") -> bool:
    try:
        resp = requests.get(f"{url}{path}", timeout=3)
        return resp.status_code == 200
    except Exception:
        return False


@pytest.mark.skipif(
    not is_service_up(MODEL_SERVER_URL),
    reason="Model server not running"
)
class TestModelServerIntegration:
    """Integration tests for the model server."""

    def test_predict_returns_valid_response(self):
        """Test end-to-end prediction."""
        payload = {
            "transaction_amount": 250.0,
            "hour_of_day": 10,
            "day_of_week": 1,
            "tx_count_last_1h": 2,
            "tx_count_last_24h": 8,
            "card_age_days": 500,
            "account_age_days": 1000,
            "merchant_category": 2,
            "distance_from_home_km": 5.0,
            "is_online_transaction": 0,
            "is_foreign_transaction": 0,
            "feature_v1": 0.5,
            "feature_v2": -0.3,
            "feature_v3": 0.8,
            "feature_v4": 0.1,
            "feature_v5": -0.6,
        }

        resp = requests.post(f"{MODEL_SERVER_URL}/predict", json=payload, timeout=10)
        assert resp.status_code == 200

        data = resp.json()
        assert 0.0 <= data["fraud_probability"] <= 1.0
        assert isinstance(data["is_fraud"], bool)
        assert data["latency_ms"] > 0

    def test_health_endpoint(self):
        """Test health endpoint returns healthy status."""
        resp = requests.get(f"{MODEL_SERVER_URL}/health", timeout=5)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] in ("healthy", "degraded")

    def test_metrics_endpoint(self):
        """Test Prometheus metrics endpoint."""
        resp = requests.get(f"{MODEL_SERVER_URL}/metrics", timeout=5)
        assert resp.status_code == 200
        assert "model_predictions_total" in resp.text


@pytest.mark.skipif(
    not is_service_up(MLFLOW_URL, "/health"),
    reason="MLflow not running"
)
class TestMLflowIntegration:
    """Integration tests for MLflow."""

    def test_mlflow_health(self):
        """Test MLflow is accessible."""
        resp = requests.get(f"{MLFLOW_URL}/health", timeout=5)
        assert resp.status_code == 200

    def test_mlflow_experiments_accessible(self):
        """Test MLflow experiments API."""
        resp = requests.get(
            f"{MLFLOW_URL}/api/2.0/mlflow/experiments/list",
            timeout=5
        )
        assert resp.status_code == 200


@pytest.mark.skipif(
    not is_service_up(PROMETHEUS_URL, "/-/healthy"),
    reason="Prometheus not running"
)
class TestPrometheusIntegration:
    """Integration tests for Prometheus."""

    def test_prometheus_health(self):
        """Test Prometheus is accessible."""
        resp = requests.get(f"{PROMETHEUS_URL}/-/healthy", timeout=5)
        assert resp.status_code == 200

    def test_prometheus_query(self):
        """Test Prometheus query API."""
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={"query": "up"},
            timeout=5
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"
