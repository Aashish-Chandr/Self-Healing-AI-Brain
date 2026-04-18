"""
Unit tests for agent tools.
Tests that don't require live external services.
"""
import os
from unittest.mock import MagicMock, patch

import pytest

# Set test environment variables
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("MLFLOW_TRACKING_URI", "http://localhost:5000")
os.environ.setdefault("PROMETHEUS_URL", "http://localhost:9090")
os.environ.setdefault("LOKI_URL", "http://localhost:3100")
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PASSWORD", "test")


class TestMetricsTool:
    """Tests for the Prometheus metrics tool."""

    @patch("agent.tools.metrics.requests.get")
    def test_get_model_metrics_success(self, mock_get):
        """Test successful metrics retrieval."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "status": "success",
            "data": {
                "result": [
                    {"value": [1234567890, "0.15"]}
                ]
            }
        }
        mock_get.return_value = mock_response

        from agent.tools.metrics import get_model_metrics
        result = get_model_metrics("fraud_detection", time_window_minutes=60)

        assert result["model_name"] == "fraud_detection"
        assert result["time_window_minutes"] == 60
        assert "timestamp" in result

    @patch("agent.tools.metrics.requests.get")
    def test_get_model_metrics_drift_status(self, mock_get):
        """Test drift status classification."""
        def mock_query(url, params=None, timeout=None):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            query = params.get("query", "") if params else ""
            if "drift_score" in query:
                resp.json.return_value = {
                    "status": "success",
                    "data": {"result": [{"value": [0, "0.27"]}]}
                }
            else:
                resp.json.return_value = {"status": "success", "data": {"result": []}}
            return resp

        mock_get.side_effect = mock_query

        from agent.tools.metrics import get_model_metrics
        result = get_model_metrics("fraud_detection")

        assert result["drift_score"] == pytest.approx(0.27)
        assert result["drift_status"] == "critical"

    @patch("agent.tools.metrics.requests.get")
    def test_get_model_metrics_prometheus_unavailable(self, mock_get):
        """Test graceful handling when Prometheus is unavailable."""
        mock_get.side_effect = Exception("Connection refused")

        from agent.tools.metrics import get_model_metrics
        result = get_model_metrics("fraud_detection")

        # Should return partial result without crashing
        assert result["model_name"] == "fraud_detection"
        assert result["drift_score"] is None
        assert result["drift_status"] == "unknown"


class TestLogsTool:
    """Tests for the Loki logs tool."""

    @patch("agent.tools.logs.requests.get")
    def test_get_recent_logs_success(self, mock_get):
        """Test successful log retrieval."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "data": {
                "result": [
                    {
                        "stream": {"app": "fraud-detection-model-server", "level": "error"},
                        "values": [
                            ["1234567890000000000", "ERROR: Database connection failed"],
                            ["1234567891000000000", "ERROR: psycopg2.OperationalError: column does not exist"],
                        ]
                    }
                ]
            }
        }
        mock_get.return_value = mock_response

        from agent.tools.logs import get_recent_logs
        result = get_recent_logs("fraud-detection-model-server", severity="error")

        assert result["service_name"] == "fraud-detection-model-server"
        assert len(result["entries"]) == 2
        assert result["summary"]["error_count"] == 2

    @patch("agent.tools.logs.requests.get")
    def test_get_recent_logs_detects_schema_errors(self, mock_get):
        """Test that schema errors are detected in log patterns."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "data": {
                "result": [
                    {
                        "stream": {"app": "model-server"},
                        "values": [
                            ["1234567890000000000", "ERROR: column 'feature_v1' does not exist in schema"],
                        ]
                    }
                ]
            }
        }
        mock_get.return_value = mock_response

        from agent.tools.logs import get_recent_logs
        result = get_recent_logs("fraud-detection-model-server")

        assert result["summary"]["error_patterns"].get("schema_errors", 0) > 0

    def test_get_recent_logs_loki_unavailable(self):
        """Test fallback when Loki is unavailable."""
        with patch("agent.tools.logs.requests.get") as mock_get:
            import requests as req
            mock_get.side_effect = req.exceptions.ConnectionError("Cannot connect to Loki")

            from agent.tools.logs import get_recent_logs
            result = get_recent_logs("fraud-detection-model-server")

            # Should return error info and fallback entries
            assert result["error"] is not None
            assert len(result["entries"]) > 0  # Fallback entries


class TestAirflowTool:
    """Tests for the Airflow DAG trigger tool."""

    @patch("agent.tools.airflow.requests.post")
    def test_trigger_dag_success(self, mock_post):
        """Test successful DAG trigger."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_response.json.return_value = {
            "dag_run_id": "agent_triggered_20240115_034200",
            "state": "queued",
            "logical_date": "2024-01-15T03:42:00Z",
        }
        mock_post.return_value = mock_response

        from agent.tools.airflow import trigger_airflow_dag
        result = trigger_airflow_dag(
            "fraud_model_retraining",
            conf={"triggered_by": "self_healing_agent", "drift_score": 0.27}
        )

        assert result["triggered"] is True
        assert result["dag_id"] == "fraud_model_retraining"
        assert result["run_id"] == "agent_triggered_20240115_034200"

    @patch("agent.tools.airflow.requests.post")
    def test_trigger_dag_failure(self, mock_post):
        """Test DAG trigger failure handling."""
        import requests as req
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.text = "DAG not found"
        mock_post.side_effect = req.exceptions.HTTPError(response=mock_response)

        from agent.tools.airflow import trigger_airflow_dag
        result = trigger_airflow_dag("nonexistent_dag")

        assert result["triggered"] is False
        assert result["error"] is not None


class TestRollbackTool:
    """Tests for the model rollback tool."""

    @patch("requests.post")
    @patch("mlflow.tracking.MlflowClient")
    def test_rollback_success(self, mock_client_class, mock_post):
        """Test successful model rollback."""
        mock_client = MagicMock()
        mock_client_class.return_value = mock_client

        # Mock production version
        prod_version = MagicMock()
        prod_version.version = "3"
        mock_client.get_latest_versions.return_value = [prod_version]

        # Mock archived versions
        archived_v2 = MagicMock()
        archived_v2.version = "2"
        archived_v2.current_stage = "Archived"

        archived_v1 = MagicMock()
        archived_v1.version = "1"
        archived_v1.current_stage = "Archived"

        mock_client.search_model_versions.return_value = [archived_v2, archived_v1]

        # Mock model server reload
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"version": "2"}
        mock_post.return_value = mock_response

        from agent.tools.rollback import rollback_model
        result = rollback_model("fraud_detection")

        assert result["success"] is True
        assert result["rolled_back_from_version"] == "3"
        assert result["rolled_back_to_version"] == "2"

    @patch("mlflow.tracking.MlflowClient")
    def test_rollback_no_archived_version(self, mock_client_class):
        """Test rollback when no archived version exists."""
        mock_client = MagicMock()
        mock_client_class.return_value = mock_client

        prod_version = MagicMock()
        prod_version.version = "1"
        mock_client.get_latest_versions.return_value = [prod_version]
        mock_client.search_model_versions.return_value = []

        from agent.tools.rollback import rollback_model
        result = rollback_model("fraud_detection")

        assert result["success"] is False
        assert "No archived version" in result["error"]


class TestMemoryTool:
    """Tests for the Qdrant memory tools."""

    @patch("agent.tools.memory._get_qdrant_client")
    @patch("agent.tools.memory._get_embedding")
    def test_search_incident_history(self, mock_embed, mock_qdrant):
        """Test incident history search."""
        mock_embed.return_value = [0.1] * 1536

        mock_client = MagicMock()
        mock_qdrant.return_value = mock_client

        mock_hit = MagicMock()
        mock_hit.score = 0.85
        mock_hit.payload = {
            "incident_type": "drift",
            "description": "Model drift detected, PSI=0.28",
            "root_cause": "Data distribution shift in transaction amounts",
            "action_taken": "Triggered retraining DAG",
            "outcome": "Drift score returned to 0.05 after retraining",
            "resolved_at": "2024-01-10T04:00:00Z",
            "resolution_time_minutes": 45.0,
        }
        mock_client.search.return_value = [mock_hit]

        from agent.tools.memory import search_incident_history
        result = search_incident_history("model drift detected high PSI score")

        assert len(result["similar_incidents"]) == 1
        assert result["similar_incidents"][0]["similarity_score"] == 0.85
        assert result["similar_incidents"][0]["incident_type"] == "drift"

    @patch("agent.tools.memory._get_qdrant_client")
    @patch("agent.tools.memory._get_embedding")
    def test_store_incident_resolution(self, mock_embed, mock_qdrant):
        """Test storing incident resolution."""
        mock_embed.return_value = [0.1] * 1536
        mock_client = MagicMock()
        mock_qdrant.return_value = mock_client

        from agent.tools.memory import store_incident_resolution
        result = store_incident_resolution(
            incident_description="Model drift PSI=0.27 detected",
            root_cause="Transaction amount distribution shifted",
            action_taken="Triggered fraud_model_retraining DAG",
            outcome="Drift score recovered to 0.08 after 45 minutes",
            incident_type="drift",
            resolution_time_minutes=45.0,
        )

        assert result["stored"] is True
        assert result["incident_id"] is not None
        mock_client.upsert.assert_called_once()


class TestSlackTool:
    """Tests for the Slack approval tool."""

    def test_auto_approve_when_slack_not_configured(self):
        """Test that low-risk actions are auto-approved when Slack is not configured."""
        with patch.dict(os.environ, {"SLACK_BOT_TOKEN": ""}):
            from agent.tools.slack import send_slack_approval_request
            result = send_slack_approval_request(
                action_description="Trigger retraining DAG",
                action_type="trigger_airflow_dag",
                risk_level="low",
                reasoning="Drift detected, retraining needed",
            )

            assert result["approved"] is True
            assert result["status"] == "auto_approved"

    def test_reject_high_risk_when_slack_not_configured(self):
        """Test that high-risk actions are rejected when Slack is not configured."""
        with patch.dict(os.environ, {"SLACK_BOT_TOKEN": ""}):
            from agent.tools.slack import send_slack_approval_request
            result = send_slack_approval_request(
                action_description="Roll back production model",
                action_type="rollback_model",
                risk_level="high",
                reasoning="Drift detected",
            )

            assert result["approved"] is False
            assert result["error"] is not None


class TestDatasetGeneration:
    """Tests for the synthetic dataset generator."""

    def test_generate_fraud_dataset(self):
        """Test that dataset generation produces valid data."""
        import sys
        sys.path.insert(0, "ml_pipeline/training")
        from generate_dataset import generate_fraud_dataset

        df = generate_fraud_dataset(n_samples=1000)

        assert len(df) == 1000
        assert "is_fraud" in df.columns
        assert df["is_fraud"].dtype in ["int64", "int32"]
        assert 0.01 <= df["is_fraud"].mean() <= 0.15  # Reasonable fraud rate
        assert df["transaction_amount"].min() > 0
        assert df["hour_of_day"].between(0, 23).all()
        assert df["day_of_week"].between(0, 6).all()

    def test_generate_drifted_dataset(self):
        """Test that drifted dataset has shifted distributions."""
        import sys
        sys.path.insert(0, "ml_pipeline/training")
        from generate_dataset import generate_drifted_dataset, generate_fraud_dataset

        base_df = generate_fraud_dataset(n_samples=1000)
        drifted_df = generate_drifted_dataset(base_df, drift_factor=0.5)

        # Drifted amounts should be higher on average
        assert drifted_df["transaction_amount"].mean() > base_df["transaction_amount"].mean()

        # More online transactions in drifted set
        assert drifted_df["is_online_transaction"].mean() > base_df["is_online_transaction"].mean()


class TestBrainRiskLevels:
    """Tests for the agent brain risk level logic."""

    def test_action_risk_levels_defined(self):
        """Test that all tools have risk levels defined."""
        from agent.brain import ACTION_RISK_LEVELS, TOOLS

        tool_names = {t["function"]["name"] for t in TOOLS}
        for tool_name in tool_names:
            assert tool_name in ACTION_RISK_LEVELS, f"Missing risk level for {tool_name}"

    def test_high_risk_actions(self):
        """Test that rollback is classified as high risk."""
        from agent.brain import ACTION_RISK_LEVELS
        assert ACTION_RISK_LEVELS["rollback_model"] == "high"

    def test_read_only_actions_are_safe(self):
        """Test that read-only tools have no risk."""
        from agent.brain import ACTION_RISK_LEVELS
        safe_tools = [
            "get_model_metrics",
            "get_recent_logs",
            "get_model_registry_info",
            "get_kubernetes_status",
            "search_incident_history",
        ]
        for tool in safe_tools:
            assert ACTION_RISK_LEVELS[tool] == "none", f"{tool} should be risk-free"

    def test_tools_schema_valid(self):
        """Test that all tool schemas are valid OpenAI function calling format."""
        from agent.brain import TOOLS

        for tool in TOOLS:
            assert tool["type"] == "function"
            func = tool["function"]
            assert "name" in func
            assert "description" in func
            assert "parameters" in func
            params = func["parameters"]
            assert params["type"] == "object"
            assert "properties" in params
