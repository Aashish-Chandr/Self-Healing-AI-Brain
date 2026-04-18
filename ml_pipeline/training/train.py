"""
Fraud detection model training script.
Trains an XGBoost classifier, logs everything to MLflow,
and registers the model in the MLflow Model Registry.
"""
import argparse
import logging
import os
from pathlib import Path

import mlflow
import mlflow.xgboost
import numpy as np
import pandas as pd
import xgboost as xgb
from dotenv import load_dotenv
from imblearn.over_sampling import SMOTE
from mlflow.models.signature import infer_signature
from sklearn.metrics import (
    average_precision_score,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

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
TARGET_COL = "is_fraud"
MODEL_NAME = os.getenv("MODEL_NAME", "fraud_detection")


def load_data(data_dir: str = "data"):
    train = pd.read_parquet(f"{data_dir}/train.parquet")
    val = pd.read_parquet(f"{data_dir}/val.parquet")
    return train, val


def compute_psi(expected: np.ndarray, actual: np.ndarray, buckets: int = 10) -> float:
    """Population Stability Index — measures distribution shift."""
    breakpoints = np.percentile(expected, np.linspace(0, 100, buckets + 1))
    breakpoints[0] = -np.inf
    breakpoints[-1] = np.inf

    expected_counts = np.histogram(expected, bins=breakpoints)[0]
    actual_counts = np.histogram(actual, bins=breakpoints)[0]

    expected_pct = expected_counts / len(expected) + 1e-6
    actual_pct = actual_counts / len(actual) + 1e-6

    psi = np.sum((actual_pct - expected_pct) * np.log(actual_pct / expected_pct))
    return float(psi)


def train_model(
    train_df: pd.DataFrame,
    val_df: pd.DataFrame,
    params: dict | None = None,
    use_smote: bool = True,
) -> tuple:
    X_train = train_df[FEATURE_COLS].values
    y_train = train_df[TARGET_COL].values
    X_val = val_df[FEATURE_COLS].values
    y_val = val_df[TARGET_COL].values

    if use_smote:
        logger.info("Applying SMOTE to handle class imbalance...")
        smote = SMOTE(random_state=42, sampling_strategy=0.1)
        X_train, y_train = smote.fit_resample(X_train, y_train)
        logger.info(f"  After SMOTE: {len(X_train):,} samples, fraud rate: {y_train.mean():.2%}")

    default_params = {
        "n_estimators": 300,
        "max_depth": 6,
        "learning_rate": 0.05,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "scale_pos_weight": 10,
        "random_state": 42,
        "n_jobs": -1,
        "tree_method": "hist",
    }
    if params:
        default_params.update(params)

    model = xgb.XGBClassifier(**default_params)
    model.fit(
        X_train,
        y_train,
        eval_set=[(X_val, y_val)],
        verbose=50,
    )

    # Evaluate
    y_pred_proba = model.predict_proba(X_val)[:, 1]
    y_pred = (y_pred_proba >= 0.5).astype(int)

    metrics = {
        "val_roc_auc": roc_auc_score(y_val, y_pred_proba),
        "val_avg_precision": average_precision_score(y_val, y_pred_proba),
        "val_f1": f1_score(y_val, y_pred),
        "val_precision": precision_score(y_val, y_pred),
        "val_recall": recall_score(y_val, y_pred),
        "val_fraud_rate": float(y_val.mean()),
        "train_samples": len(X_train),
        "val_samples": len(X_val),
    }

    logger.info("Validation metrics:")
    for k, v in metrics.items():
        logger.info(f"  {k}: {v:.4f}")

    return model, metrics, default_params, y_pred_proba


def register_model(
    model,
    metrics: dict,
    params: dict,
    val_df: pd.DataFrame,
    baseline_predictions: np.ndarray | None = None,
    run_name: str = "fraud_detection_training",
):
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000"))
    mlflow.set_experiment("fraud_detection")

    with mlflow.start_run(run_name=run_name) as run:
        mlflow.log_params(params)
        mlflow.log_metrics(metrics)

        # Log feature importance
        importance = dict(zip(FEATURE_COLS, model.feature_importances_))
        mlflow.log_dict(importance, "feature_importance.json")

        # Log baseline prediction distribution for drift detection
        X_val = val_df[FEATURE_COLS].values
        predictions = model.predict_proba(X_val)[:, 1]
        baseline_stats = {
            "mean": float(predictions.mean()),
            "std": float(predictions.std()),
            "p25": float(np.percentile(predictions, 25)),
            "p50": float(np.percentile(predictions, 50)),
            "p75": float(np.percentile(predictions, 75)),
            "p95": float(np.percentile(predictions, 95)),
        }
        mlflow.log_dict(baseline_stats, "baseline_prediction_stats.json")

        # Infer signature
        signature = infer_signature(
            val_df[FEATURE_COLS].head(5),
            model.predict_proba(val_df[FEATURE_COLS].head(5).values)[:, 1],
        )

        # Log model
        mlflow.xgboost.log_model(
            model,
            artifact_path="model",
            signature=signature,
            registered_model_name=MODEL_NAME,
        )

        run_id = run.info.run_id
        logger.info(f"MLflow run ID: {run_id}")

    # Transition to Staging using non-deprecated API
    client = mlflow.tracking.MlflowClient()
    all_versions = client.search_model_versions(f"name='{MODEL_NAME}'")
    none_stage = [v for v in all_versions if v.current_stage == "None"]
    if none_stage:
        latest = max(none_stage, key=lambda v: int(v.version))
        version = latest.version
        client.transition_model_version_stage(
            name=MODEL_NAME,
            version=version,
            stage="Staging",
            archive_existing_versions=False,
        )
        logger.info(f"Model v{version} transitioned to Staging")

    return run_id


def main():
    parser = argparse.ArgumentParser(description="Train fraud detection model")
    parser.add_argument("--data-dir", default="data", help="Path to data directory")
    parser.add_argument("--promote", action="store_true", help="Promote to Production after training")
    parser.add_argument("--no-smote", action="store_true", help="Skip SMOTE oversampling")
    args = parser.parse_args()

    # Generate data if not present
    if not Path(f"{args.data_dir}/train.parquet").exists():
        logger.info("Data not found, generating synthetic dataset...")
        import os

        from generate_dataset import generate_drifted_dataset, generate_fraud_dataset
        os.makedirs(args.data_dir, exist_ok=True)
        df = generate_fraud_dataset()
        train_end = int(0.7 * len(df))
        val_end = int(0.85 * len(df))
        df.iloc[:train_end].to_parquet(f"{args.data_dir}/train.parquet", index=False)
        df.iloc[train_end:val_end].to_parquet(f"{args.data_dir}/val.parquet", index=False)
        df.iloc[val_end:].to_parquet(f"{args.data_dir}/test.parquet", index=False)
        generate_drifted_dataset(df.iloc[val_end:]).to_parquet(
            f"{args.data_dir}/test_drifted.parquet", index=False
        )

    logger.info("Loading data...")
    train_df, val_df = load_data(args.data_dir)

    logger.info("Training model...")
    model, metrics, params, predictions = train_model(
        train_df, val_df, use_smote=not args.no_smote
    )

    logger.info("Registering model in MLflow...")
    register_model(model, metrics, params, val_df)

    if args.promote:
        client = mlflow.tracking.MlflowClient()
        all_versions = client.search_model_versions(f"name='{MODEL_NAME}'")
        staging = [v for v in all_versions if v.current_stage == "Staging"]
        if staging:
            latest = max(staging, key=lambda v: int(v.version))
            version = latest.version
            client.transition_model_version_stage(
                name=MODEL_NAME,
                version=version,
                stage="Production",
                archive_existing_versions=True,
            )
            logger.info(f"Model v{version} promoted to Production")

    logger.info("Training complete!")
    return metrics


if __name__ == "__main__":
    main()
