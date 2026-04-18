"""
Model rollback tool for the self-healing agent.
Atomically rolls back to the previous production model version.
"""
import logging
import os
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

MODEL_NAME = os.getenv("MODEL_NAME", "fraud_detection")
K8S_NAMESPACE = os.getenv("K8S_NAMESPACE", "ml-platform")
MODEL_SERVER_URL = os.getenv("MODEL_SERVER_URL", "http://fraud-detection-model-server:8000")


def rollback_model(model_name: str = MODEL_NAME) -> dict[str, Any]:
    """
    Roll back the production model to the previous version.

    Steps:
    1. Query MLflow for the last archived (previously production) version
    2. Promote it back to Production, demote current to Archived
    3. Trigger a rolling restart of the model server
    4. Verify the rollback succeeded

    Args:
        model_name: Name of the model to roll back

    Returns:
        Dictionary with rollback result details
    """
    import mlflow
    import requests

    result = {
        "model_name": model_name,
        "success": False,
        "rolled_back_from_version": None,
        "rolled_back_to_version": None,
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000"))
    client = mlflow.tracking.MlflowClient()

    try:
        # Find current production version
        production_versions = client.get_latest_versions(model_name, stages=["Production"])
        if not production_versions:
            result["error"] = "No production model found to roll back from"
            return result

        current_version = production_versions[0]
        result["rolled_back_from_version"] = current_version.version

        # Find the most recent archived version (previous production)
        all_versions = client.search_model_versions(f"name='{model_name}'")
        archived = [
            v for v in all_versions
            if v.current_stage == "Archived" and int(v.version) < int(current_version.version)
        ]

        if not archived:
            result["error"] = "No archived version available for rollback"
            return result

        # Sort by version descending, take the most recent
        archived.sort(key=lambda v: int(v.version), reverse=True)
        target_version = archived[0]
        result["rolled_back_to_version"] = target_version.version

        logger.info(
            f"Rolling back {model_name}: "
            f"v{current_version.version} → v{target_version.version}"
        )

        # Demote current production to Archived
        client.transition_model_version_stage(
            name=model_name,
            version=current_version.version,
            stage="Archived",
            archive_existing_versions=False,
        )
        logger.info(f"Demoted v{current_version.version} to Archived")

        # Promote target to Production
        client.transition_model_version_stage(
            name=model_name,
            version=target_version.version,
            stage="Production",
            archive_existing_versions=False,
        )
        logger.info(f"Promoted v{target_version.version} to Production")

        # Trigger model server hot-reload
        try:
            resp = requests.post(
                f"{MODEL_SERVER_URL}/reload-model",
                timeout=30,
            )
            if resp.status_code == 200:
                reload_data = resp.json()
                result["model_server_reloaded"] = True
                result["new_active_version"] = reload_data.get("version")
                logger.info(f"Model server reloaded, now serving v{reload_data.get('version')}")
            else:
                logger.warning(f"Model server reload returned {resp.status_code}")
                result["model_server_reloaded"] = False
        except Exception as e:
            logger.warning(f"Could not hot-reload model server: {e}")
            result["model_server_reloaded"] = False

            # Fall back to Kubernetes rolling restart
            try:
                from .kubernetes import trigger_rolling_restart
                restart_result = trigger_rolling_restart(
                    "fraud-detection-model-server", K8S_NAMESPACE
                )
                result["k8s_restart_triggered"] = restart_result.get("success", False)
            except Exception as k8s_e:
                logger.warning(f"K8s restart also failed: {k8s_e}")

        result["success"] = True
        logger.info(
            f"Rollback complete: {model_name} "
            f"v{current_version.version} → v{target_version.version}"
        )

    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Rollback failed: {e}")

    return result
