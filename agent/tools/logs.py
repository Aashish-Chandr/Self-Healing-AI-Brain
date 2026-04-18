"""
Loki log querying tool for the self-healing agent.
"""
import logging
import os
import time
from datetime import datetime
from typing import Any

import requests

logger = logging.getLogger(__name__)

LOKI_URL = os.getenv("LOKI_URL", "http://localhost:3100")


def get_recent_logs(
    service_name: str,
    severity: str = "error",
    limit: int = 50,
    time_window_minutes: int = 30,
) -> dict[str, Any]:
    """
    Query Loki for recent log entries from a service.

    Args:
        service_name: Name of the service (e.g., 'fraud-detection-model-server')
        severity: Log level filter ('error', 'warning', 'info', 'all')
        limit: Maximum number of log entries to return
        time_window_minutes: How far back to look

    Returns:
        Dictionary with log entries and summary statistics
    """
    end_ns = int(time.time() * 1e9)
    start_ns = int((time.time() - time_window_minutes * 60) * 1e9)

    # Build LogQL query
    if severity == "all":
        logql = f'{{app="{service_name}"}}'
    elif severity in ("error", "warning", "warn"):
        logql = f'{{app="{service_name}"}} |= "{severity.upper()}"'
    else:
        logql = f'{{app="{service_name}"}} | json | level="{severity}"'

    result = {
        "service_name": service_name,
        "severity_filter": severity,
        "time_window_minutes": time_window_minutes,
        "timestamp": datetime.utcnow().isoformat(),
        "entries": [],
        "summary": {},
        "error": None,
    }

    try:
        resp = requests.get(
            f"{LOKI_URL}/loki/api/v1/query_range",
            params={
                "query": logql,
                "start": str(start_ns),
                "end": str(end_ns),
                "limit": limit,
                "direction": "backward",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

        entries = []
        error_patterns = []

        if data.get("data", {}).get("result"):
            for stream in data["data"]["result"]:
                labels = stream.get("stream", {})
                for ts, line in stream.get("values", []):
                    entry = {
                        "timestamp": datetime.fromtimestamp(int(ts) / 1e9).isoformat(),
                        "message": line,
                        "labels": labels,
                    }
                    entries.append(entry)

                    # Extract error patterns
                    line_lower = line.lower()
                    if "error" in line_lower or "exception" in line_lower or "traceback" in line_lower:
                        error_patterns.append(line[:200])

        result["entries"] = entries[:limit]
        result["total_entries"] = len(entries)

        # Summarize error patterns
        if error_patterns:
            result["summary"]["error_count"] = len(error_patterns)
            result["summary"]["sample_errors"] = error_patterns[:5]

            # Detect common patterns
            patterns = {
                "database_errors": sum(
                    1 for e in error_patterns
                    if any(kw in e.lower() for kw in ["psycopg", "postgres", "database", "connection refused"])
                ),
                "schema_errors": sum(
                    1 for e in error_patterns
                    if any(kw in e.lower() for kw in ["column", "schema", "attribute", "keyerror"])
                ),
                "model_errors": sum(
                    1 for e in error_patterns
                    if any(kw in e.lower() for kw in ["model", "predict", "xgboost", "mlflow"])
                ),
                "memory_errors": sum(
                    1 for e in error_patterns
                    if any(kw in e.lower() for kw in ["memory", "oom", "killed"])
                ),
                "timeout_errors": sum(
                    1 for e in error_patterns
                    if any(kw in e.lower() for kw in ["timeout", "timed out", "deadline"])
                ),
            }
            result["summary"]["error_patterns"] = {k: v for k, v in patterns.items() if v > 0}

        logger.info(
            f"Logs retrieved for {service_name}: {len(entries)} entries, "
            f"{len(error_patterns)} errors"
        )

    except requests.exceptions.ConnectionError:
        result["error"] = f"Cannot connect to Loki at {LOKI_URL}"
        result["entries"] = _get_fallback_logs(service_name, severity, limit)
        logger.warning("Loki unavailable, using fallback logs")
    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Log query failed: {e}")

    return result


def _get_fallback_logs(service_name: str, severity: str, limit: int) -> list[dict]:
    """Return empty log list when Loki is unavailable."""
    return [
        {
            "timestamp": datetime.utcnow().isoformat(),
            "message": f"[FALLBACK] Loki unavailable — cannot retrieve logs for {service_name}",
            "labels": {"app": service_name, "level": "warning"},
        }
    ]
