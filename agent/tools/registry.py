"""
MLflow model registry tool for the self-healing agent.
"""
import logging
import os
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)


def get_model_registry_info(model_name: str) -> dict[str, Any]:
    """
    Query MLflow for model registry information.

    Args:
        model_name: Name of the registered model

    Returns:
        Dictionary with current production model info, previous version, and history
    """
    import mlflow

    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000"))
    client = mlflow.tracking.MlflowClient()

    result = {
        "model_name": model_name,
        "timestamp": datetime.utcnow().isoformat(),
        "production_version": None,
        "staging_version": None,
        "previous_production_version": None,
        "all_versions": [],
        "error": None,
    }

    try:
        # Use search_model_versions (non-deprecated in MLflow 2.9+)
        all_versions = client.search_model_versions(f"name='{model_name}'")
        all_versions_sorted = sorted(all_versions, key=lambda v: int(v.version), reverse=True)

        production_versions = []
        staging_versions = []
        archived_versions = []

        for v in all_versions_sorted:
            version_info = {
                "version": v.version,
                "stage": v.current_stage,
                "run_id": v.run_id,
                "creation_timestamp": datetime.fromtimestamp(
                    v.creation_timestamp / 1000
                ).isoformat() if v.creation_timestamp else None,
                "last_updated": datetime.fromtimestamp(
                    v.last_updated_timestamp / 1000
                ).isoformat() if v.last_updated_timestamp else None,
                "description": v.description,
            }

            # Fetch run metrics
            try:
                run = client.get_run(v.run_id)
                version_info["metrics"] = {
                    k: round(float(val), 4)
                    for k, val in run.data.metrics.items()
                    if k.startswith("val_")
                }
                version_info["params"] = {
                    k: v_param
                    for k, v_param in run.data.params.items()
                    if k in ("n_estimators", "max_depth", "learning_rate")
                }
            except Exception:
                version_info["metrics"] = {}
                version_info["params"] = {}

            result["all_versions"].append(version_info)

            if v.current_stage == "Production":
                production_versions.append(version_info)
            elif v.current_stage == "Staging":
                staging_versions.append(version_info)
            elif v.current_stage == "Archived":
                archived_versions.append(version_info)

        if production_versions:
            result["production_version"] = production_versions[0]

        if staging_versions:
            result["staging_version"] = staging_versions[0]

        # Previous production = most recent archived version
        if archived_versions:
            result["previous_production_version"] = archived_versions[0]

        # Rollback recommendation
        if result["previous_production_version"]:
            prev = result["previous_production_version"]
            curr = result["production_version"]
            if curr and prev:
                curr_auc = curr.get("metrics", {}).get("val_roc_auc", 0)
                prev_auc = prev.get("metrics", {}).get("val_roc_auc", 0)
                result["rollback_available"] = True
                result["rollback_version"] = prev["version"]
                result["rollback_metrics_comparison"] = {
                    "current_roc_auc": curr_auc,
                    "previous_roc_auc": prev_auc,
                    "delta": round(curr_auc - prev_auc, 4),
                }
        else:
            result["rollback_available"] = False

        logger.info(
            f"Registry info for {model_name}: "
            f"production=v{result['production_version']['version'] if result['production_version'] else 'none'}"
        )

    except Exception as e:
        result["error"] = str(e)
        logger.error(f"MLflow registry query failed: {e}")

    return result
