"""
Fraud Detection Model Server
FastAPI service that serves XGBoost predictions with full observability.
"""
import os
import time
from contextlib import asynccontextmanager
from typing import Optional

import mlflow
import mlflow.xgboost
import numpy as np
import psycopg2
import psycopg2.pool
import structlog
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, Field

load_dotenv()

# ── Structured logging ────────────────────────────────────────────────────────
structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.add_log_level,
        structlog.processors.JSONRenderer(),
    ]
)
logger = structlog.get_logger()

# ── Custom Prometheus metrics ─────────────────────────────────────────────────
PREDICTION_COUNTER = Counter(
    "model_predictions_total",
    "Total number of predictions",
    ["model_name", "model_version", "result"],
)
PREDICTION_LATENCY = Histogram(
    "model_prediction_latency_seconds",
    "Prediction latency in seconds",
    ["model_name"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5],
)
DRIFT_SCORE_GAUGE = Gauge(
    "model_prediction_drift_score",
    "PSI drift score comparing current vs baseline prediction distribution",
    ["model_name"],
)
FRAUD_SCORE_HISTOGRAM = Histogram(
    "model_fraud_score_distribution",
    "Distribution of fraud probability scores",
    ["model_name"],
    buckets=[0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
)
MODEL_VERSION_GAUGE = Gauge(
    "model_version_info",
    "Current model version",
    ["model_name", "version", "stage"],
)
FEATURE_STORE_ERRORS = Counter(
    "feature_store_errors_total",
    "Feature store query errors",
    ["error_type"],
)

# ── Global state ──────────────────────────────────────────────────────────────
MODEL_STATE: dict = {
    "model": None,
    "version": "unknown",
    "run_id": "unknown",
    "baseline_stats": None,
    "recent_predictions": [],
}
DB_POOL: Optional[psycopg2.pool.ThreadedConnectionPool] = None

FEATURE_COLS = [
    "transaction_amount",
    "hour_of_day",
    "day_of_week",
    "tx_count_last_1h",
    "tx_count_last_24h",
    "card_age_days",
    "account_age_days",
    "merchant_category",
    "distance_from_home_km",
    "is_online_transaction",
    "is_foreign_transaction",
    "feature_v1",
    "feature_v2",
    "feature_v3",
    "feature_v4",
    "feature_v5",
]

MODEL_NAME = os.getenv("MODEL_NAME", "fraud_detection")


# ── Lifespan ──────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    global DB_POOL
    logger.info("Starting model server", model_name=MODEL_NAME)

    # Load model from MLflow
    await load_model()

    # Initialize DB connection pool
    try:
        DB_POOL = psycopg2.pool.ThreadedConnectionPool(
            minconn=2,
            maxconn=10,
            host=os.getenv("POSTGRES_HOST", "localhost"),
            port=int(os.getenv("POSTGRES_PORT", 5432)),
            dbname=os.getenv("POSTGRES_DB", "feature_store"),
            user=os.getenv("POSTGRES_USER", "mlops"),
            password=os.getenv("POSTGRES_PASSWORD", "mlops_secret"),
        )
        logger.info("Database connection pool initialized")
    except Exception as e:
        logger.warning("Could not connect to feature store", error=str(e))

    yield

    # Cleanup
    if DB_POOL:
        DB_POOL.closeall()
    logger.info("Model server shutdown")


app = FastAPI(
    title="Fraud Detection Model Server",
    description="Self-healing ML inference service with full observability",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Auto-instrument with Prometheus
Instrumentator().instrument(app).expose(app)


# ── Pydantic models ───────────────────────────────────────────────────────────
class TransactionFeatures(BaseModel):
    transaction_amount: float = Field(..., gt=0, description="Transaction amount in USD")
    hour_of_day: int = Field(..., ge=0, le=23)
    day_of_week: int = Field(..., ge=0, le=6)
    tx_count_last_1h: int = Field(default=0, ge=0)
    tx_count_last_24h: int = Field(default=0, ge=0)
    card_age_days: int = Field(default=365, ge=0)
    account_age_days: int = Field(default=365, ge=0)
    merchant_category: int = Field(default=0, ge=0, le=9)
    distance_from_home_km: float = Field(default=0.0, ge=0)
    is_online_transaction: int = Field(default=0, ge=0, le=1)
    is_foreign_transaction: int = Field(default=0, ge=0, le=1)
    feature_v1: float = Field(default=0.0)
    feature_v2: float = Field(default=0.0)
    feature_v3: float = Field(default=0.0)
    feature_v4: float = Field(default=0.0)
    feature_v5: float = Field(default=0.0)
    # Optional: enrich from feature store
    transaction_id: Optional[str] = None


class PredictionResponse(BaseModel):
    transaction_id: Optional[str]
    fraud_probability: float
    is_fraud: bool
    model_version: str
    latency_ms: float


class HealthResponse(BaseModel):
    status: str
    model_name: str
    model_version: str
    feature_store_connected: bool
    drift_score: float


# ── Helper functions ──────────────────────────────────────────────────────────
async def load_model():
    """Load the current Production model from MLflow registry."""
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000"))
    client = mlflow.tracking.MlflowClient()

    try:
        # search_model_versions is the non-deprecated API in MLflow 2.9+
        all_versions = client.search_model_versions(f"name='{MODEL_NAME}'")
        production = [v for v in all_versions if v.current_stage == "Production"]
        staging = [v for v in all_versions if v.current_stage == "Staging"]

        versions = production or staging
        if not versions:
            logger.warning("No registered model found, using fallback")
            MODEL_STATE["version"] = "fallback"
            return

        # Take the highest version number
        version_info = max(versions, key=lambda v: int(v.version))
        model_uri = f"models:/{MODEL_NAME}/{version_info.version}"

        logger.info("Loading model", uri=model_uri, version=version_info.version)
        MODEL_STATE["model"] = mlflow.xgboost.load_model(model_uri)
        MODEL_STATE["version"] = str(version_info.version)
        MODEL_STATE["run_id"] = version_info.run_id

        # Load baseline stats for drift detection
        try:
            import json
            artifacts = client.list_artifacts(version_info.run_id)
            artifact_names = [a.path for a in artifacts]
            if "baseline_prediction_stats.json" in artifact_names:
                local_path = client.download_artifacts(
                    version_info.run_id, "baseline_prediction_stats.json"
                )
                with open(local_path) as f:
                    MODEL_STATE["baseline_stats"] = json.load(f)
        except Exception as e:
            logger.warning("Could not load baseline stats", error=str(e))

        MODEL_VERSION_GAUGE.labels(
            model_name=MODEL_NAME,
            version=MODEL_STATE["version"],
            stage=version_info.current_stage,
        ).set(float(version_info.version))

        logger.info("Model loaded successfully", version=MODEL_STATE["version"])

    except Exception as e:
        logger.error("Failed to load model from MLflow", error=str(e))
        MODEL_STATE["version"] = "error"


def compute_psi(expected_mean: float, expected_std: float, actual: np.ndarray) -> float:
    """Simplified PSI using normal distribution approximation."""
    if expected_std == 0:
        return 0.0
    buckets = 10
    breakpoints = np.linspace(
        max(0, expected_mean - 3 * expected_std),
        min(1, expected_mean + 3 * expected_std),
        buckets + 1,
    )
    breakpoints[0] = 0.0
    breakpoints[-1] = 1.0

    from scipy import stats
    expected_pct = np.diff(
        stats.norm.cdf(breakpoints, loc=expected_mean, scale=expected_std)
    ) + 1e-6
    actual_counts = np.histogram(actual, bins=breakpoints)[0]
    actual_pct = actual_counts / max(len(actual), 1) + 1e-6

    psi = float(np.sum((actual_pct - expected_pct) * np.log(actual_pct / expected_pct)))
    return max(0.0, psi)


def update_drift_score():
    """Compute and update drift score from recent predictions."""
    recent = MODEL_STATE.get("recent_predictions", [])
    if len(recent) < 50 or not MODEL_STATE.get("baseline_stats"):
        return

    baseline = MODEL_STATE["baseline_stats"]
    recent_arr = np.array(recent[-500:])  # last 500 predictions
    psi = compute_psi(baseline["mean"], baseline["std"], recent_arr)

    DRIFT_SCORE_GAUGE.labels(model_name=MODEL_NAME).set(psi)
    MODEL_STATE["current_drift_score"] = psi

    if psi > 0.25:
        logger.warning("CRITICAL drift detected", psi=psi, threshold=0.25)
    elif psi > 0.2:
        logger.warning("WARNING drift detected", psi=psi, threshold=0.2)


# ── Routes ────────────────────────────────────────────────────────────────────
@app.post("/predict", response_model=PredictionResponse)
async def predict(transaction: TransactionFeatures):
    start_time = time.time()

    if MODEL_STATE["model"] is None:
        raise HTTPException(status_code=503, detail="Model not loaded")

    # Optionally enrich from feature store
    features = transaction.model_dump(exclude={"transaction_id"})

    if transaction.transaction_id and DB_POOL:
        try:
            conn = DB_POOL.getconn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT feature_v1, feature_v2, feature_v3, feature_v4, feature_v5
                        FROM transaction_features
                        WHERE transaction_id = %s
                        """,
                        (transaction.transaction_id,),
                    )
                    row = cur.fetchone()
                    if row:
                        features["feature_v1"] = row[0]
                        features["feature_v2"] = row[1]
                        features["feature_v3"] = row[2]
                        features["feature_v4"] = row[3]
                        features["feature_v5"] = row[4]
            finally:
                DB_POOL.putconn(conn)
        except Exception as e:
            FEATURE_STORE_ERRORS.labels(error_type=type(e).__name__).inc()
            logger.error("Feature store query failed", error=str(e), transaction_id=transaction.transaction_id)

    # Build feature array
    feature_values = [features.get(col, 0.0) for col in FEATURE_COLS]
    X = np.array([feature_values])

    # Predict
    with PREDICTION_LATENCY.labels(model_name=MODEL_NAME).time():
        fraud_proba = float(MODEL_STATE["model"].predict_proba(X)[0, 1])

    is_fraud = fraud_proba >= 0.5
    latency_ms = (time.time() - start_time) * 1000

    # Update metrics
    result_label = "fraud" if is_fraud else "legitimate"
    PREDICTION_COUNTER.labels(
        model_name=MODEL_NAME,
        model_version=MODEL_STATE["version"],
        result=result_label,
    ).inc()
    FRAUD_SCORE_HISTOGRAM.labels(model_name=MODEL_NAME).observe(fraud_proba)

    # Track for drift detection
    MODEL_STATE["recent_predictions"].append(fraud_proba)
    if len(MODEL_STATE["recent_predictions"]) % 100 == 0:
        update_drift_score()
    # Keep buffer bounded
    if len(MODEL_STATE["recent_predictions"]) > 2000:
        MODEL_STATE["recent_predictions"] = MODEL_STATE["recent_predictions"][-1000:]

    logger.info(
        "prediction",
        transaction_id=transaction.transaction_id,
        fraud_probability=round(fraud_proba, 4),
        is_fraud=is_fraud,
        latency_ms=round(latency_ms, 2),
        model_version=MODEL_STATE["version"],
    )

    return PredictionResponse(
        transaction_id=transaction.transaction_id,
        fraud_probability=round(fraud_proba, 4),
        is_fraud=is_fraud,
        model_version=MODEL_STATE["version"],
        latency_ms=round(latency_ms, 2),
    )


@app.get("/health", response_model=HealthResponse)
async def health():
    feature_store_ok = False
    if DB_POOL:
        try:
            conn = DB_POOL.getconn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                feature_store_ok = True
            finally:
                DB_POOL.putconn(conn)
        except Exception:
            pass

    drift_score = MODEL_STATE.get("current_drift_score", 0.0)
    model_ok = MODEL_STATE["model"] is not None

    return HealthResponse(
        status="healthy" if model_ok else "degraded",
        model_name=MODEL_NAME,
        model_version=MODEL_STATE["version"],
        feature_store_connected=feature_store_ok,
        drift_score=drift_score,
    )


@app.post("/reload-model")
async def reload_model():
    """Hot-reload the model from MLflow registry (called after rollback/deploy)."""
    logger.info("Model reload requested")
    await load_model()
    return {"status": "reloaded", "version": MODEL_STATE["version"]}


@app.get("/model-info")
async def model_info():
    return {
        "model_name": MODEL_NAME,
        "version": MODEL_STATE["version"],
        "run_id": MODEL_STATE["run_id"],
        "baseline_stats": MODEL_STATE.get("baseline_stats"),
        "recent_prediction_count": len(MODEL_STATE.get("recent_predictions", [])),
        "current_drift_score": MODEL_STATE.get("current_drift_score", 0.0),
    }


@app.get("/metrics-raw")
async def metrics_raw():
    """Raw Prometheus metrics endpoint."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
