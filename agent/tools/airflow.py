"""
Airflow DAG trigger tool for the self-healing agent.
"""
import logging
import os
from datetime import datetime
from typing import Any

import requests
from requests.auth import HTTPBasicAuth

logger = logging.getLogger(__name__)

AIRFLOW_BASE_URL = os.getenv("AIRFLOW_BASE_URL", "http://localhost:8080")
AIRFLOW_USERNAME = os.getenv("AIRFLOW_USERNAME", "admin")
AIRFLOW_PASSWORD = os.getenv("AIRFLOW_PASSWORD", "admin")


def trigger_airflow_dag(dag_id: str, conf: dict | None = None) -> dict[str, Any]:
    """
    Trigger an Airflow DAG run via the REST API.

    Args:
        dag_id: The DAG ID to trigger (e.g., 'fraud_model_retraining')
        conf: Optional configuration dictionary passed to the DAG run

    Returns:
        Dictionary with the triggered run details
    """
    result = {
        "dag_id": dag_id,
        "conf": conf or {},
        "triggered": False,
        "run_id": None,
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    payload = {
        "conf": conf or {},
        "dag_run_id": f"agent_triggered_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}",
    }

    try:
        resp = requests.post(
            f"{AIRFLOW_BASE_URL}/api/v1/dags/{dag_id}/dagRuns",
            json=payload,
            auth=HTTPBasicAuth(AIRFLOW_USERNAME, AIRFLOW_PASSWORD),
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        result["triggered"] = True
        result["run_id"] = data.get("dag_run_id")
        result["state"] = data.get("state")
        result["logical_date"] = data.get("logical_date")

        logger.info(f"Triggered DAG {dag_id}, run_id={result['run_id']}")

    except requests.exceptions.HTTPError as e:
        result["error"] = f"HTTP {e.response.status_code}: {e.response.text}"
        logger.error(f"Failed to trigger DAG {dag_id}: {result['error']}")
    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Failed to trigger DAG {dag_id}: {e}")

    return result


def get_dag_run_status(dag_id: str, run_id: str) -> dict[str, Any]:
    """
    Get the status of a specific DAG run.

    Args:
        dag_id: The DAG ID
        run_id: The DAG run ID

    Returns:
        Dictionary with run status and task states
    """
    result = {
        "dag_id": dag_id,
        "run_id": run_id,
        "state": "unknown",
        "tasks": [],
        "error": None,
    }

    try:
        # Get run status
        resp = requests.get(
            f"{AIRFLOW_BASE_URL}/api/v1/dags/{dag_id}/dagRuns/{run_id}",
            auth=HTTPBasicAuth(AIRFLOW_USERNAME, AIRFLOW_PASSWORD),
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        result["state"] = data.get("state")
        result["start_date"] = data.get("start_date")
        result["end_date"] = data.get("end_date")

        # Get task instances
        task_resp = requests.get(
            f"{AIRFLOW_BASE_URL}/api/v1/dags/{dag_id}/dagRuns/{run_id}/taskInstances",
            auth=HTTPBasicAuth(AIRFLOW_USERNAME, AIRFLOW_PASSWORD),
            timeout=15,
        )
        task_resp.raise_for_status()
        task_data = task_resp.json()

        for task in task_data.get("task_instances", []):
            result["tasks"].append({
                "task_id": task.get("task_id"),
                "state": task.get("state"),
                "start_date": task.get("start_date"),
                "end_date": task.get("end_date"),
                "duration": task.get("duration"),
            })

    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Failed to get DAG run status: {e}")

    return result
