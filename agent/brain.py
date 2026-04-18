"""
Self-Healing AI Infrastructure Brain
Main agent loop — subscribes to Kafka events, reasons with LLM, executes actions.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from typing import Any

import structlog
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.add_log_level,
        structlog.processors.JSONRenderer(),
    ]
)
logger = structlog.get_logger()

# ── Tool definitions (OpenAI function calling schema) ─────────────────────────
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_model_metrics",
            "description": (
                "Query Prometheus for model performance metrics including drift score, "
                "latency percentiles, error rate, and request volume."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "model_name": {
                        "type": "string",
                        "description": "Name of the ML model (e.g., 'fraud_detection')",
                    },
                    "time_window_minutes": {
                        "type": "integer",
                        "description": "Time window to analyze in minutes (default: 60)",
                        "default": 60,
                    },
                },
                "required": ["model_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_logs",
            "description": (
                "Query Loki for recent log entries from a service. "
                "Use this to find stack traces, database errors, or unusual patterns."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {
                        "type": "string",
                        "description": "Service name (e.g., 'fraud-detection-model-server')",
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["error", "warning", "info", "all"],
                        "description": "Log severity filter",
                        "default": "error",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum log entries to return",
                        "default": 50,
                    },
                    "time_window_minutes": {
                        "type": "integer",
                        "description": "How far back to look in minutes",
                        "default": 30,
                    },
                },
                "required": ["service_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_model_registry_info",
            "description": (
                "Query MLflow for model registry information: current production version, "
                "previous version, training metrics, and rollback availability."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "model_name": {
                        "type": "string",
                        "description": "Name of the registered model",
                    },
                },
                "required": ["model_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_kubernetes_status",
            "description": (
                "Get Kubernetes cluster status: deployment health, pod statuses, "
                "CrashLoopBackOff pods, and recent warning events."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "namespace": {
                        "type": "string",
                        "description": "Kubernetes namespace to inspect",
                        "default": "ml-platform",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trigger_airflow_dag",
            "description": (
                "Trigger an Airflow DAG run. Use 'fraud_model_retraining' to kick off "
                "the full retraining pipeline when drift is detected."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "dag_id": {
                        "type": "string",
                        "description": "DAG ID to trigger (e.g., 'fraud_model_retraining')",
                    },
                    "conf": {
                        "type": "object",
                        "description": "Optional configuration dict passed to the DAG",
                    },
                },
                "required": ["dag_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rollback_model",
            "description": (
                "Roll back the production model to the previous version. "
                "This is a HIGH RISK action — requires human approval. "
                "Use when the current model is causing degraded predictions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "model_name": {
                        "type": "string",
                        "description": "Name of the model to roll back",
                        "default": "fraud_detection",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "patch_kubernetes_deployment",
            "description": (
                "Apply a strategic merge patch to a Kubernetes deployment. "
                "Use for dynamic scaling when traffic spikes cause latency issues."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "deployment_name": {
                        "type": "string",
                        "description": "Name of the deployment to patch",
                    },
                    "namespace": {
                        "type": "string",
                        "description": "Kubernetes namespace",
                        "default": "ml-platform",
                    },
                    "patch": {
                        "type": "object",
                        "description": "Strategic merge patch dict",
                    },
                },
                "required": ["deployment_name", "patch"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_github_pr",
            "description": (
                "Create a GitHub PR with proposed configuration fixes. "
                "Use for changes that require human review (e.g., hyperparameter tuning, "
                "schema migrations, config updates)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "PR title (under 70 chars)",
                    },
                    "description": {
                        "type": "string",
                        "description": "Detailed PR description in Markdown",
                    },
                    "file_changes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "content": {"type": "string"},
                                "message": {"type": "string"},
                            },
                        },
                        "description": "List of file changes to commit",
                    },
                },
                "required": ["title", "description", "file_changes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_incident_history",
            "description": (
                "Search past incident history for similar problems and their resolutions. "
                "Always call this early in investigation to leverage institutional knowledge."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural language description of the current problem",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum similar incidents to return",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "store_incident_resolution",
            "description": (
                "Store the current incident resolution in memory for future learning. "
                "Always call this after successfully resolving an incident."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "incident_description": {
                        "type": "string",
                        "description": "Full description of what happened",
                    },
                    "root_cause": {
                        "type": "string",
                        "description": "Identified root cause",
                    },
                    "action_taken": {
                        "type": "string",
                        "description": "What was done to resolve it",
                    },
                    "outcome": {
                        "type": "string",
                        "description": "What happened after the action",
                    },
                    "incident_type": {
                        "type": "string",
                        "description": "Category: drift, crash, schema_change, latency, oom, etc.",
                    },
                    "resolution_time_minutes": {
                        "type": "number",
                        "description": "How long it took to resolve",
                    },
                },
                "required": [
                    "incident_description",
                    "root_cause",
                    "action_taken",
                    "outcome",
                ],
            },
        },
    },
]

# ── Risk levels per action ────────────────────────────────────────────────────
ACTION_RISK_LEVELS = {
    "get_model_metrics": "none",
    "get_recent_logs": "none",
    "get_model_registry_info": "none",
    "get_kubernetes_status": "none",
    "search_incident_history": "none",
    "store_incident_resolution": "low",
    "trigger_airflow_dag": "low",
    "patch_kubernetes_deployment": "medium",
    "open_github_pr": "low",
    "rollback_model": "high",
}

SYSTEM_PROMPT = """You are an autonomous MLOps agent responsible for maintaining the health of ML systems in production.

Your primary responsibilities:
1. Monitor ML model performance, infrastructure health, and data quality
2. Diagnose root causes of incidents using available tools
3. Take appropriate remediation actions based on risk level
4. Learn from every incident to improve future responses

## Investigation Protocol
When an alert arrives, ALWAYS follow this sequence:
1. Call `search_incident_history` to check for similar past incidents
2. Call `get_model_metrics` to get quantitative context
3. Call `get_recent_logs` to check for errors and stack traces
4. Call `get_model_registry_info` to understand model version context
5. Call `get_kubernetes_status` to check infrastructure health
6. Formulate a hypothesis about root cause
7. Choose the appropriate action based on your analysis

## Action Risk Levels
- **None** (execute immediately): get_model_metrics, get_recent_logs, get_model_registry_info, get_kubernetes_status, search_incident_history
- **Low** (execute with logging): trigger_airflow_dag, open_github_pr, store_incident_resolution
- **Medium** (log and proceed): patch_kubernetes_deployment
- **High** (requires human approval via Slack): rollback_model

## Decision Guidelines
- **Drift detected (PSI > 0.25)**: Check logs first. If schema errors → rollback + open PR for schema fix. If no errors → trigger retraining DAG.
- **High latency (p95 > 500ms)**: Check pod health. If pods degraded → scale up. If model issue → investigate further.
- **CrashLoopBackOff pods**: Check logs for root cause. If OOM → scale up memory. If schema error → rollback.
- **Feature store errors**: Check logs for schema changes. Rollback model if needed, open PR for schema fix.

## Output Format
Always end your response with a structured JSON summary:
```json
{
  "incident_type": "...",
  "root_cause": "...",
  "actions_taken": [...],
  "outcome": "...",
  "confidence": 0.0-1.0
}
```
"""


# ── Tool executor ─────────────────────────────────────────────────────────────
def execute_tool(tool_name: str, tool_args: dict) -> Any:
    """Execute a tool by name with given arguments."""
    from agent.tools import (
        get_kubernetes_status,
        get_model_metrics,
        get_model_registry_info,
        get_recent_logs,
        open_github_pr,
        patch_kubernetes_deployment,
        rollback_model,
        search_incident_history,
        store_incident_resolution,
        trigger_airflow_dag,
    )

    tool_map = {
        "get_model_metrics": get_model_metrics,
        "get_recent_logs": get_recent_logs,
        "get_model_registry_info": get_model_registry_info,
        "get_kubernetes_status": get_kubernetes_status,
        "patch_kubernetes_deployment": patch_kubernetes_deployment,
        "trigger_airflow_dag": trigger_airflow_dag,
        "rollback_model": rollback_model,
        "open_github_pr": open_github_pr,
        "search_incident_history": search_incident_history,
        "store_incident_resolution": store_incident_resolution,
    }

    if tool_name not in tool_map:
        return {"error": f"Unknown tool: {tool_name}"}

    logger.info("executing_tool", tool=tool_name, args=tool_args)
    start = time.time()

    try:
        result = tool_map[tool_name](**tool_args)
        elapsed = round(time.time() - start, 3)
        logger.info("tool_completed", tool=tool_name, elapsed_seconds=elapsed)
        return result
    except Exception as e:
        logger.error("tool_failed", tool=tool_name, error=str(e))
        return {"error": str(e), "tool": tool_name}


# ── Approval gate ─────────────────────────────────────────────────────────────
def check_approval_required(tool_name: str, tool_args: dict) -> bool:
    """Check if a tool call requires human approval."""
    risk = ACTION_RISK_LEVELS.get(tool_name, "medium")
    return risk == "high"


def request_approval_if_needed(
    tool_name: str,
    tool_args: dict,
    reasoning: str,
) -> bool:
    """Request human approval for high-risk actions. Returns True if approved."""
    risk = ACTION_RISK_LEVELS.get(tool_name, "medium")

    if risk not in ("high", "medium"):
        return True  # Auto-approve low/none risk

    from agent.tools.slack import send_slack_approval_request

    action_descriptions = {
        "rollback_model": f"Roll back model '{tool_args.get('model_name', 'fraud_detection')}' to previous version",
        "patch_kubernetes_deployment": f"Patch deployment '{tool_args.get('deployment_name')}' with: {json.dumps(tool_args.get('patch', {}))}",
    }

    description = action_descriptions.get(tool_name, f"Execute {tool_name} with args: {tool_args}")

    result = send_slack_approval_request(
        action_description=description,
        action_type=tool_name,
        risk_level=risk,
        reasoning=reasoning,
    )

    approved = result.get("approved", False)
    status = result.get("status", "unknown")

    logger.info(
        "approval_result",
        tool=tool_name,
        approved=approved,
        status=status,
        responded_by=result.get("responded_by"),
    )

    return approved


# ── Main agent reasoning loop ─────────────────────────────────────────────────
class SelfHealingAgent:
    def __init__(self):
        self.openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        self.model = os.getenv("OPENAI_MODEL", "gpt-4o")
        self.max_iterations = 15  # Safety limit on tool calls per incident

    def handle_event(self, event: dict) -> dict:
        """
        Process a single infrastructure event and take appropriate action.

        Args:
            event: Kafka event dict with type, details, and timestamp

        Returns:
            Incident resolution summary
        """
        incident_start = time.time()
        event_str = json.dumps(event, indent=2)

        logger.info(
            "incident_started",
            event_type=event.get("event_type"),
            model=event.get("model_name"),
        )

        # Build initial message
        user_message = f"""New infrastructure event received. Please investigate and take appropriate action.

Event Details:
{event_str}

Follow the investigation protocol: search incident history, gather metrics, check logs, assess infrastructure, then act.
"""

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]

        reasoning_log = []
        actions_taken = []
        iteration = 0

        # Agentic loop
        while iteration < self.max_iterations:
            iteration += 1

            response = self.openai_client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=TOOLS,
                tool_choice="auto",
                temperature=0.1,  # Low temperature for consistent operational decisions
            )

            message = response.choices[0].message

            # Convert SDK object to plain dict for consistent message list handling
            assistant_msg: dict = {"role": "assistant"}
            if message.content:
                assistant_msg["content"] = message.content
            if message.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in message.tool_calls
                ]
            messages.append(assistant_msg)

            # Log reasoning
            if message.content:
                reasoning_log.append({
                    "iteration": iteration,
                    "reasoning": message.content,
                    "timestamp": datetime.utcnow().isoformat(),
                })
                logger.info("agent_reasoning", iteration=iteration, content=message.content[:200])

            # Check if done
            if response.choices[0].finish_reason == "stop":
                logger.info("agent_finished", iterations=iteration)
                break

            # Process tool calls
            if not message.tool_calls:
                break

            tool_results = []
            for tool_call in message.tool_calls:
                tool_name = tool_call.function.name
                tool_args = json.loads(tool_call.function.arguments)

                # Check if approval needed
                last_reasoning = reasoning_log[-1]["reasoning"] if reasoning_log else ""
                approved = request_approval_if_needed(tool_name, tool_args, last_reasoning)

                if not approved:
                    tool_result = {
                        "error": f"Action {tool_name} was rejected by human operator or timed out",
                        "status": "rejected",
                    }
                    logger.warning("action_rejected", tool=tool_name)
                else:
                    tool_result = execute_tool(tool_name, tool_args)
                    if ACTION_RISK_LEVELS.get(tool_name, "none") != "none":
                        actions_taken.append({
                            "tool": tool_name,
                            "args": tool_args,
                            "result_summary": str(tool_result)[:200],
                            "timestamp": datetime.utcnow().isoformat(),
                        })

                tool_results.append({
                    "tool_call_id": tool_call.id,
                    "role": "tool",
                    "content": json.dumps(tool_result, default=str),
                })

            messages.extend(tool_results)

        # Extract final summary from last assistant message (skip tool results)
        final_content = ""
        for msg in reversed(messages):
            if isinstance(msg, dict):
                if msg.get("role") == "assistant" and msg.get("content"):
                    final_content = msg["content"]
                    break
            elif hasattr(msg, "role") and msg.role == "assistant" and msg.content:
                final_content = msg.content
                break

        resolution_time = round((time.time() - incident_start) / 60, 2)

        # Write post-mortem
        post_mortem = self._write_post_mortem(
            event=event,
            reasoning_log=reasoning_log,
            actions_taken=actions_taken,
            final_summary=final_content,
            resolution_time_minutes=resolution_time,
        )

        result = {
            "event": event,
            "reasoning_log": reasoning_log,
            "actions_taken": actions_taken,
            "final_summary": final_content,
            "resolution_time_minutes": resolution_time,
            "iterations": iteration,
            "post_mortem": post_mortem,
        }

        logger.info(
            "incident_resolved",
            event_type=event.get("event_type"),
            resolution_time_minutes=resolution_time,
            actions_count=len(actions_taken),
        )

        return result

    def _write_post_mortem(
        self,
        event: dict,
        reasoning_log: list,
        actions_taken: list,
        final_summary: str,
        resolution_time_minutes: float,
    ) -> str:
        """Generate a structured post-mortem document."""
        try:
            pm_prompt = f"""Write a concise post-mortem for this ML infrastructure incident.

Event: {json.dumps(event, indent=2)}

Agent Reasoning Steps:
{json.dumps([r['reasoning'][:300] for r in reasoning_log], indent=2)}

Actions Taken:
{json.dumps(actions_taken, indent=2)}

Final Summary:
{final_summary[:500]}

Resolution Time: {resolution_time_minutes} minutes

Format as Markdown with sections: Summary, Timeline, Root Cause, Action Taken, Outcome, Prevention Recommendations.
Keep it concise — under 500 words.
"""

            response = self.openai_client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": pm_prompt}],
                temperature=0.3,
                max_tokens=800,
            )
            return response.choices[0].message.content

        except Exception as e:
            logger.warning(f"Post-mortem generation failed: {e}")
            return f"# Post-Mortem\n\nEvent: {event.get('event_type')}\nResolution time: {resolution_time_minutes}m\n"

    def save_post_mortem(self, post_mortem: str, event: dict) -> str:
        """Save post-mortem to file."""
        import os

        os.makedirs("post_mortems", exist_ok=True)
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        event_type = event.get("event_type", "unknown").replace(".", "_")
        filename = f"post_mortems/{timestamp}_{event_type}.md"

        with open(filename, "w") as f:
            f.write(post_mortem)

        logger.info("post_mortem_saved", filename=filename)
        return filename


# ── Kafka consumer loop ───────────────────────────────────────────────────────
def run_agent():
    """Main entry point — subscribe to Kafka and process events."""
    from kafka import KafkaConsumer

    agent = SelfHealingAgent()

    topics = [
        os.getenv("KAFKA_TOPIC_ALERTS", "infra.alerts"),
        os.getenv("KAFKA_TOPIC_PIPELINE", "ml.pipeline.events"),
        os.getenv("KAFKA_TOPIC_PREDICTIONS", "ml.predictions.summary"),
    ]

    bootstrap_servers = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")

    logger.info("agent_starting", topics=topics, bootstrap_servers=bootstrap_servers)

    consumer = KafkaConsumer(
        *topics,
        bootstrap_servers=bootstrap_servers,
        group_id="self-healing-agent",
        value_deserializer=lambda m: json.loads(m.decode("utf-8")),
        auto_offset_reset="latest",
        enable_auto_commit=True,
        consumer_timeout_ms=1000,
    )

    logger.info("agent_ready", status="listening")

    try:
        while True:
            for message in consumer:
                event = message.value
                topic = message.topic

                logger.info(
                    "event_received",
                    topic=topic,
                    event_type=event.get("event_type"),
                )

                # Filter: only act on actionable events
                if not _is_actionable(event):
                    continue

                try:
                    result = agent.handle_event(event)

                    # Save post-mortem
                    if result.get("post_mortem"):
                        agent.save_post_mortem(result["post_mortem"], event)

                except Exception as e:
                    logger.error("event_processing_failed", error=str(e), event=event)

    except KeyboardInterrupt:
        logger.info("agent_stopping")
    finally:
        consumer.close()


def _is_actionable(event: dict) -> bool:
    """Determine if an event requires agent action."""
    event_type = event.get("event_type", "")

    # Always act on these
    actionable_types = {
        "alert_firing",
        "model_drift_critical",
        "model_drift_warning",
        "pipeline_failed",
        "pod_crash_loop",
        "high_latency",
        "feature_store_error",
    }

    if event_type in actionable_types:
        return True

    # Act on alerts with severity >= warning
    if event_type == "prometheus_alert":
        severity = event.get("severity", "info")
        return severity in ("critical", "warning")

    return False


if __name__ == "__main__":
    run_agent()
