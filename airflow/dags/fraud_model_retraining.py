"""
Fraud Detection Model Retraining DAG
Triggered by the self-healing agent when drift is detected.
Orchestrates: data extraction → validation → training → evaluation → deployment.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta

from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator, PythonOperator
from airflow.utils.trigger_rule import TriggerRule

from airflow import DAG

logger = logging.getLogger(__name__)

# ── DAG defaults ──────────────────────────────────────────────────────────────
DEFAULT_ARGS = {
    "owner": "mlops-agent",
    "depends_on_past": False,
    "email_on_failure": False,
    "email_on_retry": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
}

MLFLOW_TRACKING_URI = os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
MODEL_NAME = os.getenv("MODEL_NAME", "fraud_detection")
POSTGRES_CONN_STR = (
    f"postgresql://{os.getenv('POSTGRES_USER', 'mlops')}:"
    f"{os.getenv('POSTGRES_PASSWORD', 'mlops_secret')}@"
    f"{os.getenv('POSTGRES_HOST', 'postgres')}:"
    f"{os.getenv('POSTGRES_PORT', '5432')}/"
    f"{os.getenv('POSTGRES_DB', 'feature_store')}"
)

# Minimum metrics to promote to production
MIN_ROC_AUC = 0.80
MIN_AVG_PRECISION = 0.50


# ── Task functions ────────────────────────────────────────────────────────────
def extract_training_data(**context):
    """Extract fresh training data from the feature store."""
    import pandas as pd
    import psycopg2

    logger.info("Extracting training data from feature store...")

    try:
        conn = psycopg2.connect(POSTGRES_CONN_STR)
        # In production this would pull recent labeled data
        # For demo, we regenerate synthetic data
        conn.close()
        logger.info("Feature store connection successful")
    except Exception as e:
        logger.warning(f"Feature store unavailable: {e}, using synthetic data")

    # Generate fresh synthetic data
    import sys
    sys.path.insert(0, "/opt/airflow/ml_pipeline/training")

    try:
        from generate_dataset import generate_fraud_dataset
    except ImportError:
        # Inline minimal dataset generation if module not available
        import numpy as np
        from sklearn.datasets import make_classification

        logger.info("Generating synthetic training data inline...")
        X, y = make_classification(
            n_samples=80_000, n_features=16, n_informative=10,
            weights=[0.965, 0.035], random_state=42
        )
        cols = [
            "transaction_amount", "hour_of_day", "day_of_week",
            "tx_count_last_1h", "tx_count_last_24h", "card_age_days",
            "account_age_days", "merchant_category", "distance_from_home_km",
            "is_online_transaction", "is_foreign_transaction",
            "feature_v1", "feature_v2", "feature_v3", "feature_v4", "feature_v5",
        ]
        df = pd.DataFrame(X, columns=cols)
        df["is_fraud"] = y
        df["transaction_amount"] = np.abs(df["transaction_amount"]) * 100 + 10
        df["hour_of_day"] = (df["hour_of_day"] * 12 + 12).astype(int).clip(0, 23)
        df["day_of_week"] = (df["day_of_week"] * 3.5 + 3.5).astype(int).clip(0, 6)

        train_end = int(0.85 * len(df))
        train_df = df.iloc[:train_end]
        val_df = df.iloc[train_end:]

        os.makedirs("/tmp/retraining_data", exist_ok=True)
        train_df.to_parquet("/tmp/retraining_data/train.parquet", index=False)
        val_df.to_parquet("/tmp/retraining_data/val.parquet", index=False)

        context["ti"].xcom_push(key="data_dir", value="/tmp/retraining_data")
        context["ti"].xcom_push(key="train_samples", value=len(train_df))
        context["ti"].xcom_push(key="val_samples", value=len(val_df))
        logger.info(f"Data extracted: {len(train_df)} train, {len(val_df)} val")
        return

    df = generate_fraud_dataset(n_samples=80_000)
    train_end = int(0.85 * len(df))
    train_df = df.iloc[:train_end]
    val_df = df.iloc[train_end:]

    os.makedirs("/tmp/retraining_data", exist_ok=True)
    train_df.to_parquet("/tmp/retraining_data/train.parquet", index=False)
    val_df.to_parquet("/tmp/retraining_data/val.parquet", index=False)

    context["ti"].xcom_push(key="data_dir", value="/tmp/retraining_data")
    context["ti"].xcom_push(key="train_samples", value=len(train_df))
    context["ti"].xcom_push(key="val_samples", value=len(val_df))
    logger.info(f"Data extracted: {len(train_df)} train, {len(val_df)} val")


def validate_data(**context):
    """Run data quality checks before training."""
    import pandas as pd

    data_dir = context["ti"].xcom_pull(key="data_dir", task_ids="extract_data")
    train_df = pd.read_parquet(f"{data_dir}/train.parquet")
    # Validate val set is readable
    pd.read_parquet(f"{data_dir}/val.parquet")

    issues = []

    # Check for nulls
    null_counts = train_df.isnull().sum()
    if null_counts.any():
        issues.append(f"Null values found: {null_counts[null_counts > 0].to_dict()}")

    # Check fraud rate
    fraud_rate = train_df["is_fraud"].mean()
    if fraud_rate < 0.005 or fraud_rate > 0.2:
        issues.append(f"Unusual fraud rate: {fraud_rate:.3%}")

    # Check feature ranges
    if train_df["transaction_amount"].min() < 0:
        issues.append("Negative transaction amounts found")

    if issues:
        logger.warning(f"Data validation issues: {issues}")
        # Don't fail — log and continue with warnings
        context["ti"].xcom_push(key="validation_warnings", value=issues)
    else:
        logger.info("Data validation passed")

    context["ti"].xcom_push(key="validation_passed", value=True)
    context["ti"].xcom_push(key="fraud_rate", value=float(fraud_rate))


def train_new_model(**context):
    """Train a new XGBoost model."""
    import mlflow
    import mlflow.xgboost
    import numpy as np
    import pandas as pd
    import xgboost as xgb
    from mlflow.models.signature import infer_signature
    from sklearn.metrics import average_precision_score, f1_score, roc_auc_score

    data_dir = context["ti"].xcom_pull(key="data_dir", task_ids="extract_data")
    train_df = pd.read_parquet(f"{data_dir}/train.parquet")
    val_df = pd.read_parquet(f"{data_dir}/val.parquet")

    feature_cols = [c for c in train_df.columns if c != "is_fraud"]
    X_train = train_df[feature_cols].values
    y_train = train_df["is_fraud"].values
    X_val = val_df[feature_cols].values
    y_val = val_df["is_fraud"].values

    # Get hyperparams from DAG conf or use defaults
    dag_run_conf = context.get("dag_run").conf or {}
    params = {
        "n_estimators": dag_run_conf.get("n_estimators", 300),
        "max_depth": dag_run_conf.get("max_depth", 6),
        "learning_rate": dag_run_conf.get("learning_rate", 0.05),
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "scale_pos_weight": 10,
        "random_state": 42,
        "n_jobs": -1,
        "tree_method": "hist",
    }

    mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
    mlflow.set_experiment("fraud_detection")

    with mlflow.start_run(run_name=f"retrain_{datetime.now().strftime('%Y%m%d_%H%M%S')}") as run:
        model = xgb.XGBClassifier(**params)
        model.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)

        y_pred_proba = model.predict_proba(X_val)[:, 1]
        y_pred = (y_pred_proba >= 0.5).astype(int)

        metrics = {
            "val_roc_auc": float(roc_auc_score(y_val, y_pred_proba)),
            "val_avg_precision": float(average_precision_score(y_val, y_pred_proba)),
            "val_f1": float(f1_score(y_val, y_pred)),
            "train_samples": len(X_train),
            "val_samples": len(X_val),
        }

        mlflow.log_params(params)
        mlflow.log_metrics(metrics)

        # Baseline stats for drift detection
        baseline_stats = {
            "mean": float(y_pred_proba.mean()),
            "std": float(y_pred_proba.std()),
            "p25": float(np.percentile(y_pred_proba, 25)),
            "p50": float(np.percentile(y_pred_proba, 50)),
            "p75": float(np.percentile(y_pred_proba, 75)),
            "p95": float(np.percentile(y_pred_proba, 95)),
        }
        mlflow.log_dict(baseline_stats, "baseline_prediction_stats.json")

        signature = infer_signature(
            val_df[feature_cols].head(5),
            model.predict_proba(val_df[feature_cols].head(5).values)[:, 1],
        )
        mlflow.xgboost.log_model(
            model, artifact_path="model",
            signature=signature,
            registered_model_name=MODEL_NAME,
        )

        run_id = run.info.run_id

    logger.info(f"Training complete. Run ID: {run_id}, Metrics: {metrics}")
    context["ti"].xcom_push(key="run_id", value=run_id)
    context["ti"].xcom_push(key="metrics", value=metrics)
    context["ti"].xcom_push(key="roc_auc", value=metrics["val_roc_auc"])
    context["ti"].xcom_push(key="avg_precision", value=metrics["val_avg_precision"])


def evaluate_model(**context):
    """Evaluate model and decide whether to promote."""
    roc_auc = context["ti"].xcom_pull(key="roc_auc", task_ids="train_model")
    avg_precision = context["ti"].xcom_pull(key="avg_precision", task_ids="train_model")

    logger.info(f"Evaluating: ROC-AUC={roc_auc:.4f}, Avg Precision={avg_precision:.4f}")
    logger.info(f"Thresholds: ROC-AUC>={MIN_ROC_AUC}, Avg Precision>={MIN_AVG_PRECISION}")

    passes = roc_auc >= MIN_ROC_AUC and avg_precision >= MIN_AVG_PRECISION
    context["ti"].xcom_push(key="evaluation_passed", value=passes)

    if passes:
        logger.info("Model evaluation PASSED — promoting to production")
        return "promote_model"
    else:
        logger.warning("Model evaluation FAILED — not promoting")
        return "evaluation_failed"


def promote_model(**context):
    """Promote the new model to Production in MLflow registry."""
    import mlflow

    run_id = context["ti"].xcom_pull(key="run_id", task_ids="train_model")
    mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
    client = mlflow.tracking.MlflowClient()

    # Find the version registered in this run
    versions = client.search_model_versions(f"run_id='{run_id}'")
    if not versions:
        raise ValueError(f"No model version found for run_id={run_id}")

    version = versions[0].version
    client.transition_model_version_stage(
        name=MODEL_NAME,
        version=version,
        stage="Production",
        archive_existing_versions=True,
    )
    logger.info(f"Model v{version} promoted to Production")
    context["ti"].xcom_push(key="promoted_version", value=version)


def trigger_kubernetes_rollout(**context):
    """Trigger a rolling restart of the model server in Kubernetes."""
    import subprocess

    version = context["ti"].xcom_pull(key="promoted_version", task_ids="promote_model")
    namespace = os.getenv("K8S_NAMESPACE", "ml-platform")

    logger.info(f"Triggering K8s rollout for model v{version}")

    try:
        # Patch the deployment to trigger a rolling restart
        result = subprocess.run(
            [
                "kubectl", "rollout", "restart",
                "deployment/fraud-detection-model-server",
                "-n", namespace,
            ],
            capture_output=True, text=True, timeout=60
        )
        if result.returncode == 0:
            logger.info("Kubernetes rollout triggered successfully")
        else:
            logger.warning(f"kubectl returned non-zero: {result.stderr}")
    except Exception as e:
        logger.warning(f"Could not trigger K8s rollout (may not be in cluster): {e}")

    # Also call the model server's reload endpoint
    import urllib.request
    model_server_url = os.getenv("MODEL_SERVER_URL", "http://fraud-detection-model-server:8000")
    try:
        req = urllib.request.Request(
            f"{model_server_url}/reload-model",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            logger.info(f"Model server reload response: {resp.status}")
    except Exception as e:
        logger.warning(f"Could not call model server reload endpoint: {e}")


def publish_pipeline_event(**context):
    """Publish pipeline completion event to Kafka."""
    try:
        from kafka import KafkaProducer

        run_id = context["ti"].xcom_pull(key="run_id", task_ids="train_model")
        metrics = context["ti"].xcom_pull(key="metrics", task_ids="train_model")
        promoted_version = context["ti"].xcom_pull(
            key="promoted_version", task_ids="promote_model", default="N/A"
        )

        event = {
            "event_type": "pipeline_completed",
            "dag_id": context["dag"].dag_id,
            "run_id": context["run_id"],
            "mlflow_run_id": run_id,
            "model_name": MODEL_NAME,
            "model_version": promoted_version,
            "metrics": metrics,
            "timestamp": datetime.utcnow().isoformat(),
            "triggered_by": context.get("dag_run").conf.get("triggered_by", "manual"),
        }

        producer = KafkaProducer(
            bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
        )
        producer.send("ml.pipeline.events", value=event)
        producer.flush()
        producer.close()
        logger.info(f"Pipeline event published: {event}")
    except Exception as e:
        logger.warning(f"Could not publish Kafka event: {e}")


def notify_failure(**context):
    """Publish failure event to Kafka."""
    try:
        from kafka import KafkaProducer

        event = {
            "event_type": "pipeline_failed",
            "dag_id": context["dag"].dag_id,
            "run_id": context["run_id"],
            "model_name": MODEL_NAME,
            "timestamp": datetime.utcnow().isoformat(),
            "error": str(context.get("exception", "Unknown error")),
        }

        producer = KafkaProducer(
            bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"),
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
        )
        producer.send("ml.pipeline.events", value=event)
        producer.flush()
        producer.close()
    except Exception as e:
        logger.warning(f"Could not publish failure event: {e}")


# ── DAG definition ────────────────────────────────────────────────────────────
with DAG(
    dag_id="fraud_model_retraining",
    description="Automated fraud detection model retraining pipeline",
    default_args=DEFAULT_ARGS,
    schedule=None,  # Triggered by agent, not on schedule
    start_date=datetime(2024, 1, 1),
    catchup=False,
    tags=["mlops", "fraud-detection", "self-healing"],
    doc_md="""
    ## Fraud Detection Model Retraining Pipeline

    This DAG is triggered by the self-healing agent when drift is detected.

    ### Steps:
    1. **Extract Data** — Pull fresh training data from feature store
    2. **Validate Data** — Run data quality checks
    3. **Train Model** — Train new XGBoost model with MLflow tracking
    4. **Evaluate Model** — Check if metrics meet production thresholds
    5. **Promote Model** — Register new model version in MLflow
    6. **Deploy** — Trigger Kubernetes rolling restart
    7. **Notify** — Publish completion event to Kafka

    ### Configuration:
    Pass `conf` dict when triggering:
    ```json
    {
        "triggered_by": "self_healing_agent",
        "drift_score": 0.27,
        "n_estimators": 400,
        "learning_rate": 0.03
    }
    ```
    """,
) as dag:

    start = EmptyOperator(task_id="start")

    extract_data = PythonOperator(
        task_id="extract_data",
        python_callable=extract_training_data,
    )

    validate = PythonOperator(
        task_id="validate_data",
        python_callable=validate_data,
    )

    train = PythonOperator(
        task_id="train_model",
        python_callable=train_new_model,
    )

    evaluate = BranchPythonOperator(
        task_id="evaluate_model",
        python_callable=evaluate_model,
    )

    promote = PythonOperator(
        task_id="promote_model",
        python_callable=promote_model,
    )

    deploy = PythonOperator(
        task_id="deploy_to_kubernetes",
        python_callable=trigger_kubernetes_rollout,
    )

    publish_success = PythonOperator(
        task_id="publish_success_event",
        python_callable=publish_pipeline_event,
    )

    evaluation_failed = EmptyOperator(task_id="evaluation_failed")

    publish_failure = PythonOperator(
        task_id="publish_failure_event",
        python_callable=notify_failure,
        trigger_rule=TriggerRule.ONE_FAILED,
    )

    end = EmptyOperator(
        task_id="end",
        trigger_rule=TriggerRule.NONE_FAILED_MIN_ONE_SUCCESS,
    )

    # DAG flow
    start >> extract_data >> validate >> train >> evaluate
    evaluate >> promote >> deploy >> publish_success >> end
    evaluate >> evaluation_failed >> end
    [extract_data, validate, train] >> publish_failure
