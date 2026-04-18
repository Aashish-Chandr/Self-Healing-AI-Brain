"""
Seed the Qdrant vector database with historical incident examples.
This gives the agent institutional knowledge from day one.
"""
import os
import sys

from dotenv import load_dotenv

load_dotenv()

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HISTORICAL_INCIDENTS = [
    {
        "incident_type": "drift",
        "description": "Model drift PSI score exceeded 0.25 threshold. Fraud detection model showing degraded performance with PSI=0.28. Transaction amount distribution shifted significantly.",
        "root_cause": "Seasonal spending pattern change during holiday season caused transaction amount distribution to shift. Model trained on pre-holiday data could not generalize.",
        "action_taken": "Triggered fraud_model_retraining DAG with fresh data. Monitored DAG completion. New model trained on updated distribution.",
        "outcome": "Drift score returned to 0.04 within 2 hours of retraining. Model performance restored. ROC-AUC improved from 0.82 to 0.89.",
        "resolution_time_minutes": 95.0,
    },
    {
        "incident_type": "schema_change",
        "description": "Feature store schema change caused model server to crash. Column 'feature_v1' renamed to 'feature_v1_new' by upstream data team without coordination.",
        "root_cause": "Upstream data pipeline team renamed a feature column without notifying ML team. Model server queries failed with 'column does not exist' error.",
        "action_taken": "Rolled back model to previous version that did not depend on renamed column. Opened GitHub PR proposing schema migration with backward compatibility. Notified data team via Slack.",
        "outcome": "Service restored within 8 minutes via rollback. Schema migration PR merged next day. Added schema change notification process to runbook.",
        "resolution_time_minutes": 8.0,
    },
    {
        "incident_type": "oom",
        "description": "Model server pods killed by OOM killer. Memory usage spiked to 2.1GB, exceeding 2GB limit. Multiple pods in CrashLoopBackOff.",
        "root_cause": "Traffic spike during flash sale event caused concurrent prediction requests to exceed memory capacity. Model loaded multiple times due to race condition in startup.",
        "action_taken": "Scaled up memory limit to 4GB via Kubernetes deployment patch. Increased replica count from 2 to 4. Added memory-based HPA metric.",
        "outcome": "Pods stabilized within 3 minutes. Latency returned to normal. Added memory limit increase to standard runbook for traffic spike events.",
        "resolution_time_minutes": 12.0,
    },
    {
        "incident_type": "latency",
        "description": "p95 prediction latency exceeded 500ms threshold. Model server responding slowly. Requests timing out for downstream services.",
        "root_cause": "Database connection pool exhausted due to slow feature store queries. PostgreSQL query plan regression after statistics update caused full table scans.",
        "action_taken": "Increased connection pool size via ConfigMap update. Triggered ANALYZE on feature store tables. Scaled up model server replicas to handle backlog.",
        "outcome": "Latency returned to p95=45ms within 5 minutes. Added connection pool monitoring to dashboard. Scheduled regular ANALYZE runs in Airflow.",
        "resolution_time_minutes": 18.0,
    },
    {
        "incident_type": "drift",
        "description": "Gradual drift detected over 3 days. PSI score slowly increasing from 0.05 to 0.22. No sudden spike but consistent upward trend.",
        "root_cause": "New merchant category introduced by business team not represented in training data. Model defaulting to low fraud probability for all transactions in new category.",
        "action_taken": "Triggered retraining with expanded dataset including new merchant category. Updated feature engineering to handle unknown categories gracefully.",
        "outcome": "Drift score stabilized at 0.06 after retraining. Fraud detection rate for new merchant category improved by 23%.",
        "resolution_time_minutes": 120.0,
    },
    {
        "incident_type": "pipeline_failed",
        "description": "Retraining DAG failed at data validation step. DAG run marked as failed. No new model produced.",
        "root_cause": "Data validation check failed because fraud rate in new training data was 0.8% (below 1% threshold). Legitimate data quality issue — fraud rate genuinely lower in new period.",
        "action_taken": "Adjusted data validation threshold from 1% to 0.5% to account for improved fraud prevention. Re-triggered DAG with updated configuration.",
        "outcome": "DAG completed successfully on retry. New model trained and deployed. Updated validation thresholds documented.",
        "resolution_time_minutes": 25.0,
    },
]


def seed_incidents():
    """Seed historical incidents into Qdrant."""
    try:
        from agent.tools.memory import store_incident_resolution
        print(f"Seeding {len(HISTORICAL_INCIDENTS)} historical incidents...")

        for i, incident in enumerate(HISTORICAL_INCIDENTS):
            result = store_incident_resolution(**incident)
            if result["stored"]:
                print(f"  [{i+1}/{len(HISTORICAL_INCIDENTS)}] Stored: {incident['incident_type']}")
            else:
                print(f"  [{i+1}/{len(HISTORICAL_INCIDENTS)}] Failed: {result.get('error')}")

        print("Incident history seeded successfully!")

    except Exception as e:
        print(f"Warning: Could not seed incident history: {e}")
        print("This is OK — the agent will build its memory over time.")


if __name__ == "__main__":
    seed_incidents()
