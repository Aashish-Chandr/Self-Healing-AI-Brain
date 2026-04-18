"""
Tests for the FastAPI model server.
All external dependencies (MLflow, psycopg2) are mocked at module level
before the app is imported to prevent any real network connections.
"""
import os
import sys
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

# Set env vars before any imports
os.environ.setdefault("MLFLOW_TRACKING_URI", "http://localhost:5000")
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PASSWORD", "test")
os.environ.setdefault("MODEL_NAME", "fraud_detection")


def _make_mock_model():
    """Create a mock XGBoost model that returns a fixed fraud probability."""
    model = MagicMock()
    # predict_proba returns [[prob_class_0, prob_class_1]]
    # class_1 = fraud → fraud_probability = 0.15
    model.predict_proba.return_value = np.array([[0.85, 0.15]])
    return model


def _make_mock_pool():
    """Create a mock psycopg2 connection pool."""
    mock_pool = MagicMock()
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
    mock_cursor.__exit__ = MagicMock(return_value=False)
    mock_cursor.fetchone.return_value = None
    mock_conn.cursor.return_value = mock_cursor
    mock_pool.getconn.return_value = mock_conn
    return mock_pool


@pytest.fixture(scope="module")
def app_with_mocks():
    """
    Import the FastAPI app with all external dependencies mocked.
    Scoped to module so the app is only imported once.
    """
    mock_model = _make_mock_model()
    mock_pool = _make_mock_pool()

    mock_mlflow_client = MagicMock()
    mock_version = MagicMock()
    mock_version.version = "1"
    mock_version.run_id = "test-run-id"
    mock_version.current_stage = "Production"
    mock_mlflow_client.search_model_versions.return_value = [mock_version]
    mock_mlflow_client.list_artifacts.return_value = []

    with (
        patch("mlflow.set_tracking_uri"),
        patch("mlflow.tracking.MlflowClient", return_value=mock_mlflow_client),
        patch("mlflow.xgboost.load_model", return_value=mock_model),
        patch("psycopg2.pool.ThreadedConnectionPool", return_value=mock_pool),
    ):
        # Force reimport with mocks active
        if "ml_pipeline.model_server.app" in sys.modules:
            del sys.modules["ml_pipeline.model_server.app"]

        import ml_pipeline.model_server.app as app_module

        # Inject state directly — bypasses the async lifespan entirely
        app_module.MODEL_STATE["model"] = mock_model
        app_module.MODEL_STATE["version"] = "1"
        app_module.MODEL_STATE["run_id"] = "test-run-id"
        app_module.MODEL_STATE["current_drift_score"] = 0.0
        app_module.DB_POOL = mock_pool

        yield app_module


@pytest.fixture
def client(app_with_mocks):
    """
    FastAPI test client with lifespan disabled.
    We patch the router's lifespan to a no-op so no real connections are attempted.
    """
    from contextlib import asynccontextmanager

    from fastapi.testclient import TestClient

    @asynccontextmanager
    async def _noop_lifespan(app):
        yield

    # Temporarily replace the lifespan with a no-op
    original_lifespan = app_with_mocks.app.router.lifespan_context
    app_with_mocks.app.router.lifespan_context = _noop_lifespan

    try:
        with TestClient(app_with_mocks.app, raise_server_exceptions=True) as c:
            yield c
    finally:
        app_with_mocks.app.router.lifespan_context = original_lifespan


class TestPredictEndpoint:
    """Tests for the /predict endpoint."""

    def test_predict_valid_transaction(self, client):
        """Test prediction with valid transaction data."""
        payload = {
            "transaction_amount": 125.50,
            "hour_of_day": 14,
            "day_of_week": 2,
            "tx_count_last_1h": 1,
            "tx_count_last_24h": 5,
            "card_age_days": 730,
            "account_age_days": 1095,
            "merchant_category": 3,
            "distance_from_home_km": 2.5,
            "is_online_transaction": 0,
            "is_foreign_transaction": 0,
            "feature_v1": 0.12,
            "feature_v2": -0.34,
            "feature_v3": 0.56,
            "feature_v4": 0.78,
            "feature_v5": -0.90,
        }

        response = client.post("/predict", json=payload)
        assert response.status_code == 200

        data = response.json()
        assert "fraud_probability" in data
        assert "is_fraud" in data
        assert "model_version" in data
        assert "latency_ms" in data
        assert 0.0 <= data["fraud_probability"] <= 1.0
        assert data["model_version"] == "1"

    def test_predict_returns_correct_fraud_flag(self, client):
        """Test that is_fraud is False when probability < 0.5."""
        payload = {
            "transaction_amount": 125.50,
            "hour_of_day": 14,
            "day_of_week": 2,
        }
        response = client.post("/predict", json=payload)
        assert response.status_code == 200
        data = response.json()
        # mock returns [[0.85, 0.15]] → fraud_probability = 0.15 → is_fraud = False
        assert data["is_fraud"] is False
        assert data["fraud_probability"] == pytest.approx(0.15, abs=0.01)

    def test_predict_invalid_amount(self, client):
        """Test that negative transaction amount is rejected."""
        payload = {
            "transaction_amount": -100.0,  # Invalid: must be > 0
            "hour_of_day": 14,
            "day_of_week": 2,
        }
        response = client.post("/predict", json=payload)
        assert response.status_code == 422

    def test_predict_missing_required_field(self, client):
        """Test that missing required field returns 422."""
        payload = {
            "hour_of_day": 14,
            # Missing transaction_amount (required)
        }
        response = client.post("/predict", json=payload)
        assert response.status_code == 422

    def test_predict_hour_out_of_range(self, client):
        """Test that hour_of_day > 23 is rejected."""
        payload = {
            "transaction_amount": 100.0,
            "hour_of_day": 25,  # Invalid: max is 23
            "day_of_week": 2,
        }
        response = client.post("/predict", json=payload)
        assert response.status_code == 422


class TestHealthEndpoint:
    """Tests for the /health endpoint."""

    def test_health_returns_200(self, client):
        """Test that health endpoint returns 200."""
        response = client.get("/health")
        assert response.status_code == 200

        data = response.json()
        assert "status" in data
        assert "model_name" in data
        assert "model_version" in data
        assert "drift_score" in data
        assert "feature_store_connected" in data

    def test_health_model_info(self, client):
        """Test health endpoint returns correct model info."""
        response = client.get("/health")
        data = response.json()

        assert data["model_name"] == "fraud_detection"
        assert data["model_version"] == "1"
        assert data["status"] == "healthy"

    def test_health_drift_score_is_float(self, client):
        """Test drift score is a valid non-negative float."""
        response = client.get("/health")
        data = response.json()
        assert isinstance(data["drift_score"], float)
        assert data["drift_score"] >= 0.0


class TestModelInfoEndpoint:
    """Tests for the /model-info endpoint."""

    def test_model_info(self, client):
        """Test model info endpoint returns expected fields."""
        response = client.get("/model-info")
        assert response.status_code == 200

        data = response.json()
        assert "model_name" in data
        assert "version" in data
        assert "recent_prediction_count" in data
        assert "current_drift_score" in data
        assert data["model_name"] == "fraud_detection"
        assert data["version"] == "1"


class TestMetricsEndpoint:
    """Tests for the Prometheus metrics endpoint."""

    def test_metrics_raw_returns_prometheus_format(self, client):
        """Test that /metrics-raw returns Prometheus text format."""
        response = client.get("/metrics-raw")
        assert response.status_code == 200
        assert len(response.text) > 0
